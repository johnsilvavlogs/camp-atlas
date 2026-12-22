import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from companion.atlas.import_saved_overlay import (active_objectives, journal_marker_references,
                                                  location_visibility, saved_actor_aliases, saved_pins,
                                                  saved_object_positions, saved_waypoint_positions)


def node(parent, ident, **fields):
    child = ET.SubElement(parent, "node", id=ident)
    for key, value in fields.items():
        ET.SubElement(child, "attribute", id=key, value=value)
    return child


def progress(entries):
    tree = ET.Element("save")
    region = ET.SubElement(tree, "region", id="Journal")
    for quest, objective, unlocked, disabled in entries:
        row = node(region, "QuestsProgress", MapKey=quest)
        value = node(ET.SubElement(row, "children"), "MapValue")
        node(ET.SubElement(value, "children"), "Quest", ObjectiveID=objective,
             QuestUnlocked=unlocked, QuestDisabled=disabled)
    return tree


def prototypes(quest_rows, objective_rows):
    quests, objectives = ET.Element("save"), ET.Element("save")
    quest_region, objective_region = ET.SubElement(quests, "region"), ET.SubElement(objectives, "region")
    for ident, title in quest_rows:
        quest = node(quest_region, "Quest", QuestID=ident, QuestVisiblity="true")
        ET.SubElement(quest, "attribute", id="QuestTitle", handle=title, version="1")
    for quest_id, objective_id, text, marker in objective_rows:
        objective = node(objective_region, "Objective", QuestID=quest_id, ObjectiveID=objective_id)
        ET.SubElement(objective, "attribute", id="Description", handle=text, version="1")
        node(ET.SubElement(objective, "children"), "Markers", Markers=marker)
    return quests, objectives


class SavedJournalTests(unittest.TestCase):
    def test_intersects_current_active_pairs_and_keeps_distinct_ids(self):
        active = active_objectives(progress([
            ("QuestA", "SharedObj", "True", "False"), ("QuestA", "SecondObj", "True", "False"),
            ("QuestB", "SharedObj", "True", "False"), ("QuestC", "Closed", "True", "True"),
            ("QuestC", "Locked", "False", "False"), ("QuestC", "Location", "True", "False"),
        ]))
        quests, objectives = prototypes([
            ("QuestA", "hSameTitle"), ("QuestB", "hSameTitle"), ("QuestC", "hOtherTitle"),
        ], [
            ("QuestA", "SharedObj", "hFirst", "npc"), ("QuestA", "SecondObj", "hSecond", "npc"),
            ("QuestB", "SharedObj", "hFirst", "npc"), ("QuestC", "Closed", "hClosed", "npc"),
            ("QuestC", "Locked", "hLocked", "npc"), ("QuestC", "Future", "hFuture", "npc"),
            ("QuestC", "Location", "hActiveLocation", "location"),
        ])
        actual = journal_marker_references(quests, objectives, active, {"npc"})
        self.assertEqual(set(actual), {"npc"})
        self.assertEqual([(row[0], row[1]) for row in actual["npc"]], [
            ("QuestA", "SecondObj"), ("QuestA", "SharedObj"), ("QuestB", "SharedObj"),
        ])

    def test_conflicting_duplicate_records_are_omitted(self):
        active = active_objectives(progress([
            ("QuestA", "Objective", "True", "False"), ("QuestB", "Objective", "True", "False"),
            ("QuestC", "Objective", "True", "False"), ("QuestD", "Objective", "True", "False"),
            ("QuestD", "Objective", "False", "False"),
        ]))
        quests, objectives = prototypes([
            ("QuestA", "hFirst"), ("QuestA", "hClash"), ("QuestB", "hTitle"),
            ("QuestC", "hTitle"), ("QuestC", "hTitle"), ("QuestD", "hTitle"),
        ], [
            ("QuestA", "Objective", "hObjective", "npc"), ("QuestB", "Objective", "hFirst", "npc"),
            ("QuestB", "Objective", "hClash", "npc"), ("QuestC", "Objective", "hObjective", "npc"),
            ("QuestC", "Objective", "hObjective", "npc"), ("QuestD", "Objective", "hObjective", "npc"),
        ])
        actual = journal_marker_references(quests, objectives, active, {"npc"})
        self.assertEqual(actual, {"npc": [("QuestC", "Objective", ("hTitle", 1), ("hObjective", 1))]})


