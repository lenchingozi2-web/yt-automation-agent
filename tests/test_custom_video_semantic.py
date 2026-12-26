"""Unit tests for Custom Video semantic matching and fallback modes in worker.py."""
from __future__ import annotations

import unittest
from unittest.mock import Mock

from worker import (
    assign_uploaded_assets,
    normalize_custom_fill_mode,
    score_custom_asset_for_scene,
    video_details,
)


def _mock_supabase(assets, *, fail_notes_column=False):
    client = Mock()

    def select_side_effect(columns):
        chain = Mock()
        if fail_notes_column and "notes" in columns:
            chain.eq.return_value.eq.return_value.order.return_value.limit.return_value.execute.side_effect = RuntimeError("PGRST204 notes column missing")
        else:
            chain.eq.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = assets
        return chain

    client.table.return_value.select.side_effect = select_side_effect
    return client


class CustomVideoSemanticTests(unittest.TestCase):
    def setUp(self):
        self.assets = [
            {
                "file_key": "custom-clips/11111111-1111-1111-1111-111111111111-classroom_wide.mp4",
                "display_name": "School Classroom Lecture",
                "tags": ["students", "teacher", "classroom"],
                "notes": "Bright schoolroom lecture",
            },
            {
                "file_key": "custom-clips/22222222-2222-2222-2222-222222222222-ward_intro.mp4",
                "display_name": "Hospital Ward Intro",
                "tags": ["doctor", "clinic", "hospital", "patients"],
                "notes": "Doctors walking hospital rounds",
            },
            {
                "file_key": "custom-clips/33333333-3333-3333-3333-333333333333-microscope_slide.jpg",
                "display_name": "Laboratory Microscope",
                "tags": ["dna", "microscope", "specimen", "lab"],
                "notes": "Biomedical lab bench",
            },
        ]

    def test_manual_pins_and_existing_semantic_assignments_are_never_overwritten(self):
        client = _mock_supabase(self.assets)
        scenes = [
            {
                "scene_number": 1,
                "narration": "Doctors walk through the hospital ward.",
                "r2_asset_key": self.assets[0]["file_key"],
                "asset_manual_pin": True,
                "asset_match_source": "manual",
            },
            {
                "scene_number": 2,
                "narration": "Students sit in a school classroom.",
                "r2_asset_key": self.assets[2]["file_key"],
                "asset_match_source": "semantic_llm",
            },
            {
                "scene_number": 3,
                "narration": "Inside the hospital clinic, doctors review patient charts.",
                "search_queries": ["hospital clinic"],
            },
        ]
        assigned = assign_uploaded_assets(client, scenes, "auto_fill_shortage", custom_fill_mode="smart_pixabay")
        self.assertEqual(assigned, 1)
        self.assertEqual(scenes[0]["r2_asset_key"], self.assets[0]["file_key"])
        self.assertEqual(scenes[0]["asset_match_source"], "manual")
        self.assertEqual(scenes[1]["r2_asset_key"], self.assets[2]["file_key"])
        self.assertEqual(scenes[1]["asset_match_source"], "semantic_llm")
        self.assertEqual(scenes[2]["r2_asset_key"], self.assets[1]["file_key"])
        self.assertEqual(scenes[2]["asset_match_source"], "semantic_keyword")

    def test_smart_pixabay_matches_semantically_and_marks_unmatched_scenes_for_pixabay(self):
        client = _mock_supabase(self.assets[:2])  # classroom + hospital only
        scenes = [
            {"scene_number": 1, "narration": "Doctors visit patients in the hospital ward.", "search_queries": ["hospital ward"]},
            {"scene_number": 2, "narration": "Volcanic lava erupts under a dark sky.", "search_queries": ["volcano lava"]},
            {"scene_number": 3, "narration": "Students take notes in a classroom with their teacher.", "search_queries": ["classroom students"]},
            {"scene_number": 4, "narration": "Coral reefs glow under deep ocean waves.", "search_queries": ["ocean reef"]},
        ]
        assigned = assign_uploaded_assets(client, scenes, "auto_fill_shortage", custom_fill_mode="smart_pixabay")
        self.assertEqual(assigned, 2)
        self.assertEqual(scenes[0]["custom_clip"], self.assets[1]["file_key"])
        self.assertEqual(scenes[0]["asset_match_source"], "semantic_keyword")
        self.assertNotIn("custom_clip", scenes[1])
        self.assertEqual(scenes[1]["asset_match_source"], "pixabay_fallback")
        self.assertTrue(scenes[1]["pixabay_fallback"])
        self.assertEqual(scenes[2]["custom_clip"], self.assets[0]["file_key"])
        self.assertEqual(scenes[3]["asset_match_source"], "pixabay_fallback")

    def test_custom_only_cycle_uses_only_r2_with_anti_repeat_and_variant_offsets(self):
        client = _mock_supabase(self.assets[1:3])  # 2 clips: hospital + microscope
        scenes = [
            {"scene_number": 1, "narration": "Doctors check the hospital ward.", "search_queries": ["hospital"]},
            {"scene_number": 2, "narration": "Volcanic lava erupts brightly.", "search_queries": ["volcano"]},
            {"scene_number": 3, "narration": "A microscope studies a lab specimen.", "search_queries": ["microscope"]},
            {"scene_number": 4, "narration": "Deep sea submarines explore trenches.", "search_queries": ["submarine"]},
            {"scene_number": 5, "narration": "Mountain hikers climb snowy peaks.", "search_queries": ["mountain"]},
        ]
        assigned = assign_uploaded_assets(client, scenes, "custom_only", custom_fill_mode="custom_only_cycle")
        self.assertEqual(assigned, 5)
        keys = [scene.get("r2_asset_key") for scene in scenes]
        self.assertTrue(all(keys))
        self.assertTrue(all(scene.get("asset_match_source") != "pixabay_fallback" for scene in scenes))
        # No back-to-back repeats when 2 clips exist
        for idx in range(1, len(keys)):
            self.assertNotEqual(keys[idx], keys[idx - 1])
        # Repeated clips receive incremented asset_variant_index for varied framing/Ken Burns/trim
        variants = [scene.get("asset_variant_index") for scene in scenes]
        self.assertTrue(any(v >= 1 for v in variants))
        self.assertTrue(any(scene.get("asset_match_source") == "custom_cycle" for scene in scenes))

    def test_strict_manual_never_auto_assigns_and_legacy_modes_map_cleanly(self):
        client = _mock_supabase(self.assets)
        scenes = [
            {"scene_number": 1, "narration": "Doctors enter the hospital ward.", "custom_clip": self.assets[1]["file_key"]},
            {"scene_number": 2, "narration": "Students sit in a classroom."},
        ]
        assigned = assign_uploaded_assets(client, scenes, "custom_only", custom_fill_mode="strict_manual")
        self.assertEqual(assigned, 0)
        self.assertEqual(scenes[0]["r2_asset_key"], self.assets[1]["file_key"])
        self.assertEqual(scenes[0]["asset_match_source"], "manual")
        self.assertNotIn("r2_asset_key", scenes[1])

        self.assertEqual(normalize_custom_fill_mode(None, "auto_fill_shortage"), "smart_pixabay")
        self.assertEqual(normalize_custom_fill_mode(None, "augment_scenes"), "smart_pixabay")
        self.assertEqual(normalize_custom_fill_mode(None, "custom_only"), "custom_only_cycle")
        self.assertEqual(normalize_custom_fill_mode("strict_manual", "auto_fill_shortage"), "strict_manual")

    def test_legacy_db_missing_notes_column_and_video_details_preserve_semantic_fields(self):
        legacy_rows = [
            {
                "file_key": "custom-clips/lab.jpg",
                "display_name": "Lab Bench",
                "tags": ["microscope", "__note:biomedical specimen analysis"],
            },
        ]
        client = _mock_supabase(legacy_rows, fail_notes_column=True)
        scenes = [{"scene_number": 1, "narration": "Inspecting a biomedical specimen on a microscope."}]
        assigned = assign_uploaded_assets(client, scenes, "auto_fill_shortage", custom_fill_mode="smart_pixabay")
        self.assertEqual(assigned, 1)
        self.assertEqual(scenes[0]["custom_image"], "custom-clips/lab.jpg")

        row = {
            "id": "job-1",
            "title": "Custom Test",
            "scenes": [
                {
                    "narration": "First scene narration.",
                    "search_queries": ["hospital"],
                    "r2_asset_key": "custom-clips/ward.mp4",
                    "asset_manual_pin": True,
                    "asset_match_source": "manual",
                    "_studio": {"custom_creation": True, "custom_fill_mode": "smart_pixabay"},
                }
            ],
        }
        parsed_scenes, _, details = video_details(row)
        self.assertEqual(details.get("custom_fill_mode"), "smart_pixabay")
        self.assertEqual(parsed_scenes[0]["r2_asset_key"], "custom-clips/ward.mp4")
        self.assertEqual(parsed_scenes[0]["custom_clip"], "custom-clips/ward.mp4")
        self.assertEqual(parsed_scenes[0]["asset_match_source"], "manual")

        raw, adj, _ = score_custom_asset_for_scene(
            {"narration": "Doctors visit the hospital ward."},
            {"key": "custom-clips/a.mp4", "label": "Hospital Ward", "tags": ["doctor"], "filename": "a.mp4", "notes": ""},
            previous_key="custom-clips/a.mp4",
            use_count=1,
            asset_count=2,
        )
        self.assertGreater(raw, adj)


if __name__ == "__main__":
    unittest.main()
