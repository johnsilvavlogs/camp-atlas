local CAPABILITY = "BG3Companion/camp-atlas-freshness-v1.json"
-- FindFiles uses the user profile root; LoadFile starts inside Script Extender.
local LEASE_DIRECTORY = "Script Extender/BG3Companion"
-- Include the legacy lease in the same directory lookup so a missing file does not
-- need a separate LoadFile call. A v2 reader can still fall back to v1.
local LEASE_GLOB = "camp-atlas-*"
local LEGACY_NAME = "camp-atlas-freshness-v1.json"
local POWER_SAVER = "camp-atlas-power-saver-v1.enabled"
local IDLE_GRACE_MS = 30000
local WAKE_PROBE_MS = 250
local LEASE_NAME_LENGTH = #"camp-atlas-ready-" + 10 + #".lease"
local MAX_LEASE_MARKERS = 8
local PROBE_MS = 500
local MAX_LEASE_SECONDS = 6
local FULL_REFRESH_MS = 300000
local MAX_RECEIPT_BYTES = 16384
local MAX_PARTY_ROWS = 128
local JSON = { Beautify = false }
local HEADER_TIMES = { sequence = true, party = true }
local MEMBER_TIMES = { sampleSequence = true, sampleEpoch = true }
local SHEET_TIMES = { sheetSequence = true, sheetEpoch = true }

local nextProbe, active = 0, false
local expires, monotonicLimit, lastEpoch, lastMonotonic
local allowStandby, idleSince = false, nil
local findLeaseFiles = type(Ext.IO.FindFiles) == "function" and Ext.IO.FindFiles or nil

local function leaseClock()
    local ok, epoch = pcall(Ext.Timer.ClockEpoch)
    if not ok or type(epoch) ~= "number" or not (epoch > 0 and epoch < math.huge) then return end
    if lastEpoch and epoch < lastEpoch then
        lastEpoch = epoch
        if expires and expires - epoch > MAX_LEASE_SECONDS then
            -- The previous lease is outside the corrected clock's valid window.
            expires, monotonicLimit = nil, nil
        end
        return
    end
    lastEpoch = epoch
    return epoch
end

local function acceptLease(now, epoch, advertised)
    local remaining = advertised - epoch
    if remaining <= 0 or remaining > MAX_LEASE_SECONDS then return false end
    local limit = now + remaining * 1000
    if expires and advertised < expires then return false end
    if advertised == expires then
        -- A lease keeps its original deadline if the wall clock stopped.
        limit = math.min(limit, monotonicLimit)
    end
    if now >= limit then return false end
    expires, monotonicLimit, active = advertised, limit, true
    return true
end

local function probeLeaseMarkers(now)
    -- Saving power is a separate, explicit desktop preference. An older
    -- extender, a failed directory lookup or an ambiguous list keeps full data.
    allowStandby = false
    if not findLeaseFiles then return false, true end
    local ok, names = pcall(findLeaseFiles, LEASE_DIRECTORY, LEASE_GLOB, "user", false, false)
    if not ok or type(names) ~= "table" then return false, true end
    local count, legacy, best, enabled = 0, false, nil, false
    local epoch
    for index, name in ipairs(names) do
        if index > 64 then return false, true end
        if name == POWER_SAVER then
            enabled = true
        elseif name == LEGACY_NAME then
            legacy = true
        elseif type(name) == "string" and name:match("^[Cc][Aa][Mm][Pp]%-[Aa][Tt][Ll][Aa][Ss]%-[Rr][Ee][Aa][Dd][Yy]%-.-%.[Ll][Ee][Aa][Ss][Ee]$") then
            count = count + 1
            if count <= MAX_LEASE_MARKERS and #name == LEASE_NAME_LENGTH then
                local digits = name:match("^camp%-atlas%-ready%-([0-9]+)%.lease$")
                local expiry = digits and tonumber(digits)
                if expiry then
                    epoch = epoch or leaseClock()
                    if not epoch then return false, false end
                    if expiry > epoch and expiry - epoch <= MAX_LEASE_SECONDS
                        and (not best or expiry > best) then best = expiry end
                end
            end
        end
    end
    if count > MAX_LEASE_MARKERS then return false, true end
    allowStandby = enabled and (epoch or leaseClock()) ~= nil
    return best ~= nil and acceptLease(now, epoch, best), legacy
end

local function leaseActive(now)
    if lastMonotonic and now < lastMonotonic then
        active, allowStandby, nextProbe = false, false, 0
        lastMonotonic = now
        return false
    end
    lastMonotonic = now

    local epoch
    if active then
        epoch = leaseClock()
        if epoch and epoch < expires and now < monotonicLimit then return true end
        active = false
        if not epoch then
            allowStandby = false
            nextProbe = now + PROBE_MS
            return false
        end
        nextProbe = now
    end
    if now < nextProbe then return false end
    nextProbe = now + PROBE_MS

    local directoryReady, legacy = probeLeaseMarkers(now)
    if directoryReady or not legacy then return directoryReady end
    local ok, raw = pcall(Ext.IO.LoadFile, CAPABILITY)
    if not ok or type(raw) ~= "string" or #raw ~= 10 or not raw:match("^%d+$") then
        allowStandby = false
        return false
    end
    epoch = leaseClock()
    if not epoch then allowStandby = false; return false end
    return acceptLease(now, epoch, tonumber(raw))
