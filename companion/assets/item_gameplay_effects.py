"""Read item effects from exact stats references and item use actions."""

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import re
from xml.etree import ElementTree as ET

from build_assets import properties, root_template_source, uuid
from effect_descriptions import describe_stat, stat_description
from item_effect_terms import format_boosts, unsupported_boosts
from item_spell_effects import SPELL_FIELDS, spell_description


ITEM_TYPES = frozenset(("Armor", "Weapon", "Object"))
MAIN_HAND = "While equipped in the main hand."
OFF_HAND = "While equipped in the off hand."
NAMED_FIELDS = {
    "PassivesOnEquip": ("passive", "While equipped."),
    "PassivesMainHand": ("passive", MAIN_HAND),
    "PassivesOffHand": ("passive", OFF_HAND),
    "StatusOnEquip": ("status", "While equipped."),
    "StatusInInventory": ("status", "While carried."),
}
BOOST_FIELDS = {"Boosts": "", "DefaultBoosts": "", "BoostsOnEquipMainHand": MAIN_HAND,
                "BoostsOnEquipOffHand": OFF_HAND}
SCOPED_LISTS = {"OnUsePeaceActions": "On use.", "OnUseCombatActions": "When used in combat."}
PASSIVE_GUARDS = ("BoostConditions", "Conditions", "EnabledConditions", "StatsFunctorContext", "StatsFunctors")
ENTRY_FIELDS = (*NAMED_FIELDS, *BOOST_FIELDS, "Properties", "StatusPropertyFlags", "OnApplyFunctors",
                "AuraStatuses", "AuraRadius", *PASSIVE_GUARDS, *SPELL_FIELDS)
EFFECT_GROUP = {"passive": "passives", "spell": "spells", "status": "statuses"}
STAT_KIND = {"passive": "PassiveData", "spell": "SpellData", "status": "StatusData"}
STAT_ID = r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}"
UNLOCK = re.compile(rf"UnlockSpell\(\s*({STAT_ID})\s*\)")
PLAYABLE = re.compile(r"IF\(\s*Tagged\('PLAYABLE',\s*context\.Source\)\s*\)\s*:\s*(.*)")
SCROLL_CAST = re.compile(rf'CanUseSpellScroll\(\s*"({STAT_ID})"\s*\)')
COATING_GUARD = re.compile(r"\(\s*Player\(\s*context\.Source\s*\)\s+or\s+\(\s*not\s+"
                           r"HasStatus\(\s*'SG_WeaponCoating'\s*,\s*GetActiveWeapon\(\s*context\.Source\s*\)\s*\)\s*\)\s*\)")
COATING_SCOPE = "For players or when the active weapon has no coating."
DICE = r"(?:[1-9]\d{0,2}d[1-9]\d{0,2}(?:\s*[+-]\s*\d{1,3})?|[1-9]\d{0,2})"
ALLIED_OUT_OF_COMBAT = re.compile(rf"TARGET:IF\(not\s+Self\(\)\s+and\s+Ally\(\)\s+and\s+not\s+Combat\(\)\)"
                                  rf":ApplyStatus\(({STAT_ID})\)")


def combine_description(*parts):
    return "\n\n".join(part for part in parts if part)


def scope_effect(effect, context):
    if context:
        effect["scope"] = context
    return effect


def named_resolver(rows, strings, level_maps):
    @lru_cache(maxsize=None)
    def resolve(kind, key, allow_hidden=False):
        fields = stat_description(rows, key, STAT_KIND[kind])
        if not fields:
            return None
        flags = fields.get("Properties", ("", None))[0].split(";")
        status_flags = fields.get("StatusPropertyFlags", ("", None))[0].split(";")
        if not allow_hidden and ("IsHidden" in flags or "DisablePortraitIndicator" in status_flags):
            return None
        record, _ = describe_stat(rows, strings, EFFECT_GROUP[kind], key, level_maps)
        return record, fields
    return resolve


