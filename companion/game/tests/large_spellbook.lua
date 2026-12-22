-- Run with Lua 5.4, passing the path to PartyDetails.lua.
-- Use large, highly distinct upcast lists and force the writer's byte limit.
local first, second, itemId = ("1"):rep(8).."-1000-2000-3000-000000000001",
    ("2"):rep(8).."-1000-2000-3000-000000000002", ("3"):rep(8).."-1000-2000-3000-000000000003"
local now, usec, changedLabel = 0, 0, nil
local actors, records = {}, {}
local function spell(i, source)
    return { Id = { Prototype = "Spell_" .. i, OriginatorPrototype = "Spell_" .. i, Source = source } }
end
for i = 1, 883 do records[i] = spell(i, "class") end
records[884] = spell(1, "second_source")
local slots = { { Item = { Uuid = { EntityUuid = itemId }, Data = { StatsId = "Gear" },
    DisplayName = { Name = "One item" } } } }
actors[first] = { SpellBook = { Spells = records }, SpellBookPrepares = { PreparedSpells = { records[884].Id } } }
actors[second] = { SpellBook = { Spells = { records[1] } }, SpellBookPrepares = { PreparedSpells = {} } }
local metadata = {
    getStat = function(id)
        return { DisplayName = id == "Spell_2" and changedLabel or id, Level = 1 }
    end,
    statAttribute = function(def, _, name) return def[name] end,
    primarySlots = function() return slots end,
    itemFacts = function() return false end,
}
Ext = {
    Timer = {
        MonotonicTime = function() return now + usec / 1000 end,
        MicrosecTime = function() usec = usec + 10; return now * 1000 + usec end,
        ClockEpoch = function() return 1800000000 + math.floor(now / 1000) end,
    },
    Entity = { Get = function(id) return actors[id] end },
    Json = { Stringify = function() return "{}" end },
}
Osi = { GetEquippedItem = function() end, GetTemplate = function() end, GetStackAmount = function() return 1 end }
local collector = assert(loadfile(arg[1]))(metadata)
local pressure, published, writes = false, nil, 0
local function writer()
    return function(_, _, party)
        published, writes = party, writes + 1
        return true
    end
end
local function stable(row)
    return { content = row, bytes = pressure and 1100000 or 50000, encoded = "{}" }
end
local step, restart = collector.newCollector(false, writer, true, stable)
local frame = { sessionId = "one", party = {{id=first}, {id=second}}, focusId = first,
    sequence = 1, refreshSequence = 1 }
local function nextRow()
    local before = writes
    for i = 1, 250 do
        now, usec = now + 33, 0
        frame.sequence = frame.sequence + 1
        local _, failure = step(now, frame, now + 2, false, now * 1000 + 1350)
        assert(not failure)
        if before < writes then return published end
    end
    error("large book never reached the writer")
end
local original = nextRow()[1].content
assert(#original.spells == 883 and not original.spellsTruncated and original.spells[1].prepared)
local other = nextRow()[2].content
assert(not other.spells[1].prepared and original.spells[1].prepared)
changedLabel = "New label"
actors[first].SpellBookPrepares.PreparedSpells = {}
restart()
local changed = nextRow()[1].content
assert(#changed.spells == 883 and not changed.spells[1].prepared and original.spells[1].prepared)
assert(changed.spells[2].name == changedLabel and original.spells[2].name == "Spell_2")
assert(changed.spells[3] == original.spells[3], "unchanged detached rows can be shared")
-- Make both members exceed the combined limit. Extra spell rows are the
-- first thing to trim. The original full row must remain usable without a rescan.
pressure = true
restart()
local full = nextRow()[1].content
local bounded = nextRow()
assert(bounded[1].content.spellsTruncated and #bounded[1].content.spells == 256)
assert(#bounded[1].content.inventory == 1 and #bounded[2].content.inventory == 1)
assert(not bounded[1].content.inventoryTruncated and not bounded[2].content.inventoryTruncated)
assert(#full.spells == 883 and not full.spellsTruncated)
pressure = false
frame.focusId = second
restart()
assert(#nextRow()[1].content.spells == 883)
for i = 884, 1030 do records[i] = spell(i, "class") end
frame.focusId = first
restart()
local capped = nextRow()[1].content
assert(#capped.spells == 1024 and capped.spellsTruncated)
print("Full spell list, preparation, reuse, overflow priority and limit passed")
