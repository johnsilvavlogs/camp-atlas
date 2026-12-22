-- Run with Lua 5.4, passing the exporter Lua directory.
local luaDirectory = assert(arg[1])
local function id(index)
    return ("12345678-1234-1234-1234-%012x"):format(index)
end

local schemas = {
    Armor = { Rarity = "Rarity", InventoryTab = "InventoryTabs" },
    Character = { Armor = "ConstantInt" },
    Weapon = { Rarity = "Rarity", InventoryTab = "InventoryTabs", SupplyValue = "ConstantInt" },
    Object = { Rarity = "Rarity", InventoryTab = "InventoryTabs", SupplyValue = "ConstantInt" },
    SpellData = { DisplayName = "TranslatedString", Icon = "FixedString", Level = "ConstantInt" },
    StatusData = {
        DisplayName = "TranslatedString", Icon = "FixedString", StatusPropertyFlags = "StatusPropertyFlags",
    },
    ModItem = { Rarity = "Rarity", InventoryTab = "InventoryTabs", SupplyValue = "ConstantInt" },
}

local statById, schemaReads, noSuchAttribute, valueReads = {}, {}, {}, {}
local function stat(name, modifierList, values)
    statById[name] = setmetatable({}, { __index = function(_, key)
        if key == "ModifierList" then return modifierList end
        valueReads[name] = valueReads[name] or {}
        valueReads[name][key] = (valueReads[name][key] or 0) + 1
        if not schemas[modifierList][key] then
            -- The real native log happens even if the Lua caller uses pcall.
            noSuchAttribute[#noSuchAttribute + 1] = name .. "." .. key
            return nil
        end
        if values[key] == false then error("Simulated stat read failure") end
        return values[key]
    end })
end

stat("Goblin_Ranger", "Character", {})
stat("MAG_Helmet", "Armor", { Rarity = "VeryRare", InventoryTab = "Equipment" })
stat("MAG_Gloves", "Armor", { Rarity = "Rare" })
stat("MAG_Sword", "Weapon", { Rarity = "Legendary", InventoryTab = "Equipment", SupplyValue = 0 })
stat("OBJ_Apple", "Object", { Rarity = "Common", InventoryTab = "Consumable", SupplyValue = 6 })
stat("ModdedFood", "ModItem", { Rarity = false, InventoryTab = "Consumable", SupplyValue = 9 })
stat("Spell_Bolt", "SpellData", { DisplayName = "Arcane Bolt", Icon = "bolt", Level = 2 })
stat("Status_Bless", "StatusData", { DisplayName = "Blessed", Icon = "bless", StatusPropertyFlags = {} })
stat("Status_Hidden", "StatusData", {
    DisplayName = "Hidden status", Icon = "hidden", StatusPropertyFlags = "DisablePortraitIndicator",
})

local ids, entities, locations = {}, {}, {}
local function addItem(index, name, statsId, count)
    local uuid = id(index)
    local entity = {
        Uuid = { EntityUuid = uuid },
        DisplayName = { Name = name },
        Data = { StatsId = statsId, Weight = 250 },
        Icon = { Icon = "icon" .. tostring(index) },
    }
    ids[uuid] = { template = id(100 + index), count = count, value = index }
    entities[uuid] = entity
    locations[index] = { Item = entity, field_8 = index + 100 }
    return entity
end

local goblin = addItem(1, "Goblin", "Goblin_Ranger", 1)
local helmet = addItem(2, "Helmet", "MAG_Helmet", 1)
local sword = addItem(3, "Sword", "MAG_Sword", 1)
local apple = addItem(4, "Apple", "OBJ_Apple", 4)
local otherApple = addItem(5, "Other Apple", "OBJ_Apple", 2)
addItem(6, "Modded Food", "ModdedFood", 3)
addItem(7, "Missing Stat", "MISSING_STAT", 1)
addItem(8, "Statless", nil, 1)
local equipped = addItem(9, "Gloves", "MAG_Gloves", 1)
locations[9] = nil

goblin.CampSupply = { Amount = 4 }
helmet.Equipable = {}
sword.Equipable, sword.Weapon = {}, {}
apple.Use = { ItemUseType = "Eat" }
otherApple.CampSupply = { Amount = 0 }
otherApple.InventoryWeight = { Weight = 125 }
otherApple.IsGold = {}
equipped.Equipable = {}

local partyId = id(90)
local function inventory(slots)
    return { PrimaryInventory = { InventoryData = { Type = "Main" }, InventoryContainer = { Items = slots } } }
end
local nested = addItem(10, "Nested Goblin", "Goblin_Ranger", 1)
locations[10] = nil
otherApple.InventoryOwner = inventory({ { Item = nested, field_8 = 200 } })

entities[partyId] = {
    InventoryOwner = inventory(locations),
    ServerCharacter = { StatusManager = { Statuses = {
        { StatusId = "Status_Bless" }, { StatusId = "Status_Hidden" }, { StatusId = "Goblin_Ranger" },
    } } },
    SpellBookPrepares = { PreparedSpells = { { OriginatorPrototype = "Spell_Bolt", Source = "Class" } } },
    SpellBook = { Spells = {
        { Id = { Prototype = "Spell_Bolt", OriginatorPrototype = "Spell_Bolt", Source = "Class" } },
        { Id = { Prototype = "Goblin_Ranger" } },
    } },
}

local now, encodedBody, writtenPath, tick
local modLookupMode = "throw"
local getStatCalls = 0
local frame = {
    schemaVersion = 1, sessionId = "inventory", sequence = 42, detailsProtocol = 1,
    party = { { id = partyId } }, focusId = partyId,
}
Ext = {
    Stats = {
        Get = function(name, level, warn)
            assert(level == nil and warn == false)
            getStatCalls = getStatCalls + 1
            return statById[name]
        end,
        GetModifierAttributes = function(modifierList)
            schemaReads[modifierList] = (schemaReads[modifierList] or 0) + 1
            if modifierList == "ModItem" and modLookupMode == "throw" then error("Stats manager unavailable") end
            if modifierList == "ModItem" and modLookupMode == "empty" then return {} end
            return schemas[modifierList]
        end,
    },
    Entity = { Get = function(uuid) return entities[uuid] end },
    Timer = { MonotonicTime = function() return now end, ClockEpoch = function() return 1700000000 end },
    Utils = { GetGameState = function() return "Running" end },
    IsServer = function() return true end,
    Events = {
        Tick = { Subscribe = function(_, callback) tick = callback; return 1 end, Unsubscribe = function() end },
        SessionLoading = { Subscribe = function() return 1 end, Unsubscribe = function() end },
    },
    Json = {
        Parse = function(value) return value end,
        Stringify = function(value)
            if value.id then encodedBody = value end
            return "{}"
        end,
    },
    IO = {
        LoadFile = function(path)
            if path == "BG3Companion/state.json" then return frame end
            if path == "BG3Companion/details.json" then return { sessionId = frame.sessionId } end
        end,
        SaveFile = function(path)
            writtenPath = path
            return true
        end,
    },
}
Osi = {
    GetEquippedItem = function(_, slot) if slot == "Gloves" then return id(9) end end,
    GetStackAmount = function(uuid) return ids[uuid].count end,
    GetTemplate = function(uuid) return ids[uuid].template end,
    ItemGetGoldValue = function(uuid) return ids[uuid].value end,
    IsPartyMember = function(uuid) return uuid == partyId and 1 or 0 end,
}

local metadata = assert(loadfile(luaDirectory .. "/InventoryMetadata.lua"))()
local details = assert(loadfile(luaDirectory .. "/PartyDetails.lua"))(metadata)
local collect = details.newCollector(false)

local function drive(step, from)
    encodedBody, writtenPath = nil, nil
    for ms = from, from + 250 do
        now = ms
        step()
        if writtenPath then return assert(encodedBody) end
    end
    error("No snapshot reached the writer")
end

local function byId(rows)
    local result = {}
    for _, row in ipairs(rows) do result[row.id] = row end
    return result
end

local function verifyItems(rows, hasModdedFields)
    local items = byId(rows)
    assert(#rows == 9)
    assert(items[id(1)].rarity == nil and items[id(1)].inventoryTab == nil and items[id(1)].isCampSupply)
    assert(items[id(2)].rarity == "VeryRare" and items[id(2)].inventoryTab == "Equipment")
    assert(items[id(2)].isCampSupply == nil and items[id(2)].isEquipment)
    assert(items[id(3)].rarity == "Legendary" and items[id(3)].inventoryTab == "Equipment")
    assert(items[id(3)].isCampSupply == false and items[id(3)].isWeapon)
    assert(items[id(4)].rarity == "Common" and items[id(4)].inventoryTab == "Consumable")
    assert(items[id(4)].isCampSupply and items[id(4)].itemUseType == "Eat")
    assert(items[id(4)].count == 4 and items[id(4)].weight == 1 and items[id(4)].value == 4)
    assert(items[id(5)].count == 2 and items[id(5)].weight == 0.625 and items[id(5)].value == 5)
    assert(items[id(5)].isCampSupply == false and items[id(5)].isGold and items[id(5)].isContainer)
    assert(items[id(5)].pickupOrder == 105 and items[id(10)].containerId == id(5))
    assert(items[id(6)].value == 6 and items[id(6)].rarity == nil)
    assert(items[id(6)].inventoryTab == (hasModdedFields and "Consumable" or nil))
    assert(items[id(6)].isCampSupply == (hasModdedFields and true or nil))
    assert(items[id(7)].statsId == "MISSING_STAT" and items[id(7)].rarity == nil and items[id(7)].value == 7)
    assert(items[id(8)].statsId == nil and items[id(8)].rarity == nil and items[id(8)].value == 8)
end

local full = drive(function() collect(now, frame) end, 0)
assert(writtenPath == "BG3Companion/details.json")
verifyItems(full.inventory, false)
assert(#full.equipment == 1 and full.equipment[1].rarity == "Rare")
assert(full.equipment[1].templateId == id(109) and full.equipment[1].slot == "Hands")
assert(#full.statuses == 1 and full.statuses[1].id == "Status_Bless")
assert(#full.spells == 1 and full.spells[1].level == 2 and full.spells[1].prepared)
assert(valueReads.OBJ_Apple.SupplyValue == 1, "native component takes precedence, including zero")

modLookupMode = "empty"
local inventoryOnly = details.newCollector(true)
verifyItems(drive(function() inventoryOnly(now, frame) end, 500).items, false)
assert(writtenPath == "BG3Companion/inventory-ui.json")

modLookupMode = "ready"
assert(details.startTemporary(partyId, frame.sessionId).active)
verifyItems(drive(tick, 1050).items, true)
assert(writtenPath == "BG3Companion/inventory-ui.json")
assert(details.stopInventoryTemporary(frame.sessionId).active == false)
assert(schemaReads.ModItem == 3 and schemaReads.Armor == 1 and schemaReads.Object == 1)
assert(schemaReads.Weapon == 1 and schemaReads.Character == 1)
assert(schemaReads.StatusData == 1 and schemaReads.SpellData == 1)
assert(#noSuchAttribute == 0, table.concat(noSuchAttribute, ", "))
-- Even with a coarse millisecond clock, stop between items when another
-- collector left only 300 microseconds of the shared first-scan allowance.
local visited = 0
local getSlot = Osi.GetEquippedItem
Osi.GetEquippedItem = function(...)
    visited = visited + 1
    return getSlot(...)
end
Ext.Timer.MicrosecTime = function() return now * 1000 + visited * 100 end
local cold = details.newCollector(false, nil, true)
cold(now, frame, now + 2, false, now * 1000 + 300)
assert(visited == 3, "equipment scan overran its remaining deadline")
print(("party stat metadata passed (%d stat lookups, zero undeclared reads)"):format(getStatCalls))
