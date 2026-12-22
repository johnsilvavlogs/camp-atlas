from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import Mock
from xml.etree import ElementTree as ET

from item_details import mechanics, read_stats, stat_fields
from item_gameplay_effects import item_equip_effects, item_use_effects, use_actions
from item_spell_effects import half_on_save


def spell_fields(**values):
    return {name: (value, "source") for name, value in values.items()}


class ScrollEffects(unittest.TestCase):
    def test_exact_cast_from_scroll_is_read_and_learn_action_is_ignored(self):
        xml = ET.fromstring('''<node><children><node id="OnUsePeaceActions"><children>
          <node id="Action"><attribute id="ActionType" value="12"/><children><node id="Attributes">
            <attribute id="SkillID" value="Projectile_Fireball_FromScroll"/>
            <attribute id="Conditions" value="CanUseSpellScroll(&quot;Projectile_Fireball_FromScroll&quot;)"/>
            <attribute id="Consume" value="True"/>
          </node></children></node>
          <node id="Action"><attribute id="ActionType" value="33"/><children><node id="Attributes">
            <attribute id="SpellId" value="Projectile_Fireball"/>
          </node></children></node></children></node></children></node>''')
        self.assertEqual(use_actions(xml), {
            "OnUsePeaceActions": [("spell", "Projectile_Fireball_FromScroll", True)],
        })

    def test_fireball_lists_damage_once_and_half_on_a_successful_target_save(self):
        def spell(*_):
            return {"name": "Fireball", "description": "Shoot a bright flame from your fingers."}, spell_fields(
                SpellRoll="not SavingThrow(Ability.Dexterity, SourceSpellDC())",
                SpellSuccess="DealDamage(8d6,Fire,Magical)", SpellFail="DealDamage((8d6)/2,Fire,Magical)",
                TooltipDamageList="DealDamage(8d6,Fire)", AreaRadius="4", TargetRadius="18")

        [effect] = item_use_effects({"OnUsePeaceActions": [("spell", "Fireball", True)]}, spell)
        self.assertTrue(effect["description"].startswith("8d6 Fire damage per affected target."))
        self.assertEqual(effect["description"].count("8d6"), 1)
        self.assertIn("Dexterity saving throw. Half damage on a successful save.", effect["description"])
        self.assertIn("Range: 18 m.", effect["description"])

    def test_scorching_ray_preserves_damage_per_ray_and_attack_roll(self):
        def spell(*_):
            return {"name": "Scorching Ray", "description": "Hurl 3 rays. Each ray deals 2d6 Fire damage."}, spell_fields(
                SpellRoll="Attack(AttackType.RangedSpellAttack)", SpellSuccess="DealDamage(2d6,Fire,Magical)",
                TooltipDamageList="DealDamage(6d6,Fire)", SpellType="Projectile", ProjectileCount="1", AmountOfTargets="3")

        [effect] = item_use_effects({"OnUsePeaceActions": [("spell", "Rays", True)]}, spell)
        self.assertIn("Each ray deals 2d6 Fire damage.", effect["description"])
        self.assertIn("Ranged spell attack.", effect["description"])
        self.assertEqual(effect["description"].count("2d6"), 1)
        self.assertNotIn("6d6", effect["description"])

    def test_damage_is_halved_only_when_the_full_formula_is_divided(self):
        self.assertTrue(half_on_save([("3d6", "Fire")], [("3d6/2", "Fire")]))
        self.assertTrue(half_on_save([("3d6+1", "Fire")], [("(3d6+1)/2", "Fire")]))
        self.assertFalse(half_on_save([("3d6+1", "Fire")], [("3d6+1/2", "Fire")]))

    def test_fire_shield_damage_belongs_to_separate_cast_choices(self):
        def resolve(kind, key, hidden):
            if key == "Shield":
                return {"name": "Fire Shield", "description": "Retaliate against melee attacks."}, spell_fields(
                    ContainerSpells="Shield_Cold;Shield_Fire", TooltipDamageList="DealDamage(2d8,Cold);DealDamage(2d8,Fire)")
            name, damage = ("Chill", "Cold") if key == "Shield_Cold" else ("Warm", "Fire")
            return {"name": name}, spell_fields(TooltipDamageList=f"DealDamage(2d8,{damage})")

        [effect] = item_use_effects({"OnUsePeaceActions": [("spell", "Shield", True)]}, resolve)
        self.assertIn("Choose one version:\nChill: 2d8 Cold damage.\nWarm: 2d8 Fire damage.", effect["description"])

    def test_tasha_has_the_verified_condition_save_and_duration_without_damage(self):
        def resolve(kind, key, hidden):
            if kind == "status":
                return {"name": "Hideous Laughter"}, spell_fields(StatusType="KNOCKED_DOWN")
            status = "ApplyStatus(HIDEOUS_LAUGHTER,100,10)"
            return {"name": "Tasha's Hideous Laughter", "description": "Leave a creature Prone with laughter."}, spell_fields(
                SpellRoll="not SavingThrow(Ability.Wisdom, SourceSpellDC())", SpellSuccess=status,
                TooltipStatusApply=status, TargetRadius="18", SpellFlags="IsSpell;IsConcentration",
                TargetConditions="Character() and not Self() and IntelligenceGreaterThan(4)")

        [effect] = item_use_effects({"OnUsePeaceActions": [("spell", "Laughter", True)]}, resolve)
        for phrase in ("falls Prone and cannot move, act, or get up", "Wisdom saving throw", "up to 10 turns",
                       "Requires Concentration", "Range: 18 m", "Intelligence 5 or higher"):
            self.assertIn(phrase, effect["description"])
        self.assertNotIn("damage", effect["description"])

    def test_passing_echo_force_is_supplemental_on_hand_of_fate_only(self):
        baseline_hit = "DealDamage(MainRangedWeapon,MainRangedWeaponDamageType)"

        def resolve(kind, key):
            common = {"SpellRoll": "Attack(AttackType.RangedWeaponAttack)"}
            if key == "Projectile_DHC_Crossbow_Alt_Attack":
                return {"name": "Hand of Fate", "description": (
                    "Expend 1 Echoing Fate to attack a target. Deals bonus Force damage equal to your level "
                    "and always benefits from Deft Passage.")}, spell_fields(
                        **common, SpellSuccess=f"{baseline_hit};DealDamage(1d12+Level,Force,Magical)",
                        TooltipDamageList=f"{baseline_hit};DealDamage(1d12+Level,Force)")
            return {"name": "Swift Surcease", "description": "Make an attack using a Bonus Action."}, spell_fields(
                **common, SpellSuccess=baseline_hit, TooltipDamageList=baseline_hit)

        fields = spell_fields(BoostsOnEquipMainHand=(
            "UnlockSpell(Projectile_DHC_Crossbow_Alt_Attack);UnlockSpell(Projectile_DHC_Crossbow_Bonus_Attack)"))
        hand, swift = item_equip_effects(fields, resolve)
        self.assertIn("1d12 + your character level Force damage in addition to the normal weapon hit.", hand["description"])
        self.assertIn("Expend 1 Echoing Fate", hand["description"])
        self.assertIn("Always benefits from Deft Passage.", hand["description"])
        self.assertNotIn("equal to your level", hand["description"])
        self.assertNotIn("Force damage", swift["description"])

    def test_passive_fallback_requires_unconditional_boosts(self):
        def resolve(kind, key):
            guards = {"BoostConditions": "HasStatus('ACTIVE')"} if key == "Conditional" else {}
            return {"name": key}, spell_fields(Boosts="AC(1)", **guards)

        plain, conditional = item_equip_effects(spell_fields(PassivesOnEquip="Plain;Conditional"), resolve)
        self.assertEqual(plain["description"], "+1 Armour Class")
        self.assertNotIn("description", conditional)

    def test_self_inheritance_keeps_lower_tier_weapon_dice_and_honors_explicit_clear(self):
        def source(contents):
            return Mock(open=Mock(return_value=StringIO(contents)))

        rows = read_stats({
            (Path("Shared.pak"), "Weapon.txt"): source('new entry "BaseBow"\ntype "Weapon"\n'
                                                       'data "Damage" "1d6"\ndata "Damage Type" "Piercing"'),
            (Path("Gustav.pak"), "Weapon.txt"): source('new entry "Bow"\ntype "Weapon"\nusing "BaseBow"\n'
                                                       'data "DefaultBoosts" "WeaponEnchantment(1)"'),
            (Path("Honour.pak"), "Weapon.txt"): source('new entry "Bow"\ntype "Weapon"\nusing "Bow"\n'
                                                       'data "DefaultBoosts" ""'),
        })
        self.assertEqual(mechanics(stat_fields(rows, "Bow")), {
            "baseDamageDice": ("1d6", "Shared.pak::Weapon.txt"),
            "baseDamageType": ("Piercing", "Shared.pak::Weapon.txt"),
        })
