"""Render a limited set of BG3 boosts whose effects can be read from the expression."""

import re

if __package__:
    from .item_details import DAMAGE_TYPES
else:
    from item_details import DAMAGE_TYPES


ABILITIES = frozenset(("Strength", "Dexterity", "Constitution", "Intelligence", "Wisdom", "Charisma"))
SKILLS = {name: name for name in (
    "Acrobatics", "Arcana", "Athletics", "Deception", "History", "Insight", "Intimidation",
    "Investigation", "Medicine", "Nature", "Perception", "Performance", "Persuasion",
    "Religion", "Stealth", "Survival",
)}
SKILLS.update(AnimalHandling="Animal Handling", SleightOfHand="Sleight of Hand")
INT = re.compile(r"[+-]?\d{1,4}")
CALL = re.compile(r"([A-Za-z][A-Za-z0-9_]*)\s*\((.*)\)", re.S)
MEDIUM_ARMOUR_GUARD = re.compile(
    r"not\s+HasPassive\(\s*'MediumArmorMaster'\s*,\s*context\.Source\s*\)"
)


def split_expression(text, delimiter):
    """Split only outside calls and strings. An ambiguous list stays unrendered."""
    terms, start, depth, quote, escaped = [], 0, 0, None, False
    for index, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return None
        elif char == delimiter and depth == 0:
            terms.append(text[start:index].strip())
            start = index + 1
    if depth or quote:
        return None
    return [*terms, text[start:].strip()]


def _signed(value):
    return f"{int(value):+d}" if INT.fullmatch(value) and int(value) else None


def _roll_type(context, detail):
    if context == "SavingThrow":
        if not detail:
            return "all saving throws"
        return f"{detail} saving throws" if detail in ABILITIES else None
    if context == "Skill" and detail in SKILLS:
        return f"{SKILLS[detail]} checks"
    if context == "Ability" and detail in ABILITIES:
        return f"{detail} ability checks"
    if not detail:
        return {
            "AllSavingThrows": "all saving throws",
            "AttackRoll": "attack rolls",
            "AllAbilities": "all ability checks",
            "AllSkills": "all skill checks",
            "DeathSavingThrow": "death saving throws",
            "Concentration": "Concentration checks",
        }.get(context)
    return None


def _read_effect(term):
    pieces = split_expression(term, ":")
    if not pieces or len(pieces) > 2:
        return None
    guard = None
    if len(pieces) == 2:
        condition = CALL.fullmatch(pieces[0])
        if not condition or condition[1] != "IF":
            return None
        guard = condition[2].strip()

    call = CALL.fullmatch(pieces[-1])
    if not call or (args := split_expression(call[2], ",")) is None or not all(args):
        return None
    name = call[1]
    if name in {"Advantage", "Disadvantage"} and len(args) <= 2:
        if args == ["SavingThrow"]:
            return None
        target = _roll_type(args[0], args[1] if len(args) == 2 else None)
        if not target:
            return None
        if guard is None:
            return f"{name} on {target}"
        if guard == "IsSpell()" and args[0] in {"AllSavingThrows", "SavingThrow"}:
            return f"{name} on {target} against spells"
        if (name == "Disadvantage" and args == ["Skill", "Stealth"]
                and MEDIUM_ARMOUR_GUARD.fullmatch(guard)):
            return "Disadvantage on Stealth checks unless you have Medium Armour Master"
        return None

    if guard is not None:
        return None
    if name in {"AC", "Initiative", "WeaponEnchantment"} and len(args) == 1:
        label = {"AC": "Armour Class", "Initiative": "Initiative", "WeaponEnchantment": "Weapon Enchantment"}[name]
        if amount := _signed(args[0]):
            return f"{amount} {label}"
    if name == "RollBonus" and len(args) in (2, 3) and args[0] in {"SavingThrow", "Attack"}:
        context, raw = args[:2]
        specifier = args[2] if len(args) == 3 else None
        target = _roll_type("AttackRoll" if context == "Attack" else context, specifier)
        if target and (amount := _signed(raw)):
            return f"{amount} to {target}"
    if name == "Skill" and len(args) == 2 and args[0] in SKILLS:
        if amount := _signed(args[1]):
            return f"{amount} to {SKILLS[args[0]]} checks"
    if name == "Resistance" and len(args) == 2 and args[0] in DAMAGE_TYPES:
        if defense := {"Resistant": "Resistance", "Immune": "Immunity", "Vulnerable": "Vulnerability"}.get(args[1]):
            return f"{defense} to {args[0].lower()} damage"
    if name == "AbilityOverrideMinimum" and len(args) == 2 and args[0] in ABILITIES:
        if INT.fullmatch(args[1]) and int(args[1]) > 0:
            return f"{args[0]} becomes {int(args[1])} if lower"
    if name == "WeaponProperty" and args == ["Magical"]:
        return "Magical weapon"
    return None


def _interpret(raw):
    if not raw:
        return []
    clauses = split_expression(raw, ";")
    if clauses is None:
        return [(raw.strip(), None)]
    return [(clause, _read_effect(clause)) for clause in clauses if clause]


def format_boosts(raw: str) -> list[dict[str, str]]:
    """Return supported player-facing effects in their authored order."""
    return [{"title": title} for _, title in _interpret(raw) if title]


def unsupported_boosts(raw: str) -> list[str]:
    """Return unrendered source expressions for internal coverage reporting."""
    return [clause for clause, title in _interpret(raw) if title is None]