def named_effect(resolver, kind, key, context, level_maps):
    pair = resolver(kind, key)
    if pair is None or not (record := pair[0]) or not record.get("name"):
        return None
    _, fields = pair
    effect = {"title": record["name"], "kind": kind}
    description = record.get("description")
    if kind == "spell":
        description = spell_description(fields, description, resolver, level_maps)
    elif kind == "passive" and not description:
        raw = fields.get("Boosts", ("", None))[0]
        flags = fields.get("Properties", ("", None))[0].casefold()
        if (raw and not re.search(r"\bIF\s*\(", raw) and "toggle" not in flags
                and not any(fields.get(guard, ("", None))[0] for guard in PASSIVE_GUARDS)):
            description = combine_description(*(entry["title"] for entry in format_boosts(raw)))
    if description:
        effect["description"] = description
    return scope_effect(effect, context)


def spell_unlock(term):
    condition = ""
    if guarded := PLAYABLE.fullmatch(term):
        term = guarded[1]
        condition = "For playable characters."
    if parsed := UNLOCK.fullmatch(term):
        return parsed[1], condition
    return None


def item_equip_effects(fields, resolver, *, existing_enchantment=False, level_maps=None):
    result = []
    level_maps = level_maps or {}
    for field, (kind, context) in NAMED_FIELDS.items():
        value, _ = fields.get(field, ("", None))
        for item in value.split(";"):
            key = item.strip()
            if re.fullmatch(STAT_ID, key) and (effect := named_effect(resolver, kind, key, context, level_maps)):
                result.append(effect)
    for field, context in BOOST_FIELDS.items():
        value, _ = fields.get(field, ("", None))
        for effect in format_boosts(value):
            if existing_enchantment and effect["title"].endswith("Weapon Enchantment"):
                continue
            result.append(scope_effect({"kind": "boost", **effect}, context))
        for term in unsupported_boosts(value):
            if unlock := spell_unlock(term):
                key, condition = unlock
                if effect := named_effect(resolver, "spell", key, combine_description(context, condition), level_maps):
                    result.append(effect)
    return unique_effects(result)


def unique_effects(effects):
    unique = {}
    for entry in effects:
        unique.setdefault((entry["title"], entry.get("description"), entry.get("scope"), entry.get("kind")), entry)
    return list(unique.values())


def use_actions(node):
    actions = {}
    for container in node.findall("./children/node"):
        field = container.get("id")
        if field not in SCOPED_LISTS:
            continue
        records = []
        for action in container.findall("./children/node[@id='Action']"):
            data = action.find("./children/node[@id='Attributes']")
            if data is None:
                continue
            action_type = properties(action).get("ActionType")
            # Cast uses SkillID. The separate action with SpellId teaches the spell and can differ.
            spec = {"7": ("status", "StatsId"), "12": ("spell", "SkillID")}.get(action_type)
            attrs = properties(data)
            if spec and (key := attrs.get(spec[1])) and re.fullmatch(STAT_ID, key):
                kind = spec[0]
                if conditions := attrs.get("Conditions"):
                    conditions = conditions.strip()
                    if kind == "status" and COATING_GUARD.fullmatch(conditions):
                        kind = "coating-status"
                    elif kind != "spell" or not (guarded := SCROLL_CAST.fullmatch(conditions)) or guarded[1] != key:
                        continue
                consumed = {"true": True, "false": False}.get(attrs.get("Consume", "").casefold())
                records.append((kind, key, consumed))
        actions[field] = records
    return actions


