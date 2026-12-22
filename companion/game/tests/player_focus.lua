-- Run with Lua 5.4, passing BootstrapServer.lua and SnapshotFreshness.lua.
local function actor(n)
    return ("abcdef00-0000-0000-0000-%012d"):format(n)
end

local host, guest, ghast, companion, remote, stale = actor(1), actor(2), actor(3), actor(4), actor(5), actor(6)
local first, second, remoteUser = 65537, 65538, 131073
local now, epoch, session = 0, 1800000000, 0
local statePath, receiptPath = "BG3Companion/state.json", "BG3Companion/state.freshness.json"
local party = { stale, remote, guest, companion, ghast, host, guest }
local avatars = { [host] = true, [guest] = true, [remote] = true }
local users = { [host] = first, [guest] = second, [ghast] = first, [companion] = second, [remote] = remoteUser }
local current = { [first] = host, [second] = guest }
local absent, events, writes, frames = {}, {}, {}, {}
local invalidQueries, avatarReads = 0, 0

local function subscribe(name)
    return { Subscribe = function(_, handler) events[name] = handler end }
end

Ext = {
    Events = { SessionLoading = subscribe("loading"), SessionLoaded = subscribe("loaded"), Tick = subscribe("tick") },
    Timer = {
        MonotonicTime = function() return now end,
        ClockEpoch = function() return epoch + math.floor(now / 1000) end,
    },
    IO = {
        FindFiles = function() return { "camp-atlas-ready-" .. (Ext.Timer.ClockEpoch() + 5) .. ".lease" } end,
        LoadFile = function() end,
        SaveFile = function(path, payload)
            if path == statePath then assert(payload:find("campAtlasFreshnessBase")) end
            writes[#writes + 1] = path
            return true
        end,
    },
    Json = {
        Stringify = function(frame)
            if frame.region then frames[#frames + 1] = frame end
            return '{"fixture":true}'
        end,
    },
    Utils = {
        GetGameState = function() return "Running" end,
        GenerateGuid = function() session = session + 1; return tostring(session) end,
        PrintWarning = function(message) error(message) end,
    },
    Entity = {
        Get = function(id)
            if absent[id] then return end
            return setmetatable({}, { __index = function(_, key)
                if key == "Avatar" then
                    avatarReads = avatarReads + 1
                    if avatars[id] then return {} end
                end
            end })
        end,
    },
}
Osi = {
    DB_PartyMembers = { Get = function()
        local rows = {}
        for index, id in ipairs(party) do rows[index] = { "S_Character_" .. id:upper() } end
        return rows
    end },
    IsPartyMember = function(id) return id == stale and 0 or 1 end,
    GetRegion = function() return "Camp" end,
    GetPosition = function() return 12, 0, -7 end,
    GetHostCharacter = function() return host:upper() end,
    GetReservedUserID = function(id) return users[id] or -65536 end,
    GetCurrentCharacter = function(user)
        if user ~= first and user ~= second then
            invalidQueries = invalidQueries + 1
            error("unexpected controller query")
        end
        if current[user] then return "S_Character_" .. current[user]:upper() end
    end,
}
local freshness = assert(loadfile(arg[2]))()
Ext.Require = function(path)
    if path == "SnapshotFreshness.lua" then return freshness end
end
assert(loadfile(arg[1]))()

local function tick(at, expected)
    now = at
    local writesBefore = #writes
    events.tick()
    assert(#writes == writesBefore + 1 and writes[#writes] == expected, "unexpected state publication at " .. at)
    return frames[#frames]
end

local function player(group, id, activeId, ...)
    assert(group.id == id and group.activeId == activeId)
    assert(table.concat(group.members, ",") == table.concat({ ... }, ","))
    for key in pairs(group) do assert(key == "id" or key == "activeId" or key == "members") end
end

local frame = tick(0, statePath)
assert(frame.focusId == host and frame.focusSource == "current-character" and #frame.players == 2)
player(frame.players[1], host, host, host, ghast)
player(frame.players[2], guest, guest, guest, companion)
party = { host, ghast, companion, guest, remote, stale }
tick(250, receiptPath)

-- The second controller can switch focus while the leader and every coordinate stay fixed.
current[second] = companion
frame = tick(500, statePath)
assert(frame.focusId == host and #frame.players == 2)
player(frame.players[2], guest, companion, guest, companion)
tick(750, receiptPath)

-- Assignment can change before the engine updates the second controller's selected actor.
users[companion] = first
frame = tick(1000, statePath)
player(frame.players[1], host, host, host, ghast, companion)
player(frame.players[2], guest, guest, guest)
tick(1250, receiptPath)

party = { host, companion, guest, remote, stale }
frame = tick(1500, statePath)
player(frame.players[1], host, host, host, companion)
assert(#frame.party == 4)
tick(1750, receiptPath)

absent[guest] = true
assert(tick(2000, statePath).players == nil)
absent[guest] = nil
assert(#tick(2250, statePath).players == 2)

avatars[companion] = true
assert(tick(2500, statePath).players == nil)
avatars[companion] = nil
assert(#tick(2750, statePath).players == 2)

users[guest] = remoteUser + 1
assert(tick(3000, statePath).players == nil)
users[guest], current[second] = second, nil
frame = tick(3250, statePath)
player(frame.players[2], guest, guest, guest)

users[host] = -65536
frame = tick(3500, statePath)
assert(frame.players == nil and frame.focusId == host and frame.focusSource == "host")
users[host] = first
assert(#tick(3750, statePath).players == 2)

party = { host, companion }
assert(tick(4000, statePath).players == nil)
local before = avatarReads
tick(4250, receiptPath)
assert(avatarReads == before, "solo position samples should not probe a stable roster every frame")
party = { host, guest }
assert(#tick(4500, statePath).players == 2, "a new roster must invalidate a pending solo probe")

current[second] = stale
tick(4750, receiptPath)
events.loading()
events.loaded()
frame = tick(5000, statePath)
assert(frame.sequence == 1 and frame.sessionId == "2" and invalidQueries == 0)
player(frame.players[2], guest, guest, guest)
print("Local controller ownership, stationary changes, fresh roster and compact position writes passed")
