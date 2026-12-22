"""A new setup must open the map from its own build and campaign."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from urllib.request import ProxyHandler, build_opener


class InstallerLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.app = app = self.root / "app" / "companion"
        app.mkdir(parents=True)
        for name in ("server.py", "live_transport.py", "asset_http.py", "inventory_metadata.py",
                     "screen_control.py", "region_preparation.py", "snapshot_freshness.py",
                     "path_support.py", "atlas/build_atlas.py"):
            (app / name).parent.mkdir(exist_ok=True)
            shutil.copyfile(Path(__file__).parent / name, app / name)
        self.manifest = app.parent / "SHA256SUMS.txt"
        self.manifest.write_text("first build", encoding="utf-8")
        self.config = self.root / "config"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CAMP_ATLAS_")}
        self.env.update(CAMP_ATLAS_DATA_DIR=str(self.root / "private"), CAMP_ATLAS_CONFIG_DIR=str(self.config))
        self.command = [sys.executable, "-B", str(app / "server.py"), "--view", "atlas",
                        "--state-file", str(self.root / "no-game" / "state.json")]

    def request(self, name, port=0, *, automatic=False, env=None, extra=()):
        receipt = self.root / f"{name}.json"
        args = [*self.command, "--port", str(port), "--ready-file", str(receipt), *extra]
        if automatic:
            args += ["--auto-port"]
        proc = self.enterContext(subprocess.Popen(args, env=self.env if env is None else env,
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
        self.addCleanup(self.stop, proc)
        return proc, receipt

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)

    def read_ready(self, proc, path):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                return json.loads(path.read_bytes())
            except (OSError, ValueError):
                if proc.poll() is not None:
                    self.fail(f"{proc.returncode}: {proc.stderr.read().decode(errors='replace')}")
                time.sleep(.025)
        self.fail(f"No ready receipt at {path}")

    @staticmethod
    def read_identity(receipt):
        origin = f"http://127.0.0.1:{receipt['port']}"
        with build_opener(ProxyHandler({})).open(origin + "/api/identity", timeout=4) as response:
            return json.load(response)

    def test_automatic_reuses_one_fallback_until_it_stops(self):
        old, path = self.request("old")
        old_receipt = self.read_ready(old, path)
        preferred = old_receipt["port"]
        old_identity = self.read_identity(old_receipt)

        self.manifest.write_text("upgraded build", encoding="utf-8")
        self.env["CAMP_ATLAS_DATA_DIR"] = str(self.root / "prepared-cache")
        strict, path = self.request("strict", preferred)
        self.assertNotEqual(strict.wait(timeout=8), 0)
        self.assertFalse(path.exists())

        launches = [self.request(f"auto-{i}", preferred, automatic=True) for i in range(5)]
        receipts = [self.read_ready(proc, path) for proc, path in launches]
        primary = receipts[0]
        self.assertTrue(all(receipt == primary for receipt in receipts))
        self.assertNotEqual(primary["port"], preferred)
        self.assertNotEqual(primary["packageId"], old_identity["packageId"])
        self.assertNotEqual(primary["storageKey"], old_identity["storageKey"])
        self.assertEqual(self.read_identity(primary)["selectedCampaign"], primary["campaign"])
        self.assertEqual(self.read_identity(old_receipt), old_identity)
        deadline = time.monotonic() + 5
        owners = [proc for proc, _ in launches if proc.poll() is None]
        while len(owners) > 1 and time.monotonic() < deadline:
            time.sleep(.025)
            owners = [proc for proc, _ in launches if proc.poll() is None]
        self.assertEqual(len(owners), 1)
        self.assertTrue(all(proc.returncode in (0, None) for proc, _ in launches))

        self.stop(old)
        proc, path = self.request("repeat", preferred, automatic=True)
        self.assertEqual(self.read_ready(proc, path), primary)
        self.assertEqual(proc.wait(timeout=8), 0)

        hint, = (self.config / "desktop-endpoints").glob("*.json")
        with self.subTest("stale hint when fallback stops"):
            self.stop(owners[0])
            proc, path = self.request("preferred", preferred, automatic=True)
            self.assertEqual(self.read_ready(proc, path)["port"], preferred)
            self.assertEqual(json.loads(hint.read_bytes())["port"], preferred)
        with self.subTest("malformed hint while exact preferred listener runs"):
            hint.write_bytes(b'{"port":"http://not-loopback"')
            retry, path = self.request("malformed", preferred, automatic=True)
            self.assertEqual(self.read_ready(retry, path)["port"], preferred)
            self.assertEqual(retry.wait(timeout=8), 0)
            self.assertEqual(json.loads(hint.read_bytes())["port"], preferred)

    def test_unhealthy_foreign_listener_is_bypassed_with_a_deadline(self):
        class ForeignHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/api/identity":
                    try:
                        for character in b"HTTP/1.0 200 OK\r\nX-Unfinished: abcdefghijklmnop":
                            self.wfile.write(bytes([character]))
                            time.sleep(.1)
                    except OSError:
                        pass
                else:
                    self.send_response(204)
                    self.end_headers()

            def log_message(self, *_args):
                pass

        foreign = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), ForeignHandler))
        thread = Thread(target=foreign.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 4)
        self.addCleanup(foreign.shutdown)
        start = time.monotonic()
        proc, path = self.request("foreign", foreign.server_port, automatic=True)
        receipt = self.read_ready(proc, path)
        self.assertLess(time.monotonic() - start, 4)
        self.assertNotEqual(receipt["port"], foreign.server_port)
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{foreign.server_port}/", timeout=4) as resp:
            self.assertEqual(resp.status, 204)

    def test_named_launch_uses_the_verified_campaign_on_a_shared_listener(self):
        profiles = self.root / "campaigns.json"
        profiles.write_text(json.dumps({
            name: {"name": name, "file": f"{name}.json", "sessionId": name, "avatars": [name]}
            for name in ("alpha", "beta")
        }), encoding="utf-8")
        registry_args = ("--profiles", str(profiles), "--saved-file", str(self.root / "alpha.json"))
        proc, path = self.request("registry", extra=registry_args + ("--campaign", "alpha"))
        receipt = self.read_ready(proc, path)
        next_launch, path = self.request("named", receipt["port"], automatic=True,
                                         extra=registry_args + ("--campaign", "beta"))
        self.assertEqual(next_launch.wait(timeout=8), 0)
        selected = self.read_ready(next_launch, path)
        self.assertEqual(selected["storageKey"], receipt["storageKey"])
        self.assertEqual(selected["port"], receipt["port"])
        self.assertEqual(selected["campaign"], "beta")
        self.assertTrue(selected["explicitCampaign"])
        self.assertEqual(selected["url"], f"http://127.0.0.1:{receipt['port']}/?campaign=beta#atlas")

    @unittest.skipUnless(os.name == "nt", "the packaged Play entrypoint is Windows PowerShell")
    def test_play_forwards_automatic_mode_only_for_ordinary_or_managed_launch(self):
        self.config.mkdir()
        data = self.root / "private"
        (self.config / "beta-settings.json").write_text(json.dumps({
            "version": 1, "python": sys.executable, "dataDir": str(data), "assetDir": str(data / "assets"),
        }), encoding="utf-8")
        beta = self.app / "beta"
        beta.mkdir()
        runner = beta / "Run-CampAtlas.ps1"
        shutil.copyfile(Path(__file__).parent / "beta" / runner.name, runner)
        (self.app / "server.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        for switches, automatic in (([], True), (["-Port", "48743"], False),
                                    (["-Port", "48743", "-AutoPort"], True)):
            with self.subTest(switches=switches):
                result = subprocess.run([str(powershell), "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
                                         "-File", str(runner), "-Mode", "Play", "-NoOpen", *switches],
                                        cwd=self.app, env=self.env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = json.loads(result.stdout)
                self.assertEqual(args[args.index("--port") + 1], "48743")
                self.assertEqual("--auto-port" in args, automatic)

    def test_ready_file_confirms_the_bound_build_and_selected_storage(self):
        proc, path = self.request("first")
        receipt = self.read_ready(proc, path)
        port = receipt["port"]
        self.assertGreater(port, 0)
        self.assertEqual(receipt["url"], f"http://127.0.0.1:{port}/#atlas")
        identity = self.read_identity(receipt)
        self.assertEqual(identity["packageId"], receipt["packageId"])
        self.assertEqual(identity["storageKey"], receipt["storageKey"])
        proc, other = self.request("reuse", port)
        self.assertEqual(proc.wait(timeout=8), 0)
        self.assertEqual(json.loads(other.read_bytes()), receipt)
        # Ready receipts are single use. A caller-owned file must never be overwritten.
        other.write_bytes(b"keep")
        proc, _ = self.request("reuse", port)
        self.assertNotEqual(proc.wait(timeout=8), 0)
        self.assertEqual(other.read_bytes(), b"keep")
        changed_env = {**self.env, "CAMP_ATLAS_DATA_DIR": str(self.root / "other")}
        proc, wrong = self.request("wrong-storage", port, env=changed_env)
        self.assertNotEqual(proc.wait(timeout=8), 0)
        self.assertFalse(wrong.exists())
        self.manifest.write_text("upgraded build", encoding="utf-8")
        proc, wrong = self.request("wrong-build", port)
        self.assertNotEqual(proc.wait(timeout=8), 0)
        self.assertFalse(wrong.exists())


if __name__ == "__main__":
    unittest.main()