def read_action_templates(packages, refs, trusted):
    templates, unavailable = {}, []

    def convert(entry):
        (_, member), file = entry
        source = root_template_source(member, file)
        try:
            return packages.xml(source)
        except ValueError as err:
            if source != file or "Unsupported compression method" not in str(err):
                raise
            return None

    extracted = packages.read(refs)
    with ThreadPoolExecutor(max_workers=4) as pool:
        # Keep source precedence independent of conversion completion order.
        paths = list(pool.map(convert, extracted.items()))
    for ref, path in zip(extracted, paths, strict=True):
        source = f"{ref[0].name}::{ref[1]}"
        if path is None:
            unavailable.append(source)
            continue
        for _, node in ET.iterparse(path, events=("end",)):
            if node.tag != "node" or node.get("id") != "GameObjects":
                continue
            fields = properties(node)
            if key := uuid(fields.get("MapKey")):
                previous = templates.get(key, {})
                row = {**previous, "source": source, "trusted": ref[0] in trusted and previous.get("trusted", True)}
                row.update({field: fields[field] for field in ("Stats", "ParentTemplateId", "Type") if field in fields})
                row.update(use_actions(node))
                templates[key] = row
            node.clear()
    return templates, unavailable


def template_actions(templates, key):
    stats, source, seen, result = None, None, set(), {}
    while key and key in templates and key not in seen:
        row = templates[key]
        if not row["trusted"]:
            return None, {}, None
        seen.add(key)
        stats = stats or row.get("Stats")
        if any(field in row for field in SCOPED_LISTS):
            source = source or row["source"]
        result.update({field: row[field] for field in SCOPED_LISTS if field in row and field not in result})
        key = uuid(row.get("ParentTemplateId"))
    return stats, result, source


def on_use_mechanics(fields, resolver):
    mechanics = []
    for clause in fields.get("OnApplyFunctors", ("", None))[0].split(";"):
        if m := re.fullmatch(rf"RegainHitPoints\(\s*({DICE})\s*\)", clause.strip()):
            mechanics.append(f"Restores {m[1]} hit points.")
        elif m := re.fullmatch(rf"RemoveStatus\(\s*({STAT_ID})\s*\)", clause.strip()):
            if pair := resolver("status", m[1], True):
                if pair[0] and (name := pair[0].get("name")):
                    mechanics.append(f"Removes {name}.")
    return " ".join(mechanics)


def allied_use_effect(fields, resolver):
    aura = fields.get("AuraStatuses", ("", None))[0].strip()
    radius = fields.get("AuraRadius", ("", None))[0].strip()
    match = ALLIED_OUT_OF_COMBAT.fullmatch(aura)
    if not match or not re.fullmatch(r"[1-9]\d*(?:\.\d+)?", radius):
        return None
    if pair := resolver("status", match[1], True):
        if mechanics := on_use_mechanics(pair[1], resolver):
            primary = fields.get("OnApplyFunctors", ("", None))[0].strip()
            secondary = pair[1].get("OnApplyFunctors", ("", None))[0].strip()
            if primary and primary == secondary:
                return "Nearby allies outside combat receive the same effect."
            return f"Nearby allies outside combat also benefit. {mechanics}"
    return None


def item_use_effects(actions, resolver, level_maps=None):
    result = []
    for field, context in SCOPED_LISTS.items():
        for kind, key, consumed in actions.get(field, ()):
            guard = COATING_SCOPE if kind == "coating-status" else ""
            if guard:
                kind = "status"
            pair = resolver(kind, key, True)
            if pair is None:
                continue
            native, fields = pair
            name = native.get("name") if native else None
            description = native.get("description") if native else None
            if not description and kind == "status":
                description = on_use_mechanics(fields, resolver)
            if kind == "spell":
                description = spell_description(fields, description, resolver, level_maps or {})
            if not description:
                continue
            title = name or "Item use"
            effect = {"kind": "use", "title": title}
            consumption = {True: "Consumed on use.", False: "Reusable."}.get(consumed)
            allied = allied_use_effect(fields, resolver) if kind == "status" else None
            effect["description"] = combine_description(description, allied)
            result.append(scope_effect(effect, combine_description(context, guard, consumption)))
    return unique_effects(result)
