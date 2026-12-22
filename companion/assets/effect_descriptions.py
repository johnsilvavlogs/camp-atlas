"""Resolve authored BG3 descriptions without evaluating character-dependent stats."""

from collections import defaultdict
from dataclasses import dataclass
import html
import re

from item_details import DAMAGE_TYPES, UNRESOLVED

STAT_LINE = r'^\s*(?:new entry "([^"]+)"|using "([^"]*)"|type "([^"]+)"|data "({fields})" "(.*)")\s*$'
DESCRIPTION_FIELDS = ("Description", "DescriptionParams", "DisplayName")
GUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
HANDLE = re.compile(rf"(h[0-9a-fg-]{{32,48}}|{GUID})(?:;(\d+))?", re.I)
PLACEHOLDER = re.compile(r"\[\s*(\d{1,3})\s*\]")
NUMBER = r"[+-]?\d{1,4}(?:\.\d{1,3})?"
DICE = r"[1-9]\d{0,2}d[1-9]\d{0,2}(?:\s*[+-]\s*\d{1,3})?"
AMOUNT = rf"(?:{NUMBER}|{DICE})"
LEVEL_AMOUNT = r"LevelMapValue\(\s*([A-Za-z0-9_]+)\s*\)"
ABILITY_MODIFIER = r"(Strength|Dexterity|Constitution|Intelligence|Wisdom|Charisma)Modifier"
FORMULAS = {"ProficiencyBonus": "your Proficiency Bonus", "ProficiencyBonus/2": "half your Proficiency Bonus"}
WEAPON_TYPES = {"MainMeleeWeaponDamageType": ("MainMeleeWeapon", "main-hand melee weapon"),
                "OffhandMeleeWeaponDamageType": ("OffhandMeleeWeapon", "off-hand melee weapon"),
                "MainRangedWeaponDamageType": ("MainRangedWeapon", "ranged weapon")}
LINK_TYPE = {"Passive": "passives", "Spell": "spells", "Status": "statuses"}
STAT_TYPES = {"statuses": {"StatusData"}, "spells": {"SpellData", "InterruptData", "PassiveData"},
              "passives": {"PassiveData"}}
LINK = re.compile(r"<LSTag\b(?P<attrs>[^>]+)>", re.I)


@dataclass
class Entry:
    source: str
    trusted: bool
    kind: str | None
    parent: str | None
    fields: dict


