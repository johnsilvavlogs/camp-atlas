-- Read only Osiris character ownership for the position export's active roster.
local STATE = "BG3Companion/state.json"
local OUTPUT = "BG3Companion/relations.json"
local TEMP = "CampAtlasRelationsOnly"
local INTERVAL = 1500
local LIMIT = 64
local NIL = "00000000-0000-0000-0000-000000000000"
local GUID = "^" .. ("%x"):rep(8) .. "%-" .. ("%x"):rep(4) .. "%-" .. ("%x"):rep(4)
    .. "%-" .. ("%x"):rep(4) .. "%-" .. ("%x"):rep(12) .. "$"

local function uuid(value)
    if type(value) ~= "string" then return nil end
    if #value > 36 and value:sub(-37, -37) ~= "_" then return nil end
    local id = value:sub(-36):lower()
    return id ~= NIL and id:match(GUID) or nil
end

local function members(frame)
    if type(frame) ~= "table" or frame.schemaVersion ~= 1 or not uuid(frame.sessionId)
        or type(frame.sequence) ~= "number" or frame.sequence < 1 or frame.sequence % 1 ~= 0
        or type(frame.party) ~= "table" or #frame.party == 0 or #frame.party > LIMIT then return nil end
    local roster = {}
    for _, member in ipairs(frame.party) do
        local id = type(member) == "table" and uuid(member.id)
        if not id or member.id ~= id or roster[id] then return nil end
        roster[id] = true
    end
    return roster
end

local function ownership(roster)
    local edges = {}
    for child in pairs(roster) do
        -- CharacterGetOwner includes party followers as well as summons.
        -- A failed query is distinct from a successful query with no parent.
        local ok, native = pcall(function() return Osi.CharacterGetOwner(child) end)
        if not ok then return nil end
        local owner = uuid(native)
        if owner and owner ~= child and roster[owner] then edges[child] = owner end
    end
    local rows = {}
    for child, owner in pairs(edges) do
        local seen, current = { [child] = true }, owner
        while edges[current] and not seen[current] do
            seen[current], current = true, edges[current]
        end
        if not seen[current] then rows[#rows + 1] = { id = child, ownerId = owner } end
    end
    table.sort(rows, function(a, b) return a.id < b.id end)
    return rows
end

local function newCollector()
    local session, sequence, nextSample = nil, 0, 0
    return function(now, frame)
        if type(frame) ~= "table" or type(frame.sequence) ~= "number" then return nil end
        if session ~= frame.sessionId then
            session, sequence, nextSample = frame.sessionId, 0, 0
        end
        if now < nextSample or frame.sequence <= sequence then return nil end
        nextSample = now + INTERVAL
        local roster = members(frame)
        if not roster then return nil, nil, true end
        local rows = ownership(roster)
        local epoch = Ext.Timer.ClockEpoch()
        if not rows or type(epoch) ~= "number" or epoch <= 0 then return nil, nil, true end
        local payload = {
            schemaVersion = 1, sessionId = session, sequence = frame.sequence,
            sampleEpoch = epoch, relations = rows,
        }
        if not Ext.IO.SaveFile(OUTPUT, Ext.Json.Stringify(payload, { Beautify = false })) then
            return nil, "Could not write " .. OUTPUT, true
        end
        sequence = frame.sequence
        return #rows, nil, true
    end
end

local function running()
    return tostring(Ext.Utils.GetGameState()) == "Running"
end

local function readFrame()
    local raw = Ext.IO.LoadFile(STATE)
    if raw and #raw <= 262144 then
        local ok, frame = pcall(Ext.Json.Parse, raw)
        if ok and members(frame) then return frame end
    end
end

local function startTemporary(expectedAvatar, expectedSession)
    if not Ext.IsServer() or not running() or not uuid(expectedAvatar) or uuid(expectedAvatar) ~= expectedAvatar
        or not uuid(expectedSession) or Osi.IsPartyMember(expectedAvatar, 0) ~= 1 then
        return { active = false, reason = "Expected running party and session required" }
    end
    local first = readFrame()
    if not first or first.sessionId ~= expectedSession or not members(first)[expectedAvatar] then
        return { active = false, reason = "Matching position exporter frame required" }
    end
    if first.relationsProtocol == 1 then
        return { active = true, packaged = true, sessionId = expectedSession }
    end
    if _G[TEMP] then
        return { active = _G[TEMP].session == expectedSession, sessionId = _G[TEMP].session }
    end

    local owner, step = { session = expectedSession }, newCollector()
    local checked, advance = 0, first.sequence
    local function stop()
        if owner.tick then Ext.Events.Tick:Unsubscribe(owner.tick) end
        if owner.loading then Ext.Events.SessionLoading:Unsubscribe(owner.loading) end
        _G[TEMP] = nil
    end
    local ok, errorMessage = pcall(function()
        owner.loading = Ext.Events.SessionLoading:Subscribe(stop)
        owner.tick = Ext.Events.Tick:Subscribe(function()
            local now = Ext.Timer.MonotonicTime()
            if now < checked or not running() then return end
            checked = now + INTERVAL
            local latest = readFrame()
            if not latest then return end
            if latest.sessionId ~= owner.session or latest.relationsProtocol == 1 then stop(); return end
            if latest.sequence <= advance then return end
            advance = latest.sequence
            local success, count, failure = pcall(step, now, latest)
            if success and count then owner.sequence = latest.sequence end
            owner.lastError = success and failure or (not success and tostring(count) or nil)
        end)
    end)
    if not ok then stop(); error(errorMessage) end
    _G[TEMP] = owner
    return { active = true, sessionId = expectedSession }
end

return { newCollector = newCollector, startTemporary = startTemporary }
