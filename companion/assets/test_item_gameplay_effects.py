from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

import build_assets
from effect_descriptions import Entry
from item_gameplay_effects import (item_equip_effects, item_use_effects, named_resolver, read_action_templates, template_actions,
                                    use_actions)


class ItemGameplayEffectTests(unittest.TestCase):
    def test_both_root_readers_preserve_the_source_and_check_its_fingerprint(self):
        with TemporaryDirectory() as temp:
            work = Path(temp)
            raw = work / "extracted.lsf"
            tagged = b"LSOF" + (6).to_bytes(4, "little") + b"test data"
            raw.write_bytes(tagged)
            xml = work / "converted.lsx"
            key = "deadcafe-0000-4000-8000-000000000003"
            xml.write_text(f'<node id="GameObjects"><attribute id="MapKey" value="{key}"/>'
                           '<attribute id="Stats" value="Sword"/></node>', encoding="utf-8")
            ref = work / "test.pak", build_assets.LEGACY_ROOT
            packages = Mock()
            packages.read.return_value = {ref: raw}

            def convert(path):
                if path.read_bytes() != b"LSOF" + (5).to_bytes(4, "little") + b"test data":
                    raise ValueError("Unsupported compression method: 15")
                return xml

            packages.xml.side_effect = convert
            with patch.object(build_assets, "LEGACY_ROOT_SHA256", sha256(tagged).hexdigest()):
                self.assertEqual(build_assets.templates(packages, [ref])[key]["Stats"], "Sword")
                actions, unavailable = read_action_templates(packages, [ref], {ref[0]})
                self.assertEqual(actions[key]["Stats"], "Sword")
                self.assertEqual(unavailable, [])
                self.assertEqual(raw.read_bytes(), tagged)
                self.assertEqual(build_assets.root_template_source("Other.lsf", raw), raw)
                raw.write_bytes(tagged + b"changed")
                with self.assertRaisesRegex(ValueError, "Unsupported compression"):
                    build_assets.templates(packages, [ref])
                self.assertEqual(read_action_templates(packages, [ref], {ref[0]}),
                                 ({}, [f"{ref[0].name}::{ref[1]}"]))

    def test_equipment_boosts_preserve_scope_and_dedupe(self):
        fields = {"Boosts": ("AC(1);RollBonus(SavingThrow,1)", "source"),
                  "DefaultBoosts": ("AC(1);WeaponEnchantment(2)", "source")}
        effects = item_equip_effects(fields, lambda *_: None, existing_enchantment=True)
        self.assertEqual(effects, [{"title": "+1 Armour Class", "kind": "boost"},
                                   {"title": "+1 to all saving throws", "kind": "boost"}])

    def test_granted_spell_keeps_verified_equip_conditions(self):
        def find(kind, key):
            return ({"name": key, "description": "A native action."}, {})

        fields = {"BoostsOnEquipMainHand": ("IF(Tagged('PLAYABLE',context.Source)):UnlockSpell(Visible);"
                                           "IF(HasStatus('READY')):UnlockSpell(UnknownCondition)", "source")}
        [entry] = item_equip_effects(fields, find)
        self.assertEqual(entry["title"], "Visible")
        self.assertEqual(entry["description"], "A native action.")
        self.assertEqual(entry["scope"], "While equipped in the main hand.\n\nFor playable characters.")

    def test_hidden_passive_is_omitted_and_visible_passive_retains_native_text(self):
        name = "deadcafe-0000-4000-8000-000000000004"
        description = "deadcafe-0000-4000-8000-000000000005"
        fields = {"DisplayName": f"{name};1", "Description": f"{description};1"}
        rows = {"Visible": [Entry("src", True, "PassiveData", None, fields)],
                "Hidden": [Entry("src", True, "PassiveData", None, dict(fields, Properties="IsHidden"))]}
        strings = {name: {1: ("Test passive", "lang")}, description: {1: ("A known result.", "lang")}}
        resolver = named_resolver(rows, strings, {})
        [entry] = item_equip_effects({"PassivesOnEquip": ("Visible;Hidden", "source")}, resolver)
        self.assertEqual(entry, {"title": "Test passive", "kind": "passive", "scope": "While equipped.",
                                 "description": "A known result."})

    def test_template_only_reads_verified_use_action_types(self):
        xml = ET.fromstring('''<node><children><node id="OnUsePeaceActions"><children>
          <node id="Action"><attribute id="ActionType" value="7"/><children><node id="Attributes">
            <attribute id="StatsId" value="PotionStatus"/><attribute id="Consume" value="True"/>
          </node></children></node>
          <node id="Action"><attribute id="ActionType" value="33"/><children><node id="Attributes">
            <attribute id="SpellId" value="ConditionalScroll"/><attribute id="Conditions" value="Player()"/>
          </node></children></node><node id="Action"><attribute id="ActionType" value="33"/>
          <children><node id="Attributes"><attribute id="SpellId" value="LearnedSpell"/></node></children>
          </node></children></node></children></node>''')
        actions = use_actions(xml)
        self.assertEqual(actions, {"OnUsePeaceActions": [("status", "PotionStatus", True)]})

        def status(kind, key, hidden):
            self.assertTrue(hidden)
            return None, {"OnApplyFunctors": ("RegainHitPoints(2d4+2);SomethingUnsupported()", "src")}

        self.assertEqual(item_use_effects(actions, status), [{"title": "Item use", "kind": "use",
                          "description": "Restores 2d4+2 hit points.", "scope": "On use.\n\nConsumed on use."}])

    def test_aura_keeps_ally_and_combat_restrictions_and_reusability(self):
        def status(kind, key, hidden):
            fields = {"OnApplyFunctors": ("RegainHitPoints(2d4+2)", "source")}
            if key == "Potion":
                fields.update(AuraRadius=("10", "source"), AuraStatuses=(
                    "TARGET:IF(not Self() and Ally() and not Combat()):ApplyStatus(Splash)", "source"))
            return None, fields

        [effect] = item_use_effects({"OnUsePeaceActions": [("status", "Potion", False)]}, status)
        self.assertIn("Nearby allies outside combat receive the same effect.", effect["description"])
        self.assertEqual(effect["description"].count("Restores 2d4+2 hit points."), 1)
        self.assertTrue(effect["scope"].endswith("Reusable."))

        def different_status(kind, key, hidden):
            name, fields = status(kind, key, hidden)
            if key == "Splash":
                fields["OnApplyFunctors"] = ("RegainHitPoints(1d4)", "source")
            return name, fields

        [effect] = item_use_effects({"OnUsePeaceActions": [("status", "Potion", False)]}, different_status)
        self.assertIn("Nearby allies outside combat also benefit. Restores 1d4 hit points.", effect["description"])

    def test_coating_use_preserves_known_guard_and_verified_consumption(self):
        guard = "(Player(context.Source) or (not HasStatus('SG_WeaponCoating', GetActiveWeapon(context.Source))))"
        template = '''<node><children><node id="OnUsePeaceActions"><children>
          <node id="Action"><attribute id="ActionType" value="7"/><children><node id="Attributes">
            <attribute id="StatsId" value="CoatingStatus"/><attribute id="Consume" value="{consume}"/>
            <attribute id="Conditions" value="{guard}"/>
          </node></children></node>
        </children></node></children></node>'''

        def status(kind, key, hidden):
            self.assertEqual((kind, key, hidden), ("status", "CoatingStatus", True))
            return {"name": "Native coating", "description": "A native coating effect."}, {}

        for consume, note in (("True", "Consumed on use."), ("False", "Reusable.")):
            node = ET.fromstring(template.format(guard=guard, consume=consume))
            self.assertEqual(item_use_effects(use_actions(node), status), [{
                "kind": "use", "title": "Native coating", "description": "A native coating effect.",
                "scope": "On use.\n\nFor players or when the active weapon has no coating.\n\n" + note,
            }])

        unknown = ET.fromstring(template.format(guard=guard.replace("SG_WeaponCoating", "OTHER"), consume="False"))
        self.assertEqual(item_use_effects(use_actions(unknown), status), [])

    def test_template_stops_at_unverified_override(self):
        key = "deadcafe-0000-4000-8000-000000000006"
        parent = "deadcafe-0000-4000-8000-000000000007"
        roots = {key: {"trusted": True, "source": "child", "Stats": "Object", "ParentTemplateId": parent},
                 parent: {"trusted": False, "source": "old", "OnUsePeaceActions": [("spell", "One", True)]}}
        self.assertEqual(template_actions(roots, key), (None, {}, None))


if __name__ == "__main__":
    unittest.main()