end

local function shouldCollect(now)
    if leaseActive(now) or not allowStandby then
        idleSince = nil
        return true
    end
    if not idleSince or now < idleSince then idleSince = now end
    if now - idleSince < IDLE_GRACE_MS then return true end
    nextProbe = math.min(nextProbe, now + WAKE_PROBE_MS)
    return false
end

local function resetActivity()
    idleSince, allowStandby, nextProbe, active = nil, false, 0, false
end

local function sameValue(left, right, exclude)
    local kind = type(left)
    if kind ~= type(right) then return false end
    if kind == "table" then
        if left == right then return true end
        for key, value in pairs(left) do
            if not (exclude and exclude[key]) and not sameValue(value, right[key]) then return false end
        end
        for key in pairs(right) do
            if not (exclude and exclude[key]) and left[key] == nil then return false end
        end
        return true
    end
    if left ~= right then return false end
    if kind == "number" then
        return math.type(left) == math.type(right) and (left ~= 0 or 1 / left == 1 / right)
    end
    return true
end

local function unchanged(base, meta, rows, rich)
    if #base.rows ~= #rows or not sameValue(base.meta, meta, HEADER_TIMES) then return false end
    for index, row in ipairs(rows) do
        local prior = base.rows[index]
        if rich then
            if not sameValue(prior.content, row.content, MEMBER_TIMES) then return false end
        elseif not sameValue(prior, row, meta.sheetProtocol == 1 and SHEET_TIMES or nil) then
            return false
        end
    end
    return true
end

local function save(path, raw)
    local ok, result = pcall(Ext.IO.SaveFile, path, raw)
    return ok and result
end

local function reseedRequested(path, base, now)
    if now < base.nextReseedProbe then return false end
    base.nextReseedProbe = now + PROBE_MS
    local ok, request = pcall(Ext.IO.LoadFile, path)
    return ok and request == base.identity
end

local function newWriter(path, maxBytes, rich)
    local receiptPath = path:gsub("%.json$", ".freshness.json")
    local reseedPath = path:gsub("%.json$", ".reseed")
    local serial, base = 0, nil
    return function(now, meta, rows, encode)
        local compact = #rows > 0 and #rows <= MAX_PARTY_ROWS and leaseActive(now)
        serial = serial + 1
        if compact and base and now < base.refreshAt and unchanged(base, meta, rows, rich)
            and not reseedRequested(reseedPath, base, now) then
            local receipt = {
                base = base.serial, baseBytes = base.bytes, serial = serial,
                sessionId = meta.sessionId, sequence = meta.sequence,
            }
            if rich then
                receipt.party = {}
                for index, row in ipairs(rows) do
                    receipt.party[index] = { row.content.sampleSequence, row.content.sampleEpoch }
                end
            elseif meta.sheetProtocol == 1 then
                -- A basic sheet refresh must not force a full position write.
                -- Zeroes mean this actor has not had a sheet scan yet.
                receipt.sheets = {}
                for index, row in ipairs(rows) do
                    receipt.sheets[index] = { row.sheetSequence or 0, row.sheetEpoch or 0 }
                end
            end
            local wire = Ext.Json.Stringify(receipt, JSON)
            if #wire <= MAX_RECEIPT_BYTES and save(receiptPath, wire) then
                -- The latest equivalent rows keep comparison work local to newly sampled members.
                base.meta, base.rows = meta, rows
                return true
            end
            compact = false
        end
        base = nil
        local raw = encode(meta, rows)
        if #raw > maxBytes then return false end
        if compact then
            local tagged = raw:sub(1, -2) .. ',"campAtlasFreshnessBase":' .. serial .. "}"
            if #tagged <= maxBytes and save(path, tagged) then
                base = {
                    serial = serial, bytes = #tagged, meta = meta, rows = rows, refreshAt = now + FULL_REFRESH_MS,
                    identity = meta.sessionId .. ":" .. serial, nextReseedProbe = now,
                }
                return true
            end
        end
        return save(path, raw)
    end
end

-- Keep the expensive stable JSON separate from its small, changing sample clocks.
-- The writer can still publish a normal complete member, with no change to its shape
-- or byte count. Reuse only detached Lua data, never an engine proxy.
local function encodeStableMember(content, previous)
    local stable, clocks = {}, {}
    for key, value in pairs(content) do
        if MEMBER_TIMES[key] then clocks[key] = value else stable[key] = value end
    end
    local body
    if previous and previous.body and sameValue(previous.content, content, MEMBER_TIMES) then
        body = previous.body
        for key in pairs(stable) do content[key] = previous.content[key] end
    else
        body = Ext.Json.Stringify(stable, JSON):sub(1, -2)
    end
    local stamps = Ext.Json.Stringify(clocks, JSON):sub(2)
    return {
        content = content, body = body, stamps = stamps, bytes = #body + 1 + #stamps,
    }
end

local function memberJson(row)
    return row.encoded or (row.body .. "," .. row.stamps)
end

return {
    newWriter = newWriter, leaseProtocol = findLeaseFiles and 2 or nil,
    shouldCollect = shouldCollect, resetActivity = resetActivity,
    encodeStableMember = encodeStableMember, memberJson = memberJson,
}
