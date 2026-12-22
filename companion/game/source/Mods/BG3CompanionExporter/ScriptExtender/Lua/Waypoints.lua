local OUTPUT = "BG3Companion/waypoints.json"
local SCAN_MS = 2000
local HEARTBEAT_MS = 5000
local NIL_GUID = "00000000-0000-0000-0000-000000000000"
local GUID = "^" .. ("%x"):rep(8) .. "%-" .. ("%x"):rep(4) .. "%-" .. ("%x"):rep(4)
    .. "%-" .. ("%x"):rep(4) .. "%-" .. ("%x"):rep(12) .. "$"

local function guid(value)
    if type(value) ~= "string" or (#value > 36 and value:sub(-37, -37) ~= "_") then return end
    local id = value:sub(-36):lower()
    if id ~= NIL_GUID then return id:match(GUID) end
end

local function optional(read, ...)
    local ok, a, b, c = pcall(read, ...)
    if ok then return a, b, c end
end

local function nonempty(value)
    if type(value) == "string" and value:match("%S") then return value end
end

local function finite(value)
    return type(value) == "number" and value > -math.huge and value < math.huge
end

local function definitions()
    local rows = optional(function() return Osi.DB_WaypointInfo:Get(nil, nil, nil, nil) end)
    if type(rows) ~= "table" then return end
    local items = {}
    for _, row in ipairs(rows) do
        local id = type(row) == "table" and nonempty(row[2])
        local itemId = id and guid(row[3])
        if itemId then
            local prior = items[id]
            if prior == nil then
                items[id] = { native = row[3], itemId = itemId }
            elseif prior and prior.itemId ~= itemId then
                items[id] = false
            end
        end
    end
    if next(items) then return items end
end

local function admittedGrants(grants, party)
    local actors, regions, visibleTo = {}, {}, {}
    for _, member in ipairs(party) do
        actors[member.id] = true
        if member.region then regions[member.region] = true end
    end
    for _, grant in ipairs(grants) do
        local key = type(grant) == "table" and nonempty(grant[1])
        local id = key and guid(grant[2])
        if actors[id] then
            if not visibleTo[key] then visibleTo[key] = {} end
            visibleTo[key][id] = true
        end
    end
    return visibleTo, regions
end

local function loadedItem(itemId)
    local entity = Ext.Entity.Get(itemId)
    return entity and entity.IsItem ~= nil
end

local function labelOf(id)
    local key = Ext.Loca.GetTranslatedStringKey(id)
    if key == nil then return end
    local handle = type(key) == "string" and key or key.Handle.Handle
    if nonempty(handle) then return nonempty(Ext.Loca.GetTranslatedString(handle, "")) end
end

local function waypoint(id, item, actors, regions)
    -- Resolving a GUID through ECS is quiet even when the shrine is unloaded.
    if not optional(loadedItem, item.itemId) then return end
    local region = nonempty(optional(function() return Osi.GetRegion(item.native) end))
    if not regions[region] then return end
    local x, y, z = optional(function() return Osi.GetPosition(item.native) end)
    if not (finite(x) and finite(y) and finite(z)) then return end

    item.label = item.label or optional(labelOf, id)
    local visibleTo = {}
    for actor in pairs(actors) do visibleTo[#visibleTo + 1] = actor end
    table.sort(visibleTo)
    return { id = id, label = item.label or id, region = region, x = x, y = y, z = z, visibleTo = visibleTo }
end

local function sameWaypoints(left, right)
    if not left or #left ~= #right then return false end
    for i, row in ipairs(left) do
        local other = right[i]
        if row.id ~= other.id or row.label ~= other.label or row.region ~= other.region
            or row.x ~= other.x or row.y ~= other.y or row.z ~= other.z
            or #row.visibleTo ~= #other.visibleTo then return false end
        for j, id in ipairs(row.visibleTo) do
            if id ~= other.visibleTo[j] then return false end
        end
    end
    return true
end

local function newCollector()
    local session, items, last, nextScan, nextHeartbeat
    return function(now, frame, _, scanOnly)
        if scanOnly or frame.powerSaving or not frame.sessionId then return end
        if frame.sessionId ~= session then
            session, items, last, nextScan, nextHeartbeat = frame.sessionId, nil, nil, 0, 0
        end
        if now < nextScan then return end
        nextScan = now + SCAN_MS

        local grants = optional(function() return Osi.DB_WaypointUnlocked:Get(nil, nil) end)
        if type(grants) ~= "table" then return nil, nil, true end
        local visibleTo, regions = admittedGrants(grants, frame.party)
        if next(visibleTo) then
            items = items or definitions()
            if not items then return nil, nil, true end
        end

        local rows = {}
        for id, actors in pairs(visibleTo) do
            local item = items[id]
            local row = item and waypoint(id, item, actors, regions)
            if row then rows[#rows + 1] = row end
        end
        table.sort(rows, function(a, b) return a.id < b.id end)
        if now < nextHeartbeat and sameWaypoints(last, rows) then
            nextScan = math.min(nextScan, nextHeartbeat)
            return nil, nil, true
        end

        local epoch = optional(Ext.Timer.ClockEpoch)
        if finite(epoch) and epoch > 0 then
            local saved = optional(function()
                local payload = { schemaVersion = 1, sessionId = session, sampleEpoch = epoch, waypoints = rows }
                return Ext.IO.SaveFile(OUTPUT, Ext.Json.Stringify(payload, { Beautify = false }))
            end)
            if saved then last, nextHeartbeat = rows, now + HEARTBEAT_MS end
        end
        return nil, nil, true
    end
end

return { newCollector = newCollector }
