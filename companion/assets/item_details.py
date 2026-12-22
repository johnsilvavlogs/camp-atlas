"""Resolve authored item metadata from BG3 root templates, stats and localization."""

from collections import defaultdict
import html
import math
import re
import struct
from xml.etree import ElementTree as ET

STAT_LINE = re.compile(
    r'^\s*(?:new entry "([^"]+)"|using "([^"]+)"|type "([^"]+)"|data '
    r'"(Weight|Rarity|Damage|Damage Type|ArmorClass|Shield|DefaultBoosts|InventoryTab|ItemUseType|'
    r'SupplyValue|ObjectCategory|ValueOverride)" "([^"]*)")'
)
ITEM_FIELDS = (
    ("type", "statsType"), ("Rarity", "rarity"), ("Weight", "weightKg"),
    ("InventoryTab", "inventoryTab"), ("ItemUseType", "itemUseType"),
    ("SupplyValue", "supplyValue"), ("ObjectCategory", "objectCategory"),
    ("ValueOverride", "unitValueGold"),
)
FIELDS = {"Description": "description", "DisplayName": "name"}
DAMAGE_TYPES = frozenset((
    "Slashing", "Piercing", "Bludgeoning", "Acid", "Thunder", "Necrotic", "Fire",
    "Lightning", "Cold", "Psychic", "Poison", "Radiant", "Force",
))
DAMAGE_DICE = re.compile(r"[1-9]\d{0,2}d[1-9]\d{0,2}(?:\s*[+-]\s*\d{1,3})?")
WEAPON_ENCHANTMENT = re.compile(r"WeaponEnchantment\(\s*([+-]?\d{1,3})\s*\)")
UNRESOLVED = re.compile(r'\[\s*\d+(?:\s*[,;:]\s*\d+)*\s*\]|\{\{|\$\w+|%[sdif]|^h[0-9a-fg-]{35,}$', re.I)
LOC_HEADER = struct.Struct("<4sII")
LOC_ENTRY = struct.Struct("<64sHI")


def read_stats(extracted):
    rows = defaultdict(list)
    for (package, member), file in extracted.items():
        entry = None
        with file.open(encoding="utf-8-sig", errors="replace") as source:
            for line in source:
                match = STAT_LINE.match(line)
                if not match:
                    continue
                name, parent, kind, field, value = match.groups()
                ref = f"{package.name}::{member}"
                if name is not None:
                    entry = {}
                    rows[name].append(entry)
                elif entry is not None and parent is not None:
                    entry["using"] = parent
                elif entry is not None:
                    entry[field or "type"] = (value if field else kind, ref)
    return rows


def stat_fields(rows, key):
    resolved, visited = {}, set()
    index = len(rows.get(key, ())) - 1
    while key and index >= 0 and (key, index) not in visited:
        visited.add((key, index))
        row = rows[key][index]
        for field, value in row.items():
            if field != "using":
                resolved.setdefault(field, value)
        if row.get("using") == key:
            index -= 1
        else:
            key = row.get("using")
            index = len(rows.get(key, ())) - 1
    return resolved


def mechanics(fields):
    kind = fields.get("type", (None, None))[0]
    result = {}
    if kind == "Weapon":
        dice, source = fields.get("Damage", ("", None))
        dice = dice.strip()
        if DAMAGE_DICE.fullmatch(dice):
            result["baseDamageDice"] = (dice, source)

        damage_type, source = fields.get("Damage Type", ("", None))
        if damage_type in DAMAGE_TYPES:
            result["baseDamageType"] = (damage_type, source)

        boosts, source = fields.get("DefaultBoosts", ("", None))
        if boosts.count("WeaponEnchantment") == 1:
            for clause in boosts.split(";"):
                match = WEAPON_ENCHANTMENT.fullmatch(clause.strip())
                if match and (level := int(match[1])) != 0:
                    result["weaponEnchantment"] = (level, source)

    if kind == "Armor":
        defense, source = fields.get("ArmorClass", ("", None))
        if re.fullmatch(r"[1-9]\d{0,2}", defense):
            shield = fields.get("Shield", ("No", None))[0]
            key = "baseShieldArmorBonus" if shield == "Yes" else "baseArmorClass"
            result[key] = (int(defense), source)
    return result


def add_mechanics(manifest, rows, item_ids):
    for key in sorted(item_ids):
        values = mechanics(stat_fields(rows, key))
        if values:
            item = manifest["items"].setdefault(key, {})
            sources = item.setdefault("detailSources", {})
            for field, (value, ref) in values.items():
                item[field] = value
                sources[field] = ref


