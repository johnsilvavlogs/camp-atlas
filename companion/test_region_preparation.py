"""Regression coverage for live, region-only artwork preparation."""

from hashlib import sha256
from http.client import HTTPConnection
import json
import os
import subprocess
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion import prepare_art as art, region_preparation as regions, server
from companion.saved.import_save import scratch_directory


CITY = "CTY_Main_A"
RIVINGTON = "BGO_Main_A"
SESSION = "deadcafe-0000-4000-8000-000000000023"


def live(region=CITY):
    return {"source": "live", "snapshot": {"sessionId": SESSION, "sequence": 12, "region": region,
                                          "focusId": "first", "party": [{"id": "first", "x": 0, "z": 11}]}}


def fixture(root):
    args = SimpleNamespace(atlas_cache=root / "atlas", assets_cache=root / "assets", mods=root / "profile" / "Mods",
                           data=root / "game" / "Data", lslib=root / "tools", missing_region=CITY)
    for folder in (args.atlas_cache, args.assets_cache, args.data, args.lslib, args.mods):
        folder.mkdir(parents=True)
    for name in ("Gustav.pak", "VirtualTextures.pak"):
        (args.data / name).write_bytes(b"installed game fixture")
    art.save_json(args.assets_cache / "index.json", {"version": 1, "fixture": True})
    return args


def write_region(cache, region):
    layers = []
    for floor, _, _ in regions.MAPS[region][1]:
        data = floor.encode()
        image = f"native-{floor}-{sha256(data).hexdigest()[:12]}.webp"
        (cache / image).write_bytes(data)
        layers.append({"kind": "game-art", "floorId": floor, "image": image, "worldToPixel": [1, 0, 0, 0, -1, 64]})
    art.save_json(cache / "index.json", {"version": 1, "regions": {region: {"layers": layers}}})


def build(_divine, _data, _library, stage, levels):
    if levels != [CITY]:
        raise AssertionError(f"Unexpected areas passed to the native builder: {levels!r}")
    write_region(stage, CITY)


