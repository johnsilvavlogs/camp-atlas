import unittest

from effect_descriptions import Entry, describe_stat, formatted_description, linked_stats, stat_description
from build_descriptions import authored_range, effect_ids


class EffectDescriptionTests(unittest.TestCase):
    def test_uses_fixed_native_parameter_forms_and_preserves_terms(self):
        text = ('<LSTag Tooltip="AbilityCheck">Checks</LSTag> apply within [1].<br><br>'
                'Deals [2] damage, then restores [3].')
        self.assertEqual(formatted_description(text, "Distance(9);DealDamage(1d6,Necrotic);RegainHitPoints(1d4)"),
                         "Checks apply within 9 m.\n\nDeals 1d6 Necrotic damage, then restores 1d4 hit points.")

    def test_omits_paragraph_with_unknown_parameter(self):
        self.assertEqual(formatted_description("A fixed description.<br><br>Current value is [1].", "Owner.Level"),
                         "A fixed description.")
        self.assertIsNone(formatted_description("Current value is [1].", "Owner.Level"))
        self.assertEqual(formatted_description("A fixed description. Current value is [1]. It then ends.",
                                               "Owner.Level"), "A fixed description.")

    def test_formats_authored_ranges_and_keeps_proficiency_symbolic(self):
        self.assertEqual(authored_range(["3d4", "1d4", "2d4", "1d4"]), "1d4–3d4")
        self.assertEqual(authored_range(["10", "2", "10"]), "2–10")
        self.assertIsNone(authored_range(["Power()", "1d4"]))
        used = {}
        params = "DealDamage(LevelMapValue(D4Cantrip),Necrotic);ProficiencyBonus/2;GainTemporaryHitPoints(25)"
        source = {"D4Cantrip": ("1d4–3d4", "test-level-map")}
        self.assertEqual(formatted_description("Deal [1]. Gain +[2] (half Proficiency Bonus) and [3].",
                                               params, source, used),
                         "Deal 1d4–3d4 Necrotic damage. Gain half your Proficiency Bonus and 25 temporary hit points.")
        self.assertEqual(used, {"D4Cantrip": "test-level-map"})

    def test_weapon_damage_and_ability_modifier_remain_symbolic(self):
        params = "DealDamage(2d6+DexterityModifier,MainMeleeWeaponDamageType);DealDamage(MainRangedWeapon,MainRangedWeaponDamageType)"
        self.assertEqual(formatted_description("Deal [1]. Your next attack deals [2].", params),
                         "Deal (2d6 + your Dexterity modifier) damage of your main-hand melee weapon's type. "
                         "Your next attack deals your ranged weapon's damage.")

    def test_uses_explicit_inheritance_and_stops_at_unverified_override(self):
        rows = {"stat": [Entry("base", True, "SpellData", None, {"Description": "desc"}),
                         Entry("mod", True, "SpellData", "stat", {"DescriptionParams": "Distance(2)"})]}
        self.assertEqual(stat_description(rows, "stat", "SpellData"),
                         {"Description": ("desc", "base"), "DescriptionParams": ("Distance(2)", "mod"),
                          "entry": ("stat", "mod")})
        rows["stat"].append(Entry("unverified", False, "SpellData", "stat", {}))
        self.assertIsNone(stat_description(rows, "stat", "SpellData"))
        self.assertIsNone(stat_description(rows, "stat", "StatusData"))

    def test_links_keep_exact_stats_ids(self):
        body = ('&lt;LSTag Tooltip="MyPassive" Type="Passive"&gt;Passive label&lt;/LSTag&gt;'
                '<LSTag Tooltip="AbilityCheck">Checks</LSTag>')
        self.assertEqual(list(linked_stats(body)), [("passives", "MyPassive")])

    def test_repertoire_adds_observed_groups_and_variants(self):
        document = {"party": [{"repertoire": {"groups": {
            "known": [{"id": "Selected", "origin": "Origin", "variants": [{"id": "Variant"}]}],
            "exchange": [{"id": "Replacement"}, {"id": "Invisible", "visible": False}],
            "reactions": [{"id": "Interrupt", "variants": [{"id": "HigherRank"}, {"id": "Hidden", "hidden": True}]}],
            "invented-group": [{"id": "Unreported"}],
        }}}]}
        self.assertEqual(effect_ids([document])["spells"],
                         {"Selected", "Origin", "Variant", "Replacement", "Interrupt", "HigherRank"})

    def test_interrupt_and_name_only_guid_localization(self):
        name_handle = "DEADCAFE-0000-4000-8000-000000000001"
        description_handle = "deadcafe-0000-4000-8000-000000000002"
        strings = {name_handle: {1: ("Valid Label", "English")},
                   description_handle: {2: ("A native description.", "English")}}
        row = Entry("stats", True, "InterruptData", None, {"DisplayName": f"{name_handle};1"})
        entries = {"Interrupt_Test": [row]}
        matched, _ = describe_stat(entries, strings, "spells", "Interrupt_Test", {})
        self.assertEqual(matched["nameHandle"], name_handle.casefold())
        self.assertEqual(matched["name"], "Valid Label")
        self.assertNotIn("description", matched)
        row.fields["Description"] = f"{description_handle};2"
        matched, _ = describe_stat(entries, strings, "spells", "Interrupt_Test", {})
        self.assertEqual(matched["description"], "A native description.")
        self.assertEqual(matched["source"]["statType"], "InterruptData")
        self.assertIsNone(formatted_description(name_handle))


if __name__ == "__main__":
    unittest.main()
