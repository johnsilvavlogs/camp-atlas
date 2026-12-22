"""Add verified native status, spell, class, and ability descriptions to the private catalog."""

import argparse
from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re
import sys
from uuid import uuid4
from xml.etree import ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_assets import (ABILITIES, DATA, DIVINE, HERE, LIBRARY, MODS, Packages, catalog_update,
                          effects_of, host_pak_hashes, module_order, package_members, repertoire_effects,
                          select_mods, shipped_packages)
from effect_descriptions import HANDLE, NUMBER, describe_stat, find_localized, formatted_description, read_entries
from item_details import read_strings


TOOLTIP_BASE = "Public/Game/GUI/Library/Tooltips.xaml"
TOOLTIP_MOD = "bc1081b4-e2a9-ce49-8b60-6f64b7eecce4"
XAML = "{http://schemas.microsoft.com/winfx/2006/xaml/presentation}"
STATS_RESOURCE = re.compile(r"/stats/generated/data/[^/]+\.txt$", re.I)
CLASS_RESOURCE = re.compile(r"/classdescriptions/[^/]+\.(?:lsx|lsf)$", re.I)
LEVEL_RESOURCE = re.compile(r"/levelmaps/levelmapvalues\.(?:lsx|lsf)$", re.I)
ENGLISH_RESOURCE = re.compile(r"(?:^|/)localization/english/[^/]+\.(?:loca|xml)$", re.I)
SOURCE_BINDING = re.compile(r"Source\s*=\s*'([^']+)'")


def effect_ids(documents):
    requests = defaultdict(set)
    for document in documents:
        for group, row in (*effects_of(document), *repertoire_effects(document)):
            candidates = (row.get("id"), row.get("origin")) if group == "spells" else (row.get("id"),)
            requests[group].update(key for key in candidates if isinstance(key, str) and key)
    return requests


def class_references(packages, refs, trusted):
    rows = {}
    for ref, file in packages.read(refs).items():
        for node in ET.parse(packages.xml(file)).iter("node"):
            if node.get("id") != "ClassDescription":
                continue
            fields = {a.get("id"): a for a in node.findall("attribute")}
            key = fields["UUID"].get("value")
            if ref[0] not in trusted:
                rows.pop(key, None)
                continue
            if "DisplayName" in fields and "Description" in fields:
                values = [f"{fields[name].get('handle', '')};{fields[name].get('version', '1')}"
                          for name in ("DisplayName", "Description")]
                rows[key] = (*values, f"{ref[0].name}::{ref[1]}")
    return rows.values()


def ability_references(packages, ref):
    fields = defaultdict(set)
    document = ET.parse(packages.read([ref])[ref])
    for template in document.iter(XAML + "DataTemplate"):
        if template.get("DataType") != "{x:Type ls:VMAbility}":
            continue
        for trigger in template.iter(XAML + "DataTrigger"):
            if trigger.get("Binding") != "{Binding Ability}":
                continue
            for setter in trigger.findall(XAML + "Setter"):
                if setter.get("TargetName") == "Description":
                    if match := SOURCE_BINDING.search(setter.get("Value", "")):
                        fields[trigger.get("Value")].add(match[1])
    return {key: (next(iter(fields[name])), f"{ref[0].name}::{ref[1]}") for key, name in ABILITIES.items()
            if len(fields[name]) == 1}


def authored_range(values):
    if values and all(re.fullmatch(NUMBER, value) for value in values):
        values = sorted(set(values), key=Decimal)
    elif values:
        dice = [re.fullmatch(r"([1-9]\d{0,2})d([1-9]\d{0,2})", value) for value in values]
        if not all(dice) or len({match[2] for match in dice}) != 1:
            return None
        values = sorted(set(values), key=lambda value: int(value.split("d")[0]))
    return "–".join(dict.fromkeys((values[0], values[-1]))) if values else None


def level_map_ranges(packages, refs, trusted):
    ranges = {}
    for ref, file in packages.read(refs).items():
        tree = ET.parse(packages.xml(file))
        for node in tree.iter("node"):
            if node.get("id") != "LevelMapSeries":
                continue
            fields = {a.get("id"): a.get("value", "").strip() for a in node.findall("attribute")}
            if not (key := fields.get("Name")):
                continue
            values = [value for name, value in fields.items() if re.fullmatch(r"Level\d+", name)]
            if ref[0] in trusted and (value := authored_range(values)):
                ranges[key] = (value, f"{ref[0].name}::{ref[1]}")
            else:
                ranges.pop(key, None)
    return ranges


def catalog_text(strings, reference, authored):
    if found := find_localized(strings, reference):
        value, localization, handle = found
        if description := formatted_description(value):
            return {"description": description,
                    "source": {"entry": authored, "localization": localization, "handle": handle}}
    return None


