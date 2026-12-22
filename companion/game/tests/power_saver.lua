-- Run with Lua 5.4. Pass BootstrapServer.lua and SnapshotFreshness.lua.
-- No actual files, game entities or timeouts are needed.
local now, epoch = 0, 1800000000
local names, calls, events, frames = {}, {}, {}, {}
local enabled = "camp-atlas-power-saver-v1.enabled"
local target, other = ("a"):rep(8) .. "-1234-4321-1234-123456789012", ("b"):rep(8) .. "-1234-4321-1234-123456789012"
local hp, level, listed, legacy = 87, 10, true, nil
local function subscribe(name)
    return { Subscribe = function(_, callback) events[name] = callback end }
end
local function count(name)
    calls[name] = (calls[name] or 0) + 1
end
Ext = {
    Timer = {
        MonotonicTime = function() return now end,
        ClockEpoch = function() return epoch + math.floor(now / 1000) end,
    },
    IO = {
        FindFiles = function()
            if not listed then error("directory unavailable") end
            return names
        end,
        LoadFile = function(path)
            if path:match("freshness%-v1.json$") then return legacy end
        end,
        SaveFile = function() return true end,
    },
    Json = { Stringify = function(row)
        if row.region then frames[#frames + 1] = row end
        return '{"fixture":true}'
    end },
    Utils = {
        GenerateGuid = function() return target end,
        GetGameState = function() return "Running" end,
        PrintWarning = function(msg) error(msg) end,
    },
    Events = { SessionLoaded = subscribe("loaded"), SessionLoading = subscribe("loading"), Tick = subscribe("tick") },
    Entity = { Get = function() return { Health = { Hp = hp, MaxHp = 110 } } end },
}
Osi = {
    DB_PartyMembers = { Get = function() return {{target}, {other}} end },
    IsPartyMember = function() return 1 end,
    GetRegion = function() return "Camp" end,
    GetPosition = function() return now / 1000, 0, 4 end,
    GetHostCharacter = function() return target end,
    GetReservedUserID = function() return 1 end,
    GetCurrentCharacter = function() return other end,
    GetLevel = function(id) count("level"); return id == other and level or 9 end,
    GetEquippedItem = function() return nil end,
}
local writer = assert(loadfile(arg[2]))()
Ext.Require = function(name)
    if name == "SnapshotFreshness.lua" then return writer end
    return { newCollector = function()
        return function(_, _, _, scanOnly)
            if not scanOnly then count(name); return 1, nil, true end
        end, function() count("cancelled") end
    end }
end
assert(loadfile(arg[1]))()
local function at(t)
    now = t
    events.tick()
    return frames[#frames]
end
local function run(first, last)
    for t = first, last, 25 do at(t) end
end
run(0, 35000)
assert(#frames == 141 and not frames[#frames].powerSaving, "default reader-free cadence changed")
assert(calls["PartyDetails.lua"] and calls["Repertoire.lua"] and not calls.cancelled)
names = {enabled}
run(35025, 65250)
assert(not frames[#frames].powerSaving, "preference skipped grace period")
run(65275, 66000)
local first = frames[#frames]
assert(first.powerSaving and calls.cancelled == 2, "idle scans did not pause together")
local before = { #frames, calls["PartyDetails.lua"], calls["Repertoire.lua"], calls.level,
    calls["PartyRelations.lua"], calls["Waypoints.lua"] }
hp, level = 54, 11
run(66025, 72000)
local idle = frames[#frames]
assert(#frames == before[1] + 6 and idle.party[2].hp == hp and idle.party[2].level == 10)
assert(idle.party[2].sheetEpoch == first.party[2].sheetEpoch, "a beacon renewed stale gear")
assert(calls["PartyDetails.lua"] == before[2] and calls["Repertoire.lua"] == before[3] and calls.level == before[4])
assert(calls["PartyRelations.lua"] > before[5], "owner relationships expired while idle")
assert(before[6] > 0 and calls["Waypoints.lua"] == before[6], "waypoint discovery must pause while idle")
names[2] = "camp-atlas-ready-" .. (epoch + 77) .. ".lease"
local fresh = at(72250)
assert(not fresh.powerSaving and fresh.refreshSequence == fresh.sequence)
assert(fresh.party[2].sheetSequence < fresh.refreshSequence, "stale equipment was promoted on wake")
run(72275, 72500)
fresh = frames[#frames]
assert(fresh.party[2].level == 11 and fresh.party[2].sheetSequence >= fresh.refreshSequence)
assert(calls["PartyDetails.lua"] > before[2] and calls["Repertoire.lua"] > before[3])
assert(calls["Waypoints.lua"] > before[6], "waypoint discovery did not resume")
-- Two viewers can take turns renewing the shared lease. Expiration of a
-- single marker must never trigger a pause, even during a short outage.
for second = 73, 110 do
    if second % 2 == 1 and (second < 78 or second > 88) then
        names[2] = "camp-atlas-ready-" .. (epoch + second + 5) .. ".lease"
    end
    run(second * 1000 - 475, second * 1000 + 500)
    assert(not frames[#frames].powerSaving and calls.cancelled == 2)
end
names = {enabled}
run(110525, 147000)
assert(frames[#frames].powerSaving)
names[2], legacy = "camp-atlas-freshness-v1.json", tostring(epoch + 152)
run(147025, 147300)
assert(not frames[#frames].powerSaving, "a v1 signal did not wake the feed")
names = {enabled}
run(147325, 184000)
assert(frames[#frames].powerSaving)
listed = false
run(184025, 184300)
assert(not frames[#frames].powerSaving, "failed lookup must restore the full feed")
listed, names = true, {enabled}
events.loading()
events.loaded()
local reset = at(184325)
assert(reset.sequence == 1 and reset.refreshSequence == 1 and not reset.powerSaving)
run(184350, 215000)
assert(frames[#frames].powerSaving)
names = {}
run(215025, 215300)
assert(not frames[#frames].powerSaving, "disabling Power Saver must resume all data without a reader")
print("Default, grace period, idle scans, two screens, automatic wake and reader fallback passed")