class SavedLocationVisibilityTests(unittest.TestCase):
    def test_normalizes_current_actor_roots_and_origins_without_guessing(self):
        entity = "00000000-0000-0000-0000-000000000011"
        custom = "e1e2e3e4-0000-0000-0000-000000000001"
        companion_entity = "00000000-0000-0000-0000-000000000022"
        companion_root = "e1e2e3e4-0000-0000-0000-000000000002"
        dismissed = "00000000-0000-0000-0000-000000000033"
        duplicated = "e1e2e3e4-0000-0000-0000-000000000004"
        other_entity = "00000000-0000-0000-0000-000000000055"
        tree = ET.Element("save")
        root = node(ET.SubElement(tree, "region", id="Characters"), "root")
        fac = node(ET.SubElement(root, "children"), "CharacterFactory")
        children = ET.SubElement(fac, "children")
        creators = ET.SubElement(node(children, "Creators"), "children")
        characters = ET.SubElement(node(children, "Characters"), "children")
        for fields, character in [
            ({"Entity": entity, "UUID": custom, "TemplateType": "0"}, {}),
            ({"Entity": companion_entity, "TemplateType": "1"}, {"CurrentTemplate": companion_root}),
            ({"Entity": dismissed, "UUID": duplicated, "TemplateType": "0"}, {}),
            ({"Entity": other_entity, "UUID": duplicated, "TemplateType": "0"}, {}),
        ]:
            node(creators, "Creator", **fields)
            node(characters, "Object", **character)
        aliases = saved_actor_aliases(tree, [f"S_Player_{entity}", companion_root.upper(), duplicated, other_entity])
        self.assertEqual(aliases, {entity: custom, custom: custom, companion_entity: companion_root,
                                   companion_root: companion_root, other_entity: other_entity})

    def test_private_locations_preserve_empty_shared_and_unknown_scope(self):
        active = "deadcafe-0000-4000-8000-000000000014"
        dismissed = "deadcafe-0000-4000-8000-000000000015"
        canonical = "deadcafe-0000-4000-8000-000000000016"
        aliases = {active: canonical}
        locations = {"exact", "historical", "broadcast", "other-script", "legacy"}
        native = {"exact", "historical", "legacy"}
        grants = [
            {"marker": "exact", "target": f"S_Active_{active.upper()}"},
            {"marker": "exact", "target": dismissed},
            {"marker": "historical", "target": dismissed},
            {"marker": "broadcast", "target": "NULL_00000000-0000-0000-0000-000000000000"},
            {"marker": "broadcast", "target": active},
            {"marker": "other-script", "target": active},
            {"marker": "quest", "target": active},
        ]
        self.assertEqual(location_visibility(locations, native, grants, aliases), {
            "exact": {"visibility": "actors", "visibleTo": [canonical]},
            "historical": {"visibility": "actors", "visibleTo": []},
            "broadcast": {"visibility": "party"},
        })
        self.assertEqual(location_visibility(locations, native, grants, {}), {
            "exact": {"visibility": "actors", "visibleTo": []},
            "historical": {"visibility": "actors", "visibleTo": []},
            "broadcast": {"visibility": "party"},
        })


