from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

import build_assets as assets
from companion.path_support import display_path
from companion.saved.import_save import scratch_directory


class SavedPortraitTests(unittest.TestCase):
    def test_ghast_portraits_resolve_only_verified_conflicts(self):
        for scenario in ("verified copies", "unknown copy", "replaced stock", "missing stock",
                         "sole future copy", "identical future copies"):
            with self.subTest(scenario=scenario), scratch_directory() as root:
                cache = root / "cache"
                cache.mkdir()
                stock = root / "Shared.pak"
                gustav = root / "Gustav_Textures.pak"
                expansion = root / "ActTwoExpansion.pak"
                key = assets.GHAST_ICON
                actor_ids = ("deadcafe-0000-4000-8000-000000000008", "deadcafe-0000-4000-8000-000000000009")
                snapshot = root / "snapshot.json"
                snapshot.write_text(json.dumps({"party": [
                    {"id": actor_ids[0], "portraitIcon": key},
                    {"id": actor_ids[1], "portraitIcon": "Icon_Ghoul_Ghast", "portraitIconKeys": [key]},
                ]}), encoding="utf-8")
                args = SimpleNamespace(
                    data=root, mods=None, snapshot=snapshot, portraits=None, details=[], equipment_only=False,
                    module_order=None, host_paks=None, item_details=False, icon_key=[], stat_id=[], cache=cache,
                )
                files = {}
                # Put a same-path mod copy after stock. It must still be checked
                # even when the normal path lookup has overwritten the stock entry.
                candidates = (
                    (gustav, f"Mods/GustavDev/GUI/Assets/Portraits/{key}.DDS", "green"),
                    (stock, assets.GHAST_STOCK_MEMBER, "red"),
                    (expansion, assets.GHAST_STOCK_MEMBER, "blue"),
                )
                for package, member, color in candidates:
                    path = root / f"{color}.dds"
                    Image.new("RGBA", (4, 4), color).save(path)
                    files[package, member] = path
                expected_sha = sha256((root / "red.dds").read_bytes()).hexdigest()
                other_hashes = {sha256((root / f"{color}.dds").read_bytes()).hexdigest()
                                for color in ("green", "blue")}
                expected = None
                if scenario == "verified copies":
                    expected = stock, assets.GHAST_STOCK_MEMBER
                if scenario == "unknown copy":
                    Image.new("RGBA", (4, 4), "orange").save(root / "blue.dds")
                elif scenario == "replaced stock":
                    Image.new("RGBA", (4, 4), "orange").save(root / "red.dds")
                elif scenario == "missing stock":
                    del files[stock, assets.GHAST_STOCK_MEMBER]
                elif scenario == "sole future copy":
                    expected = expansion, assets.GHAST_STOCK_MEMBER
                    Image.new("RGBA", (4, 4), "orange").save(root / "blue.dds")
                    files = {expected: root / "blue.dds"}
                elif scenario == "identical future copies":
                    expected = stock, assets.GHAST_STOCK_MEMBER
                    Image.new("RGBA", (4, 4), "orange").save(root / "red.dds")
                    files = dict.fromkeys(files, root / "red.dds")
                packages = SimpleNamespace(read=lambda refs: {ref: files[ref] for ref in refs})
                with (patch.object(assets, "shipped_packages", return_value=[gustav, stock, expansion]),
                      patch.object(assets, "package_members", return_value=files),
                      patch.object(assets, "GHAST_STOCK_SHA256", expected_sha),
                      patch.object(assets, "GHAST_VARIANT_HASHES", other_hashes)):
                    assets.build(args, root, packages=packages)
                catalog = json.loads((cache / "index.json").read_bytes())
                if expected:
                    image_name = catalog["icons"][key]
                    self.assertEqual(catalog["portraits"], dict.fromkeys(actor_ids, image_name))
                    self.assertEqual(catalog["sources"][key], {
                        "package": expected[0].name, "member": expected[1],
                        "sha256": sha256(files[expected].read_bytes()).hexdigest(),
                    })
                    with Image.open(cache / image_name) as image, Image.open(files[expected]) as source:
                        self.assertEqual(image.tobytes(), source.convert("RGBA").tobytes())
                else:
                    self.assertNotIn(key, catalog["icons"])
                    self.assertEqual(catalog["portraits"], {})

    def test_exports_verified_portrait_from_long_absolute_receipt_path(self):
        actor = "deadcafe-0000-4000-8000-000000000010"
        with scratch_directory() as root:
            # The portrait receipt contains a normal absolute path, even when
            # the checkpoint needs Windows extended-length filesystem access.
            portrait = root / ("campaign-" + "a" * 80) / "portraits" / (actor + "-" + "b" * 130 + ".webp")
            portrait.parent.mkdir(parents=True)
            self.assertGreater(len(str(display_path(portrait))), 260)
            with BytesIO() as output:
                Image.new("RGB", (2, 2), "red").save(output, format="WEBP")
                data = output.getvalue()
            portrait.write_bytes(data)
            digest = sha256(data).hexdigest()
            receipt = root / "portraits.json"
            receipt.write_text(json.dumps({actor: {"path": str(display_path(portrait)), "sha256": digest}}),
                               encoding="utf-8")
            snapshot = root / "snapshot.json"
            snapshot.write_text(json.dumps({"party": [{"id": actor}]}), encoding="utf-8")
            cache = root / "cache"
            cache.mkdir()
            args = SimpleNamespace(
                divine=None, lslib=None, data=None, mods=None, snapshot=snapshot, portraits=receipt,
                details=[], equipment_only=False, module_order=None, host_paks=None, item_details=False,
                icon_key=[], stat_id=[], cache=cache,
            )
            with patch.object(assets, "shipped_packages", return_value=[]):
                assets.build(args, root)
            catalog = json.loads((cache / "index.json").read_bytes())
            self.assertEqual(catalog["portraits"][actor], digest[:24] + ".webp")
            self.assertEqual((cache / catalog["portraits"][actor]).read_bytes(), data)
            self.assertEqual(catalog["sources"]["portrait:" + actor]["sha256"], digest)


if __name__ == "__main__":
    unittest.main()
