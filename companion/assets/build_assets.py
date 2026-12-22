"""Export exact BG3 GUI art referenced by a campaign snapshot."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import sys
from uuid import UUID, uuid4
from xml.etree import ElementTree as ET

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if __package__ in (None, ""):
    sys.path[:0] = [str(HERE), str(ROOT)]
from item_details import FIELDS, add_details
from companion import game_tools
from companion.path_support import native_path

DIVINE = ROOT / "tools/Packed/Tools/Divine.exe"
LIBRARY = ROOT / "tools/Packed"
DATA = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / (
    "Steam/steamapps/common/Baldurs Gate 3/Data"
)
MODS = Path(os.environ.get("LOCALAPPDATA", ".")) / "Larian Studios/Baldur's Gate 3/Mods"
BUILTIN = ("Shared", "Gustav", "GustavX", "Icons", "Game", "Gustav_Textures")
BUILTIN_MODULES = {"shared", "shareddev", "gustav", "gustavdev", "gustavx", "honour"}
ABILITIES = dict(zip(("STR", "DEX", "CON", "INT", "WIS", "CHA"),
                     ("Strength", "Dexterity", "Constitution", "Intelligence", "Wisdom", "Charisma")))
REPERTOIRE_GROUPS = ("known", "prepared", "prepare", "exchange", "actions", "bonus", "reactions", "other")
LEGACY_ROOT = "Public/AbsoluteWrath/RootTemplates/AW_merged.lsf"
LEGACY_ROOT_SHA256 = "1b9574aaf75b94003987fe802846b702833f0b45d8d38101b8aa69529965f0bf"
PORTRAIT_FOLDER = "/gui/assets/portraits/"
GHAST_ICON = "021c3422-9fa1-cf69-c239-b05c4d200b52-_(Icon_Ghoul_Ghast)"
GHAST_STOCK_MEMBER = f"Mods/SharedDev/GUI/Assets/Portraits/{GHAST_ICON}.DDS"
GHAST_STOCK_SHA256 = "3a37b27e4a66b4aff11cd44814081eb00d0c3fe82ed0b7fb6405d7fef9abc25e"
# SharedDev's Undead_Ghast template names this key. These other baked copies
# depict the same portrait with different pixel values.
GHAST_VARIANT_HASHES = {
    "70aaecf6a42a18eda093d39eb1b5a08c04fa26459b9b155c1e291f9e0d329268",  # GustavDev
    "57a736240dc676bab0ae7c8b476490ede3dde7e3d0f9652f4de83215242eed64",  # Act Two Expansion
}


def properties(node):
    return {a.get("id"): a.get("value") for a in node.findall("attribute") if "value" in a.attrib}


def uuid(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        return None


def digest(file, algorithm="sha256"):
    checksum = hashlib.new(algorithm)
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def run(args):
    result = subprocess.run(args, encoding="utf-8", errors="replace", capture_output=True)
    if result.returncode:
        raise ValueError(f"{args[0]} failed:\n{result.stdout}{result.stderr}")
    return result.stdout


def resolve_lslib(selected):
    for library in (selected, selected / "Packed", selected.parent):
        if not (library / "LSLib.dll").is_file():
            continue
        for divine in (library / "Tools/Divine.exe", library / "Divine.exe"):
            if divine.is_file():
                return divine, library
    raise ValueError("Select the extracted official LSLib v1.20.4 release or its Packed directory")


class Packages:
    def __init__(self, divine, library, work, *, reuse_lists=False):
        self.divine, self.library, self.work = divine, library, work
        self._lists = {} if reuse_lists else None

    def list(self, pak, pattern=None):
        key = pak, pattern
        if self._lists is not None and key in self._lists:
            return self._lists[key]
        cmd = [self.divine, "-g", "bg3", "-a", "list-package", "-s", pak]
        if pattern:
            cmd += ["-x", pattern]
        members = [line.split("\t")[0] for line in run(cmd).splitlines() if "\t" in line]
        if self._lists is not None:
            self._lists[key] = members
        return members

    def read(self, refs):
        results, pending = {}, defaultdict(list)
        for pak, member in refs:
            file = self.work / (hashlib.sha256(f"{pak}\n{member}".encode()).hexdigest()
                                + PurePosixPath(member).suffix)
            results[pak, member] = file
            if not file.is_file():
                pending[pak].append({"member": member, "destination": str(file)})
        if pending:
            plan = self.work / "members.json"
            plan.write_text(json.dumps([{"package": str(p), "members": m} for p, m in pending.items()]),
                            encoding="utf-8")
            run(game_tools.command(self.library, "members", plan))
            for path in results.values():
                if not path.is_file():
                    raise ValueError(f"Package extractor omitted {path.name}")
        return results

    def xml(self, source):
        if source.suffix.lower() == ".lsx":
            return source
        output = source.with_suffix(".lsx")
        if not output.is_file():
            run([self.divine, "-g", "bg3", "-a", "convert-resource", "-s", source, "-d", output])
        return output


def module_order(document):
    if not document:
        return []
    doc = ET.parse(document)
    return [a for node in doc.findall(".//node[@id='ModuleShortDesc']")
            if (a := properties(node)).get("Folder") and uuid(a.get("UUID"))]


def select_mods(packages, mods_dir, requested, receipt, host_hashes, *, include_unverified=False):
    requested = [module for module in requested if module["Folder"].casefold() not in BUILTIN_MODULES]
    if not requested:
        return []
    wanted = {m["Folder"].casefold(): m for m in requested}
    paths = sorted(mods_dir.glob("*.pak"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        files = list(pool.map(lambda p: packages.list(p, "Mods/*/meta.lsx"), paths))
    candidates = defaultdict(list)
    for path, members in zip(paths, files):
        for member in members:
            folder = PurePosixPath(member).parent.name.casefold()
            if folder in wanted:
                candidates[folder].append((path, member))
    extracted = packages.read(ref for rs in candidates.values() for ref in rs)
    selected = []
    for module in requested:
        folder = module["Folder"]
        matches = []
        for ref in candidates[folder.casefold()]:
            record = ET.parse(extracted[ref]).find(".//node[@id='ModuleInfo']")
            attrs = properties(record) if record is not None else {}
            if (attrs.get("Folder") != folder or uuid(attrs.get("UUID")) != uuid(module.get("UUID"))
                    or attrs.get("Version64") != module.get("Version64")):
                continue
            matches.append(ref[0])
        verified = {}
        if host_hashes is not None:
            for path in matches:
                expected = host_hashes.get(path.name.casefold())
                if expected and digest(path) == expected:
                    verified[path] = expected
            if matches and not verified and not include_unverified:
                receipt.append({"folder": folder, "status": "host-sha-unavailable-or-different"})
                continue
            if verified:
                matches = list(verified)
        # Multiple local copies are interchangeable only if the bytes are identical.
        if len(matches) > 1 and len({digest(p) for p in matches}) == 1:
            matches = matches[:1]
        if len(matches) != 1:
            receipt.append({"folder": folder, "status": "ambiguous" if len(matches) > 1 else "not-present"})
            continue
        package = matches[0]
        if package not in selected:
            selected.append(package)
        status = "identity-version" if host_hashes is None else "host-sha-unavailable-or-different"
        evidence = {"folder": folder, "package": package.name, "uuid": uuid(module["UUID"]),
                    "version": module["Version64"], "status": "host-sha256" if verified else status}
        if verified:
            evidence["sha256"] = verified[package]
        receipt.append(evidence)
    return selected


@dataclass(frozen=True)
class Texture:
    package: Path
    member: str
    rect: tuple = ()
    atlas: str = ""
    size: tuple = ()
    atlas_package: str = ""
    sha256: str = ""

    @property
    def ref(self):
        return self.package, self.member


def texture_bank(read, packages):
    resources = {}
    for ref, file in read.items():
        if "/content/ui/" not in ref[1].lower():
            continue
        for node in ET.parse(packages.xml(file)).findall(".//region[@id='TextureBank']//node[@id='Resource']"):
            fields = properties(node)
            if uuid(fields.get("ID")) and fields.get("SourceFile"):
                resources[uuid(fields["ID"])] = fields["SourceFile"].replace("\\", "/")
    return resources


def atlas_uvs(entries, extracted, bank, wanted):
    icons = {}
    for (package, member), file in extracted.items():
        section = ET.parse(file)
        uv = section.find("./region[@id='IconUVList']")
        info = section.find("./region[@id='TextureAtlasInfo']")
        if uv is None or info is None:
            continue
        path = properties(info.find(".//node[@id='TextureAtlasPath']"))
        tokens = member.replace("\\", "/").split("/")
        local = path.get("Path", "").replace("\\", "/")
        if local and not local.lower().startswith("public/"):
            local = f"{tokens[0]}/{tokens[1]}/{local}"
        canonical = bank.get(uuid(path.get("UUID")))
        if local.lower() not in entries and canonical:
            local = canonical
        if local.lower() not in entries:
            continue
        dimensions = properties(info.find(".//node[@id='TextureAtlasTextureSize']"))
        dims = (int(dimensions["Width"]), int(dimensions["Height"]))
        for node in uv.findall(".//node[@id='IconUV']"):
            fields = properties(node)
            name = fields.get("MapKey")
            if name not in wanted:
                continue
            left, right, top, bottom = (float(fields[key]) for key in ("U1", "U2", "V1", "V2"))
            w, h = dims
            # Authored bounds lie half a pixel inside their cells to avoid visible seams.
            rect = (math.floor(left*w + 0.0001), math.floor(top*h + 0.0001),
                    math.ceil(right*w - 0.0001), math.ceil(bottom*h - 0.0001))
            if 0 <= rect[0] < rect[2] <= w and 0 <= rect[1] < rect[3] <= h:
                icons[name] = Texture(*entries[local.lower()], rect, member, dims, package.name)
    return icons


def root_template_source(member, source):
    if member != LEGACY_ROOT:
        return source
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != LEGACY_ROOT_SHA256:
        return source
    # This specific resource declares V6 but its four segments use the V5 header.
    # Give Divine a private V5 copy and keep the extracted member byte-identical.
    normalized = source.with_name(f"{source.stem}-lsf5.lsf")
    normalized.write_bytes(data[:4] + (5).to_bytes(4, "little") + data[8:])
    return normalized


def templates(packages, refs, *, localized=False):
    result = {}
    for ref, path in packages.read(refs).items():
        # Drop completed nodes so the large stock root-template files stay bounded.
        source = root_template_source(ref[1], path)
        for _, node in ET.iterparse(packages.xml(source), events=("end",)):
            if node.tag == "node" and node.attrib.get("id") == "GameObjects":
                fields = properties(node)
                key = uuid(fields.get("MapKey"))
                if key:
                    target = result.setdefault(key, {})
                    target.update({k: fields[k] for k in ("Icon", "Stats", "Type", "ParentTemplateId") if k in fields})
                    if localized:
                        package, member = ref
                        for attr in node.findall("attribute"):
                            field = attr.get("id")
                            if field in FIELDS:
                                target.setdefault("localizedText", {})[field] = (
                                    attr.get("handle"), int(attr.get("version", "0")), f"{package.name}::{member}",
                                )
                node.clear()
    return result


def root_icon(rows, key):
    visited = set()
    while key and key in rows and key not in visited:
        visited.add(key)
        icon = rows[key].get("Icon")
        if icon and icon != "CustomIconSet":
            return icon
        key = uuid(rows[key].get("ParentTemplateId"))
    return None


STAT_PATTERN = re.compile(r'^\s*(?:new entry "([^"]+)"|using "([^"]+)"|data "Icon" "([^"]*)")')


def stat_icons(extracted, ids):
    data = defaultdict(dict)
    for path in extracted.values():
        name = None
        with path.open(encoding="utf-8-sig", errors="replace") as source:
            for line in source:
                match = STAT_PATTERN.match(line)
                if not match:
                    continue
                entry, parent, icon = match.groups()
                if entry is not None:
                    name = entry
                elif name is not None:
                    data[name]["parent" if parent is not None else "icon"] = parent if parent is not None else icon
    result = {}
    for key in ids:
        visited, name = set(), key
        while name and name in data and name not in visited:
            visited.add(name)
            if data[name].get("icon"):
                result[key] = data[name]["icon"]
                break
            name = data[name].get("parent")
    return result


def direct_texture(entries, keys, folder_term, *, packages=None):
    options = defaultdict(list)
    for path, ref in entries.items():
        if folder_term not in path or not path.endswith(".dds"):
            continue
        name = PurePosixPath(ref[1]).stem
        if name in keys:
            options[name].append(ref)
    duplicates = packages.read(ref for matches in options.values() if len(matches) > 1
                               for ref in matches) if packages is not None else {}
    result = {}
    for key, matches in options.items():
        if len(matches) == 1 or (duplicates and all(ref in duplicates for ref in matches)
                                 and len({digest(duplicates[ref]) for ref in matches}) == 1):
            result[key] = Texture(*matches[0])
    return result


def ghast_texture(packages, data, matches):
    if not matches:
        return None
    stock = (data / "Shared.pak", GHAST_STOCK_MEMBER)
    hashes = {ref: digest(file) for ref, file in packages.read(matches).items()}
    variants = set(hashes.values())
    if len(variants) > 1 and not (
        hashes.get(stock) == GHAST_STOCK_SHA256 and variants <= (GHAST_VARIANT_HASHES | {GHAST_STOCK_SHA256})
    ):
        return None
    source = stock if stock in hashes else min(hashes)
    return Texture(*source, sha256=hashes[source])


def members_of(snapshot):
    for role in ("party", "camp", "members"):
        rows = snapshot.get(role, [])
        if isinstance(rows, list):
            yield from (m for m in rows if isinstance(m, dict))


def items_of(member, equipment_only):
    kinds = ("equipment",) if equipment_only else ("equipment", "inventory", "items")
    for kind in kinds:
        items = member.get(kind, [])
        if isinstance(items, list):
            yield from (m for m in items if isinstance(m, dict))


def effects_of(document):
    # Live snapshots use party members. One-shot console receipts wrap a single sheet in result.
    result = document.get("result")
    sources = [document, *members_of(document)]
    if isinstance(result, dict):
        sources.append(result)
    for source in sources:
        for kind in ("statuses", "spells"):
            entries = source.get(kind, [])
            if not isinstance(entries, list):
                continue
            for row in entries:
                if not isinstance(row, dict) or row.get("hidden") is True or row.get("visible") is False:
                    continue
                yield kind, row


def repertoire_effects(document):
    for member in (document, *members_of(document)):
        repertoire = member.get("repertoire")
        groups = repertoire.get("groups") if isinstance(repertoire, dict) else None
        if not isinstance(groups, dict):
            continue
        for group in REPERTOIRE_GROUPS:
            records = groups.get(group)
            if not isinstance(records, list):
                continue
            for row in records:
                if not isinstance(row, dict) or row.get("hidden") is True or row.get("visible") is False:
                    continue
                yield "spells", row
                variants = row.get("variants")
                if isinstance(variants, list):
                    for variant in variants:
                        if isinstance(variant, dict) and variant.get("hidden") is not True and variant.get("visible") is not False:
                            yield "spells", variant


def effect_requirements(documents):
    observed = defaultdict(set)
    missing = set()
    exact_keys = set()
    for document in documents:
        for kind, row in (*effects_of(document), *repertoire_effects(document)):
            icon = row.get("icon")
            ids = [row.get("id")]
            if kind == "spells":
                ids.append(row.get("origin"))
            if isinstance(icon, str) and icon.strip():
                exact_keys.add(icon)
                for key in ids:
                    if isinstance(key, str) and key.strip():
                        observed[key].add(icon)
            else:
                missing.update(key for key in ids if isinstance(key, str) and key.strip())
    return observed, missing - set(observed), exact_keys


def portrait_rows(path):
    if not path:
        return {}
    value = json.loads(path.read_text("utf-8-sig"))
    value = value.get("portraits", value)
    return value if isinstance(value, dict) else {}


def open_texture(file):
    try:
        return Image.open(file)
    except NotImplementedError:
        native = bytearray(file.read_bytes())
        if native[:4] != b"DDS " or native[84:88] != b"DX10" or len(native) < 148:
            raise
        dxgi, = struct.unpack_from("<I", native, 128)
        alias = {72: 71, 75: 74, 78: 77}.get(dxgi)
        if alias is None:
            raise
        # These sRGB variants have identical BC block layouts and sample bytes.
        # Pillow can decode their UNORM aliases without touching the texture data.
        struct.pack_into("<I", native, 128, alias)
        return Image.open(BytesIO(native))


def write_picture(picture, file, cache):
    output = file.with_suffix(".png")
    picture.save(output, optimize=True)
    name = f"{digest(output)[:24]}.png"
    output.replace(cache / name)
    return name


def keep_matched_portraits(previous, manifest, documents, cache):
    """Retain a captured HUD match only for the same actor, campaign, resource and verified mod bytes."""
    approved = {m["package"]: m["sha256"] for m in manifest["modules"] if m.get("status") == "host-sha256"}
    for doc in documents:
        session = doc.get("sessionId", "")
        for member in members_of(doc):
            actor = uuid(member.get("id"))
            key = "portrait:" + (actor or "")
            provenance = previous.get("sources", {}).get(key, {})
            if actor in manifest["portraits"] or provenance.get("source") != "hud-matched-native-dds":
                continue
            scope = provenance.get("saveSessionId")
            same_game = scope == session if scope else bool(doc.get("campaignId") and doc["campaignId"] == provenance.get("campaignId"))
            image = previous.get("portraits", {}).get(actor, "")
            if (not same_game or not session.startswith("save:") or provenance.get("actorId") != actor
                    or not provenance.get("packageSha256") or approved.get(provenance.get("package")) != provenance["packageSha256"]
                    or provenance.get("resourceKey") not in (member.get("portraitIconKeys") or [])
                    or not re.fullmatch(r"[0-9a-f]{24}\.png", image) or not (cache / image).is_file()):
                continue
            if digest(cache / image)[:24] == Path(image).stem:
                manifest["portraits"][actor] = image
                manifest["sources"][key] = dict(provenance, saveSessionId=session)


def host_pak_hashes(path):
    if not path:
        return None
    source = json.loads(path.read_text("utf-8-sig"))
    rows = source.get("packages") if isinstance(source, dict) else source
    if not isinstance(rows, list):
        raise ValueError("The host package receipt must contain a packages list")
    hashes = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Package receipt rows require a PAK basename and SHA-256")
        name = row.get("name") or row.get("Name") or row.get("file")
        sha = row.get("sha256") or row.get("SHA256")
        if (not isinstance(name, str) or not re.fullmatch(r"[^/\\:\x00]+\.pak", name, re.I)
                or not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", sha)):
            raise ValueError("Package receipt rows require a PAK basename and SHA-256")
        key, sha = name.casefold(), sha.lower()
        if key in hashes and hashes[key] != sha:
            raise ValueError(f"Conflicting host SHA-256 values for {name}")
        hashes[key] = sha
    return hashes


def native_icons(packages, entries, atlases, banks, keys, *, portraits=False):
    icons = atlas_uvs(entries, packages.read(atlases), texture_bank(packages.read(banks), packages), keys)
    # Use exact, registered names for controller icons when the hotbar atlas has no entry.
    for folder in ("/gui/assets/controlleruiicons/items_png/", "/gui/assets/controlleruiicons/skills_png/",
                   "/gui/assets/tooltips/itemicons/", "/gui/assets/tooltips/icons/"):
        for key, tex in direct_texture(entries, keys, folder).items():
            icons.setdefault(key, tex)
    if portraits:
        icons.update(direct_texture(entries, keys, PORTRAIT_FOLDER, packages=packages))
    return icons



def export_icons(packages, manifest, icons, cache):
    pictures = packages.read(t.ref for t in icons.values())
    rendered = {}
    for key, tex in icons.items():
        if tex not in rendered:
            file = pictures[tex.ref]
            with open_texture(file) as image:
                if tex.size and image.size != tex.size:
                    raise ValueError(f"Atlas size mismatch in {tex.member}: {image.size} != {tex.size}")
                rgba = image.convert("RGBA")
                if tex.rect:
                    rgba = rgba.crop(tex.rect)
                if rgba.getbbox() is None:
                    continue
                rendered[tex] = write_picture(rgba, file, cache)
        manifest["icons"][key] = rendered[tex]
        manifest["sources"][key] = {"package": tex.package.name, "member": tex.member}
        if tex.sha256:
            manifest["sources"][key]["sha256"] = tex.sha256
        if tex.rect:
            manifest["sources"][key].update(atlas=tex.atlas, atlasPackage=tex.atlas_package, crop=tex.rect)


def shipped_packages(data):
    base = [data / f"{name}.pak" for name in BUILTIN]
    base.extend(sorted(data.glob("Patch*_HotFix*.pak"), key=lambda path: [
        int(part) for part in re.findall(r"\d+", path.stem)
    ]))
    return base


def package_members(packages, paks):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for package, members in zip(paks, pool.map(packages.list, paks)):
            for member in members:
                yield package, member


@contextmanager
def catalog_update(cache):
    lock = (cache / ".catalog-lock").open("a+b")
    with lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError("Another Camp Atlas asset update is running") from exc

            def unlock():
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Another Camp Atlas asset update is running") from exc

            def unlock():
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        try:
            yield
        finally:
            unlock()


def build(args, work, *, packages=None):
    packages = packages if packages is not None else Packages(args.divine, args.lslib, work)
    manifest = {"version": 1, "icons": {}, "portraits": {}, "items": {}, "templates": {},
                "classIcons": {}, "abilityIcons": {}, "statIcons": {}, "sources": {}, "modules": []}
    sources = [path for path in (args.snapshot, *args.details) if path]
    documents = [json.loads(path.read_text("utf-8-sig")) for path in sources]
    members = [member for document in documents for member in members_of(document)]
    items = [i for m in members for i in items_of(m, args.equipment_only)]
    base = shipped_packages(args.data)
    paks = base + select_mods(packages, args.mods, module_order(args.module_order),
                              manifest["modules"], host_pak_hashes(args.host_paks))
    entries, atlases, banks, roots, stats, localization = {}, [], [], [], [], []
    ghast_matches = []
    ghast_filename = f"/{GHAST_ICON.lower()}.dds"
    for path, member in package_members(packages, paks):
        lower = member.lower()
        ref = (path, member)
        entries[lower] = ref
        if lower.endswith(ghast_filename) and PORTRAIT_FOLDER in lower:
            ghast_matches.append(ref)
        if re.search(r"/gui/[^/]+\.lsx$", lower):
            atlases.append(ref)
        elif "/content/ui/" in lower and lower.endswith((".lsf", ".lsx")):
            banks.append(ref)
        elif "/roottemplates/" in lower and lower.endswith((".lsf", ".lsx")):
            roots.append(ref)
        elif "/stats/generated/data/" in lower and lower.endswith(".txt") and re.search(
                r"/(?:armor|weapon|object|passive|spell_[^/]+|status_[^/]+)\.txt$", lower):
            stats.append(ref)
        elif (args.item_details and lower.endswith((".loca", ".xml"))
              and "/localization/english/" in f"/{lower}"):
            localization.append(ref)

    keys = set(args.icon_key)
    class_names, actor_sources = set(), {}
    item_ids = {i["statsId"] for i in items if i.get("statsId")}
    ids_needing_roots = bool(any((i.get("templateId") or i.get("statsId")) and not i.get("icon") for i in items)
                            or any(m.get("originTemplateId") and not m.get("portraitIcon") for m in members))
    rows = templates(packages, roots, localized=args.item_details) if ids_needing_roots or args.item_details else {}
    icon_rows = rows if ids_needing_roots else {}
    fallback = defaultdict(set)
    for key, row in icon_rows.items():
        if row.get("Stats") in item_ids and (icon := root_icon(icon_rows, key)):
            fallback[row["Stats"]].add(icon)
    for item in items:
        key, stats_id = uuid(item.get("templateId")), item.get("statsId")
        icon = item.get("icon") or root_icon(icon_rows, key)
        if key and icon:
            manifest["templates"][key] = {"iconKey": icon}
            if stats_id:
                manifest["templates"][key]["statsId"] = stats_id
        if stats_id and icon:
            fallback[stats_id].add(icon)
        if icon:
            keys.add(icon)
    for stats_id, variants in fallback.items():
        if len(variants) == 1:
            icon = next(iter(variants))
            manifest["items"][stats_id] = {"iconKey": icon}
            keys.add(icon)
    observed, missing_effects, effect_keys = effect_requirements(documents)
    keys.update(effect_keys)
    requested_stats = (set(args.stat_id) | missing_effects) - observed.keys()
    if requested_stats:
        manifest["statIcons"].update(stat_icons(packages.read(stats), requested_stats))
        keys.update(manifest["statIcons"].values())
    for stat, variants in observed.items():
        if len(variants) == 1:
            manifest["statIcons"][stat] = next(iter(variants))

    for member in members:
        key = uuid(member.get("id"))
        raw_icons = member.get("portraitIconKeys") or []
        variants = [name for name in dict.fromkeys(raw_icons + [member.get("portraitIcon")])
                    if name and name != "CustomIconSet"]
        if key and not variants and (native_root := root_icon(rows, uuid(member.get("originTemplateId")))):
            variants.append(native_root)
        if key and variants:
            actor_sources[key] = variants
            keys.update(variants)
        class_names.update(c["name"] for c in member.get("classes", []) if c.get("name"))

    icons = native_icons(packages, entries, atlases, banks, keys - {GHAST_ICON}, portraits=True)
    if GHAST_ICON in keys and (ghast := ghast_texture(packages, args.data, ghast_matches)):
        icons[GHAST_ICON] = ghast

    for ability, name in ABILITIES.items():
        path = f"public/game/gui/assets/abilityicons/{name.lower()}.dds"
        if path in entries:
            manifest["abilityIcons"][ability] = key = f"ability:{ability}"
            icons[key] = Texture(*entries[path])
    for name in class_names:
        path = f"public/game/gui/assets/classicons/{name.lower()}.dds"
        if path in entries:
            manifest["classIcons"][name] = key = f"class:{name}"
            icons[key] = Texture(*entries[path])

    export_icons(packages, manifest, icons, args.cache)
    for actor, variants in actor_sources.items():
        resolved = [key for key in variants if key in manifest["icons"]]
        if resolved:
            manifest["portraits"][actor] = manifest["icons"][resolved[0]]

    for ident, row in portrait_rows(args.portraits).items():
        actor = uuid(ident)
        if not actor or actor not in {uuid(m.get("id")) for m in members}:
            continue
        path = Path(row.get("file") or row["path"])
        if not path.is_absolute():
            path = args.portraits.parent / path
        data = native_path(path).read_bytes()
        proof = hashlib.sha256(data).hexdigest()
        if row.get("sha256") and proof != row["sha256"].lower():
            raise ValueError(f"Portrait data SHA-256 differs from its save receipt: {actor}")
        with Image.open(BytesIO(data)) as picture:
            if picture.format != "WEBP" or min(picture.size) <= 0:
                raise ValueError(f"Portrait receipt is not a native WebP: {actor}")
            picture.verify()
        name = f"{proof[:24]}.webp"
        (args.cache / name).write_bytes(data)
        manifest["portraits"][actor] = name
        manifest["sources"][f"portrait:{actor}"] = {"source": "save:CharacterCreationCustomIconComponent",
                                                    "sha256": proof}

    manifest["statIcons"] = {key: icon for key, icon in manifest["statIcons"].items()
                             if icon in manifest["icons"]}
    manifest["items"] = {key: val for key, val in manifest["items"].items()
                         if val["iconKey"] in manifest["icons"]}
    manifest["templates"] = {key: val for key, val in manifest["templates"].items()
                             if val["iconKey"] in manifest["icons"]}
    if args.item_details:
        english = (args.data / "Localization/English.pak", "Localization/English/english.loca")
        item_stats = [ref for ref in stats if PurePosixPath(ref[1]).name.lower() in
                      ("armor.txt", "weapon.txt", "object.txt")]
        add_details(manifest, rows, packages.read(item_stats), packages.read([english, *localization]), item_ids)

    index = args.cache / "index.json"
    if index.is_file():
        try:
            previous = json.loads(index.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            previous = {}
        if isinstance(previous, dict) and previous.get("version") == 1:
            keep_matched_portraits(previous, manifest, documents, args.cache)
            if isinstance(previous.get("ui"), dict):
                manifest["ui"] = previous["ui"]
    output = work / "index.json"
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    output.replace(index)
    print(f"{len(manifest['icons'])} icons; {len(manifest['portraits'])} portraits; "
          f"{len(manifest['items'])} exact stats IDs and {len(manifest['templates'])} item templates")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--mods", type=Path, default=MODS)
    parser.add_argument("--divine", type=Path, default=DIVINE)
    parser.add_argument("--lslib", type=Path, default=LIBRARY)
    parser.add_argument("--cache", type=Path, default=HERE / "cache")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--details", type=Path, action="append", default=[],
                        help="Live inventory, spell/status detail JSON, or a console probe receipt; repeatable")
    parser.add_argument("--module-order", type=Path, help="Converted meta.lsx from the same save")
    parser.add_argument("--host-paks", type=Path, help="Host JSON receipt containing PAK names and SHA-256 hashes")
    parser.add_argument("--portraits", type=Path, help="Save component portrait file receipt JSON")
    parser.add_argument("--item-details", action="store_true", help="Read native item descriptions and static stats")
    parser.add_argument("--equipment-only", action="store_true", help="Skip inventory while checking equipped items")
    parser.add_argument("--icon-key", action="append", default=[])
    parser.add_argument("--stat-id", action="append", default=[])
    args = parser.parse_args()
    for name in ("data", "mods", "divine", "lslib", "cache"):
        setattr(args, name, getattr(args, name).resolve())
    args.cache.mkdir(parents=True, exist_ok=True)
    work = args.cache / f"build-{uuid4().hex}"
    work.mkdir()
    try:
        with catalog_update(args.cache):
            build(args, work)
    finally:
        for file in work.iterdir():
            file.unlink()
        work.rmdir()


if __name__ == "__main__":
    main()