class SavedWaypointTests(unittest.TestCase):
    active = "faca0000-0000-4000-8000-000000000001"
    actor_entity = "faca0000-0000-4000-8000-000000000002"
    inactive = "faca0000-0000-4000-8000-000000000003"
    template = "faca0000-0000-4000-8000-000000000004"
    bounds = {"minX": -50, "maxX": 50, "minZ": -50, "maxZ": 50}

    def globals(self, shrines):
        tree = ET.Element("save")
        actor_region = node(ET.SubElement(tree, "region", id="Characters"), "Characters")
        actor_factory = node(ET.SubElement(actor_region, "children"), "CharacterFactory")
        actor_nodes = ET.SubElement(actor_factory, "children")
        node(ET.SubElement(node(actor_nodes, "Creators"), "children"), "Creator",
             Entity=self.actor_entity, UUID=self.active, TemplateType="0")
        node(ET.SubElement(node(actor_nodes, "Characters"), "children"), "Character")

        root = node(ET.SubElement(tree, "region", id="RegisteredWaypoints"), "RegisteredWaypoints")
        registered = node(ET.SubElement(root, "children"), "RegisteredWaypoints")
        registrations = ET.SubElement(registered, "children")
        items = node(ET.SubElement(tree, "region", id="Items"), "Items")
        factory = node(ET.SubElement(items, "children"), "ItemFactory")
        children = ET.SubElement(factory, "children")
        creators = ET.SubElement(node(children, "Creators"), "children")
        items = ET.SubElement(node(children, "Items"), "children")
        for index, (ident, level, position) in enumerate(shrines, 1):
            entity = f"7e34fd98-56eb-4516-a54b-cbc6210000{index:02}"
            node(registrations, "RegisteredWaypoint", WaypointName=ident, WaypointObject=entity)
            node(creators, "Creator", Entity=entity, TemplateID=self.template)
            node(items, "Item", CurrentTemplate=self.template, Level=level, Translate=position)
        return tree

    def test_imports_only_unlocked_shrines_for_the_current_saved_party(self):
        globals_tree = self.globals([
            ("WAYP_Visible", "BGO_Main_A", "12 3 -14"),
            ("WAYP_Locked", "BGO_Main_A", "1 0 -5"),
            ("WAYP_Inactive", "BGO_Main_A", "7 2 -12"),
            ("WAYP_Elsewhere", "SCL_Main_A", "9 0 12"),
        ])
        strings = ET.Element("save")
        region = ET.SubElement(strings, "region", id="TranslatedStringKeys")
        for name in ("Visible", "Locked", "Inactive", "Elsewhere"):
            row = node(region, "TranslatedStringKey", UUID=f"WAYP_{name}")
            ET.SubElement(row, "attribute", id="Content", handle=f"h{name}", version="2")
        story = {"party": [f"S_Player_{self.active.upper()}"], "waypoints": [
            {"waypoint": "WAYP_Visible", "target": f"S_Player_{self.actor_entity}"},
            {"waypoint": "WAYP_Visible", "target": self.active},
            {"waypoint": "WAYP_Inactive", "target": self.inactive},
            {"waypoint": "WAYP_Elsewhere", "target": self.active},
        ]}
        module = "companion.atlas.import_saved_overlay"
        with (patch(f"{module}.resource", side_effect=[globals_tree, strings]) as resource,
              patch(f"{module}.saved_story_markers", return_value=story) as story_reader,
              patch(f"{module}.extract"),
              patch(f"{module}.loca_entries", return_value=[(("hVisible", 2), "Visible Shrine")]) as labels):
            pins = saved_pins(Path("test.lsv"), None, Path("data"), Path("out"), self.bounds)
        self.assertEqual(pins, [{"id": "WAYP_Visible", "type": "waypoint", "label": "Visible Shrine",
                                 "x": 12.0, "y": 3.0, "z": -14.0, "visibility": "actors",
                                 "visibleTo": [self.active]}])
        self.assertEqual(resource.call_count, 2)
        self.assertEqual(story_reader.call_args.args[1], set())
        self.assertEqual(labels.call_args.args[1], {"hVisible"})

    def test_conflicting_registrations_bad_positions_and_missing_grants_are_omitted(self):
        tree = self.globals([
            ("WAYP_Ambiguous", "BGO_Main_A", "12 3 -14"),
            ("WAYP_Ambiguous", "BGO_Main_A", "1 0 -5"),
            ("WAYP_Outside", "BGO_Main_A", "77 2 -12"),
            ("WAYP_Nonfinite", "BGO_Main_A", "1 nan 2"),
        ])
        self.assertEqual(saved_waypoint_positions(tree, {"WAYP_Ambiguous", "WAYP_Outside", "WAYP_Nonfinite"},
                                                  self.bounds), {})
        module = "companion.atlas.import_saved_overlay"
        with (patch(f"{module}.resource", return_value=tree) as resource,
              patch(f"{module}.saved_story_markers", return_value={"party": [self.active]}),
              patch(f"{module}.extract") as extract):
            self.assertEqual(saved_pins(Path("test.lsv"), None, Path("data"), Path("out"), self.bounds), [])
        resource.assert_called_once()
        extract.assert_not_called()


