"""Regression checks for saved campaigns sharing one local live exporter."""
from base64 import b64decode
from copy import deepcopy
from hashlib import sha256
from http.client import HTTPMessage
from io import BytesIO
from ipaddress import IPv4Network
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from server import (CompanionHandler, Feed, LIVE, campaign_feeds, map_payload, presentation_assets, public_item_effects, public_repertoire,
                    refresh_missing_icons, ui_bindings, ui_styles, valid_relations, valid_snapshot)
from tablet import COOKIE, Pairing, TabletHandler, display_member


def frame(session, members, **extra):
    return {"schemaVersion": 1, "sessionId": session, "sequence": 1,
            "party": [{"id": member} for member in members], **extra}


class CampaignFeedTests(unittest.TestCase):
    def setUp(self):
        profile = {"sessionId": "one", "avatars": ["custom-avatar"]}
        self.feed = Feed(Path("live"), Path("saved"), campaign=profile)
        self.feed.live.read = Mock(return_value=True)
        self.feed.saved.read = Mock(return_value=True)
        self.feed.saved.snapshot = frame("save:one", ["custom-avatar", "shared-origin"],
                                         savedAt="2020-01-01T00:00:00Z", camp=[{"id": "reserve"}])
        self.feed.live.stamp = 1700000000
        self.clock = patch("server.time.time", return_value=self.feed.live.stamp + 1)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_live_position_does_not_renew_a_sleeping_sheet_or_its_other_streams(self):
        avatar = "custom-avatar"
        current = self.feed.live.snapshot = frame("run", [avatar], sequence=120, sheetProtocol=1,
            powerSaving=True, refreshSequence=1, detailsProtocol=1, repertoireProtocol=1)
        actor = current["party"][0]
        epoch = self.feed.live.stamp
        before = [{"name": "Former gloves", "slot": "Hands"}]
        actor.update(sheetEpoch=epoch - 1, sheetSequence=100, equipment=before, hp=54)
        for stream in [self.feed.details, self.feed.repertoire]:
            stream.read = Mock(return_value=True)
            stream.snapshot = frame("run", [avatar], sequence=110)
            stream.snapshot["party"][0].update(sampleEpoch=epoch - 1, sampleSequence=100)
        bag = self.feed.details.snapshot["party"][0]
        bag.update(equipment=before, inventory=[{"name": "Scroll"}], statuses=[{"id": "BLESSED"}])
        book = self.feed.repertoire.snapshot["party"][0]
        book["repertoire"] = {"coverage": "complete", "groups": {}}
        for waking in (False, True):
            if waking:
                current.update(powerSaving=False, refreshSequence=115)
            info = self.feed.character(avatar)
            self.assertEqual(info["source"], "live")
            self.assertEqual(info["member"]["hp"], 54)
            self.assertTrue(info["refreshing"])
            for stream in ("equipment", "inventory", "details", "repertoire"):
                self.assertEqual(info[stream + "Source"], "sampled")
                self.assertNotEqual(info[stream + "At"], info["updatedAt"])
            self.assertEqual(info["member"]["equipment"][0]["name"], "Former gloves")
        actor.update(sheetEpoch=epoch, sheetSequence=116, equipment=[{"name": "New gloves", "slot": "Hands"}])
        info = self.feed.character(avatar)
        self.assertEqual(info["equipmentSource"], "live")
        self.assertEqual(info["member"]["equipment"][0]["name"], "New gloves")
        self.assertEqual(info["inventorySource"], "sampled")
        self.assertTrue(info["refreshing"])
        self.feed.details.snapshot.update(sequence=117)
        bag.update(sampleSequence=117, sampleEpoch=epoch, equipment=actor["equipment"])
        info = self.feed.character(avatar)
        self.assertEqual(info["inventorySource"], "live")
        self.assertEqual(info["repertoireSource"], "sampled")
        self.assertTrue(info["refreshing"])
        self.feed.repertoire.snapshot.update(sequence=119)
        book.update(sampleSequence=119, sampleEpoch=epoch)
        info = self.feed.character(avatar)
        self.assertNotIn("refreshing", info)
        self.assertEqual(info["repertoireSource"], "live")

    def test_unsampled_gear_is_distinct_from_empty_gear(self):
        actor = "custom-avatar"
        current = self.feed.live.snapshot = frame("run", [actor], sequence=35, sheetProtocol=1, refreshSequence=33)
        waiting = self.feed.character(actor)
        self.assertEqual(waiting["equipmentSource"], "pending")
        self.assertIsNone(waiting["equipmentAt"])
        self.assertTrue(waiting["refreshing"])
        current["party"][0].update(sheetSequence=34, sheetEpoch=self.feed.live.stamp)
        ready = self.feed.character(actor)
        self.assertEqual(ready["equipmentSource"], "live")
        self.assertEqual(ready["member"]["equipment"], [])
        self.assertNotIn("refreshing", ready)
        self.assertNotIn("sheetEpoch", self.feed.map_state()["snapshot"]["party"][0])

    def test_shared_origin_and_another_campaign_never_become_live(self):
        self.feed.live.snapshot = frame("run-two", ["other-avatar", "shared-origin"])
        self.assertEqual(self.feed.state()["source"], "save")
        self.feed.live.snapshot = frame("run-two", ["custom-avatar"], gameSessionId="different")
        self.assertEqual(self.feed.state()["source"], "save")
        self.feed.saved.snapshot["sessionId"] = "save:different"
        self.assertEqual(self.feed.state()["source"], "waiting")

    def test_registration_uses_exact_session_for_shared_avatars_and_rejects_ambiguous_legacy_frames(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        registry = Path(work.name) / "campaigns.json"
        registry.write_text(json.dumps({
            "one": {"name": "One", "sessionId": "one", "file": "one.json",
                    "avatars": ["origin", "custom-one"], "legacyAvatars": ["origin", "custom-one"]},
            "two": {"name": "Two", "sessionId": "two", "file": "two.json",
                    "avatars": ["origin", "custom-two", "other-origin"], "legacyAvatars": ["custom-two"]},
        }), encoding="utf-8")
        feeds, default = campaign_feeds(Path("live"), Path("one.json"), registry)
        self.assertEqual(default, "one")
        with patch.dict("os.environ", {"CAMP_ATLAS_ACTIVE_CAMPAIGN": "two"}):
            restricted, selected = campaign_feeds(Path("live"), Path("one.json"), registry)
        self.assertEqual((set(restricted), selected), ({"two"}, "two"))
        self.assertFalse(restricted["two"].matches_live(frame("legacy", ["custom-one", "custom-two"])))
        cases = (
            (frame("legacy", ["origin"]), set()),
            (frame("legacy", ["other-origin"]), set()),
            (frame("legacy", ["custom-one", "custom-two"]), set()),
            (frame("legacy", ["custom-one", "other-origin"]), {"one"}),
            (frame("legacy", ["custom-one"], gameSessionId=""), set()),
            (frame("legacy", ["custom-one"], gameSessionId="foreign-session"), set()),
            (frame("current", ["origin"], gameSessionId="two"), {"two"}),
        )
        for live, matched in cases:
            with self.subTest(live=live):
                self.assertEqual({key for key, feed in feeds.items() if feed.matches_live(live)}, matched)

    def test_unregistered_live_does_not_require_a_saved_campaign(self):
        feeds, default = campaign_feeds(Path("live"), Path("missing-save"))
        feed = feeds[default]
        feed.saved.read = Mock(return_value=False)
        feed.live.read = Mock(return_value=True)
        feed.live.stamp = self.feed.live.stamp
        feed.live.snapshot = frame("origin-run", ["origin"])
        self.assertEqual(feed.state()["source"], "live")

    def test_different_game_id_within_same_campaign_is_still_the_right_save(self):
        self.feed.saved.snapshot["campaignId"] = "new-game-id"
        self.assertEqual(self.feed.state()["source"], "save")

    def test_correct_live_then_foreign_live_preserves_last_matching_frame(self):
        live = frame("run-one", ["custom-avatar", "shared-origin"])
        self.feed.live.snapshot = live
        status = self.feed.state()
        self.assertEqual(status["source"], "live")
        self.assertEqual(status["savedCamp"]["savedAt"], "2020-01-01T00:00:00Z")
        self.assertEqual(status["savedCamp"]["members"], [{"id": "reserve"}])
        self.feed.live.snapshot = frame("run-two", ["other-avatar", "shared-origin"])
        last = self.feed.state()
        self.assertEqual(last["source"], "lastSeen")
        self.assertIs(last["snapshot"], live)

    def test_details_are_scoped_to_the_position_session_and_character(self):
        self.feed.live.snapshot = frame("run-one", ["custom-avatar"])
        self.feed.saved.snapshot["party"][0]["inventory"] = [{"id": "saved-potion", "count": 3}]
        self.feed.details.read = Mock(return_value=True)
        self.feed.details.stamp = self.feed.live.stamp
        self.feed.details.snapshot = frame("other-session", ["custom-avatar"])
        detail = self.feed.details.snapshot["party"][0]
        detail["inventory"] = [{"id": "live-potion", "count": 2, "icon": "NativePotion"}]
        self.assertIsNone(self.feed.character("other-character"))
        first = self.feed.character("custom-avatar")
        self.assertEqual(first["inventorySource"], "save")
        self.assertEqual(first["member"]["inventory"][0]["id"], "saved-potion")
        self.feed.details.snapshot["sessionId"] = "run-one"
        current = self.feed.character("custom-avatar")
        self.assertEqual(current["inventorySource"], "live")
        self.assertEqual(current["member"]["inventory"][0]["count"], 2)
        detail["sampleEpoch"] = self.feed.live.stamp - 300
        self.assertEqual(self.feed.character("custom-avatar")["inventorySource"], "sampled")
        del detail["inventory"]
        detail["inventoryAvailable"] = True
        self.assertEqual(self.feed.character("custom-avatar")["member"]["inventory"], [])

    def inventory_fixture(self):
        self.feed.live.snapshot = frame("run-one", ["custom-avatar", "shared-origin"], sequence=30)
        self.feed.details.read = Mock(return_value=True)
        self.feed.details.stamp = self.feed.live.stamp
        self.feed.details.snapshot = frame("run-one", ["custom-avatar"], sequence=25)
        detail = self.feed.details.snapshot["party"][0]
        item = {"id": "stack", "count": 3, "containerId": "pouch", "statsId": "Potion", "rarity": "Rare"}
        detail.update(sampleEpoch=self.feed.live.stamp, sampleSequence=23, inventory=[item])
        self.feed.inventory_ui.read = Mock(return_value=True)
        self.feed.inventory_ui.stamp = self.feed.live.stamp
        self.feed.inventory_ui.snapshot = frame("run-one", ["custom-avatar"], sequence=24)
        self.feed.inventory_ui.snapshot["party"][0].update(
            sampleEpoch=self.feed.live.stamp, sampleSequence=24,
            items=[{**item, "pickupOrder": 49, "weight": 0.7, "value": 12, "rarity": "Legendary",
                    "isContainer": False, "sourceFile": "private.lsv"}])
        for patcher in (patch("server.presentation_assets"), patch("server._inventory_catalog", {"items": {
                "Potion": {"itemUseType": "Potion", "inventoryTab": "Consumable", "weightKg": 0.4, "unitValueGold": 50}
        }})):
            patcher.start()
            self.addCleanup(patcher.stop)
        return item

    def test_legacy_live_inventory_uses_only_matching_instance_measurements(self):
        item = self.inventory_fixture()
        detail = self.feed.character("custom-avatar")
        output = detail["member"]["inventory"][0]
        self.assertEqual(detail["inventorySource"], "live")
        self.assertEqual(output["categories"], ["potions", "rare"])
        self.assertEqual((output["weight"], output["value"], output["pickupOrder"]), (0.7, 12, 49))
        self.assertFalse(output["isContainer"])
        self.assertEqual((output["id"], output["count"], output["containerId"]), ("stack", 3, "pouch"))
        self.assertNotIn("sourceFile", output)
        self.assertNotIn("pickupOrder", item)
        self.feed.inventory_ui.read.reset_mock()
        with patch("server.presentation_assets") as catalog:
            self.assertNotIn("inventory", self.feed.map_state()["snapshot"]["party"][0])
            catalog.assert_not_called()
        self.feed.inventory_ui.read.assert_not_called()

    def test_inventory_measurements_ignore_foreign_stale_and_changed_stacks(self):
        self.inventory_fixture()
        sample = deepcopy(self.feed.inventory_ui.snapshot)
        cases = (
            ("foreign session", lambda row, member, item: row.update(sessionId="other-run")),
            ("future envelope", lambda row, member, item: row.update(sequence=31)),
            ("foreign member", lambda row, member, item: member.update(id="shared-origin")),
            ("stale sample", lambda row, member, item: member.update(sampleEpoch=self.feed.live.stamp - 45)),
            ("future sample", lambda row, member, item: member.update(sampleSequence=25)),
            ("moved item", lambda row, member, item: item.update(containerId="different")),
            ("changed count", lambda row, member, item: item.update(count=4)),
            ("unknown count", lambda row, member, item: item.pop("count")),
            ("changed stat", lambda row, member, item: item.update(statsId="ForeignPotion")),
            ("duplicate item", lambda row, member, item: member["items"].append(dict(item, value=99))),
        )
        for title, update in cases:
            with self.subTest(title=title):
                row = deepcopy(sample)
                member = row["party"][0]
                update(row, member, member["items"][0])
                self.feed.inventory_ui.snapshot = row
                item = self.feed.character("custom-avatar")["member"]["inventory"][0]
                self.assertEqual((item["weight"], item["value"]), (1.2, 150))
                self.assertNotIn("pickupOrder", item)
        self.feed.inventory_ui.snapshot = sample
        self.feed.inventory_ui.stamp -= 45
        self.assertNotIn("pickupOrder", self.feed.character("custom-avatar")["member"]["inventory"][0])

    def test_packaged_inventory_keeps_its_own_truth(self):
        item = self.inventory_fixture()
        self.feed.details.snapshot["inventoryMetadataVersion"] = 1
        item.update(weight=0.125, value=90, pickupOrder=4, itemUseType="Arrow")
        result = self.feed.character("custom-avatar")["member"]["inventory"][0]
        self.assertEqual((result["weight"], result["value"], result["pickupOrder"]), (0.125, 90, 4))
        self.assertEqual(result["categories"], ["arrows", "rare"])
        self.feed.inventory_ui.read.assert_not_called()

    def test_item_effect_context_survives_desktop_and_phone_projection(self):
        effect = {"kind": "passive", "title": "Precision", "description": "Adds 1 to attack rolls."}
        main = dict(effect, scope="In the main hand.")
        off = dict(effect, scope="In the off hand.")
        public = public_item_effects([main, dict(main, debug="private"), off])
        self.assertEqual(public, [main, off])
        scroll = {"kind": "use", "title": "Example spell", "scope": "On use.\n\nConsumed on use.", "formula": "2d6 Fire"}
        public += public_item_effects([scroll])
        self.assertEqual(public[-1], scroll)
        member = {"id": "example", "equipment": [{"name": "Blade", "effects": public}]}
        self.assertEqual(display_member(member, inventory_metadata=True)["equipment"][0]["effects"], public)

    def test_saved_inventory_and_gear_use_exact_authored_fields_and_effects(self):
        self.feed.live.snapshot = None
        self.feed.inventory_ui.read = Mock()
        source = self.feed.saved.snapshot["party"][0]
        source["inventory"] = [{"id": "bag", "count": 1, "statsId": "Potion", "isContainer": True},
                               {"id": "saved-stack", "count": 2, "statsId": "Potion", "templateId": "wrong-stat"},
                               {"id": "unseen-stack", "count": 1, "statsId": "GlobalItem"}]
        source["equipment"] = [
            {"id": "saved-blade", "templateId": "true-template", "statsId": "Blade",
             "effects": [{"title": "Instance blessing", "sourceFile": "private.lsv"}]},
            {"id": "another-blade", "templateId": "fallback-template", "statsId": "Blade"},
        ]
        cache = {"version": 1, "items": {
            "Potion": {"itemUseType": "Potion", "weightKg": 0.5, "unitValueGold": 4,
                       "effects": [{"title": "Shared potion effect"}]},
            "Blade": {"effects": [{"title": "Stats effect", "kind": "passive", "raw": "private record"}]},
            "GlobalItem": {"effectOnly": True, "effects": [{"title": "Effect on a newly encountered item"}]},
            "UnownedItem": {"effectOnly": True, "effects": [{"title": "Unowned effect"}]},
        }, "templates": {
            "wrong-stat": {"statsId": "NotPotion", "itemUseType": "Arrow", "weightKg": 100},
            "true-template": {"statsId": "Blade", "effects": [{"title": "Native edge", "description": "Adds light.",
                                                            "source": "private/path"}]},
            "fallback-template": {"statsId": "Blade", "effects": []},
        }}
        with (patch("server._asset_index_key", None), patch("server._asset_index", {}),
              patch("server._inventory_catalog", {}), patch("server._repertoire_name_index", {}),
              patch("server.Path.stat", return_value=SimpleNamespace(st_mtime_ns=1, st_size=1)),
              patch("server.Path.read_bytes", return_value=json.dumps(cache).encode())):
            result = self.feed.character("custom-avatar")
            public = presentation_assets()
        self.assertEqual(result["inventorySource"], "save")
        bag, stack, unseen = result["member"]["inventory"]
        self.assertEqual(bag["typeOrder"], 1)
        self.assertNotIn("weight", bag)
        self.assertEqual((stack["categories"], stack["weight"], stack["value"]), (["potions"], 1.0, 8))
        self.assertNotIn("effects", stack)
        self.assertEqual(public["items"]["Potion"]["effects"], [{"title": "Shared potion effect"}])
        self.assertEqual(unseen["effects"], [{"title": "Effect on a newly encountered item"}])
        self.assertNotIn("GlobalItem", public["items"])
        self.assertNotIn("Unowned effect", str(result))
        first, second = result["member"]["equipment"]
        self.assertEqual(first["effects"], [{"title": "Instance blessing"},
                                            {"title": "Native edge", "description": "Adds light."}])
        self.assertEqual(second["effects"], [{"title": "Stats effect", "kind": "passive"}])
        self.assertNotIn("itemUseType", public["items"]["Potion"])
        self.assertNotIn("private", str(public))
        self.feed.inventory_ui.read.assert_not_called()

    def test_paired_character_uses_inventory_fields_and_sanitized_effects(self):
        row = {"id": "tracked", "name": "Flask", "entityId": "entity", "containerId": "bag", "count": 3,
               "categories": ["potions", "rare", "private/source", {"raw": "hidden"}],
               "typeOrder": 4, "pickupOrder": 12, "value": 10, "weight": 0.25, "isContainer": False,
               "effects": [{"title": "Restoration", "description": "Heals.", "kind": "spell",
                            "statBlob": "private effect"}], "sourceFile": "private.lsv"}
        member = {"id": "custom-avatar", "equipment": [row], "inventory": [row]}
        handler = TabletHandler.__new__(TabletHandler)
        handler.server = SimpleNamespace(admin=False)
        handler.path = "/api/character?id=custom-avatar"
        with patch.object(CompanionHandler, "send_json", autospec=True) as send:
            handler.send_json({"member": member, "inventorySource": "live"}, True)
        payload = send.call_args.args[1]
        output = payload["member"]["inventory"][0]
        self.assertEqual(output, payload["member"]["equipment"][0])
        self.assertEqual(output["categories"], ["potions", "rare"])
        self.assertEqual([output[key] for key in ("typeOrder", "pickupOrder", "value", "weight", "isContainer")],
                         [4, 12, 10, 0.25, False])
        self.assertEqual(output["effects"], [{"title": "Restoration", "description": "Heals.", "kind": "spell"}])
        self.assertNotIn("private", str(payload))
        self.assertNotIn("pickupOrder", display_member(member)["equipment"][0])
        self.assertNotIn("effects", display_member(member)["equipment"][0])

    def test_fast_map_feed_omits_bags_without_mutating_saved_items(self):
        self.feed.live.snapshot = None
        saved = self.feed.saved.snapshot["party"][0]
        saved["inventory"] = [{"name": "Potion", "count": 2}]
        saved["savedStatusIds"] = ["HIDDEN_ENGINE_RECORD"]
        reduced = map_payload(self.feed.state())
        self.assertNotIn("inventory", reduced["snapshot"]["party"][0])
        self.assertNotIn("savedStatusIds", reduced["snapshot"]["party"][0])
        self.assertEqual(self.feed.character("custom-avatar")["member"]["inventory"], saved["inventory"])

    def test_last_seen_retains_conditions_and_spellbook_from_matching_sample(self):
        self.feed.live.snapshot = frame("run-one", ["custom-avatar"])
        self.feed.live.stamp -= 100
        self.feed.details.read = Mock(return_value=True)
        self.feed.details.stamp = self.feed.live.stamp
        self.feed.details.snapshot = frame("run-one", ["custom-avatar"])
        self.feed.details.snapshot["party"][0].update(spells=[{"name": "Silvered Clarity"}], statuses=[{"name": "Bless"}])
        sheet = self.feed.character("custom-avatar")
        self.assertEqual((sheet["source"], sheet["detailsSource"]), ("lastSeen", "sampled"))
        self.assertEqual(sheet["member"]["spells"], [{"name": "Silvered Clarity"}])
        self.assertEqual(sheet["member"]["statuses"], [{"name": "Bless"}])

    def test_native_style_uses_local_files_and_omits_local_source_paths(self):
        texture, font = "0123456789abcdef01234567.png", "0123456789abcdef01234567.ttf"
        ui = ui_bindings({"components": {"portraitActive": {"image": texture, "source": "private/path", "slice": [12, 14, 12, 14]},
                                             "wrong": {"image": "https://example.com/texture.png"}},
                          "fonts": {"keyboardRegular": {"file": font, "source": "private/font"}}})
        css = ui_styles(ui)
        self.assertIn("--bg3-portrait-active:url('/assets/" + texture, css)
        self.assertIn("--bg3-portrait-active-slice:12 14 12 14", css)
        self.assertIn("--bg3-font-keyboard-regular:", css)
        self.assertNotIn("wrong", css)
        self.assertNotIn("private/", str(ui))

    def test_newly_seen_item_can_start_one_native_icon_lookup(self):
        self.feed.live.path = LIVE
        sheet = {"detailsSource": "live", "member": {"inventory": [{"icon": "NewPotion"}]}}
        with (patch("server._icon_worker", None), patch("server._next_icon_check", 0),
              patch("server._recent_icon_keys", {}), patch("server.Path.is_file", return_value=True),
              patch("server.presentation_assets", return_value={"icons": {"KnownPotion": "a.png"}}),
              patch("server.subprocess.Popen") as worker):
            refresh_missing_icons(self.feed, dict(sheet, detailsSource="sampled"))
            refresh_missing_icons(self.feed, {"detailsSource": "live", "member": {"equipment": [{"icon": "KnownPotion"}]}})
            worker.assert_not_called()
            refresh_missing_icons(self.feed, sheet)
            refresh_missing_icons(self.feed, sheet)
            worker.assert_called_once()

    def test_live_repertoire_icons_include_variants_once(self):
        self.feed.live.path = LIVE
        recent = {}
        sheet = {"detailsSource": "sampled", "repertoireSource": "live", "member": {
            "inventory": [{"icon": "SampledInventory"}],
            "repertoire": {"groups": {"known": [{"icon": "BookIcon", "variants": [{"icon": "VariantIcon"}]}],
                                      "actions": [{"icon": "BookIcon"}], "exchange": []}},
        }}
        with (patch("server._icon_worker", None), patch("server._next_icon_check", 0),
              patch("server._recent_icon_keys", recent), patch("server.Path.is_file", return_value=True),
              patch("server.presentation_assets", return_value={"icons": {"BookIcon": "a.png"}}),
              patch("server.subprocess.Popen") as worker):
            refresh_missing_icons(self.feed, dict(sheet, repertoireSource="sampled"))
            worker.assert_not_called()
            refresh_missing_icons(self.feed, sheet)
            refresh_missing_icons(self.feed, sheet)
            worker.assert_called_once()
            self.assertEqual(set(recent), {"VariantIcon"})

    def test_recruited_member_active_in_game_is_not_duplicated_at_camp(self):
        self.feed.live.snapshot = frame("run-one", ["custom-avatar", "reserve"])
        self.assertEqual(self.feed.state()["savedCamp"]["members"], [])
        self.assertFalse(valid_snapshot(frame("save:one", ["reserve"], camp=[{"id": "reserve"}])))

    def test_live_ownership_requires_fresh_position_session_and_active_owner(self):
        self.feed.live.snapshot = frame("run-one", ["custom-avatar", "ghast", "familiar"], sequence=15)
        self.feed.live.snapshot["party"][1]["ownerId"] = "forged"
        self.feed.saved.snapshot["party"].append({"id": "ghast", "ownerId": "shared-origin"})
        self.feed.relations.read = Mock(return_value=True)
        self.feed.relations.stamp = self.feed.live.stamp
        self.feed.relations.snapshot = {
            "schemaVersion": 1, "sessionId": "run-one", "sequence": 14, "sampleEpoch": self.feed.live.stamp,
            "relations": [{"id": "ghast", "ownerId": "custom-avatar"}, {"id": "familiar", "ownerId": "absent"}],
        }
        self.assertTrue(valid_relations(self.feed.relations.snapshot))
        self.assertTrue(valid_relations(dict(self.feed.relations.snapshot, relations={})))
        self.assertEqual(self.feed.map_state()["snapshot"]["party"], [
            {"id": "custom-avatar"}, {"id": "ghast", "ownerId": "custom-avatar"}, {"id": "familiar"},
        ])
        for field, invalid in (("sessionId", "another-run"), ("sequence", 16),
                               ("sampleEpoch", self.feed.live.stamp - 8)):
            with self.subTest(field=field):
                original = self.feed.relations.snapshot[field]
                self.feed.relations.snapshot[field] = invalid
                self.assertNotIn("ownerId", self.feed.map_state()["snapshot"]["party"][1])
                self.feed.relations.snapshot[field] = original
        self.feed.relations.stamp -= 8
        self.assertNotIn("ownerId", self.feed.map_state()["snapshot"]["party"][1])

    def test_saved_ownership_and_cycle_checks_stay_with_the_saved_roster(self):
        saved = self.feed.saved.snapshot
        saved["party"].extend([{"id": "summon", "ownerId": "custom-avatar"},
                               {"id": "loop-one", "ownerId": "loop-two"},
                               {"id": "loop-two", "ownerId": "loop-one"}])
        saved["camp"][0]["ownerId"] = "custom-avatar"
        result = self.feed.map_state()["snapshot"]
        self.assertEqual([m["id"] for m in result["party"] if "ownerId" in m], ["summon"])
        self.assertNotIn("ownerId", result["camp"][0])
        self.feed.live.snapshot = frame("run-one", ["custom-avatar", "summon"])
        self.feed.live.snapshot["party"][1]["ownerId"] = "custom-avatar"
        self.feed.live.stamp -= 10
        state = self.feed.map_state()
        self.assertEqual(state["source"], "lastSeen")
        self.assertNotIn("ownerId", state["snapshot"]["party"][1])

    def test_last_seen_keeps_valid_groups_without_calling_them_live_or_using_them_for_a_save(self):
        actor = "custom-avatar"
        # The game can stop while the last spellbook is still within the detail freshness window.
        self.feed.live.stamp -= 10
        stamp = self.feed.live.stamp
        self.feed.live.snapshot = frame("run-one", [actor], sequence=120, repertoireProtocol=1)
        book = self.feed.repertoire
        book.read = Mock(return_value=True)
        book.snapshot = frame("run-one", [actor], sequence=119)
        row = book.snapshot["party"][0]
        row.update(sampleEpoch=stamp - 1, sampleSequence=118,
                   repertoire={"coverage": "complete", "groups": {"known": [{"id": "hex", "name": "Hex"}],
                               "exchange": [{"id": "misty", "name": "Misty Step"}]}})

        # Map polling must stay small even with a large cached spellbook.
        self.assertEqual(self.feed.map_state()["source"], "lastSeen")
        book.read.assert_not_called()
        sheet = self.feed.character(actor)
        self.assertEqual((sheet["source"], sheet.get("repertoireSource")), ("lastSeen", "sampled"))
        self.assertEqual(sheet["repertoireAt"], "2023-11-14T22:13:09+00:00")
        groups = sheet["member"]["repertoire"]["groups"]
        self.assertEqual(groups["known"][0]["name"], "Hex")
        self.assertEqual(groups["exchange"][0]["name"], "Misty Step")

        for target, key, invalid in ((book.snapshot, "sessionId", "another-game"),
                                     (book.snapshot, "sequence", 121), (row, "id", "another-actor"),
                                     (row, "sampleSequence", 120), (row, "sampleEpoch", stamp + 100)):
            with self.subTest(key=key):
                with patch.dict(target, {key: invalid}):
                    self.assertNotIn("repertoire", self.feed.character(actor)["member"])
        book.read.reset_mock()
        self.assertEqual(self.feed.character("reserve")["source"], "save")
        self.feed.saved.snapshot["savedAt"] = "2023-11-14T22:13:19Z"
        self.assertEqual(self.feed.character(actor)["source"], "save")
        book.read.assert_not_called()

    def test_repertoire_only_appears_on_the_selected_live_character(self):
        self.feed.live.snapshot = frame("run-one", ["custom-avatar", "shared-origin"], sequence=12)
        self.feed.live.snapshot["party"][0]["repertoire"] = {"private": "forged"}
        self.feed.repertoire.read = Mock(return_value=True)
        self.feed.repertoire.snapshot = frame("run-one", ["custom-avatar", "shared-origin"], sequence=11)
        first, other = self.feed.repertoire.snapshot["party"]
        first.update(sampleEpoch=self.feed.live.stamp, sampleSequence=10, repertoire={
            "coverage": "complete", "rawCount": 3, "notes": ["Native repertoire", {"private": "secret"}],
            "classes": [
                {"id": "class-asset", "name": "Warlock", "mode": "exchange", "exchangeLimit": 1,
                 "exchangeAtClassLevel": 18, "private": "secret"},
                {"id": "cleric-asset", "name": "Cleric", "mode": "prepare", "prepareLimit": 20},
            ],
            "groups": {"known": [
                {"id": "hex", "name": "Hex", "key": "1234abcd", "level": 1,
                 "source": "Progression", "origin": "Target_Hex",
                 "variants": [{"id": "hex-two", "name": "Hex II", "level": 2, "privateSource": "secret"}],
                 "privateSource": "secret"},
                {"id": "hex", "name": "Hex", "key": "1234abce", "level": 1, "source": "interrupt"},
            ], "actions": {}},
        })
        other.update(sampleEpoch=self.feed.live.stamp, sampleSequence=10, repertoire={
            "coverage": "partial", "groups": {"known": [{"id": "other", "name": "Other spell"}]},
        })
        self.assertNotIn("repertoire", self.feed.map_state()["snapshot"]["party"][0])

        def project_unlocked(sample):
            self.assertFalse(self.feed.lock.locked())
            return public_repertoire(sample)

        with patch("server.public_repertoire", side_effect=project_unlocked):
            sheet = self.feed.character("custom-avatar")
        self.assertEqual(sheet["repertoireSource"], "live")
        repertoire = sheet["member"]["repertoire"]
        self.assertEqual(repertoire["groups"]["actions"], [])
        self.assertEqual(repertoire["groups"]["known"][0]["variants"],
                         [{"id": "hex-two", "name": "Hex II", "level": 2}])
        self.assertEqual([row["key"] for row in repertoire["groups"]["known"]], ["1234abcd", "1234abce"])
        self.assertEqual(repertoire["groups"]["known"][1]["source"], "interrupt")
        self.assertEqual(repertoire["classes"][0]["exchangeLimit"], 1)
        self.assertEqual(repertoire["classes"][0]["exchangeAtClassLevel"], 18)
        self.assertEqual(repertoire["classes"][1]["prepareLimit"], 20)
        self.assertNotIn("secret", str(sheet))
        self.assertNotIn("Other spell", str(sheet))
        first["sampleEpoch"] -= 30
        self.assertEqual(self.feed.character("custom-avatar")["repertoireSource"], "sampled")
        self.feed.repertoire.snapshot["sessionId"] = "other-session"
        self.assertNotIn("repertoire", self.feed.character("custom-avatar")["member"])

    def test_saved_catalog_labels_require_matching_id_and_handle_and_refresh(self):
        raw = "deadcafe-0000-4000-8000-000000000021"
        different = "deadcafe-0000-4000-8000-000000000022"
        stat = "Target_Arcane_Action"
        catalog = {"version": 1, "descriptions": {
            "spells": {stat: {"name": "Native Arcane Label", "nameHandle": raw.upper(), "source": "private/path"}},
        }}
        fixture = {"coverage": "complete", "groups": {"actions": [
            {"id": stat, "name": raw + ";1", "key": "1234abcd"},
            {"id": stat, "name": different, "key": "1234abce"},
            {"id": "Mod_Shout_Other_Action", "name": raw, "key": "not-an-opaque-key"},
            {"id": stat, "name": "Current live label", "key": "1234abcf"},
        ]}}
        stamp = SimpleNamespace(st_mtime_ns=1, st_size=1)
        with (patch("server._asset_index_key", None), patch("server._asset_index", {}), patch("server._inventory_catalog", {}),
              patch("server._repertoire_name_index", {}), patch("server.Path.stat", return_value=stamp),
              patch("server.Path.read_bytes", return_value=json.dumps(catalog).encode()) as read,
              patch("server.presentation_assets", wraps=presentation_assets) as index):
            only_readable = {"coverage": "complete", "groups": {"actions": [fixture["groups"]["actions"][-1]]}}
            self.assertEqual(public_repertoire(only_readable)["groups"]["actions"][0]["name"], "Current live label")
            index.assert_not_called()
            rows = public_repertoire(fixture)["groups"]["actions"]
            self.assertEqual([row["name"] for row in rows],
                             ["Native Arcane Label", "Arcane Action", "Other Action", "Current live label"])
            self.assertNotIn("key", rows[2])
            index.assert_called_once()
            self.assertEqual(presentation_assets()["descriptions"]["spells"][stat], {"name": "Native Arcane Label"})
            catalog["descriptions"]["spells"][stat].update(name="New native label", nameHandle=different)
            stamp.st_mtime_ns += 1
            read.return_value = json.dumps(catalog).encode()
            rows = public_repertoire(fixture)["groups"]["actions"]
            self.assertEqual([row["name"] for row in rows[:2]], ["Arcane Action", "New native label"])

    def test_native_descriptions_expose_only_public_text_metadata(self):
        catalog = {"version": 1, "descriptions": {
            "statuses": {"BLESS": {"description": "Adds a bonus.", "iconKey": "BlessIcon", "source": "private/path"}},
            "spells": {"Spell": {"name": "Spell", "description": "First paragraph.\n\nSecond paragraph."}},
            "classes": {"Warlock": {"name": "Warlock", "description": "A pact caster.", "statsId": "private/id"}},
            "untrusted": {"source": {"description": "should not pass"}},
        }}
        with (patch("server._asset_index_key", None), patch("server._asset_index", {}), patch("server._inventory_catalog", {}),
              patch("server._repertoire_name_index", {}),
              patch("server.Path.stat", return_value=SimpleNamespace(st_mtime_ns=1, st_size=1)),
              patch("server.Path.read_bytes", return_value=json.dumps(catalog).encode())):
            public = presentation_assets()["descriptions"]
        self.assertEqual(public["statuses"]["BLESS"], {"description": "Adds a bonus.", "iconKey": "BlessIcon"})
        self.assertEqual(public["spells"]["Spell"]["description"], "First paragraph.\n\nSecond paragraph.")
        self.assertNotIn("private", str(public))
        self.assertNotIn("untrusted", public)


class SavedMapTests(unittest.TestCase):
    PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aFegAAAAASUVORK5CYII=")
    REGION = "BGO_Main_A"

    def setUp(self):
        self.root = Path(__file__).resolve().parent / "saved-map-fixture"
        self.folder = self.root / "saved-overlays"
        self.files = {}

        def open_fixture(path, mode):
            if path not in self.files:
                raise FileNotFoundError(path)
            return BytesIO(self.files[path])

        atlas = patch("server.ATLAS", self.root)
        clock = patch("server.time.time", return_value=1700000001)
        storage = patch("server.Path.open", new=open_fixture)
        atlas.start()
        storage.start()
        self.now = clock.start()
        self.addCleanup(atlas.stop)
        self.addCleanup(storage.stop)
        self.addCleanup(clock.stop)
        self.feed = self.make_feed("one", "arlen", "checkpoint-one")
        self.other = self.make_feed("two", "other-avatar", "checkpoint-two")
        self.pairing = Pairing(clock=lambda: 1)
        _, self.phone_token = self.pairing.connect("127.0.0.2", self.pairing.invitation)
        self.mask = self.folder / f"exploration-{sha256(self.PNG).hexdigest()[:24]}.png"
        self.files[self.mask] = self.PNG
        self.row = {
            "saveSessionId": "save:one", "campaignId": "checkpoint-one", "region": self.REGION,
            "layerId": "native-rivington", "sequence": 1, "savedAt": "2020-01-01T00:00:00Z",
            "saveLabel": "HonourMode", "fog": {"image": self.mask.name, "minX": -8, "minZ": -8, "maxX": 8, "maxZ": 8},
            "markers": [
                {"id": "raphael", "type": "quest", "label": "Raphael", "x": 1, "y": 2, "z": 3, "source": "private/marker"},
                {"id": "outside", "type": "location", "label": "Outside", "x": 100, "y": 2, "z": 3},
            ],
        }
        self.write_index()

    def make_feed(self, session, avatar, game_id):
        result = Feed(self.root / "live.json", self.root / f"{session}.json",
                      campaign={"sessionId": session, "avatars": [avatar]})
        result.live.read = Mock(return_value=True)
        result.saved.read = Mock(return_value=True)
        result.live.stamp = 1700000000
        result.saved.snapshot = frame(f"save:{session}", [avatar], campaignId=game_id,
                                      region=self.REGION, savedAt="2020-01-01T00:00:00Z", saveLabel="HonourMode")
        return result

    def write_index(self, *additional):
        self.files[self.folder / "index.json"] = json.dumps({"version": 1, "overlays": [self.row, *additional]}).encode()

    def request(self, url, *, head=False, phone=False):
        handler_type = TabletHandler if phone else CompanionHandler
        handler = handler_type.__new__(handler_type)
        handler.server = SimpleNamespace(server_port=48743, default_campaign="arlen-ash",
                                         campaign_names={"arlen-ash": "Arlen", "other": "Other"},
                                         feeds={"arlen-ash": self.feed, "other": self.other})
        handler.path = url
        handler.command = "HEAD" if head else "GET"
        handler.requestline = f"{handler.command} {url} HTTP/1.0"
        handler.request_version = "HTTP/1.0"
        handler.headers = HTTPMessage()
        handler.headers["Host"] = "127.0.0.1:48743"
        if phone:
            handler.server.authority = handler.headers["Host"]
            handler.server.admin = handler.server.secure = False
            handler.server.network = IPv4Network("127.0.0.0/8")
            handler.server.pairing = self.pairing
            handler.client_address = ("127.0.0.2", 56000)
            handler.headers["Cookie"] = f"{COOKIE}={self.phone_token}"
        handler.wfile = BytesIO()
        handler.log_request = Mock()
        handler.log_error = Mock()
        handler.serve(not head)
        headers, _, body = handler.wfile.getvalue().partition(b"\r\n\r\n")
        return int(headers.split()[1]), headers.lower(), body

    def test_live_and_save_frames_bind_current_session_and_hide_private_fields(self):
        uri = "/api/saved-map?campaign=arlen-ash"
        code, _, raw = self.request(uri)
        result = json.loads(raw)
        self.assertEqual(code, 200)
        self.assertEqual(result["overlay"]["sessionId"], "save:one")
        self.feed.live.snapshot = frame("current-run", ["arlen"], region=self.REGION)
        _, _, raw = self.request(uri)
        overlay = json.loads(raw)["overlay"]
        self.assertEqual((overlay["campaign"], overlay["sessionId"]), ("arlen-ash", "current-run"))
        self.assertEqual(overlay["markers"], [{"id": "raphael", "type": "quest", "label": "Raphael", "x": 1, "y": 2, "z": 3}])
        self.assertNotIn(b"checkpoint-one", raw)
        self.assertNotIn(self.mask.name.encode(), raw)
        self.assertNotIn("viewerVersion", json.loads(raw))
        _, _, raw = self.request("/api/status?campaign=arlen-ash")
        self.assertEqual(json.loads(raw)["savedCheckpoint"], {"sequence": 1, "savedAt": "2020-01-01T00:00:00Z"})
        self.assertEqual(json.loads(raw)["viewerVersion"], 3)
        self.assertNotIn(b'"markers"', raw)

    def test_journal_entries_are_scoped_to_quest_pins_and_checkpoint(self):
        first = {"questId": "Quest_A", "objectiveId": "Current_A", "title": "The Archive",
                 "objective": "Search the archive.", "privatePath": "private-source"}
        second = dict(first, questId="Quest_B", objectiveId="Current_B", title="A Missing Key")
        self.row["markers"][0]["journal"] = [first, second, first, {"objective": "private-source"}]
        self.row["markers"].append({"id": "archive", "type": "location", "label": "Archive",
                                    "x": 2, "y": 0, "z": 3, "journal": [first]})
        self.write_index()
        status, _, raw = self.request("/api/saved-map?campaign=arlen-ash")
        self.assertEqual(status, 200)
        quest, location = json.loads(raw)["overlay"]["markers"]
        self.assertEqual([r["title"] for r in quest["journal"]], ["The Archive", "A Missing Key"])
        self.assertNotIn("journal", location)
        self.assertNotIn(b"private-source", raw)
        self.assertIsNone(json.loads(self.request("/api/saved-map?campaign=other")[2])["overlay"])

    def test_live_status_relays_only_validated_player_fields_on_desktop_and_phone(self):
        first = "10000000-0000-4000-8000-000000000001"
        second = "10000000-0000-4000-8000-000000000002"
        groups = [{"id": actor, "activeId": actor, "members": [actor]} for actor in (first, second)]
        self.feed.live.snapshot = frame("current-run", [first, second], gameSessionId="one", region=self.REGION,
                                        focusId=second, players=[dict(groups[0], userId=42), groups[1]])
        for phone in (False, True):
            with self.subTest(phone=phone):
                code, _, raw = self.request("/api/status?campaign=arlen-ash", phone=phone)
                self.assertEqual(code, 200)
                snapshot = json.loads(raw)["snapshot"]
                self.assertEqual(snapshot["players"], groups)
                self.assertEqual(snapshot["focusId"], second)
                self.assertNotIn(b"userId", raw)

    def test_location_and_waypoint_grants_project_only_current_actors_on_desktop_and_phone(self):
        arlen = "10000000-0000-4000-8000-000000000001"
        kestrel = "10000000-0000-4000-8000-000000000002"
        inactive = "10000000-0000-4000-8000-000000000003"
        actors = [{"id": actor, "region": self.REGION, "x": 1, "y": 2, "z": 3} for actor in (arlen, kestrel)]
        self.feed.campaign["avatars"] = [arlen, kestrel]
        self.feed.saved.snapshot["party"] = [*actors, {"id": inactive, "region": self.REGION}]
        self.feed.live.snapshot = frame("current-run", [], gameSessionId="one", region=self.REGION,
                                        focusId=arlen, party=actors)
        location = {"type": "location", "x": 2, "y": 0, "z": 3, "source": "private/grant"}
        waypoint = dict(location, type="waypoint", visibility="actors")
        self.row["markers"].extend([
            dict(location, id="for-arlen", label="Arlen only", visibleTo=[inactive, arlen, arlen]),
            dict(location, id="for-kestrel", label="Kestrel only", visibleTo=[kestrel]),
            dict(location, id="for-no-active-actor", label="No active actors", visibleTo=[inactive]),
            dict(location, id="empty", label="Explicitly empty", visibleTo=[]),
            dict(location, id="shared", label="Shared legacy location"),
            dict(location, id="missing-grants", label="Incomplete actor-specific scope", visibility="actors"),
            dict(location, id="invalid-scope", label="Invalid scope", visibleTo=arlen),
            dict(location, id="invalid-entry", label="Invalid entry", visibleTo=[kestrel, "private/grant"]),
            dict(waypoint, id="WAYP_WYR_Rivington", label="Rivington", visibleTo=[inactive, arlen]),
            dict(waypoint, id="WAYP_WYR_Inactive", label="Inactive actor only", visibleTo=[inactive]),
            dict(waypoint, id="WAYP_WYR_Unscoped", label="Incomplete actor-specific scope"),
            dict(location, id="WAYP_bad", type="waypoint", label="Unverified"),
            dict(location, id="Q_B", type="quest", label="Quest restricted to Arlen", visibleTo=[arlen,inactive]),
            dict(waypoint, id="WAYP_WYR_Invalid", label="Invalid scope", visibleTo=[arlen, "private/grant"]),
        ])
        self.write_index()

        for phone in (False, True):
            with self.subTest(phone=phone):
                code, _, raw = self.request("/api/saved-map?campaign=arlen-ash", phone=phone)
                self.assertEqual(code, 200)
                overlay = json.loads(raw)["overlay"]
                expected_session = self.pairing.display_id("current-run") if phone else "current-run"
                self.assertEqual(overlay["sessionId"], expected_session)
                markers = {pin["id"]: pin for pin in overlay["markers"]}
                self.assertEqual({key: pin["visibleTo"] for key, pin in markers.items() if "visibleTo" in pin},
                                 {"for-arlen": [arlen], "for-kestrel": [kestrel], "for-no-active-actor": [], "empty": [],
                                  "Q_B": [arlen], "WAYP_WYR_Rivington": [arlen], "WAYP_WYR_Inactive": []})
                self.assertEqual(set(markers), {"raphael", "shared", "for-arlen", "for-kestrel", "for-no-active-actor", "empty",
                                                "Q_B", "WAYP_WYR_Rivington", "WAYP_WYR_Inactive"})
                self.assertEqual(markers["WAYP_WYR_Rivington"]["type"], "waypoint")
                self.assertNotIn(inactive.encode(), raw)
                self.assertNotIn(b"private/grant", raw)
                self.assertNotIn(b'"visibility"', raw)
                _, _, raw = self.request("/api/status?campaign=arlen-ash", phone=phone)
                status = json.loads(raw)["snapshot"]
                self.assertEqual(status["sessionId"], expected_session)
                self.assertEqual(status["party"], actors)

    def test_current_mask_only_for_named_campaign_and_verified_bytes(self):
        uri = "/api/saved-map-image?campaign=arlen-ash"
        code, headers, body = self.request(uri)
        self.assertEqual((code, body), (200, self.PNG))
        self.assertIn(b"content-type: image/png", headers)
        self.assertIn(b"cache-control: no-store", headers)
        self.assertIn(b"cross-origin-resource-policy: same-origin", headers)
        self.assertNotIn(b"access-control-allow-origin", headers)
        self.assertEqual(self.request(uri, head=True)[2], b"")
        self.assertEqual(self.request("/api/saved-map-image?campaign=other")[0], 404)
        self.assertEqual(self.request(uri + "&image=" + self.mask.name)[0], 404)
        self.assertEqual(self.request("/atlas/saved-overlays/" + self.mask.name)[0], 404)
        self.files[self.mask] = self.PNG + b"changed"
        self.assertEqual(self.request(uri)[0], 404)
        self.assertIsNone(json.loads(self.request("/api/saved-map?campaign=arlen-ash")[2])["overlay"])

    def test_foreign_or_older_checkpoint_rows_and_traversal_are_rejected(self):
        uri = "/api/saved-map?campaign=arlen-ash"
        for key, invalid in (
            ("saveSessionId", "save:two"), ("campaignId", "another-checkpoint"),
            ("sequence", 0), ("savedAt", "2019-01-01T00:00:00Z"), ("region", "another-region"),
        ):
            with self.subTest(key=key):
                original = self.row[key]
                self.row[key] = invalid
                self.write_index()
                self.assertIsNone(json.loads(self.request(uri)[2])["overlay"])
                self.assertEqual(self.request("/api/saved-map-image?campaign=arlen-ash")[0], 404)
                self.row[key] = original
        self.row["fog"]["image"] = "../" + self.mask.name
        self.write_index()
        self.assertIsNone(json.loads(self.request(uri)[2])["overlay"])

    def test_live_region_and_freshness_are_required_and_bad_save_has_no_checkpoint(self):
        uri = "/api/saved-map?campaign=arlen-ash"
        self.feed.live.snapshot = frame("current-run", ["arlen"], region="another-region")
        self.assertIsNone(json.loads(self.request(uri)[2])["overlay"])
        self.feed.live.snapshot["region"] = self.REGION
        self.assertIsNotNone(json.loads(self.request(uri)[2])["overlay"])
        self.now.return_value += 10
        self.assertIsNone(json.loads(self.request(uri)[2])["overlay"])
        self.assertNotIn("savedCheckpoint", json.loads(self.request("/api/status?campaign=arlen-ash")[2]))
        self.feed.last_live = None
        self.feed.live.snapshot = None
        self.feed.saved.read.return_value = False
        self.assertEqual(self.request("/api/saved-map-image?campaign=arlen-ash")[0], 404)

    def test_final_snapshot_can_use_only_the_matching_save_at_exit(self):
        saved = self.feed.saved.snapshot
        when = "2023-11-14T22:13:18Z"
        saved.update(savedAt=when, savedTimeSource="embedded", sequence=1699999998)
        self.row.update(savedAt=when, sequence=saved["sequence"])
        self.write_index()
        saved["party"][0].update(region=self.REGION, x=5.25, y=3, z=12.1, hp=81)
        member = dict(saved["party"][0])
        self.feed.live.snapshot = frame("last-run", [], gameSessionId="one", region=self.REGION, party=[member])
        self.now.return_value = 1700000200
        for phone in (True, False):
            status = json.loads(self.request("/api/status?campaign=arlen-ash", phone=phone)[2])
            self.assertEqual(status["source"], "lastSeen")
            self.assertEqual(status["savedCheckpoint"]["sequence"], saved["sequence"])
            self.assertEqual(self.request("/api/saved-map-image?campaign=arlen-ash", phone=phone)[0], 200)
        for obj, changes in [(member, {"id": "other"}), (member, {"hp": 32}), (member, {"x": 6}),
                             (member, {"region": "another area"}), (member, {"y": None}),
                             (saved, {"savedTimeSource": "filesystem"}), (saved, {"party": []}),
                             (saved, {"savedAt": "2023-11-14T22:13:02Z"})]:
            with self.subTest(changes=changes), patch.dict(obj, changes):
                self.assertNotIn("savedCheckpoint", self.feed.state())
        self.feed.live.read.return_value = False
        self.assertNotIn("savedCheckpoint", self.feed.state())

    def test_split_checkpoint_uses_only_fresh_active_regions(self):
        overlay_uri = "/api/saved-map?campaign=arlen-ash"
        status_uri = "/api/status?campaign=arlen-ash"
        image_uri = "/api/saved-map-image?campaign=arlen-ash"
        outside = "CTY_Main_A"
        self.feed.saved.snapshot["party"].append({"id": "split", "region": self.REGION})
        self.feed.saved.snapshot["camp"] = [{"id": "reserve", "region": self.REGION}]

        cases = (
            (outside, 1, "one", False), (self.REGION, 1, "one", True), (self.REGION, 10, "one", False),
            (self.REGION, 1, "one", True), (outside, 1, "one", False), (self.REGION, -1, "one", False),
            (self.REGION, 1, "two", False), (self.REGION, 1, "one", True),
        )
        for sequence, (region, age, campaign, available) in enumerate(cases, 1):
            with self.subTest(sequence=sequence, region=region, age=age, campaign=campaign):
                self.now.return_value += 15
                self.feed.live.stamp = self.now.return_value - age
                snapshot = frame("current-run", ["arlen", "split", "unknown"], region=outside,
                                 focusId="arlen", sequence=sequence, gameSessionId=campaign)
                snapshot["party"][0].update(region=outside, subregion="City", x=100, y=5, z=100)
                snapshot["party"][1].update(region=region, subregion="Split area", x=1, y=2, z=3)
                self.feed.live.snapshot = snapshot
                fresh = age == 1 and campaign == "one"
                for phone in (False, True):
                    _, _, raw = self.request(status_uri, phone=phone)
                    status = json.loads(raw)
                    visible = status["snapshot"]
                    identifier = self.pairing.display_id("current-run") if phone else "current-run"
                    self.assertEqual(visible["sessionId"], identifier)
                    self.assertEqual(status["source"], "live" if fresh else "lastSeen")
                    if fresh:
                        self.assertEqual(visible["region"], outside)
                        self.assertEqual(visible["party"], snapshot["party"])
                    self.assertEqual("savedCheckpoint" in status, available)
                    overlay = json.loads(self.request(overlay_uri, phone=phone)[2])["overlay"]
                    mask_status, _, mask = self.request(image_uri, phone=phone)
                    if available:
                        self.assertEqual(status["savedCheckpoint"], {"sequence": 1, "savedAt": self.row["savedAt"]})
                        self.assertEqual((overlay["sessionId"], overlay["region"], overlay["layerId"], overlay["sequence"]),
                                         (identifier, self.REGION, self.row["layerId"], self.row["sequence"]))
                        self.assertEqual((mask_status, mask), (200, self.PNG))
                    else:
                        self.assertIsNone(overlay)
                        self.assertEqual(mask_status, 404)


if __name__ == "__main__":
    unittest.main()