class RegionPreparationTests(unittest.TestCase):
    def test_only_positioned_members_of_a_fresh_native_session_supply_regions(self):
        state = live()
        frame = state["snapshot"]
        frame["party"] = [{"id": "other", "region": RIVINGTON, "x": 22, "z": 99}, *frame["party"],
                          {"id": "unsupported", "region": "Untrusted", "x": 1, "z": 1},
                          {"id": "bad-position", "region": "WLD_Main_A", "x": float("nan"), "z": 2}]
        frame["camp"] = [{"id": "reserve", "region": "SCL_Main_A", "x": 1, "z": 2}]
        self.assertEqual(regions.live_regions(state), (CITY, RIVINGTON))
        for source in ("save", "lastSeen", "waiting"):
            self.assertEqual(regions.live_regions(dict(state, source=source)), ())
        for update in ({"sessionId": "save:abc"}, {"sequence": 0}, {"sessionId": None}):
            self.assertEqual(regions.live_regions(dict(state, snapshot=dict(frame, **update))), ())
        frame["party"][1]["region"] = None
        self.assertEqual(regions.live_regions(state), (RIVINGTON,))

    def test_region_only_publication_is_shared_with_setup_and_preserves_the_other_caches(self):
        with scratch_directory() as root:
            args = fixture(root)
            atlas = args.atlas_cache
            write_region(atlas, RIVINGTON)
            previous = art.atlas_index(atlas)["regions"][RIVINGTON]
            overlay = atlas / "saved-overlays"
            overlay.mkdir()
            (overlay / "index.json").write_bytes(b"preserve prior overlay")
            original_assets = (args.assets_cache / "index.json").read_bytes()
            with (patch.object(art.native, "write_native", side_effect=build) as writer,
                  patch.object(art, "toolchain", return_value=(args.lslib / "Divine.exe", args.lslib)),
                  patch.object(art, "tool_signatures", return_value=[]),
                  patch.object(art, "prepare_assets") as prepare_assets):
                with art.assets.catalog_update(atlas):
                    self.assertEqual(art.prepare_missing_region(args), regions.BUSY)
                    self.assertFalse((atlas / regions.RETRY_FILE).exists())
                self.assertEqual(art.prepare_missing_region(args), 0)
                previous_manifest = (atlas / "index.json").read_bytes()
                self.assertEqual(art.prepare_missing_region(args), 0)
                self.assertEqual((atlas / "index.json").read_bytes(), previous_manifest)
                writer.assert_called_once()
                prepare_assets.assert_not_called()
                current = art.atlas_index(atlas)["regions"]
                self.assertEqual(current[RIVINGTON], previous)
                self.assertTrue(art.files_ready(atlas, art.map_files(current[CITY])))
                self.assertEqual((overlay / "index.json").read_bytes(), b"preserve prior overlay")
                self.assertEqual((args.assets_cache / "index.json").read_bytes(), original_assets)
                (atlas / current[CITY]["layers"][0]["image"]).unlink()
                self.assertEqual(art.prepare_missing_region(args), 0)
                self.assertEqual(writer.call_count, 2)

    def test_attempt_budget_and_backoff_survive_separate_worker_invocations(self):
        with scratch_directory() as root:
            args = fixture(root)
            now = 1_000
            with (patch.object(art, "toolchain", side_effect=ValueError("broken fixture")) as toolchain,
                  patch.object(art.time, "time") as clock):
                for delay in regions.RETRY_DELAYS:
                    clock.return_value = now
                    with self.assertRaisesRegex(ValueError, "broken fixture"):
                        art.prepare_missing_region(args)
                    self.assertEqual(art.prepare_missing_region(args), regions.BUSY)
                    now += delay
                self.assertEqual(toolchain.call_count, len(regions.RETRY_DELAYS))
                manager = regions.RegionPreparation(root, args.atlas_cache, args.assets_cache, args.data, args.lslib)
                self.assertEqual(manager.status(live(), native=True)["unavailableRegions"], [CITY])
                self.assertFalse((args.atlas_cache / "index.json").exists())

    def test_stuck_builder_releases_the_only_preparation_slot(self):
        with scratch_directory() as root:
            args = fixture(root)
            manager = regions.RegionPreparation(root, args.atlas_cache, args.assets_cache, args.data, args.lslib)
            manager._region = CITY
            with patch.object(regions.subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 900)) as run:
                manager._prepare(CITY)
            self.assertEqual(run.call_args.kwargs["timeout"], regions.CLAIM_SECONDS)
            self.assertIsNone(manager._region)
            self.assertEqual(manager.status(live(), native=True)["unavailableRegions"], [CITY])

    def test_live_status_keeps_serving_while_a_worker_holds_the_catalog_lock(self):
        with scratch_directory() as root:
            args = fixture(root)
            entered, release, finished = (threading.Event() for _ in range(3))
            managers = [regions.RegionPreparation(root, args.atlas_cache, args.assets_cache, args.data, args.lslib)
                        for _ in range(2)]
            desktop, tablet = managers

            def blocked_build(*parameters):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Live status did not finish while native artwork was being built")
                build(*parameters)

            def run(command, **kwargs):
                self.assertEqual(command[-2:], ["--missing-region", CITY])
                if hasattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS"):
                    self.assertTrue(kwargs["creationflags"] & subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                try:
                    return SimpleNamespace(returncode=art.prepare_missing_region(args))
                finally:
                    finished.set()

            with (patch.object(regions.subprocess, "run", side_effect=run) as spawn,
                  patch.object(art, "toolchain", return_value=(args.lslib / "Divine.exe", args.lslib)),
                  patch.object(art, "tool_signatures", return_value=[]),
                  patch.object(art.native, "write_native", side_effect=blocked_build)):
                self.assertEqual(desktop.status(live(), native=False), {"mapRevision": ""})
                self.assertEqual(desktop.status(live(), native=True)["preparingRegions"], [CITY])
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(desktop.status(live(), native=True)["mapRevision"], "")
                    self.assertEqual(tablet.status(live(), native=True)["preparingRegions"], [CITY])
                    spawn.assert_called_once()
                finally:
                    release.set()
                    self.assertTrue(finished.wait(5))
                ready = tablet.status(live(), native=True)
                self.assertEqual(set(ready), {"mapRevision"})
                self.assertRegex(ready["mapRevision"], r"^[0-9]+(?:-[0-9]+){4}$")
                spawn.assert_called_once()

    def test_desktop_status_uses_the_native_feed_instead_of_request_parameters(self):
        with scratch_directory() as root:
            args = fixture(root)
            trace = root / "native-fixture" / "state.json"
            trace.parent.mkdir()
            frame = dict(live()["snapshot"], schemaVersion=1)
            art.save_json(trace, frame)
            launched = threading.Event()
            with (patch.multiple(server, LIVE=trace, USER_DATA=root, ATLAS=args.atlas_cache, ASSETS=args.assets_cache),
                  patch.dict(os.environ, {"CAMP_ATLAS_GAME_DATA": str(args.data), "CAMP_ATLAS_LSLIB": str(args.lslib)}),
                  patch.object(regions.RegionPreparation, "_prepare", side_effect=lambda _: launched.set()) as worker,
                  server.DesktopListener(("127.0.0.1", 0), server.CompanionHandler) as host):
                host.default_campaign = "default"
                host.campaign_names = {"default": "Fixture"}
                host.feeds = {"default": server.Feed(trace, root / "missing-save.json")}
                listener = threading.Thread(target=host.serve_forever, kwargs={"poll_interval": 0.01})
                listener.start()
                http = HTTPConnection("127.0.0.1", host.server_port, timeout=2)
                try:
                    http.request("HEAD", "/api/status?region=WLD_Main_A")
                    response = http.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b"")
                    worker.assert_not_called()
                    http.request("GET", "/api/status?region=WLD_Main_A")
                    response = http.getresponse()
                    self.assertEqual(response.status, 200)
                    result = json.loads(response.read())
                    self.assertEqual(result["source"], "live")
                    self.assertEqual(result["preparingRegions"], [CITY])
                    self.assertTrue(launched.wait(2))
                    worker.assert_called_once_with(CITY)
                finally:
                    http.close()
                    host.shutdown()
                    listener.join(2)


if __name__ == "__main__":
    unittest.main()