class SavedDynamicQuestTests(unittest.TestCase):
    template = "faca0000-0000-4000-8000-000000000004"
    actor = "faca0000-0000-4000-8000-000000000001"
    bounds = {"minX": -50, "maxX": 50, "minZ": -50, "maxZ": 50}

    def save_with_targets(self, kind, entries):
        tree = ET.Element("save")
        root = node(ET.SubElement(tree, "region", id=f"{kind}s"), f"{kind}s")
        factory = node(ET.SubElement(root, "children"), f"{kind}Factory")
        children = ET.SubElement(factory, "children")
        creators = ET.SubElement(node(children, "Creators"), "children")
        objects = ET.SubElement(node(children, f"{kind}s"), "children")
        for template_type, level, position in entries:
            node(creators, "Creator", TemplateID=self.template, TemplateType=template_type)
            node(objects, kind, Level=level, Translate=position)
        return tree

    def test_only_a_unique_level_template_in_the_current_region_resolves(self):
        for kind in ("Character", "Item"):
            with self.subTest(kind=kind):
                local = ("1", "BGO_Main_A", "12 3 -14")
                elsewhere = ("1", "CTY_Main_A", "12 3 -14")
                root_template = ("0", "BGO_Main_A", "5 4 3")
                active = self.save_with_targets(kind, [root_template, local])
                self.assertEqual(saved_object_positions(active, kind, {self.template}, self.bounds),
                                 {self.template: (12.0, 3.0, -14.0)})
                for entries in ([elsewhere], [local, elsewhere], [local, local]):
                    ambiguous = self.save_with_targets(kind, entries)
                    self.assertIsNone(saved_object_positions(ambiguous, kind, {self.template},
                                                            self.bounds)[self.template])

    def test_active_dynamic_pin_needs_a_saved_grant_but_can_lack_journal_text(self):
        tree = self.save_with_targets("Item", [("1", "BGO_Main_A", "12 3 -14")])
        manager = node(ET.SubElement(tree, "region", id="MarkerManager"), "MarkerManager")
        visible = node(ET.SubElement(manager, "children"), "ActiveVisibleMarkers")
        rows = node(ET.SubElement(visible, "children"), "Markers")
        active_rows = ET.SubElement(rows, "children")
        for key, deactivate in (("Visible", "False"), ("NoGrant", "False"), ("Hidden", "True")):
            node(active_rows, "Marker", MarkerID=key, RequestedDeactivate=deactivate)
        fields = {"MarkerIcon": "QuestMarker", "MarkerTargetObjectType": "Item",
                  "MarkerTargetObjectUUID": self.template}
        story = {"party": [self.actor], "grants": [{"marker": "Visible", "target": self.actor}]}
        module = "companion.atlas.import_saved_overlay"
        with (patch(f"{module}.resource", return_value=tree),
              patch(f"{module}.marker_definitions", return_value={"Visible": (fields, "hExample", 1),
                                                                   "NoGrant": (fields, "hExample", 1)}) as defs,
              patch(f"{module}.saved_story_markers", return_value=story) as story_reader,
              patch(f"{module}.saved_actor_aliases", return_value={self.actor: self.actor}),
              patch(f"{module}.extract"),
              patch(f"{module}.loca_entries", return_value=[(("hExample", 1), "Example")])):
            pins = saved_pins(Path("test.lsv"), None, Path("data"), Path("out"), self.bounds)
        self.assertEqual(pins, [{"id": "Visible", "type": "quest", "label": "Example", "x": 12.0,
                                 "y": 3.0, "z": -14.0, "visibility": "actors", "visibleTo": [self.actor]}])
        self.assertEqual(defs.call_args.args[-1], {"Visible", "NoGrant"})
        self.assertEqual(story_reader.call_args.args[1], {"Visible", "NoGrant"})


if __name__ == "__main__":
    unittest.main()