def template_fields(rows, key):
    resolved, visited = {}, set()
    stats = None
    while key and key in rows and key not in visited:
        visited.add(key)
        row = rows[key]
        stats = stats or row.get("Stats")
        for field, desc in row.get("localizedText", {}).items():
            resolved.setdefault(field, desc)
        key = row.get("ParentTemplateId", "").lower()
    return stats, resolved


def loca_entries(file, handles):
    data = file.read_bytes()
    magic, count, offset = LOC_HEADER.unpack_from(data)
    table_end = LOC_HEADER.size + LOC_ENTRY.size * count
    if magic != b"LOCA" or not table_end <= offset <= len(data):
        raise ValueError(f"Invalid BG3 localization header in {file.name}")
    for handle, version, size in LOC_ENTRY.iter_unpack(data[LOC_HEADER.size:table_end]):
        if size < 1 or offset + size > len(data) or data[offset + size - 1]:
            raise ValueError(f"Invalid BG3 localization entry in {file.name}")
        key = handle.split(b"\x00", 1)[0].decode("utf-8")
        if key in handles:
            yield (key, version), data[offset:offset + size - 1].decode("utf-8")
        offset += size


def xml_entries(file, handles):
    for _, node in ET.iterparse(file, events=("end",)):
        if node.tag == "content":
            if node.get("contentuid") in handles:
                yield (node.get("contentuid"), int(node.get("version", "1"))), "".join(node.itertext())
            node.clear()


def read_strings(extracted, handles):
    strings = defaultdict(dict)
    for (package, member), path in extracted.items():
        read = loca_entries if path.suffix.lower() == ".loca" else xml_entries
        ref = f"{package.name}::{member}"
        for (key, version), text in read(path, handles):
            strings[key][version] = (text, ref)
    return strings


def plain_text(value):
    text = html.unescape(html.unescape(value))
    text = re.sub(r"</?(?:br|p)\b[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"</?(?:LSTag|i|b|u|em|strong|span)\b[^>]*>", "", text, flags=re.I)
    text = "\n".join(line.strip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if (not text or len(text) > 640 or UNRESOLVED.search(text) or "<" in text or ">" in text
            or text.casefold() in {"description", "placeholder", "todo", "none", "null", "n/a"}
            or not any(char.isalpha() for char in text)):
        return None
    return text


def add_stat_details(manifest, stats, item_ids):
    for key in sorted(item_ids):
        fields = stat_fields(stats, key)
        details, sources = {}, {}
        for source_name, name in ITEM_FIELDS:
            value, location = fields.get(source_name, (None, None))
            if value is None or value == "":
                continue
            if source_name == "Weight":
                try:
                    value = float(value)
                except ValueError:
                    continue
                if not math.isfinite(value) or value < 0:
                    continue
            if source_name in ("SupplyValue", "ValueOverride"):
                if not re.fullmatch(r"\d{1,9}", value):
                    continue
                value = int(value)
            details[name] = value
            sources[name] = location
        if details:
            item = manifest["items"].setdefault(key, {})
            item.update(details)
            item.setdefault("detailSources", {}).update(sources)
    add_mechanics(manifest, stats, item_ids)


def add_details(manifest, rows, stat_files, loc_files, item_ids):
    stats = read_stats(stat_files)
    by_template = {}
    for key, item in manifest["templates"].items():
        associated_stats, fields = template_fields(rows, key)
        if associated_stats and associated_stats == item.get("statsId"):
            by_template[key] = fields
    handles = {handle for row in by_template.values() for handle, _, _ in row.values() if handle}
    strings = read_strings(loc_files, handles)
    # Stats fields are shared by exact Stat ID. The display strings stay on their exact template.
    add_stat_details(manifest, stats, item_ids)
    for key, fields in by_template.items():
        details, sources = {}, {}
        for field, (handle, version, origin) in fields.items():
            versions = strings.get(handle, {})
            found = versions.get(version)
            if found is None and len(versions) == 1:
                found = next(iter(versions.values()))
            if found is not None and (text := plain_text(found[0])):
                name = FIELDS[field]
                details[name] = text
                sources[name] = {"template": origin, "localization": found[1], "handle": handle}
        if details.get("name") == details.get("description"):
            details.pop("description", None)
            sources.pop("description", None)
        if details:
            manifest["templates"][key].update(details, detailSources=sources)
