-- Run with Lua 5.4, passing the path to Repertoire.lua.
local path = assert(arg[1])
local function id(n)
    return ("00000000-0000-0000-0000-%012x"):format(n)
end

local first, focus = id(1), id(2)
local class, tableId = id(3), id(4)
local listId, mergedListId = id(5), id(6)

local function spellIdentity(spell)
    return { Prototype = spell, OriginatorPrototype = spell, ProgressionSource = class,
        SourceType = "ProgressionClass" }
end

local function caster(spell, level, hasPick, needsPreparation)
    local upgrade = { Class = class, Type = "Spell", SelectorId = "Choice", Spells = { spell } }
    return {
        Classes = { Classes = {{ ClassUUID = class, Level = level }} },
        LevelUp = { LevelUps = hasPick and {{ Upgrades = { Spells = { upgrade } } }} or {} },
        SpellBook = { Spells = {{ Id = spellIdentity(spell),
            PrepareType = needsPreparation and "RequiresPreparation" or nil }} },
    }
end

local function fixture(precise, preparedClass, tickAllowance)
    local now, elapsed, sequence = 0, 0, 0
    local ids, choices, publications = {}, {}, {}
    local entities, priorRows = { [first] = { SpellBook = { Spells = {} } } }, {}
    local reads = { definitions = 0, idLists = 0, spellLists = 0, maxSlice = 0 }
    for n = 1, 112 do ids[n] = id(100 + n) end
    for n = 1, 40 do choices[n] = ("Spell_Choice_%02d"):format(n) end
    local selector = { Arg3 = 1, SpellUUID = listId, SelectorId = "Choice" }

    local function tickLocalSpells()
        local createdAt = sequence
        return setmetatable({}, { __pairs = function()
            assert(sequence == createdAt, "the spell-list proxy crossed a tick boundary")
            return function(state, cursor)
                assert(sequence == createdAt, "the spell-list iterator crossed a tick boundary")
                local nextIndex = (cursor or 0) + 1
                if state[nextIndex] then return nextIndex, state[nextIndex] end
            end, choices
        end })
    end

    local env = setmetatable({ Ext = {
        Timer = {
            MonotonicTime = function() return now + elapsed / 1000 end,
            MicrosecTime = precise and function() return now * 1000 + elapsed end or nil,
            ClockEpoch = function() return 1800000000 + now / 1000 end,
        },
        Entity = { Get = function(member) return entities[member] end },
        StaticData = {
            GetAll = function(kind)
                assert(kind == "Progression")
                reads.idLists = reads.idLists + 1
                return ids
            end,
            Get = function(asset, kind)
                if kind == "ClassDescription" then
                    return { DisplayName = "Caster", ProgressionTableUUID = tableId,
                        MustPrepareSpells = preparedClass }
                elseif kind == "Progression" then
                    reads.definitions = reads.definitions + 1
                    elapsed = elapsed + 100
                    if asset == ids[1] then return { TableUUID = tableId, Level = 2, SelectSpells = { selector } } end
                    if asset == ids[2] then return { TableUUID = tableId, Level = 3, SelectSpells = { selector } } end
                    return { TableUUID = id(7), Level = 2 }
                elseif kind == "SpellList" then
                    reads.spellLists = reads.spellLists + 1
                    if asset == listId then return { MergedInto = mergedListId } end
                    assert(asset == mergedListId)
                    return { Spells = tickLocalSpells() }
                end
            end,
        },
        Json = { Stringify = function() return '{"schemaVersion":1}' end },
    } }, { __index = _G })

    local metadata = {
        getStat = function(spell)
            return { DisplayName = spell, Level = 1, SpellFlags = "IsSpell", UseCosts = "ActionPoint:1" }
        end,
        statAttribute = function(stats, _, attribute) return stats[attribute] end,
    }
    local module = assert(loadfile(path, "t", env))(metadata)
    local function newWriter(snapshotPath)
        assert(snapshotPath == "BG3Companion/repertoire.json")
        return function(_, frame, rows, encode)
            assert(frame.sequence == sequence)
            assert(encode(frame, rows):find('"party":[{', 1, true))
            publications[#publications + 1] = rows
            return true
        end
    end
    local function encodeStableMember(content, previous)
        priorRows[content.id] = previous
        return { content = content, bytes = 2 }
    end
    local step, restart = module.newCollector(newWriter, true, encodeStableMember, function() return "{}" end)
    local frame = { sessionId = "fixture", focusId = focus, focusSource = "current-character",
        party = {{ id = first }, { id = focus }} }

    local function tick(scanOnly)
        local before = reads.definitions
        now, elapsed, sequence = now + 25, 0, sequence + 1
        frame.sequence = sequence
        local _, reason = step(now, frame, now + 2, scanOnly, tickAllowance and now * 1000 + tickAllowance)
        assert(reason == nil)
        reads.maxSlice = math.max(reads.maxSlice, reads.definitions - before)
    end

    local function advanceUntil(ready)
        for _ = 1, 250 do
            if ready() then return end
            tick()
        end
        error("expected repertoire work did not finish")
    end

    return { entities = entities, reads = reads, publications = publications, priorRows = priorRows,
        restart = restart, tick = tick, advanceUntil = advanceUntil }
end

local partial = fixture(false, true)
partial.entities[focus] = caster("Spell_Prepared", 1, false, true)
partial.advanceUntil(function() return #partial.publications == 1 end)
local firstRows = partial.publications[1]
assert(#firstRows == 1 and firstRows[1].id == focus, "cold start did not prioritize the focus")
local partialBook = firstRows[1].content.repertoire
assert(partialBook.coverage == "partial" and partialBook.classes[1].prepareLimit == nil)
assert(partialBook.notes[1] == "Current spell preparations could not be read.")
assert(#partialBook.groups.prepared == 0)
assert(partial.reads.idLists == 1 and partial.reads.definitions == 0, "indexed with no class picks")

local cold = fixture(true, false)
cold.entities[focus] = caster("Spell_Old", 1, true, false)
cold.advanceUntil(function() return cold.reads.definitions > 0 end)
assert(#cold.publications == 0)
cold.entities[focus] = caster("Spell_New", 2, true, false)
cold.advanceUntil(function() return #cold.publications == 1 end)
local focused = cold.publications[1][1].content
local book = focused.repertoire
assert(focused.id == focus and book.classes[1].level == 2, "the initial index delayed a stale class sample")
assert(#book.groups.known == 1 and book.groups.known[1].id == "Spell_New", "published the pre-index spellbook")
assert(book.classes[1].exchangeAtClassLevel == 3 and #book.groups.exchange == 40)
assert(book.groups.exchange[40].id == "Spell_Choice_40")
assert(cold.reads.definitions == 112 and cold.reads.maxSlice == 9 and cold.reads.spellLists < 10)

cold.advanceUntil(function() return #cold.publications == 2 end)
local earlier = cold.publications[2]
assert(#earlier == 2 and earlier[1].id == first and earlier[2].id == focus)
local priorEpoch, priorSequence = earlier[1].content.sampleEpoch, earlier[1].content.sampleSequence
cold.restart()
cold.tick(true)
assert(#cold.publications == 2, "spare scan started a wake publication")
cold.advanceUntil(function() return #cold.publications == 3 end)
local resumed = cold.publications[3]
assert(resumed[1] == earlier[1] and resumed[1].content.sampleEpoch == priorEpoch)
assert(resumed[1].content.sampleSequence == priorSequence)
assert(resumed[2].content.sampleEpoch > earlier[2].content.sampleEpoch)
assert(resumed[2].content.sampleSequence > earlier[2].content.sampleSequence)
assert(cold.priorRows[focus] == earlier[2] and cold.reads.idLists == 1 and cold.reads.definitions == 112)
-- A busy collector earlier in a tick may have used most of its budget.
local shared = fixture(true, false, 300)
shared.entities[focus] = caster("Spell_Known", 1, true, false)
shared.advanceUntil(function() return #shared.publications == 1 end)
assert(shared.reads.maxSlice == 3, "indexing overran the time left by the preceding collector")
assert(#shared.publications[1][1].content.repertoire.groups.exchange == 40)

local fallback = fixture(false, false)
fallback.entities[focus] = caster("Spell_Known", 1, true, false)
fallback.advanceUntil(function() return #fallback.publications == 1 end)
assert(fallback.reads.definitions == 112 and fallback.reads.maxSlice == 16)
assert(#fallback.publications[1][1].content.repertoire.groups.exchange == 40)

print("Repertoire coverage, bounded indexing, tick-local iteration and wake refresh passed")