def read_entries(extracted, trusted, extra_fields=()):
    pattern = re.compile(STAT_LINE.format(fields="|".join(map(re.escape, (*DESCRIPTION_FIELDS, *extra_fields)))))
    rows = defaultdict(list)
    for (package, member), file in extracted.items():
        entry = None
        source = f"{package.name}::{member}"
        with file.open(encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                match = pattern.fullmatch(line)
                if not match:
                    continue
                name, parent, kind, field, value = match.groups()
                if name:
                    entry = Entry(source, package in trusted, None, None, {})
                    rows[name].append(entry)
                elif entry is not None:
                    if field:
                        entry.fields[field] = value
                    elif kind is not None:
                        entry.kind = kind
                    else:
                        entry.parent = parent
    return rows


def stat_description(rows, key, kind):
    fields, visited = {}, set()
    index = len(rows.get(key, ())) - 1
    first = True
    while key and index >= 0 and (key, index) not in visited:
        row = rows[key][index]
        if row.kind != kind or not row.trusted:
            return None
        if first:
            fields["entry"] = (key, row.source)
            first = False
        visited.add((key, index))
        for name, value in row.fields.items():
            fields.setdefault(name, (value, row.source))
        if row.parent == key:
            index -= 1  # Mods can explicitly inherit the earlier entry with the same exact ID.
        else:
            key = row.parent
            index = len(rows.get(key, ())) - 1
    return fields


def find_localized(strings, reference):
    match = HANDLE.fullmatch(reference)
    if not match:
        return None
    handle, version = match.groups()
    versions = strings.get(handle, {})
    selected = versions.get(int(version)) if version else None
    if selected is None and len(versions) == 1:
        selected = next(iter(versions.values()))
    return (selected[0], selected[1], handle) if selected is not None else None


def amount_value(expression, level_maps, used):
    if re.fullmatch(AMOUNT, expression):
        return expression
    if match := re.fullmatch(LEVEL_AMOUNT, expression):
        if match[1] in level_maps:
            value, source = level_maps[match[1]]
            used[match[1]] = source
            return value
    if match := re.fullmatch(rf"UnarmedDamage\s*\+\s*({DICE})", expression):
        return f"(unarmed damage + {match[1]})"
    if match := re.fullmatch(rf"({DICE})\s*\+\s*{ABILITY_MODIFIER}", expression):
        return f"({match[1]} + your {match[2]} modifier)"
    if match := re.fullmatch(ABILITY_MODIFIER, expression):
        return f"your {match[1]} modifier"
    return None


def parameter_value(expression, following, level_maps, used):
    expression = expression.strip()
    if expression in FORMULAS:
        return FORMULAS[expression]
    if re.fullmatch(rf"{NUMBER}%", expression):
        return expression
    if value := amount_value(expression, level_maps, used):
        return value
    if match := re.fullmatch(rf"Distance\(\s*({NUMBER})\s*\)", expression):
        return f"{match[1]} m"
    if match := re.fullmatch(r"(RegainHitPoints|GainTemporaryHitPoints)\((.+?)(?:,\s*)?\)", expression):
        if value := amount_value(match[2].strip(), level_maps, used):
            temporary = match[1] == "GainTemporaryHitPoints"
            unit = "temporary hit points" if temporary else "hit points"
            return value if re.match(rf"\s+(?:{unit}|HP)\b", following, re.I) else f"{value} {unit}"
    match = re.fullmatch(r"DealDamage\(\s*(.*?)\s*,\s*([A-Za-z]+)\s*\)", expression)
    if match and match[2] in DAMAGE_TYPES:
        suffix = "" if re.match(r"\s+damage\b", following, re.I) else " damage"
        if not match[1]:
            return f"{match[2]}{suffix}"
        if value := amount_value(match[1], level_maps, used):
            return f"{value} {match[2]}{suffix}"
    if match and match[2] in WEAPON_TYPES:
        source, weapon = WEAPON_TYPES[match[2]]
        suffix = "" if re.match(r"\s+damage\b", following, re.I) else " damage"
        if match[1] == source:
            return f"your {weapon}'s{suffix}"
        if value := amount_value(match[1], level_maps, used):
            if suffix:
                return f"{value} damage of your {weapon}'s type"
            return f"{value} (using your {weapon}'s type)"
    return None


def unescape(value):
    return html.unescape(html.unescape(value)).replace(r"\n", "\n")


def formatted_description(value, parameters="", level_maps=None, used=None):
    value = unescape(value)
    value = re.sub(r"</?(?:br|p)\b[^>]*>", "\n", value, flags=re.I)
    value = re.sub(r"<LSTag\b[^>]*\/>", " ", value, flags=re.I)
    value = re.sub(r"</?(?:LSTag|i|b|u|em|strong|span|sub|sup)\b[^>]*>", "", value, flags=re.I)
    args = [arg.strip() for arg in parameters.split(";")]
    level_maps = level_maps or {}
    used = {} if used is None else used
    for index, arg in enumerate(args, 1):
        if arg in FORMULAS:
            value = re.sub(rf"\+?\[\s*{index}\s*\](?:\s*\((?:half )?Proficiency Bonus\))?",
                           f"[{index}]", value, flags=re.I)

    def render(part, sources):
        def substitute(match):
            index = int(match[1]) - 1
            replacement = (parameter_value(args[index], part[match.end():], level_maps, sources)
                           if 0 <= index < len(args) else None)
            return replacement if replacement is not None else match[0]

        part = PLACEHOLDER.sub(substitute, part)
        part = "\n".join(re.sub(r" {2,}", " ", line.strip()) for line in part.splitlines()).strip()
        if (part and not UNRESOLVED.search(part) and not HANDLE.fullmatch(part)
                and "<" not in part and ">" not in part and "\ufffd" not in part
                and any(char.isalpha() for char in part)
                and part.casefold() not in {"description", "placeholder", "todo", "none", "null", "n/a"}):
            return part
        return None

    readable = []
    for paragraph in re.split(r"\n\s*\n", value):
        sources = {}
        if part := render(paragraph, sources):
            readable.append(part)
            used.update(sources)
            continue
        # Keep only complete leading sentences when a later sentence uses an unavailable value.
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", paragraph)
        leading = []
        for sentence in sentences[:-1]:
            sources = {}
            if not (part := render(sentence, sources)):
                break
            leading.append(part)
            used.update(sources)
        if leading:
            readable.append(" ".join(leading))
    description = "\n\n".join(readable)
    if not description or len(description) > 6000:
        return None
    return description


def linked_stats(value):
    for match in LINK.finditer(unescape(value)):
        attrs = dict(re.findall(r"(Type|Tooltip)\s*=\s*['\"]([^'\"]+)['\"]", match["attrs"]))
        if attrs.get("Type") in LINK_TYPE and attrs.get("Tooltip"):
            yield LINK_TYPE[attrs["Type"]], attrs["Tooltip"]


def describe_stat(rows, strings, group, key, level_maps):
    entries = rows.get(key)
    kind = entries[-1].kind if entries else None
    if kind not in STAT_TYPES[group] or not (fields := stat_description(rows, key, kind)):
        return None, ()
    source = {"entry": fields["entry"][1], "statType": kind}
    record, links = {}, ()
    name_ref, name_stats = fields.get("DisplayName", ("", None))
    if label := find_localized(strings, name_ref):
        if name := formatted_description(label[0]):
            record.update(name=name, nameHandle=label[2].casefold())
            source.update(nameStats=name_stats, nameLocalization=label[1])
    reference, stats = fields.get("Description", ("", None))
    if found := find_localized(strings, reference):
        value, localization, handle = found
        params, param_source = fields.get("DescriptionParams", ("", None))
        used = {}
        if description := formatted_description(value, params, level_maps, used):
            source.update(stats=stats, localization=localization, handle=handle)
            if params and PLACEHOLDER.search(value):
                source.update(parameters=params, parameterSource=param_source)
            if used:
                source["levelMaps"] = used
                description += "\n\nScales with level."
            record["description"] = description
            links = tuple(linked_stats(value))
    if not record:
        return None, ()
    record["source"] = source
    return record, links
