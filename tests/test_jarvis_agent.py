"""Unit tests for the Jarvis autonomous agent system (zero network, zero external deps)."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from jarvis.analytics import diagnose_performance, next_growth_playbook
from jarvis.drive_reader import (
    _reject_json_key_env,
    extract_text_from_docx_bytes,
    extract_text_from_pptx_bytes,
    map_course_folder,
    prioritize_high_yield_exam_text,
)
from jarvis.orchestrator import build_teaser_short_payload, run_orchestrator, sweep_active_tickets
from jarvis.state_machine import (
    COURSES,
    InvalidTransition,
    SafetyViolation,
    assert_drive_read_only,
    assert_mode_allowed,
    assert_not_promotions_action,
    assert_schedule_safe,
    can_update_thumbnail,
    create_ticket,
    default_state,
    is_render_timed_out,
    is_retry_due,
    load_state,
    record_ticket_failure,
    resolve_course_for_day,
    save_state,
    schedule_ticket_retry,
    transition_ticket,
)


def _make_docx_bytes(paragraph_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f'<w:body><w:p><w:r><w:t>{paragraph_text}</w:t></w:r></w:p></w:body></w:document>',
        )
        # Embedded image must be skipped completely.
        zf.writestr("word/media/image1.png", b"\x89PNG\r\n\x1a\nFAKEIMAGE")
    return buf.getvalue()


def _make_pptx_bytes(slide_text: str, note_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f'<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{slide_text}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
        )
        zf.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f'<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{note_text}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>',
        )
        zf.writestr("ppt/media/image1.jpg", b"\xff\xd8\xff\xe0FAKEJPEG")
    return buf.getvalue()


class TestJarvisSafetyGuards(unittest.TestCase):
    def test_promotions_package_hard_blocked(self):
        with self.assertRaises(SafetyViolation):
            assert_not_promotions_action("youtube_promotion_package")
        with self.assertRaises(SafetyViolation):
            assert_not_promotions_action({"action": "start paid promotion on youtube"})
        assert_not_promotions_action("organic title and chapter optimization")

    def test_custom_and_ai_cinema_blocked_in_auto_mode(self):
        for blocked in ("custom", "custom_video", "custom_creation", "ai_cinema", "ai_cinema_mode"):
            with self.assertRaises(SafetyViolation):
                assert_mode_allowed(blocked)
        assert_mode_allowed("custom_video", explicit_owner_command=True)
        assert_mode_allowed("podcast")
        assert_mode_allowed("auto_long")
        assert_mode_allowed("auto_short")

    def test_schedule_floor_enforced(self):
        now = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
        with self.assertRaises(SafetyViolation):
            assert_schedule_safe("public", (now + timedelta(hours=2)).isoformat(), now)
        with self.assertRaises(SafetyViolation):
            assert_schedule_safe("private", (now + timedelta(minutes=15)).isoformat(), now)
        assert_schedule_safe("private", (now + timedelta(minutes=60)).isoformat(), now)

    def test_drive_read_only_guard(self):
        assert_drive_read_only("GET")
        assert_drive_read_only("HEAD")
        for forbidden in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaises(SafetyViolation):
                assert_drive_read_only(forbidden)

    def test_reject_service_account_json_key(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tmp:
            json.dump({"type": "service_account", "private_key": "-----BEGIN PRIVATE KEY-----"}, tmp)
            key_path = tmp.name
        try:
            with patch.dict("os.environ", {"GOOGLE_APPLICATION_CREDENTIALS": key_path}):
                with self.assertRaises(SafetyViolation):
                    _reject_json_key_env()
        finally:
            Path(key_path).unlink(missing_ok=True)

    def test_manual_thumbnail_override_locked(self):
        self.assertTrue(can_update_thumbnail({"thumbnail_locked": False}))
        self.assertFalse(can_update_thumbnail({"thumbnail_locked": True}))
        self.assertFalse(can_update_thumbnail({"manual_thumbnail_override": True}))


class TestCourseRotationAndStateMachine(unittest.TestCase):
    def test_five_day_course_cycle_idempotent_same_day(self):
        state = default_state()
        seen = []
        for i in range(6):
            day = (datetime(2026, 12, 31) + timedelta(days=i)).date().isoformat()
            c1 = resolve_course_for_day(state, day)
            c2 = resolve_course_for_day(state, day)  # Same day retry must NOT advance.
            self.assertEqual(c1, c2)
            seen.append(c1)
        self.assertEqual(seen[:5], list(COURSES))
        self.assertEqual(seen[5], COURSES[0])

    def test_idempotent_ticket_creation_and_transitions(self):
        state = default_state()
        t1, created1 = create_ticket(state, day="2026-12-31", slot="podcast_1", mode="podcast", title="AP Ep 1", course="Anatomical Pathology")
        t2, created2 = create_ticket(state, day="2026-12-31", slot="podcast_1", mode="podcast", title="Duplicate Attempt", course="Anatomical Pathology")
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(t1["ticket_id"], t2["ticket_id"])
        self.assertEqual(t1["job_id"], t2["job_id"])

        now = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
        transition_ticket(t1, "RENDERING", now=now)
        transition_ticket(t1, "READY", now=now)
        transition_ticket(t1, "SCHEDULED_1H", now=now)
        transition_ticket(t1, "MONITORING", now=now)
        with self.assertRaises(InvalidTransition):
            transition_ticket(t1, "QUEUED", now=now)

    def test_bounded_retry_and_timeout_recovery(self):
        state = default_state()
        now = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
        ticket, _ = create_ticket(state, day="2026-12-31", slot="podcast_2", mode="podcast", title="AP Ep 2", now=now)
        self.assertFalse(is_render_timed_out(ticket, now + timedelta(hours=2)))
        self.assertTrue(is_render_timed_out(ticket, now + timedelta(hours=5)))
        for attempt in range(3):
            self.assertTrue(record_ticket_failure(ticket, f"err {attempt}", now=now))
            self.assertTrue(is_retry_due(ticket, now + timedelta(hours=3)))
            schedule_ticket_retry(ticket, now=now + timedelta(hours=3))
        self.assertFalse(record_ticket_failure(ticket, "final err", now=now))
        self.assertFalse(is_retry_due(ticket, now + timedelta(days=2)))

    def test_state_persistence_enforces_hard_safety_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "jarvis_state.json"
            state = default_state()
            state["safety"]["allow_promotions"] = True
            state["safety"]["auto_ai_cinema"] = True
            save_state(p, state)
            reloaded = load_state(p)
            self.assertFalse(reloaded["safety"]["allow_promotions"])
            self.assertFalse(reloaded["safety"]["auto_ai_cinema"])
            self.assertTrue(reloaded["safety"]["drive_read_only"])
            self.assertEqual(reloaded["safety"]["min_schedule_minutes"], 60)


class TestDriveExtractionAndCourseMapping(unittest.TestCase):
    def test_strict_five_course_mapping(self):
        self.assertEqual(map_course_folder("01_Anatomical_Pathology"), "Anatomical Pathology")
        self.assertEqual(map_course_folder("2. Chemical Pathology"), "Chemical Pathology")
        self.assertEqual(map_course_folder("Haematology and Immunology"), "Haematology/Immuno")
        self.assertEqual(map_course_folder("Medical Microbiology"), "Microbiology")
        self.assertEqual(map_course_folder("Clinical Pharmacology"), "Pharmacology")
        # Ambiguous / unrelated folders must NOT be guessed.
        self.assertIsNone(map_course_folder("Misc Lecture Notes"))
        self.assertIsNone(map_course_folder("Pathology and Pharmacology Combined"))

    def test_docx_and_pptx_text_only_skip_embedded_images(self):
        docx_text = extract_text_from_docx_bytes(_make_docx_bytes("Q1. Caseous necrosis is classic in TB."))
        self.assertIn("Caseous necrosis", docx_text)
        self.assertNotIn("FAKEIMAGE", docx_text)

        pptx_text = extract_text_from_pptx_bytes(_make_pptx_bytes("MCQ: Reed-Sternberg cells", "High-yield Hodgkin trap"))
        self.assertIn("Reed-Sternberg", pptx_text)
        self.assertIn("Hodgkin trap", pptx_text)
        self.assertNotIn("FAKEJPEG", pptx_text)

    def test_prioritize_high_yield_exam_text(self):
        raw = "Administrative syllabus welcome note.\n\nMCQ Q1: Best initial test for PE?\n\nGeneral course schedule."
        out = prioritize_high_yield_exam_text(raw, max_chars=200)
        self.assertTrue(out.startswith("MCQ Q1"))


class TestTeaserShortAndAnalytics(unittest.TestCase):
    def test_build_teaser_short_from_uploaded_long_video(self):
        long_narration = " ".join(["word"] * 75)
        long_row = {
            "id": "11111111-1111-1111-1111-111111111111",
            "title": "How Diagnostic Accuracy Works in Clinical AI",
            "scenes": [
                {
                    "scene_number": 1,
                    "narration": long_narration,
                    "search_queries": ["doctor laptop"],
                    "_studio": {
                        "duration_seconds": 900,
                        "youtube_id": "dQw4w9WgXcQ",
                        "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                        "tags": ["ai", "medicine"],
                    },
                }
            ],
        }
        payload = build_teaser_short_payload(long_row, short_job_id="22222222-2222-2222-2222-222222222222", ticket_id="jrv-2026-12-31-auto_short")
        self.assertIsNotNone(payload)
        assert payload is not None
        meta = payload["scenes"][0]["_studio"]
        self.assertEqual(meta["format"], "9:16")
        self.assertEqual(meta["thumbnail_mode"], "video_frame")
        self.assertIn("https://www.youtube.com/watch?v=dQw4w9WgXcQ", meta["description"])
        self.assertEqual(meta["derived_from_video_id"], long_row["id"])

    def test_analytics_respects_locked_thumbnail_and_no_promotions(self):
        diag = diagnose_performance(
            {
                "video_id": "dQw4w9WgXcQ",
                "analytics_status": "ok",
                "views": 120,
                "hook_30s_retention_pct": 42.0,
                "midpoint_retention_pct": 25.0,
                "average_view_percentage": 22.0,
            },
            ticket={"thumbnail_locked": True},
        )
        self.assertTrue(any("Manual thumbnail override locked" in f for f in diag["findings"]))
        self.assertTrue(all(p["proposal_type"] != "title_swap" for p in diag["proposals"]))

        state = default_state()
        note = next_growth_playbook(state)
        self.assertFalse(note["promotions_used"])
        self.assertTrue(note["monetization_safe"])

    def test_orchestrator_dry_run_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "jarvis_state.json"
            jp = Path(tmp) / "jarvis_journal.md"
            summary = run_orchestrator(mode="dry-run", state_path=sp, journal_path=jp)
            self.assertEqual(summary["course"], "Anatomical Pathology")
            self.assertTrue(any("dry-run" in n for n in summary["notes"]))

    def test_wakeup_spawns_teaser_short_once_and_records_teaser_job_id(self):
        from jarvis.orchestrator import sweep_active_tickets
        state = default_state()
        now = datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
        ticket, _ = create_ticket(
            state,
            day="2026-12-31",
            slot="auto_long",
            mode="auto_long",
            title="AI Clinical Diagnostics",
            thumbnail_mode="video_frame",
            now=now,
        )
        ticket["state"] = "READY"
        inserted = []

        class FakeSupabase:
            configured = True

            def get_video(self, video_id: str):
                return {
                    "id": video_id,
                    "title": "AI Clinical Diagnostics",
                    "scenes": [
                        {
                            "scene_number": 1,
                            "narration": " ".join(["clinical"] * 90),
                            "search_queries": ["medical clinic"],
                            "_studio": {
                                "actual_duration_seconds": 900,
                                "youtube_id": "dQw4w9WgXcQ",
                                "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                            },
                        }
                    ],
                }

            def insert_video(self, row: dict):
                inserted.append(row)
                return row

        class FakeMcp:
            configured = False

        wakeup = {
            "video_id": ticket["job_id"],
            "youtube_video_id": "dQw4w9WgXcQ",
            "mode": "auto",
            "status": "uploaded",
        }
        notes = sweep_active_tickets(state, FakeMcp(), FakeSupabase(), now=now, wakeup_payload=wakeup)
        self.assertEqual(len(inserted), 1)
        self.assertEqual(ticket.get("teaser_job_id"), inserted[0]["id"])
        self.assertEqual(ticket["state"], "RENDERING_SHORT")
        self.assertTrue(any("teaser_job_id=" in n for n in notes))
        short_dur = inserted[0]["scenes"][0]["_studio"]["duration_seconds"]
        self.assertTrue(60 <= short_dur <= 180)

        # Idempotent: second sweep with same wakeup must NOT spawn a duplicate teaser Short.
        sweep_active_tickets(state, FakeMcp(), FakeSupabase(), now=now, wakeup_payload=wakeup)
        self.assertEqual(len(inserted), 1)

    def test_payload_hard_gates_custom_cinema_and_api_promotion(self):
        with self.assertRaises(SafetyViolation):
            assert_mode_allowed({"custom_creation": True, "podcast_mode": False})
        with self.assertRaises(SafetyViolation):
            assert_mode_allowed({"ai_cinema_mode": True})
        # Podcast uses custom_creation=True internally and must stay allowed.
        assert_mode_allowed({"custom_creation": True, "podcast_mode": True})
        # Explicit owner command unlocks custom/ai_cinema.
        assert_mode_allowed({"ai_cinema_mode": True}, explicit_owner_command=True)
        with self.assertRaises(SafetyViolation):
            assert_not_promotions_action({"endpoint": "/api/promotion", "action": "start"})

    def test_studio_publish_thumbnail_lock_guard(self):
        from studio_publish import is_thumbnail_locked, thumbnail_due
        now = datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
        base_meta = {
            "publish_status": "uploaded",
            "publish_approved_at": "2026-12-31T12:00:00Z",
            "publish_approved_by": "lenchingozi2@gmail.com",
            "thumbnail_url": "https://cdn.example/t.jpg",
            "youtube_id": "dQw4w9WgXcQ",
            "thumbnail_publish_status": "retry",
        }
        self.assertTrue(thumbnail_due({"status": "completed", "scenes": [{"_studio": base_meta}]}, "v1", now))
        for lock_patch in (
            {"manual_thumbnail_override": True},
            {"thumbnail_locked": True},
            {"thumbnail_publish_status": "applied"},
            {"thumbnail_kind": "manual"},
        ):
            locked_meta = {**base_meta, **lock_patch}
            self.assertTrue(is_thumbnail_locked(locked_meta))
            self.assertFalse(thumbnail_due({"status": "completed", "scenes": [{"_studio": locked_meta}]}, "v1", now))

    def test_llm_json_model_fallback_and_override(self):
        import io
        import urllib.error
        from unittest.mock import patch
        from jarvis.orchestrator import DEFAULT_GEMINI_MODELS, _call_llm_json, _gemini_model_candidates

        with patch.dict("os.environ", {"JARVIS_SCRIPT_MODEL": "gemini-custom-test"}, clear=False):
            cands = _gemini_model_candidates()
            self.assertEqual(cands[0], "gemini-custom-test")
            self.assertEqual(tuple(cands[1:]), DEFAULT_GEMINI_MODELS)

        with patch.dict("os.environ", {"JARVIS_SCRIPT_MODEL": "gemini-2.5-flash"}, clear=False):
            cands = _gemini_model_candidates()
            self.assertEqual(cands[0], "gemini-2.5-flash")
            self.assertEqual(len(cands), len(set(cands)))

        calls = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]
                }).encode("utf-8")

        def fake_urlopen(req, timeout=90):
            calls.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
            return FakeResp()

        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key", "JARVIS_SCRIPT_MODEL": ""}, clear=False):
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                out = _call_llm_json("Say ok", max_tokens=200)
        self.assertEqual(out, {"ok": True})
        self.assertEqual(len(calls), 2)
        self.assertIn("gemini-3.1-flash-lite", calls[0][0])
        self.assertEqual(calls[0][1]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "MINIMAL"})
        self.assertIn("gemini-2.5-flash", calls[1][0])
        self.assertEqual(calls[1][1]["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})


if __name__ == "__main__":
    unittest.main()
