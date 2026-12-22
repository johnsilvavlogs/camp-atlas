"""Derive backpack list metadata from native item and authored stat fields."""

import math


USE_CATEGORIES = {
    "Potion": "potions",
    "Scroll": "scrolls",
    "Arrow": "arrows",
    "Grenade": "throwables",
    "Throwable": "throwables",
}
RARITY_CATEGORIES = {
    "Common": "common",
    "Uncommon": "uncommon",
    "Rare": "rare",
    "VeryRare": "very-rare",
    "Very Rare": "very-rare",
    "Legendary": "legendary",
}
ITEM_GROUPS = {
    category: rank for rank, category in enumerate((
        "weapons", "equipment", "potions", "scrolls", "arrows", "throwables", "camp-supplies",
    ), start=2)
}
TAB_GROUPS = {"Consumable": 9, "Magical": 10, "Ingredient": 11, "BooksAndKeys": 12, "Misc": 13}


def nonnegative(value):
    if type(value) in (int, float) and 0 <= value < math.inf:
        return value
    return None


def with_inventory_metadata(item, authored=None):
    """Prefer this instance's measured data, then exact authored stats for missing fields."""
    item = dict(item)
    authored = authored or {}
    rarity = item.get("rarity") or authored.get("rarity")
    use = item.get("itemUseType") or authored.get("itemUseType")
    tab = item.get("inventoryTab") or authored.get("inventoryTab")
    stats_type = authored.get("statsType")
    equipment = item.get("isEquipment", stats_type in {"Armor", "Weapon"} or tab == "Equipment")
    weapon = item.get("isWeapon", stats_type == "Weapon")
    supply = item.get("isCampSupply", (nonnegative(authored.get("supplyValue")) or 0) > 0)
    categories = []
    if equipment or weapon:
        categories.append("equipment")
    if category := USE_CATEGORIES.get(use):
        categories.append(category)
    if supply:
        categories.append("camp-supplies")
    if weapon:
        categories.append("weapons")
    if category := RARITY_CATEGORIES.get(rarity):
        categories.append(category)
    if categories:
        item["categories"] = categories

    # Group native item kinds together. The game's private tie-breaker is unavailable.
    type_order = min((ITEM_GROUPS[group] for group in categories if group in ITEM_GROUPS),
                     default=TAB_GROUPS.get(tab, 13) if tab else None)
    if item.get("isGold") or authored.get("objectCategory") == "Gold":
        type_order = 0
    elif item.get("isContainer"):
        type_order = 1
    if type_order is not None:
        item["typeOrder"] = type_order

    count = nonnegative(item.get("count"))
    if count and not item.get("isContainer"):
        for total, unit in (("weight", "weightKg"), ("value", "unitValueGold")):
            if nonnegative(item.get(total)) is None:
                if (amount := nonnegative(authored.get(unit))) is not None:
                    item[total] = round(amount * count, 6)
    return item
