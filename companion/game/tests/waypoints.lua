-- Run with Lua 5.4, passing Waypoints.lua.
local function guid(n)
    return ("abcdef00-0000-0000-0000-%012d"):format(n)
end

local function native(kind, id)
    return "S_" .. kind .. "_" .. id:upper()
end

local host, guest, outsider = guid(1), guid(2), guid(3)
local shrine, remote, missing, trigger, decorative = guid(4), guid(5), guid(6), guid(7), guid(8)
local site, secondSite = "WAYP_WYR_Rivington", "WAYP_WYR_SharessCaress"
local sites = {
    { "Act3a", site, native("Item", shrine), native("Trigger", trigger) },
    { "Act3a", secondSite, native("Item", decorative), native("Trigger", trigger) },
    { "Act3b", "WAYP_LOW_Remote", native("Item", remote), native("Trigger", trigger) },
    { "Act1", "WAYP_FOR_Missing", native("Item", missing), native("Trigger", trigger) },
    { "Act3a", "WAYP_WYR_Locked", native("Item", trigger), native("Trigger", trigger) },
}
local grants = {
    { site, native("Actor", guest) },
    { site, native("Actor", host) },
    { site, native("Actor", host) },
    { site, native("Actor", outsider) },
    { secondSite, native("Actor", outsider) },
    { "WAYP_LOW_Remote", native("Actor", host) },
    { "WAYP_FOR_Missing", native("Actor", host) },
}
local frame = {
    sessionId = "first",
    party = { { id = host, region = "BGO_Main_A" }, { id = guest, region = "BGO_Main_A" } },
}
local now, grantReads, catalogReads, unexpected = 0, 0, 0, 0
local absentGrants, absentCatalog, saveFailed = true, false, false
local writes, available = {}, { [shrine] = true, [remote] = true, [decorative] = true }
local function fail(message)
    unexpected = unexpected + 1
    error(message)
end

Ext = {
    Entity = { Get = function(id)
        if id == trigger or id == decorative and frame.sessionId == "first" then fail("undiscovered object read") end
        if available[id] then return { IsItem = {} } end
    end },
    Loca = {
        GetTranslatedStringKey = function(id)
            if id == secondSite then return { Handle = { Handle = "hsharess" } } end
            assert(id == site)
            return "hrivington"
        end,
        GetTranslatedString = function(handle, empty)
            if empty ~= "" then fail("invalid translation fallback") end
            if handle == "hrivington" then return "Rivington" end
            if handle == "hsharess" then return "Sharess' Caress" end
            fail("invalid localization handle")
        end,
    },
    Timer = { ClockEpoch = function() return 1800000000 + math.floor(now / 1000) end },
    Json = { Stringify = function(payload) return payload end },
    IO = { SaveFile = function(path, payload)
        if path ~= "BG3Companion/waypoints.json" then fail("unexpected output path") end
        if saveFailed then error("fixture write failure") end
        writes[#writes + 1] = payload
        return true
    end },
}
Osi = {
    DB_WaypointUnlocked = { Get = function(_, ...)
        if select("#", ...) ~= 2 or (...) ~= nil then fail("unlock query arity") end
        grantReads = grantReads + 1
        if absentGrants then error("unlock DB unavailable") end
        return grants
    end },
    DB_WaypointInfo = { Get = function(_, ...)
        if select("#", ...) ~= 4 or (...) ~= nil then fail("definition query arity") end
        catalogReads = catalogReads + 1
        if absentCatalog then error("definition DB unavailable") end
        return sites
    end },
    GetRegion = function(item)
        if item == native("Item", remote) then return "CTY_Main_A" end
        if item == native("Item", shrine) or item == native("Item", decorative) then return "BGO_Main_A" end
        fail("unavailable or ungranted shrine queried")
    end,
    GetPosition = function(item)
        if item == native("Item", shrine) then return -8.6, 54.5, -118.4 end
        if item == native("Item", decorative) then return 16.9, 43.4, 75.5 end
        fail("unavailable, off-map, or ungranted shrine position queried")
    end,
}

local step = assert(loadfile(arg[1]))().newCollector()
local function tick(at, scanOnly)
    now = at
    local _, failure = step(now, frame, now + 2, scanOnly)
    assert(failure == nil)
    return writes[#writes]
end

assert(tick(0) == nil and grantReads == 1 and catalogReads == 0)
absentGrants, absentCatalog = false, true
assert(tick(2000) == nil and grantReads == 2 and catalogReads == 1)
absentCatalog = false
local data = tick(4000)
assert(data.schemaVersion == 1 and data.sessionId == "first" and data.sampleEpoch == 1800000004)
assert(#data.waypoints == 1 and catalogReads == 2)
local waypoint = data.waypoints[1]
assert(waypoint.id == site and waypoint.region == "BGO_Main_A" and waypoint.label == "Rivington")
assert(waypoint.x == -8.6 and waypoint.y == 54.5 and waypoint.z == -118.4)
assert(table.concat(waypoint.visibleTo, ",") == host .. "," .. guest)
tick(5000)
assert(grantReads == 3)
tick(6000)
tick(8000)
assert(#writes == 1 and catalogReads == 2)
data = tick(9000)
assert(#writes == 2 and data.sampleEpoch == 1800000009)

frame.party = { { id = guest, region = "BGO_Main_A" } }
data = tick(11000)
assert(#writes == 3 and #data.waypoints == 1 and table.concat(data.waypoints[1].visibleTo) == guest)
frame.powerSaving = true
local count = grantReads
tick(13000)
tick(15000)
frame.powerSaving = nil
tick(17000, true)
assert(grantReads == count and #writes == 3)

grants, saveFailed = {}, true
tick(17000)
assert(#writes == 3)
saveFailed = false
data = tick(19000)
assert(#writes == 4 and type(data.waypoints) == "table" and #data.waypoints == 0)

frame.sessionId = "second"
sites = {}
grants = { { secondSite, native("Actor", guest) } }
tick(19025)
assert(#writes == 4 and catalogReads == 3, "new sessions must reread empty definitions")
sites = { { "Act3a", secondSite, native("Item", decorative), native("Trigger", trigger) } }
data = tick(21025)
assert(#writes == 5 and data.sessionId == "second" and catalogReads == 4)
assert(#data.waypoints == 1 and data.waypoints[1].label == "Sharess' Caress" and unexpected == 0)
print("Discovered waypoint joins, roster isolation, missing data, heartbeat and session reset passed")
