import unittest

if __package__:
    from .item_effect_terms import format_boosts, unsupported_boosts
else:
    from item_effect_terms import format_boosts, unsupported_boosts


class ItemEffectTermsTests(unittest.TestCase):
    def test_installed_ring_of_protection_has_both_bonuses(self):
        raw = "AC(1);RollBonus(SavingThrow,1)"
        self.assertEqual(format_boosts(raw), [
            {"title": "+1 Armour Class"},
            {"title": "+1 to all saving throws"},
        ])
        self.assertEqual(unsupported_boosts(raw), [])

    def test_direct_bonuses_keep_their_exact_targets(self):
        raw = "RollBonus(SavingThrow, 1, Intelligence);Skill(SleightOfHand, 1);RollBonus(Attack, 1)"
        self.assertEqual(format_boosts(raw), [
            {"title": "+1 to Intelligence saving throws"},
            {"title": "+1 to Sleight of Hand checks"},
            {"title": "+1 to attack rolls"},
        ])

    def test_known_advantage_conditions_are_visible(self):
        raw = ("IF(IsSpell()):Advantage(AllSavingThrows);AC(2);"
               "IF(not HasPassive('MediumArmorMaster', context.Source)):Disadvantage(Skill,Stealth)")
        self.assertEqual(format_boosts(raw), [
            {"title": "Advantage on all saving throws against spells"},
            {"title": "+2 Armour Class"},
            {"title": "Disadvantage on Stealth checks unless you have Medium Armour Master"},
        ])
        self.assertEqual(unsupported_boosts(raw), [])

    def test_unknown_guards_and_contexts_keep_only_source_coverage(self):
        opaque = [
            "IF(HasStatus('FOO;BAR', context.Source)):AC(1)",
            "IF(Tagged('PLAYABLE',context.Source)):UnlockSpell(Target_MAG_FlamingFist_ScoutRing_Invisibility)",
            "RollBonus(SavingThrow, 1, UnknownAbility)",
            "Advantage(AttackTarget)",
            "RollBonus(SavingThrow, SpellCastingAbilityModifier)",
            "AbilityOverrideMinimum(Constitution, 23, true)",
        ]
        raw = ";".join([opaque[0], "Advantage(SavingThrow, Dexterity)", *opaque[1:]])
        self.assertEqual(format_boosts(raw), [{"title": "Advantage on Dexterity saving throws"}])
        self.assertEqual(unsupported_boosts(raw), opaque)

    def test_unbalanced_input_stays_unrendered(self):
        raw = "AC(1);IF(IsSpell():Advantage(AllSavingThrows)"
        self.assertEqual(format_boosts(raw), [])
        self.assertEqual(unsupported_boosts(raw), [raw])


if __name__ == "__main__":
    unittest.main()
