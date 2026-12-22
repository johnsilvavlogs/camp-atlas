"""Render mechanics proved by the exact spell used by an item."""

from collections import Counter
import re

from effect_descriptions import amount_value
from item_details import DAMAGE_TYPES
from item_effect_terms import ABILITIES, split_expression


SPELL_FIELDS = ("SpellType", "TooltipDamageList", "SpellRoll", "SpellSuccess", "SpellFail", "SpellProperties",
                "TooltipAttackSave", "TooltipStatusApply", "SpellFlags", "AmountOfTargets", "ProjectileCount",
                "TargetRadius", "ExplodeRadius", "AreaRadius", "TargetConditions", "StatusType", "TickType",
                "RemoveConditions", "RemoveEvents", "Cooldown", "UseCosts", "ContainerSpells")
SAVE = re.compile(r"not\s+SavingThrow\(\s*Ability\.([A-Za-z]+)\s*,\s*SourceSpellDC\(\)\s*\)")
ATTACKS = {"MeleeSpellAttack": "Melee spell attack", "RangedSpellAttack": "Ranged spell attack",
           "MeleeWeaponAttack": "Melee weapon attack", "RangedWeaponAttack": "Ranged weapon attack"}
ATTACK = re.compile(rf"Attack\(\s*AttackType\.({'|'.join(ATTACKS)})\s*\)")
AMOUNT = re.compile(r"[1-9]\d{0,3}(?:\.\d{1,3})?")
STATUS = re.compile(r"ApplyStatus\(\s*([A-Za-z0-9_]+)\s*,\s*100\s*,\s*([1-9]\d?)\s*\)")
INTELLIGENCE_TARGET = re.compile(r"Character\(\)\s+and\s+not\s+Self\(\)\s+and\s+IntelligenceGreaterThan\((\d{1,2})\)")
HALF_AMOUNT = re.compile(r"\((.+)\)/2|([1-9]\d*(?:d[1-9]\d*)?)/2")
GROUND_SUMMON = re.compile(r"GROUND:Summon\(\s*[0-9a-fA-F-]{36}\s*,\s*Permanent\s*(?:,.*)?\)")
LEVEL_BONUS = re.compile(r"([1-9]\d{0,2}d[1-9]\d{0,2})\s*\+\s*Level")
WEAPON_HIT = re.compile(r"DealDamage\(\s*(MainRangedWeapon|MainMeleeWeapon|OffhandMeleeWeapon)\s*,\s*\1DamageType\s*(?:,.*)?\)")


def field(fields, name):
    return fields.get(name, ("", None))[0].strip()


def clauses(value):
    return split_expression(value, ";") or []


def damage_expressions(value):
    for clause in clauses(value):
        match = re.fullmatch(r"DealDamage\((.*)\)", clause)
        if not match or not (args := split_expression(match[1], ",")) or len(args) < 2:
            continue
        expression, damage_type = args[:2]
        if damage_type in DAMAGE_TYPES:
            yield expression, damage_type


def half_on_save(primary, failed):
    if not primary or len(primary) != len(failed):
        return False
    amounts = Counter()
    for expression, damage_type in failed:
        if not (half := HALF_AMOUNT.fullmatch("".join(expression.split()))):
            return False
        amounts[half[1] or half[2], damage_type] += 1
    return amounts == Counter(("".join(expression.split()), damage_type) for expression, damage_type in primary)


def replace_incomplete_level_text(native, damage_type):
    if not native:
        return native
    pattern = rf"^Deals? bonus {damage_type} damage equal to your (?:character )?level(?: and (.*?))?[.!]?$"
    kept = []
    for sentence in re.split(r"(?<=[.!?])\s+", native):
        if match := re.fullmatch(pattern, sentence, re.I):
            if text := match[1]:
                kept.append(f"{text[0].upper()}{text[1:]}.")
        else:
            kept.append(sentence)
    return " ".join(kept)


def damage_summary(fields, native, level_maps):
    success = field(fields, "SpellSuccess")
    direct = list(damage_expressions(success))
    if not direct:
        direct = list(damage_expressions(field(fields, "SpellProperties")))
    tooltip_damage = set(damage_expressions(field(fields, "TooltipDamageList")))
    attack = ATTACK.fullmatch(field(fields, "SpellRoll"))
    radius = field(fields, "AreaRadius") or field(fields, "ExplodeRadius")
    quantity = field(fields, "AmountOfTargets")
    projectile = (field(fields, "SpellType") == "Projectile" and field(fields, "ProjectileCount") == "1"
                  and re.fullmatch(r"[1-9]\d?", quantity) and int(quantity) > 1)
    lines, rendered = [], []
    for raw, damage_type in direct:
        levels = {}
        level_bonus = LEVEL_BONUS.fullmatch(raw)
        if level_bonus:
            amount = f"{level_bonus[1]} + your character level"
            native = replace_incomplete_level_text(native, damage_type)
        else:
            amount = amount_value(raw, level_maps, levels)
        if not amount:
            continue
        rendered.append((raw, damage_type))
        if native and re.search(rf"(?<!\w){re.escape(amount)}\s+{damage_type}\s+damage\b", native, re.I):
            continue
        unit = " per affected target" if AMOUNT.fullmatch(radius) else ""
        dice = re.fullmatch(r"([1-9]\d*)d([1-9]\d*)", amount)
        if projectile and attack and dice:
            total = f"{int(dice[1]) * int(quantity)}d{dice[2]}"
            if (total, damage_type) in tooltip_damage:
                unit = " per ray that hits" if native and re.search(r"\brays?\b", native, re.I) else " per projectile that hits"
        elif attack:
            unit = " on a hit"
        if level_bonus and attack and any(WEAPON_HIT.fullmatch(term) for term in clauses(success)):
            unit = " in addition to the normal weapon hit"
        line = f"{amount} {damage_type} damage{unit}."
        if levels:
            line += " Scales with level."
        lines.append(line)
    if (not direct and not field(fields, "ContainerSpells") and len(tooltip_damage) == 1
            and len(clauses(field(fields, "TooltipDamageList"))) == 1):
        raw, damage_type = next(iter(tooltip_damage))
        levels = {}
        if amount := amount_value(raw, level_maps, levels):
            if not native or not re.search(rf"(?<!\w){re.escape(amount)}\s+{damage_type}\s+damage\b", native, re.I):
                # For summons, surfaces, and other indirect effects the tooltip does not establish timing or target.
                line = f"Listed spell damage: {amount} {damage_type}."
                lines.append(line + (" Scales with level." if levels else ""))
    fail = list(damage_expressions(field(fields, "SpellFail")))
    return lines, half_on_save(direct, fail) and len(rendered) == len(direct), native


