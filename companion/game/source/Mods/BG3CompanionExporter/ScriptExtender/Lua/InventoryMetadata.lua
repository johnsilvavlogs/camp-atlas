-- Used by the packaged exporter and the temporary inventory-only contributor.
local function optional(read, ...)
    local ok, value = pcall(read, ...)
    if ok then return value end
    return nil
end

local attributesByType = {}

local function getField(object, key)
    return object[key]
end

local function getStat(id)
    if not id then return end
    local stat = optional(Ext.Stats.Get, id, nil, false)
    if not stat then return end
    local modifierList = optional(getField, stat, "ModifierList")
    if type(modifierList) ~= "string" or modifierList == "" then return end
    local attributes = attributesByType[modifierList]
    if not attributes then
        attributes = optional(Ext.Stats.GetModifierAttributes, modifierList)
        if type(attributes) ~= "table" or not next(attributes) then return end
        -- Keep declarations only. A mod can change the values on a stat at runtime.
        attributesByType[modifierList] = attributes
    end
    return stat, attributes
end

local function statAttribute(stat, attributes, key)
    -- BG3SE logs undeclared reads in native code, even inside a protected Lua call.
    if attributes and attributes[key] then return optional(getField, stat, key) end
    return nil
end

local function number(value)
    if type(value) == "number" and value >= 0 and value < math.huge then return value end
end

local function label(value)
    if value == nil then return nil end
    value = tostring(value)
    if value:match("^[%a][%w ]*$") then return value end
end

local function primarySlots(owner)
    local inv = owner and owner.InventoryOwner
    local primary = inv and inv.PrimaryInventory
    local kind = primary and primary.InventoryData and primary.InventoryData.Type
    local container = primary and primary.InventoryContainer
    if container and (kind == nil or tostring(kind) == "Main") then
        return container.Items
    end
end

local function totalGold(id)
    return Osi.ItemGetGoldValue(id)
end

local function itemFacts(item, id, entry, stats, attributes, location)
    local equipable = item.Equipable
    local use = item.Use
    local data = item.Data
    local children = optional(primarySlots, item)
    entry.inventoryTab = optional(label, statAttribute(stats, attributes, "InventoryTab"))
    entry.itemUseType = use and label(use.ItemUseType)
    entry.isEquipment = equipable ~= nil
    entry.isWeapon = item.Weapon ~= nil
    entry.isGold = item.IsGold ~= nil
    local camp = item.CampSupply
    local supply = camp and number(camp.Amount) or tonumber(statAttribute(stats, attributes, "SupplyValue"))
    if supply then entry.isCampSupply = supply > 0 end
    entry.isContainer = children ~= nil
    -- The slot's stored acquisition ordinal is independent of its grid index.
    entry.pickupOrder = location and number(location.field_8)
    entry.value = number(optional(totalGold, id))
    local grams, count = data and number(data.Weight), number(entry.count)
    if grams and count then
        local contents = item.InventoryWeight
        entry.weight = (grams * count + (contents and number(contents.Weight) or 0)) / 1000
    end
    return children
end

return {primarySlots = primarySlots, itemFacts = itemFacts, getStat = getStat, statAttribute = statAttribute}
