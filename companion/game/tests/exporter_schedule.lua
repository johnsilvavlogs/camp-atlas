-- Run with Lua 5.4, passing the path to BootstrapServer.lua.
local a = "00000000-0000-0000-0000-000000000001"
local b = "00000000-0000-0000-0000-000000000002"
local c = "00000000-0000-0000-0000-000000000003"
local summonIcon = "Portrait_Ghast"
local portraits = { [a] = "CustomIconSet", [c] = summonIcon }
local now, state, party, focus, position, elapsed = 0, "Running", { a, b }, a, 0, 0
local events, steps, frames = {}, {}, {}
local session, writesFail = 0, false
local relationsDue, waypointsDue, repertoireRuns = 0, 0, true
local detailsFail
local allowSpareScan, positionCost = false, 9
local work, warningCount = {}, 0

local function performed(kind)
    work[kind] = (work[kind] or 0) + 1
    steps[kind] = (steps[kind] or 0) + 1
end

local function event(name)
    events[name] = {}
    return {
        Subscribe = function(_, handler)
            table.insert(events[name], handler)
        end,
    }
end

Ext = {
    Events = { SessionLoading = event("loading"), SessionLoaded = event("loaded"), Tick = event("tick") },
    Timer = { MonotonicTime = function() return now + elapsed end,
        MicrosecTime = function() return (now + elapsed) * 1000 end },
    Utils = {
        GetGameState = function() return state end,
        GenerateGuid = function() session = session + 1; return tostring(session) end,
        PrintWarning = function() warningCount = warningCount + 1 end,
    },
    Require = function(path)
        if path == "SnapshotFreshness.lua" then
            return { leaseProtocol = 2, newWriter = function()
                return function(_, frame)
                    performed("position")
                    elapsed = elapsed + positionCost
                    if writesFail then return false end
                    frames[#frames + 1] = frame
                    return true
                end
            end }
        end
        return { newCollector = function()
            return function(started, frame, deadline, scanOnly, finishUs)
                if work.position then
                    assert(path ~= "Waypoints.lua", "waypoints used a position tick")
                    assert(not finishUs, "a coalesced position tick must not accelerate a scan")
                else
                    assert(finishUs and finishUs > now * 1000 and finishUs <= now * 1000 + 1350)
                end
                assert(frame == frames[#frames])
                assert(started == now + elapsed, "collector started with a stale time budget")
                if scanOnly then
                    if not allowSpareScan or path ~= "PartyDetails.lua" then return end
                    assert(started < deadline and deadline <= now + 2, "scan used another tick's deadline")
                    performed("spare detail scan")
                    return nil, nil, true, true
                end
                if path == "PartyRelations.lua" then
                    if now < relationsDue then return end
                    relationsDue = now + 1500
                end
                if path == "Waypoints.lua" then
                    if now < waypointsDue then return end
                    waypointsDue = now + 2000
                end
                if path == "Repertoire.lua" and not repertoireRuns then return end
                performed(path)
                if path == "PartyDetails.lua" and detailsFail == "return" then
                    return nil, "fixture write failure", true
                elseif path == "PartyDetails.lua" and detailsFail == "throw" then
                    error("fixture collector exception")
                end
                return 1, nil, true
            end
        end }
    end,
    Entity = { Get = function(id)
        return { Health = { Hp = id == a and 1 or 2 }, DisplayName = { Name = id }, Icon = { Icon = portraits[id] } }
    end },
}
Osi = {
    DB_PartyMembers = { Get = function()
        local rows = {}
        for i, id in ipairs(party) do rows[i] = { id } end
        return rows
    end },
    IsPartyMember = function() return 1 end,
    GetRegion = function() return "Camp" end,
    GetPosition = function() return position, 0, 0 end,
    GetLevel = function(id) performed("sheet"); return id == a and 10 or 12 end,
    GetEquippedItem = function() return nil end,
    GetHostCharacter = function() return a end,
    GetReservedUserID = function() return 1 end,
    GetCurrentCharacter = function() return focus end,
}
assert(loadfile(arg[1]))()
assert(#events.tick == 1 and #events.loading == 1 and #events.loaded == 1)

local function tick(at, coalesced)
    now, elapsed, work = at, 0, {}
    events.tick[1]()
    local count = 0
    for _, calls in pairs(work) do count = count + calls end
    assert(count <= (coalesced and 2 or 1), "expensive steps overlapped")
    if coalesced then assert(work.position == 1, "coalesced tick skipped movement") end
end

tick(0)
assert(frames[1].sequence == 1 and frames[1].focusId == a and frames[1].campAtlasLeaseProtocol == 2)
assert(frames[1].party[1].hp == 1 and frames[1].party[1].name == a and frames[1].party[1].level == nil)
assert(frames[1].party[1].portraitIcon == nil and frames[1].party[2].portraitIcon == nil)
for at = 25, 225, 25 do tick(at) end
assert(steps["PartyDetails.lua"] >= 2 and steps["Repertoire.lua"] >= 2)
assert(steps["Waypoints.lua"] and steps["Waypoints.lua"] > 0)
assert(steps.sheet == 2 and steps["PartyRelations.lua"] == 1)
position, party, focus = 40, { b, c }, c
tick(250)
assert(frames[2].sequence == 2 and frames[2].focusId == c)
assert(frames[2].party[1].id == b and frames[2].party[1].hp == 2 and frames[2].party[2].x == 40)
assert(frames[2].party[2].hp == 2 and frames[2].party[2].name == c and frames[2].party[2].level == nil)
assert(frames[2].party[2].portraitIcon == summonIcon, "a fresh summon needs its portrait before the first sheet scan")
repertoireRuns = false
local detailBefore = steps["PartyDetails.lua"]
for at = 275, 475, 25 do tick(at) end
assert(steps["PartyDetails.lua"] - detailBefore >= 7, "idle collectors held a turn")
tick(500)
assert(frames[3].party[2].level == 12 and frames[3].party[2].id == c)
assert(frames[3].party[2].portraitIcon == summonIcon, "a completed sheet must preserve the summon portrait")

state = "Paused"
tick(750)
assert(next(work) == nil)
state, writesFail = "Running", true
tick(775)
assert(warningCount == 1 and #frames == 3)
tick(3775)
assert(next(work) == nil, "collector ran against a stale frame")
tick(5750)
assert(next(work) == nil, "position writer bypassed error backoff")
writesFail = false
tick(5775)
assert(frames[4].sequence == 4)
events.loading[1]()
events.loaded[1]()
tick(5800)
assert(frames[5].sequence == 1 and frames[5].sessionId ~= frames[4].sessionId)
assert(frames[5].party[1].level == nil, "sheet cache crossed a session boundary")

repertoireRuns = true
local function verifyCoalesced(interval, first)
    local before = { sheet = steps.sheet, details = steps["PartyDetails.lua"], relations = steps["PartyRelations.lua"],
        repertoire = steps["Repertoire.lua"] }
    local startSequence = frames[#frames].sequence
    party, focus = { a, c }, c
    for i = 1, 24 do tick(first + interval * (i - 1), true) end
    local frame = frames[#frames]
    assert(frame.sequence == startSequence + 24 and frame.focusId == c)
    assert(frame.party[1].id == a and frame.party[1].hp == 1 and frame.party[2].id == c and frame.party[2].hp == 2)
    assert(steps.sheet > before.sheet and steps["PartyDetails.lua"] > before.details)
    assert(steps["PartyRelations.lua"] > before.relations and steps["Repertoire.lua"] > before.repertoire)
end
verifyCoalesced(250, 6050)
verifyCoalesced(500, 12300)

local firstFailure, secondFailure
detailsFail = "return"
for at = 24000, 24300, 25 do
    tick(at)
    if work["PartyDetails.lua"] then firstFailure = at; break end
end
assert(firstFailure and warningCount == 2)
local blockedDetails = steps["PartyDetails.lua"]
local ongoingRepertoire = steps["Repertoire.lua"]
for at = firstFailure + 25, firstFailure + 4975, 25 do tick(at) end
assert(steps["PartyDetails.lua"] == blockedDetails and steps["Repertoire.lua"] > ongoingRepertoire)
detailsFail = "throw"
for at = firstFailure + 5000, firstFailure + 5300, 25 do
    tick(at)
    if work["PartyDetails.lua"] then secondFailure = at; break end
end
assert(secondFailure and warningCount == 2, "collector warning repeated in one session")
detailsFail = nil
for at = secondFailure + 25, secondFailure + 5375, 25 do tick(at) end
assert(steps["PartyDetails.lua"] > blockedDetails + 1, "collector did not recover")

allowSpareScan, positionCost = true, 1
for at = secondFailure + 5400, secondFailure + 5700, 25 do
    now, elapsed, work = at, 0, {}
    events.tick[1]()
    if work.position then
        assert(not work["spare detail scan"] and not work["PartyDetails.lua"],
            "a normal position tick should leave headroom for the game")
        break
    end
end
assert(work.position, "position tick was not exercised with a cheap write")
print("exporter schedule passed")
