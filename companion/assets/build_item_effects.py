"""Add exact authored item mechanics from installed BG3 and verified active mods."""

import argparse
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_assets import DATA, DIVINE, HERE, LIBRARY, MODS, catalog_update, items_of, members_of, uuid
from build_descriptions import LEVEL_RESOURCE, STATS_RESOURCE, english_resources, level_map_ranges, source_resources
from effect_descriptions import HANDLE, read_entries, stat_description
from item_details import mechanics, read_strings
from item_gameplay_effects import (BOOST_FIELDS, ENTRY_FIELDS, ITEM_TYPES, NAMED_FIELDS, SCOPED_LISTS,
                                    item_equip_effects, item_use_effects, named_resolver, read_action_templates,
                                    template_actions, unique_effects)


ROOT_RESOURCE = re.compile(r"/roottemplates/[^/]+\.(?:lsf|lsx)$", re.I)
BASE_FIELDS = ("Damage", "Damage Type", "ArmorClass", "Shield")
AUDIT_FIELDS = (*NAMED_FIELDS, *BOOST_FIELDS, *BASE_FIELDS)
MECHANICS_FIELDS = ("baseDamageDice", "baseDamageType", "weaponEnchantment", "baseShieldArmorBonus", "baseArmorClass")


def add_effects(row, effects, sources, *, observed):
    if observed:
        row.pop("effectOnly", None)
    elif row.keys() <= {"statsId", "effectOnly"}:
        row["effectOnly"] = True
    row["effects"] = effects
    row["gameplayEffectSources"] = sorted({ref for ref in sources if ref})


def refresh_observed_mechanics(items, key, kind, fields):
    if kind not in {"Armor", "Weapon"}:
        return
    resolved = mechanics({**fields, "type": (kind, fields["entry"][1])})
    if not resolved and key not in items:
        return
    row = items.setdefault(key, {})
    sources = row.setdefault("detailSources", {})
    for name in MECHANICS_FIELDS:
        if name in resolved:
            row[name], sources[name] = resolved[name]
        else:
            row.pop(name, None)
            sources.pop(name, None)
    if resolved:
        row.pop("effectOnly", None)
    if not sources:
        row.pop("detailSources", None)


def audit_equipped(rows, receipt):
    records = json.loads(receipt.read_text(encoding="utf-8-sig"))["result"]
    verified, mismatches, unresolved = 0, set(), set()
    for item in records:
        key = item["statsId"]
        variants = rows.get(key)
        if not variants or not (fields := stat_description(rows, key, variants[-1].kind)):
            unresolved.add(key)
            continue
        for field in AUDIT_FIELDS:
            native = item.get(field)
            if native is None:
                continue
            normalize = lambda value: re.sub(r"\s+", "", value).rstrip(";")
            default = "0" if field == "ArmorClass" else ""
            authored = fields.get(field, (default, None))[0]
            if normalize(native) != normalize(authored or default):
                mismatches.add(key)
            else:
                verified += 1
    print(f"Live equipment audit: {verified} matching authored fields. "
          f"{len(unresolved)} unavailable stats definitions and {len(mismatches)} disagreements.", flush=True)
    for key in sorted(unresolved | mismatches):
        print(f"Omitting unverifiable live item effects: {key}", flush=True)
    return mismatches | unresolved