def timed_status(fields):
    executed = {*clauses(field(fields, "SpellSuccess")), *clauses(field(fields, "SpellProperties"))}
    shown = clauses(field(fields, "TooltipStatusApply"))
    matches = [match for term in shown if term in executed and (match := STATUS.fullmatch(term))]
    if len(matches) == 1:
        return matches[0].groups()
    return None


def damage_choices(fields, resolver, level_maps):
    choices = [key for key in clauses(field(fields, "ContainerSpells")) if key]
    if len(choices) < 2:
        return []
    outcomes = []
    for key in choices:
        pair = resolver("spell", key, True)
        if not pair or not (name := (pair[0] or {}).get("name")):
            return []
        amounts = list(damage_expressions(field(pair[1], "TooltipDamageList")))
        if len(amounts) != 1:
            return []
        formula, damage_type = amounts[0]
        if not (amount := amount_value(formula, level_maps, {})):
            return []
        outcomes.append(f"{name}: {amount} {damage_type} damage.")
    return outcomes


def spell_description(fields, native, resolver, level_maps):
    damage, half, native = damage_summary(fields, native, level_maps)
    outcome, notes = [], []
    if not damage and (choices := damage_choices(fields, resolver, level_maps)):
        damage.append("Choose one version:\n" + "\n".join(choices))
    resolution = field(fields, "SpellRoll")
    save = SAVE.fullmatch(resolution)
    attack = ATTACK.fullmatch(resolution)
    tooltip = field(fields, "TooltipAttackSave")
    ability = save[1] if save else tooltip
    if not attack and ability in ABILITIES:
        text = f"{ability} saving throw."
        if save and half:
            text += " Half damage on a successful save."
        notes.append(text)
    elif attack or tooltip in ATTACKS:
        notes.append(f"{ATTACKS[attack[1] if attack else tooltip]}.")

    if status := timed_status(fields):
        key, duration = status
        pair = resolver("status", key, True)
        status_record, status_fields = pair if pair else (None, {})
        if key == "HIDEOUS_LAUGHTER" and field(status_fields, "StatusType") == "KNOCKED_DOWN" and save:
            outcome.append("On a failed save, the target falls Prone and cannot move, act, or get up.")
            native = None  # The same outcome is already expressed in plain language.
        elif not native and status_record and status_record.get("description"):
            outcome.append(status_record["description"])
        status_name = (status_record or {}).get("name") or "The condition"
        suffix = "turn" if duration == "1" else "turns"
        notes.append(f"{status_name} lasts up to {duration} {suffix}.")
        if key == "HIDEOUS_LAUGHTER" and field(status_fields, "TickType") == "EndTurn":
            removal = SAVE.fullmatch(f"not {field(status_fields, 'RemoveConditions')}")
            events = set(clauses(field(status_fields, "RemoveEvents")))
            if save and removal and save[1] == removal[1] and {"OnDamage", "OnTurn"} <= events:
                notes.append(f"The target repeats the {save[1]} save after taking damage and at the end of its turn.")

    if not (native or damage or outcome):
        return None
    if any(GROUND_SUMMON.fullmatch(term) for term in clauses(field(fields, "SpellProperties"))):
        notes.append("The summon has no turn limit.")
    if cooldown := {"OncePerShortRest": "Recharges on a short rest.",
                    "OncePerLongRest": "Recharges on a long rest.",
                    "OncePerTurn": "Once per turn."}.get(field(fields, "Cooldown")):
        notes.append(cooldown)
    costs = clauses(field(fields, "UseCosts"))
    if "BonusActionPoint:1" in costs and "bonus action" not in (native or "").casefold():
        notes.append("Costs a Bonus Action.")
    if "ActionPoint:1" in costs:
        notes.append("Costs an Action.")
    if "IsConcentration" in field(fields, "SpellFlags").split(";"):
        notes.append("Requires Concentration.")
    if AMOUNT.fullmatch(distance := field(fields, "TargetRadius")):
        notes.append(f"Range: {distance} m.")
    if target := INTELLIGENCE_TARGET.fullmatch(field(fields, "TargetConditions")):
        notes.append(f"Targets another creature with Intelligence {int(target[1]) + 1} or higher.")
    return "\n\n".join(part for part in (*damage, *outcome, native, " ".join(notes)) if part)
