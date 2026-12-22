"""Prepare the selected Windows BG3 installation for Camp Atlas. Play never runs this importer."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET


APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP / "beta"), str(APP)]
from path_support import display_path, map_storage_key, native_path

EXPORTER = "BG3CompanionExporter.pak"
EXPORTER_UUID = "8740760b-3d14-41cb-ac9d-e39827312168"
BASE_MAPS = ("TUT_Avernus_C", "WLD_Main_A", "SCL_Main_A", "BGO_Main_A", "CTY_Main_A")


def game_data(path):
    root = Path(path).expanduser()
    for data in (root, root / "Data"):
        if (data / "Gustav.pak").is_file() and (data / "VirtualTextures.pak").is_file():
            return data.resolve()
    return None


def steam_libraries(steam):
    yield steam
    try:
        content = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return
    for path in re.findall(r'"(?:path|[0-9]+)"\s*"((?:\\.|[^"\\])*)"', content, flags=re.I):
        candidate = Path(path.replace(r"\\", "\\"))
        if candidate.is_absolute():
            yield candidate


def registry_installations():
    """Return BG3 installations and Steam library roots from both Windows registry views."""
    import winreg
    games, steam = [], []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            def entry(path):
                return winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view)
            for field in ("SteamPath", "InstallPath"):
                try:
                    with entry(r"Software\Valve\Steam") as key:
                        steam.append(Path(winreg.QueryValueEx(key, field)[0]))
                except OSError:
                    pass
            try:
                with entry(r"Software\GOG.com\Games") as key:
                    for index in range(winreg.QueryInfoKey(key)[0]):
                        try:
                            with winreg.OpenKey(key, winreg.EnumKey(key, index)) as game:
                                games.append(Path(winreg.QueryValueEx(game, "path")[0]))
                        except OSError:
                            continue
            except OSError:
                pass
    return games, steam


def find_game(explicit=None):
    if explicit:
        data = game_data(explicit)
        if data is None:
            raise ValueError("Choose the BG3 installation or its Data folder containing Gustav.pak and VirtualTextures.pak.")
        return data
    games, roots = registry_installations() if os.name == "nt" else ([], [])
    standard = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    roots.append(standard / "Steam")
    for steam in dict.fromkeys(roots):
        for library in steam_libraries(steam):
            steamapps = library / "steamapps"
            games.append(steamapps / "common/Baldurs Gate 3")
            try:
                acf = (steamapps / "appmanifest_1086940.acf").read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                continue
            match = re.search(r'"installdir"\s*"([^"]+)"', acf, re.I)
            if match and Path(match[1]).name == match[1]:
                games.append(steamapps / "common" / match[1])
    verified = list(dict.fromkeys(data for location in games if (data := game_data(location))))
    if len(verified) == 1:
        return verified[0]
    for path in verified:
        print(f"Found {path}", file=sys.stderr)
    if sys.stdin.isatty():
        return manual_game()
    raise ValueError("Choose your Baldur's Gate 3 installation or its Data folder and retry. The command-line launcher accepts -GameData.")


def manual_game():
    path = input("Enter your Baldur's Gate 3 installation folder\n").strip().strip('"')
    if not path:
        raise ValueError("No game folder was selected.")
    return find_game(path)


def write_settings(path, data):
    path = native_path(path)
    if path.is_file():
        try:
            if json.loads(path.read_text(encoding="utf-8-sig")) == data:
                return
        except (OSError, ValueError):
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
        except BaseException:
            out.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def inspect_exporter(data, profile):
    package = APP / "game" / EXPORTER
    mods = profile / "Mods"
    version = "different build" if any(mods.glob("BG3CompanionExporter*.pak")) else "missing"
    size, digest = package.stat().st_size, sha256(package.read_bytes()).digest()
    for installed in mods.glob("*.pak"):
        # Managers may rename an imported package. Only hash files of the expected size.
        if installed.stat().st_size == size and sha256(installed.read_bytes()).digest() == digest:
            version = "beta"
            break
    active = False
    try:
        tree = ET.parse(profile / "PlayerProfiles/Public/modsettings.lsx")
        active = any((attr.get("value") or "").lower() == EXPORTER_UUID
                     for attr in tree.findall(".//node[@id='ModuleShortDesc']/attribute[@id='UUID']"))
    except (OSError, ET.ParseError):
        pass
    return version, active, (data.parent / "bin/DWrite.dll").is_file()


def describe_exporter(data, profile):
    version, active, loader = inspect_exporter(data, profile)
    print(f"BG3 exporter package: {version}. Active in the Public profile: {'yes' if active else 'no'}.")
    if not loader:
        print("For live play, install Norbyte's Script Extender in the game's bin folder. See READ ME.txt.")
    if version != "beta" or not active:
        print(f"In BG3 Mod Manager, import {APP / 'game' / EXPORTER}, move BG3 Companion Exporter to Active Mods, and export your order.")
    if loader and active and version == "beta":
        print("Load the campaign and look for Live on the map to confirm the exporter is running.")


def campaign_art(private, campaign):
    if campaign is None:
        return private / "assets" / "base-game"
    fingerprint = sha256()
    for field in ("moduleOrder", "hostPaks"):
        fingerprint.update(native_path(campaign[field]).read_bytes())
        fingerprint.update(b"\0")
    return private / "assets" / campaign["campaign"] / fingerprint.hexdigest()[:16]


def live_art_inputs(profile, campaign, distinctive):
    folder = profile / "Script Extender/BG3Companion"
    try:
        state_path = folder / "state.json"
        if state_path.stat().st_size > 2 * 1024 * 1024:
            return []
        frame = json.loads(state_path.read_bytes())
        if "gameSessionId" in frame:
            matches = frame["gameSessionId"] == campaign["sessionId"]
        else:
            matches = any(row.get("id") in distinctive for row in frame.get("party", []))
        if not matches or not frame.get("sessionId"):
            return []
    except (OSError, ValueError, TypeError, AttributeError):
        return []
    found = []
    for name in ("details.json", "repertoire.json"):
        path = folder / name
        try:
            if path.stat().st_size <= 12 * 1024 * 1024 and json.loads(path.read_bytes()).get("sessionId") == frame["sessionId"]:
                found.append(path)
        except (OSError, ValueError, AttributeError):
            continue
    return found


def saved_exporter_dependency(campaign):
    if not campaign:
        return False
    host = json.loads(native_path(campaign["hostPaks"]).read_bytes())
    return any(row["uuid"].casefold() == EXPORTER_UUID for row in host["modules"])


def default_desktop_launch(settings, profile):
    data = Path(settings["dataDir"])
    named = bool(settings.get("campaign")) and not settings.get("currentGameFirst")
    if named:
        saved, profiles = settings["snapshot"], settings["profiles"]
        if not all(native_path(path).is_file() for path in (saved, profiles)):
            return None
    else:
        saved = data / "current-game/snapshot.json"
        # A custom registry's default must be selected by the regular launcher.
        if native_path(saved.with_name("campaigns.json")).is_file():
            return None
        profiles = None
    live = profile / "Script Extender/BG3Companion/state.json"
    key = map_storage_key(data, settings["assetDir"], data / "atlas", live, saved, profiles)
    return {"storageKey": key, "campaign": settings["campaign"] if named else "default", "explicitCampaign": named}


def prepare(args, *, game_activated=False):
    data = find_game(args.game_data or os.environ.get("CAMP_ATLAS_GAME_DATA"))
    private = display_path(native_path(args.data_dir).resolve())
    profile = Path(os.environ["LOCALAPPDATA"]) / "Larian Studios/Baldur's Gate 3"
    if private.is_relative_to(data.parent) or private.is_relative_to(profile):
        raise ValueError("Choose a cache folder outside the game installation and the Larian profile.")
    print(f"Game data: {data}\nPrivate companion data: {private}", flush=True)
    if not args.install_game:
        describe_exporter(data, profile)
    elif not game_activated:
        from install_game import assert_closed, install
        game_plan = install(data, profile, private / "backups" / "game-integration",
                            lslib=args.lslib, offline=args.offline, check=True)
        if game_plan["status"] == "needs-install":
            assert_closed()
    if args.check:
        print(f"Map catalog: {'present' if (private/'atlas/index.json').is_file() else 'awaiting preparation'}.")
        settings_file = native_path(args.settings)
        settings = json.loads(settings_file.read_text(encoding="utf-8-sig")) if settings_file.is_file() else {}
        ready = settings.get("assetDir") and (native_path(settings["assetDir"]) / "index.json").is_file()
        print(f"Item and interface catalog: {'present' if ready else 'awaiting preparation'}.")
        return

    env = dict(os.environ, PYTHONUTF8="1", CAMP_ATLAS_GAME_DATA=str(data), CAMP_ATLAS_DATA_DIR=str(private),
               CAMP_ATLAS_LSLIB=str(args.lslib))
    if args.dotnet_root:
        env.update(DOTNET_ROOT_X64=str(args.dotnet_root), DOTNET_ROOT=str(args.dotnet_root))
    print("Reading the local campaign…", flush=True)
    command = [sys.executable, "-B", "-Xutf8", str(APP / "saved/prepare_campaign.py"), "--game-data", str(data),
               "--divine", str(args.divine), "--library", str(args.lslib), "--output", str(private / "saved")]
    if args.save:
        command.extend(("--save", str(args.save.resolve())))
    priority = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    result = subprocess.run(command, cwd=APP.parent, env=env, stdout=subprocess.PIPE, encoding="utf-8", creationflags=priority)
    campaign = None
    if result.returncode == 0:
        campaign = json.loads(result.stdout.lstrip("\ufeff"))
    elif result.returncode == 3 and not args.save:
        print("No local save yet. You can follow the live party once the exporter is active. Run setup again after your first save for portraits and camp details.")
    else:
        raise ValueError("Campaign preparation did not finish. Check the import message above and run setup again.")

    asset_dir = campaign_art(private, campaign)
    command = [sys.executable, "-B", "-Xutf8", str(APP / "prepare_art.py"), "--data", str(data),
               "--lslib", str(args.lslib), "--assets-cache", str(asset_dir),
               "--atlas-cache", str(private / "atlas"), "--mods", str(profile / "Mods")]
    if campaign:
        slug = campaign["campaign"]
        profiles = json.loads(native_path(campaign["profiles"]).read_text(encoding="utf-8"))
        active = profiles[slug]
        others = {avatar for other, entry in profiles.items() if other != slug for avatar in entry.get("avatars", [])}
        distinctive = set(active.get("legacyAvatars", active["avatars"])) - others
        print(f"Campaign {'reused' if campaign.get('reused') else 'imported'}: {active['name']}.", flush=True)
        for key, flag in (("snapshot","--snapshot"),("moduleOrder","--module-order"),("portraits","--portraits"),
                          ("hostPaks","--host-paks"),("sourceSave","--save")):
            if campaign.get(key):
                command.extend((flag, str(campaign[key])))
        for path in live_art_inputs(profile, campaign, distinctive):
            command.extend(("--details", str(path)))
    for region in dict.fromkeys(BASE_MAPS if args.all_maps else args.region or ([] if campaign else ["TUT_Avernus_C"])):
        command.extend(("--region", region))
    print("Preparing native maps, character artwork and item descriptions. You can repeat this step after a mod or campaign change.", flush=True)
    subprocess.run(command, cwd=APP.parent, env=env, check=True, creationflags=priority)
    if args.install_game and not game_activated:
        print("Setting up the BG3 Companion Exporter and checking the active mod order…", flush=True)
        game_install = install(data, profile, private / "backups" / "game-integration",
                               lslib=args.lslib, offline=args.offline)
        print(f"Game integration: {game_install['status']}.", flush=True)
        if game_install["status"] == "installed" and saved_exporter_dependency(campaign):
            # A migrated save can explicitly require the exporter. Publish settings for the
            # installed dependencies, including the verified package, before opening a map.
            print("Refreshing the saved campaign’s exporter information…", flush=True)
            return prepare(args, game_activated=True)
    settings = {"version": 1, "dataDir": str(private), "assetDir": str(asset_dir), "gameData": str(data), "python": sys.executable,
                "lslib": str(args.lslib), "divine": str(args.divine),
                "rollForward": os.environ.get("DOTNET_ROLL_FORWARD"),
                "dotnetRoot": str(args.dotnet_root) if args.dotnet_root else None}
    if campaign:
        # A PAK load order defines item effects. Serve that order and its campaign together.
        settings.update(campaign=slug, snapshot=campaign["snapshot"], profiles=campaign["profiles"],
                        currentGameFirst=not distinctive)
        if settings["currentGameFirst"]:
            print("This party has no unique custom avatar. Open Map follows the running game. Use Open Map.cmd -SavedCampaign for this checkpoint.")
    if args.install_game:
        settings["desktopLaunch"] = default_desktop_launch(settings, profile)
    write_settings(args.settings, settings)
    if args.install_game:
        print("Camp Atlas is ready. Load your campaign in BG3 to see live positions.", flush=True)
    else:
        print("Preparation complete. Use Open Map.cmd on the game PC. For another device, use Share Screen.cmd.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("settings", "data-dir", "lslib", "divine"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--pwsh", help=argparse.SUPPRESS)
    parser.add_argument("--game-data", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--dotnet-root", type=Path)
    parser.add_argument("--region", action="append")
    parser.add_argument("--all-maps", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--install-game", action="store_true")
    parser.add_argument("--offline", action="store_true")
    try:
        prepare(parser.parse_args())
    except (KeyError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Camp Atlas setup: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