def build_catalog(args, work, *, packages=None):
    index = args.cache / "index.json"
    catalog = json.loads(index.read_text(encoding="utf-8"))
    if catalog.get("version") != 1:
        raise ValueError("Build a compatible asset catalog before adding item effects")
    templates, items = catalog["templates"], catalog["items"]
    documents = [json.loads(path.read_text(encoding="utf-8-sig")) for path in args.details]
    observed = [item for doc in documents for member in members_of(doc) for item in items_of(member, False)]
    observed_by_template = {key: item for item in observed if (key := uuid(item.get("templateId")))}
    observed_stats = {key for item in observed if (key := item.get("statsId"))}

    packages, trusted, refs, _ = source_resources(args, work, packages=packages)
    stat_refs = [ref for ref in refs if STATS_RESOURCE.search(ref[1])]
    rows = read_entries(packages.read(stat_refs), trusted, (*ENTRY_FIELDS, *BASE_FIELDS))
    excluded = audit_equipped(rows, args.worn_audit) if args.worn_audit else set()
    level_maps = level_map_ranges(packages, [ref for ref in refs if LEVEL_RESOURCE.search(ref[1])], trusted)
    handles = {match[1] for variants in rows.values() for row in variants if row.trusted
               for value in row.fields.values() if (match := HANDLE.fullmatch(value))}
    strings = read_strings(packages.read(english_resources(args.data, refs, trusted)), handles)
    resolver = named_resolver(rows, strings, level_maps)

    # Old generated effect rows can outlive a changed mod list. Reapply from the current sources.
    for group in (items, templates):
        for key, row in list(group.items()):
            if row.pop("gameplayEffectSources", None) is not None:
                row.pop("effects", None)
                if row.get("effectOnly") and row.keys() <= {"statsId", "effectOnly"}:
                    del group[key]

    effects_by_stats = {}
    for key in sorted(rows):
        kind = rows[key][-1].kind
        if key.startswith("_") or kind not in ITEM_TYPES or key in excluded:
            continue
        if not (fields := stat_description(rows, key, kind)):
            continue
        if key in observed_stats:
            refresh_observed_mechanics(items, key, kind, fields)
        effects = item_equip_effects(fields, resolver, existing_enchantment=bool(items.get(key, {}).get("weaponEnchantment")),
                                     level_maps=level_maps)
        if effects:
            sources = [fields[field][1] for field in (*NAMED_FIELDS, *BOOST_FIELDS) if field in fields and fields[field][0]]
            effects_by_stats[key] = effects
            add_effects(items.setdefault(key, {}), effects, sources, observed=key in observed_stats)

    roots, unavailable = read_action_templates(packages, [ref for ref in refs if ROOT_RESOURCE.search(ref[1])], trusted)
    for source in unavailable:
        print(f"Root action resource unavailable: {source}", flush=True)
    candidates = set(observed_by_template)
    candidates.update(key for key, row in roots.items() if row.get("Type") == "item"
                      and any(row.get(field) for field in SCOPED_LISTS))
    use_count = 0
    for key in sorted(candidates):
        expected, actions, source = template_actions(roots, key)
        observed_item = observed_by_template.get(key, {})
        if not expected or expected in excluded or observed_item and observed_item.get("statsId") != expected:
            continue
        if not (use := item_use_effects(actions, resolver, level_maps)):
            continue
        row = templates.setdefault(key, {})
        if row.get("statsId", expected) != expected:
            continue
        row.setdefault("statsId", expected)
        add_effects(row, unique_effects([*effects_by_stats.get(expected, []), *use]),
                    [source, *items.get(expected, {}).get("gameplayEffectSources", [])],
                    observed=key in observed_by_template)
        use_count += 1

    output = work / index.name
    output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    output.replace(index)
    return len(effects_by_stats), use_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", type=Path, action="append", default=[],
                        help="Include exact templates from local live details or saved inventory. Repeatable.")
    parser.add_argument("--worn-audit", type=Path,
                        help="Compare independent live authored item fields and omit disagreements.")
    parser.add_argument("--module-order", type=Path, required=True)
    parser.add_argument("--host-paks", type=Path, required=True)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--mods", type=Path, default=MODS)
    parser.add_argument("--divine", type=Path, default=DIVINE)
    parser.add_argument("--lslib", type=Path, default=LIBRARY)
    parser.add_argument("--cache", type=Path, default=HERE / "cache")
    args = parser.parse_args()
    for name in ("data", "mods", "divine", "lslib", "cache"):
        setattr(args, name, getattr(args, name).resolve())
    work = args.cache / f"item-effects-{uuid4().hex}"
    work.mkdir()
    try:
        with catalog_update(args.cache):
            stats, templates = build_catalog(args, work)
    finally:
        for path in work.iterdir():
            path.unlink()
        work.rmdir()
    print(f"Item gameplay effects: {stats} stats IDs and {templates} exact use-action templates.")


if __name__ == "__main__":
    main()