def source_resources(args, work, *, packages=None):
    packages = packages if packages is not None else Packages(args.divine, args.lslib, work)
    mods = module_order(args.module_order)
    receipts = []
    host_hashes = host_pak_hashes(args.host_paks)
    mod_paths = select_mods(packages, args.mods, mods, receipts, host_hashes or {}, include_unverified=True)
    base = shipped_packages(args.data)
    trusted = {*base, *(args.mods / row["package"] for row in receipts if row["status"] == "host-sha256")}
    order = {path: index for index, path in enumerate([*base, *mod_paths])}
    refs = sorted(package_members(packages, order), key=lambda ref: (order[ref[0]], ref[1].casefold()))
    return packages, trusted, refs, receipts


def english_resources(data, refs, trusted):
    english = (data / "Localization/English.pak", "Localization/English/english.loca")
    return [english, *(ref for ref in refs if ref[0] in trusted and ENGLISH_RESOURCE.search(ref[1]))]


def add_descriptions(args, work, *, packages=None):
    documents = [json.loads(path.read_text(encoding="utf-8-sig")) for path in args.details]
    requests = effect_ids(documents)
    packages, trusted, refs, receipts = source_resources(args, work, packages=packages)
    stats = [ref for ref in refs if STATS_RESOURCE.search(ref[1])]
    class_refs = [ref for ref in refs if CLASS_RESOURCE.search(ref[1])]
    locales = english_resources(args.data, refs, trusted)
    rows = read_entries(packages.read(stats), trusted) if requests else {}
    classes = list(class_references(packages, class_refs, trusted))
    level_maps = level_map_ranges(packages, [ref for ref in refs if LEVEL_RESOURCE.search(ref[1])], trusted) if requests else {}
    tooltip = (args.data / "Game.pak", TOOLTIP_BASE)
    tooltip_mod = next((m for m in receipts if m.get("uuid") == TOOLTIP_MOD), None)
    if tooltip_mod is not None:
        ref = (args.mods / tooltip_mod["package"], f"Mods/{tooltip_mod['folder']}/GUI/Library/Lib_Keyboard.xaml")
        if ref[0] in trusted and ref in refs:
            tooltip = ref
    abilities = ability_references(packages, tooltip)

    handles = {m[1] for options in rows.values() for row in options if row.trusted
               for value in row.fields.values() if (m := HANDLE.fullmatch(value))}
    handles.update(reference.split(";", 1)[0] for label, description, _ in classes for reference in (label, description))
    handles.update(handle for handle, _ in abilities.values())
    strings = read_strings(packages.read(locales), handles)

    descriptions = {key: {} for key in ("statuses", "spells", "passives", "classes", "abilities")}
    for group, keys in requests.items():
        for key in sorted(keys):
            record, links = describe_stat(rows, strings, group, key, level_maps)
            if record is None:
                continue
            for link_group, link_id in dict.fromkeys(links):
                if link_group != "passives":
                    continue
                related, _ = describe_stat(rows, strings, link_group, link_id, level_maps)
                if related is None or not related.get("description"):
                    continue
                descriptions["passives"][link_id] = related
                if record.get("name") and record["name"] == related.get("name") and related["description"] != record["description"]:
                    record["description"] += "\n\n" + related["description"]
                    record["source"].setdefault("linkedPassives", {})[link_id] = related["source"]
            descriptions[group][key] = record
    for name, reference, authored in classes:
        label = catalog_text(strings, name, authored)
        record = catalog_text(strings, reference, authored)
        if label and record:
            descriptions["classes"][label["description"]] = record
    for key, (reference, authored) in abilities.items():
        if record := catalog_text(strings, reference, authored):
            descriptions["abilities"][key] = record

    index = args.cache / "index.json"
    catalog = json.loads(index.read_text(encoding="utf-8"))
    if catalog.get("version") != 1:
        raise ValueError("Build a compatible asset catalog before adding descriptions")
    catalog["descriptions"] = descriptions
    stage = work / index.name
    stage.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    stage.replace(index)
    return descriptions, requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", type=Path, action="append", required=True,
                        help="A trusted local detail or repertoire snapshot. Repeat to load both.")
    parser.add_argument("--module-order", type=Path, required=True)
    parser.add_argument("--host-paks", type=Path, required=True)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--mods", type=Path, default=MODS)
    parser.add_argument("--divine", type=Path, default=DIVINE)
    parser.add_argument("--lslib", type=Path, default=LIBRARY)
    parser.add_argument("--cache", type=Path, default=HERE / "cache")
    args = parser.parse_args()
    for key in ("data", "mods", "divine", "lslib", "cache"):
        setattr(args, key, getattr(args, key).resolve())
    work = args.cache / f"descriptions-{uuid4().hex}"
    work.mkdir()
    try:
        with catalog_update(args.cache):
            descriptions, requests = add_descriptions(args, work)
    finally:
        for path in work.iterdir():
            path.unlink()
        work.rmdir()
    for group, rows in descriptions.items():
        count = sum(bool(row.get("description")) for row in rows.values())
        total = f"/{len(requests[group])}" if group in requests else ""
        labels = f", {len(rows) - count} name-only" if len(rows) != count else ""
        print(f"{group}: {count}{total} descriptions{labels}")


if __name__ == "__main__":
    main()
