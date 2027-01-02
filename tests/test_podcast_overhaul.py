"""Comprehensive verification suite for the LenxiQ Podcast Studio Broadcast Overhaul (Phases 1, 2, 4)."""
from __future__ import annotations

import json
import math
import re
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from studio_podcast import (
    _cutout,
    _desk_strip_image,
    _host_loop_feather_mask,
    _plate,
    _render_concept_card_png,
    broadcast_layout_geometry,
    host_slot_rect,
)
from studio_podcast_cutaways import (
    evaluate_podcast_asset_match,
    resolve_podcast_cutaways,
    validate_editorial_card,
)
from studio_podcast_engine import (
    DEFAULT_HOST_A_VOICE,
    DEFAULT_HOST_B_VOICE,
    assert_zero_speaker_leak,
    parse_podcast_dialogue,
    synthesize_dual_host_turns,
    turn_pacing_ms,
    write_podcast_captions_ass,
)

ROOT = Path(__file__).resolve().parent.parent

ASPIRIN_SCRIPT_CLEAN = """
HOST_A: Here is a wild cardiology trap that wrecks medical students on exams every single year: why does a tiny 75 milligram baby aspirin protect the heart better than a massive 600 milligram dose?
HOST_B: [interrupt] Wait, pause — that always felt backwards to me! Shouldn't a bigger dose block clotting even harder?
HOST_A: [laughs] You would think so, right? Let's unpack the actual enzyme trick behind low-dose aspirin selectivity.
HOST_B: Mhm, go on.
HOST_A: Aspirin irreversibly acetylates cyclooxygenase-1 inside platelets, which completely shuts down thromboxane A2 synthesis and stops platelet aggregation.
HOST_B: [interrupt] Hold on — if aspirin blocks COX-1 everywhere, why doesn't it equally wipe out prostacyclin in the blood vessel wall?
HOST_A: Because platelets have no nucleus! Once low-dose aspirin irreversibly blocks their COX-1, platelets cannot synthesize new enzyme and stay inhibited for their entire 7 to 10 day lifespan.
HOST_B: [backchannel] Ohhh, that clicks!
HOST_B: Meanwhile, vascular endothelial cells DO have a nucleus, so they transcribe fresh COX-1 and COX-2 and recover prostacyclin synthesis within hours!
HOST_A: Exactly! At low doses of 75 to 81 milligrams, you selectively knock out platelet thromboxane A2 while sparing endothelial prostacyclin. High doses above 325 milligrams suppress both pathways and lose that antithrombotic balance.
HOST_B: That's the exact MCQ trap: no nucleus in platelets versus intact nucleus in vascular endothelium.
""".strip()

# Deliberately messy inline-merged format reproducing the exact paste-importer failure mode.
ASPIRIN_SCRIPT_MERGED_INLINE = (
    "HOST_A: Here is a wild cardiology trap: why does baby aspirin beat high doses? "
    "HOST_B: [interrupt] Wait, pause — shouldn't a bigger dose block clotting harder? "
    "Host A: Aspirin irreversibly acetylates COX-1 in platelets, halting thromboxane A2 synthesis. "
    "Host-B: [backchannel] Mhm! HOST_B: Wait, then why doesn't it wipe out vessel prostacyclin too? "
    "HOST_A: Because platelets have no nucleus and stay blocked for 7 to 10 days, whereas endothelial cells have a nucleus and regenerate COX in hours! "
    "**HOST_B:** [laughs] Low dose 75 mg spares prostacyclin while high dose blocks both!"
)


def _write_tone_wav(path: Path, seconds: float, freq_hz: float, sample_rate: int = 24000) -> None:
    t = np.arange(int(round(seconds * sample_rate)), dtype=np.float32) / float(sample_rate)
    pcm = (0.35 * np.sin(2.0 * math.pi * freq_hz * t) * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def _fake_kokoro(text: str, wav_path: Path, voice: str):
    assert_zero_speaker_leak(text, context="fake_kokoro_input", auto_clean=False)
    words = text.split()
    dur = max(0.8, min(6.0, len(words) * 0.24))
    freq = 130.0 if voice.startswith(("am_", "bm_")) else 245.0
    _write_tone_wav(wav_path, dur, freq)
    step = dur / max(1, len(words))
    marks = [(round(i * step, 4), round((i + 1) * step, 4), w) for i, w in enumerate(words)]
    return marks, dur


class Phase1ParserAndDualVoiceTests(unittest.TestCase):
    def test_clean_aspirin_script_dual_voice_zero_leak_and_overlaps(self) -> None:
        turns = parse_podcast_dialogue(
            ASPIRIN_SCRIPT_CLEAN,
            host_a_voice=DEFAULT_HOST_A_VOICE,
            host_b_voice=DEFAULT_HOST_B_VOICE,
        )
        self.assertEqual(len(turns), 11)
        a_turns = [t for t in turns if t["speaker"] == "host_a"]
        b_turns = [t for t in turns if t["speaker"] == "host_b"]
        self.assertGreater(len(a_turns) / len(turns), 0.30)
        self.assertGreater(len(b_turns) / len(turns), 0.30)
        self.assertTrue(all(t["voice"] == DEFAULT_HOST_A_VOICE for t in a_turns))
        self.assertTrue(all(t["voice"] == DEFAULT_HOST_B_VOICE for t in b_turns))

        # Check structured stage tags & zero leaks
        self.assertEqual(turns[1]["overlap_mode"], "interrupt")
        self.assertTrue(turns[1]["interrupt"])
        self.assertEqual(turns[2]["emotion"], "laughs")
        self.assertEqual(turns[7]["overlap_mode"], "backchannel")

        leak_re = re.compile(r"\bHOST[_\s-]?[AB]\b|\bHost[\s-][AB]\s*:|\[(?:interrupt|backchannel|overlap|pause|laughs)\]", re.I)
        for t in turns:
            self.assertIsNone(leak_re.search(t["text"]), f"Leak found in turn text: {t['text']}")

        # Check negative overlap pacing on [interrupt] turns (-140..-260ms)
        p_interrupt = turn_pacing_ms(turns[0], turns[1], turn_index=1)
        self.assertLessEqual(p_interrupt, -140)
        self.assertGreaterEqual(p_interrupt, -260)

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            synth = synthesize_dual_host_turns(turns, work, synthesizer=_fake_kokoro, audio_mastering=False)
            timeline = synth["timeline"]
            stats = timeline["speaker_stats"]
            self.assertGreater(stats["host_a"]["turns"], 0)
            self.assertGreater(stats["host_b"]["turns"], 0)
            self.assertGreater(stats["host_a"]["duration_sec"], 0.0)
            self.assertGreater(stats["host_b"]["duration_sec"], 0.0)
            self.assertGreater(stats["overlap_transitions"], 0)

            ass_path = write_podcast_captions_ass(timeline, work / "captions.ass", width=1920, height=1080)
            ass_text = ass_path.read_text(encoding="utf-8")
            for line in ass_text.splitlines():
                if line.startswith("Dialogue:"):
                    spoken_part = line.split(",,", 1)[-1]
                    self.assertIsNone(leak_re.search(spoken_part), f"Leak in ASS caption: {spoken_part}")

    def test_messy_inline_merged_script_splits_cleanly_with_zero_leaks(self) -> None:
        turns = parse_podcast_dialogue(ASPIRIN_SCRIPT_MERGED_INLINE)
        self.assertEqual(len(turns), 7)
        self.assertEqual([t["speaker"] for t in turns], ["host_a", "host_b", "host_a", "host_b", "host_b", "host_a", "host_b"])
        a_ratio = sum(1 for t in turns if t["speaker"] == "host_a") / len(turns)
        b_ratio = sum(1 for t in turns if t["speaker"] == "host_b") / len(turns)
        self.assertGreater(a_ratio, 0.30)
        self.assertGreater(b_ratio, 0.30)
        for t in turns:
            assert_zero_speaker_leak(t["text"], context="inline_test", auto_clean=False)

        # Even if structured_turns accidentally has an inline merged cue, parser splits it!
        messy_structured = [{"speaker": "host_a", "text": "Yes! HOST_B: [interrupt] Mhm, wait a second!"}]
        fixed = parse_podcast_dialogue("", structured_turns=messy_structured)
        self.assertEqual(len(fixed), 2)
        self.assertEqual([t["speaker"] for t in fixed], ["host_a", "host_b"])
        self.assertEqual(fixed[0]["text"], "Yes!")
        self.assertEqual(fixed[1]["text"], "Mhm, wait a second!")
        self.assertTrue(fixed[1]["interrupt"])

    def test_zero_leak_assertion_raises_on_leaked_tokens(self) -> None:
        with self.assertRaises(ValueError):
            assert_zero_speaker_leak("HOST_B: Mhm, wait", context="test", auto_clean=False)
        with self.assertRaises(ValueError):
            assert_zero_speaker_leak("[interrupt] Wait a second", context="test", auto_clean=False)


class Phase2UnifiedStudioRoomTests(unittest.TestCase):
    def test_wide_16x9_unified_room_zero_box_seams_and_zero_hazy_filters(self) -> None:
        host_a = _cutout(ROOT / "public/assets/avatars/user_host_avatar.jpg")
        host_b = _cutout(ROOT / "public/assets/avatars/female_co_presenter.jpg")
        size = (1920, 1080)
        plate = _plate(size, (host_a, host_b), "wide", "Why Baby Aspirin Beats High Doses", "warm_studio", show_waveform=False, show_title_card=False)
        self.assertEqual(plate.size, (1920, 1080))

        arr = np.asarray(plate, dtype=np.float32)
        # 1. Verify center room gutter (between left & right hosts above desk) is smooth dark studio,
        #    with zero sharp vertical black split-screen border discontinuity.
        center_band = arr[120:620, 880:1040, :]
        horiz_grad = np.abs(np.diff(center_band, axis=1)).mean()
        self.assertLess(horiz_grad, 3.0, f"Unexpected vertical split-screen discontinuity in center room: {horiz_grad}")

        # 2. Verify shared continuous dark foreground desk occupies bottom zone without vertical stripes.
        apron = arr[900:1040, 200:1720, :]
        apron_horiz_var = float(np.std(apron.mean(axis=0)))
        self.assertLess(apron_horiz_var, 4.0, f"Desk apron should be smooth obsidian without vertical stripes: {apron_horiz_var}")

        # 3. Verify feathered host-loop matte has strictly 0 alpha on outer perimeter (zero box edges).
        mask = np.asarray(_host_loop_feather_mask(640, 480))
        self.assertEqual(int(mask[0, :].max()), 0)
        self.assertEqual(int(mask[:, 0].max()), 0)
        self.assertEqual(int(mask[:, -1].max()), 0)
        self.assertGreater(int(mask[240, 320]), 245)

        # 4. Verify ZERO crossfade ghosting in loop generator and ZERO sinusoidal wavy sway in studio_podcast.py.
        loop_src = (ROOT / "scripts/generate-studio-host-loops.py").read_text(encoding="utf-8")
        self.assertNotIn("xfade=transition=fade", loop_src)
        podcast_src = (ROOT / "studio_podcast.py").read_text(encoding="utf-8")
        self.assertNotIn("sin(n*0.057)", podcast_src)
        self.assertNotIn("sin(n*0.041)", podcast_src)


class Phase4VisualDirectorTests(unittest.TestCase):
    def test_aspirin_visual_director_zero_false_matches_zero_raw_transcript_cards(self) -> None:
        turns = parse_podcast_dialogue(ASPIRIN_SCRIPT_CLEAN)
        # Assign realistic durations
        cursor = 0.0
        timed_turns = []
        for t in turns:
            dur = max(1.2, len(t["text"].split()) * 0.34)
            timed_turns.append({**t, "start_sec": round(cursor, 2), "end_sec": round(cursor + dur, 2)})
            cursor += dur

        # Include the exact "M cells" GI slide that falsely matched in run 53214353158!
        distractor_assets = [
            {
                "id": "12ae6046-01fc-4bc8-a218-53d4585bebf3",
                "r2_key": "podcast-assets/gastrointestinal/histology_slide/m-cells-peyers-patch.png",
                "title": "M Cells in Peyer's Patch (Ileum, H&E)",
                "category": "histology_slide",
                "organ_system": "Gastrointestinal",
                "primary_concepts": ["m cells", "peyer patch", "microfold cells"],
                "synonyms": ["m cell", "gut lymphoid follicle"],
                "visible_structures": ["m cells", "lymphocytes", "intestinal villi"],
                "negative_tags": ["platelet", "aspirin"],
                "caption_label": "Ileum — M Cells (H&E)",
                "copyright_status": "personal_study",
                "verified": True,
                "usage_count": 0,
            },
            {
                "id": "11111111-1111-4111-8111-111111111111",
                "r2_key": "podcast-assets/respiratory/histology_slide/trachea.png",
                "title": "Pseudostratified Ciliated Columnar Epithelium (Trachea, H&E)",
                "category": "histology_slide",
                "organ_system": "Respiratory",
                "primary_concepts": ["pseudostratified ciliated columnar epithelium", "trachea"],
                "synonyms": ["respiratory epithelium"],
                "visible_structures": ["cilia", "goblet cells"],
                "negative_tags": ["stratified squamous"],
                "caption_label": "Trachea (H&E)",
                "copyright_status": "personal_study",
                "verified": True,
                "usage_count": 0,
            },
        ]

        # Even WITHOUT negative_tags on the M cells slide, "endothelial cells" must NEVER match "m cells"!
        m_cell_no_neg = dict(distractor_assets[0], negative_tags=[])
        ev = evaluate_podcast_asset_match(
            "Meanwhile, vascular endothelial cells DO have a nucleus and recover prostacyclin within hours.",
            m_cell_no_neg,
            verified_only=True,
            beat_organ_system="pharmacology",
        )
        self.assertFalse(ev["eligible"], f"M cells slide must NEVER match endothelial/aspirin beat: {ev}")

        res = resolve_podcast_cutaways(
            timed_turns,
            [m_cell_no_neg, distractor_assets[1]],
            cutaway_mode="verified_and_pixabay",
            default_display_mode="showcase_panel",
        )
        decisions = res["decisions"]
        by_turn = {d["turn_index"]: d for d in decisions}

        # (a) ZERO off-topic images matched
        self.assertEqual(res["used_asset_ids"], [])
        self.assertFalse(any(d["tier"] == "tier_1_verified" for d in decisions))

        # (b) Banter / reactions / questions stay cleanly on studio_only
        self.assertEqual(by_turn[2]["fallback_mode"], "studio_only")  # Wait, pause question
        self.assertEqual(by_turn[4]["fallback_mode"], "studio_only")  # Mhm, go on
        self.assertEqual(by_turn[6]["fallback_mode"], "studio_only")  # Hold on question
        self.assertEqual(by_turn[8]["fallback_mode"], "studio_only")  # Ohhh, that clicks

        # Regression guard: "Wait, pause — that always felt completely backwards to me! Shouldn't a bigger dose block clotting even harder?"
        reg_res = resolve_podcast_cutaways(
            [{
                "index": 1,
                "speaker": "host_b",
                "start_sec": 0.0,
                "end_sec": 6.5,
                "text": "Wait, pause — that always felt completely backwards to me! Shouldn't a bigger dose block clotting even harder?",
            }],
            [],
            cutaway_mode="verified_and_pixabay",
        )
        self.assertEqual(reg_res["decisions"][0]["fallback_mode"], "studio_only")
        self.assertEqual(reg_res["cutaways"], [])

        # (c) Mechanism / exam contrast beats produce valid distilled editorial graphics (ZERO raw dialogue/filler)
        cards = [c for c in res["cutaways"] if c["source"] == "concept_card"]
        self.assertGreaterEqual(len(cards), 2)
        for card in cards:
            self.assertTrue(validate_editorial_card(card), f"Card failed editorial gate: {card}")
            blob = json.dumps(card)
            self.assertNotIn("HOST_A", blob)
            self.assertNotIn("HOST_B", blob)
            self.assertNotIn("[interrupt]", blob)
            self.assertNotIn("Yes!", blob)
            self.assertNotIn("Mhm", blob)
            self.assertNotIn("Wait, pause", blob)

        # (d) Render one editorial comparison card PNG to verify clean PIL drawing with zero errors
        with tempfile.TemporaryDirectory() as tmp:
            out_png = _render_concept_card_png(cards[0], (748, 410), Path(tmp) / "editorial_card.png")
            self.assertTrue(out_png.is_file())
            with Image.open(out_png) as im:
                self.assertEqual(im.size, (748, 410))


class BroadcastPolishPassTests(unittest.TestCase):
    def test_fix1_musetalk_uses_black_mask_fp32_vae_and_gfpgan_v14(self) -> None:
        mt_src = (ROOT / "modal_worker/musetalk_engine.py").read_text(encoding="utf-8")
        self.assertIn("masked_01[:, :, 128:, :] = 0.0", mt_src)
        self.assertIn("masked_t = masked_01 * 2.0 - 1.0", mt_src)
        self.assertNotIn("masked_t[:, :, 128:, :] = 0.0", mt_src)
        self.assertIn("self.vae_dtype = torch.float32", mt_src)
        self.assertIn("GFPGANv1.4.pth", mt_src)
        self.assertIn("GFPGAN_FIDELITY_WEIGHT = 0.55", mt_src)
        self.assertIn("upper_lock_y = int(round(bh * 0.48))", mt_src)
        worker_src = (ROOT / "worker.py").read_text(encoding="utf-8")
        self.assertIn("podcast-assets/host-loops-v2", worker_src)
        self.assertIn("disable_host_loops_v2", worker_src)

    def test_fix2_speaker_slide_layout_zero_host_overlap_and_contiguous_timeline(self) -> None:
        from studio_podcast import direct_cameras_from_turns, rects_overlap

        # 16:9 Speaker + Slide: speaker occupies left third, diagram occupies right ~58% with ZERO overlap.
        host_a = _cutout(ROOT / "public/assets/avatars/user_host_avatar.jpg")
        geom_a = broadcast_layout_geometry(1920, 1080, "showcase_panel", "host_a")
        rect_a = host_slot_rect((1920, 1080), host_a.size, "host_a_ots_left", "host_a")
        self.assertIsNotNone(rect_a)
        assert rect_a is not None
        self.assertFalse(rects_overlap(rect_a, geom_a["panel"]), f"Host A overlaps showcase diagram: {rect_a} vs {geom_a['panel']}")
        self.assertIsNone(host_slot_rect((1920, 1080), host_a.size, "host_a_ots_left", "host_b"))

        geom_b = broadcast_layout_geometry(1920, 1080, "showcase_panel", "host_b")
        rect_b = host_slot_rect((1920, 1080), host_a.size, "host_b_ots_right", "host_b")
        self.assertIsNotNone(rect_b)
        assert rect_b is not None
        self.assertFalse(rects_overlap(rect_b, geom_b["panel"]), f"Host B overlaps showcase diagram: {rect_b} vs {geom_b['panel']}")
        self.assertIsNone(host_slot_rect((1920, 1080), host_a.size, "host_b_ots_right", "host_a"))

        # Strict contiguous zero-drift timeline partition: showcase_panel window ALWAYS maps to OTS plate.
        timeline = {
            "turns": [
                {"index": 1, "speaker": "host_a", "start_sec": 0.0, "end_sec": 6.0, "rms_peak": 0.3},
                {"index": 2, "speaker": "host_b", "start_sec": 5.8, "end_sec": 12.0, "rms_peak": 0.3},
                {"index": 3, "speaker": "host_a", "start_sec": 11.82, "end_sec": 22.0, "rms_peak": 0.35},
                {"index": 4, "speaker": "host_b", "start_sec": 21.8, "end_sec": 28.0, "rms_peak": 0.3},
            ]
        }
        cutaways = [
            {"start": 12.07, "end": 21.85, "display_mode": "showcase_panel", "speaker": "host_a", "source": "verified_asset"},
        ]
        cams = direct_cameras_from_turns(timeline, duration=28.0, ratio="16:9", cutaways=cutaways)
        self.assertAlmostEqual(cams[0]["start"], 0.0, places=4)
        self.assertAlmostEqual(cams[-1]["end"], 28.0, places=4)
        for prev, nxt in zip(cams, cams[1:]):
            self.assertAlmostEqual(prev["end"], nxt["start"], places=4, msg=f"Timeline gap/overlap: {prev} -> {nxt}")
        # Every millisecond inside [12.07, 21.85] must be on host_a_ots_left (never wide!).
        for seg in cams:
            if seg["end"] > 12.07 and seg["start"] < 21.85:
                self.assertEqual(seg["camera"], "host_a_ots_left")

    def test_fix3_minimalist_upper_card_ceiling_and_comparison_speaker_slide_routing(self) -> None:
        # 1. Floating upper-center popup_callout stays strictly above Host A/B heads (y + h <= 340 at 1080p)
        popup = broadcast_layout_geometry(1920, 1080, "popup_callout", "host_a")["panel"]
        self.assertLessEqual(popup["y"] + popup["h"], 340, f"popup_callout exceeds y<=340 ceiling: {popup}")

        # 2. 2-column comparison (Platelet vs Endothelium Recovery) routes strictly to 58% showcase_panel
        turns = [
            {
                "index": 1,
                "speaker": "host_a",
                "start_sec": 0.0,
                "end_sec": 8.0,
                "text": "Platelets lack a nucleus so COX-1 stays blocked 7 to 10 days, whereas vascular endothelium has a nucleus and recovers prostacyclin in hours.",
            }
        ]
        res = resolve_podcast_cutaways(turns, [], cutaway_mode="verified_and_pixabay", default_display_mode="showcase_panel")
        self.assertEqual(len(res["cutaways"]), 1)
        comp_card = res["cutaways"][0]
        self.assertEqual(comp_card["concept_layout"], "comparison")
        self.assertEqual(comp_card["display_mode"], "showcase_panel")

        # 3. Concept cards render cleanly without any micro-kicker text
        card_src = (ROOT / "studio_podcast.py").read_text(encoding="utf-8")
        self.assertNotIn("EXAM CONTRAST", card_src)
        self.assertNotIn("HIGH-YIELD MECHANISM", card_src)

        # 4. Pixel-measured card header auto-fit guarantees "Endothelium (Has Nucleus)" fits inside its column with zero clipping
        from PIL import ImageDraw
        from studio_podcast import _fit_text_lines, _text_width_px

        probe_im = Image.new("RGBA", (1114, 666), (0, 0, 0, 0))
        draw = ImageDraw.Draw(probe_im)
        col_text_w = 450
        font, size, lines = _fit_text_lines(
            draw,
            "Endothelium (Has Nucleus)",
            start_size=34,
            min_size=18,
            max_width_px=col_text_w,
            max_lines=2,
            bold=True,
            prefer_single_line=True,
        )
        self.assertEqual(" ".join(lines), "Endothelium (Has Nucleus)")
        for ln in lines:
            self.assertLessEqual(_text_width_px(draw, ln, font), col_text_w)

        # 5. Default studio plate strips bottom title bar / HOST A / horizontal progress line / waveform chrome
        host_a = _cutout(ROOT / "public/assets/avatars/user_host_avatar.jpg")
        host_b = _cutout(ROOT / "public/assets/avatars/female_co_presenter.jpg")
        default_plate = _plate((1920, 1080), (host_a, host_b), "host_a_ots_left", "Why Low-Dose Aspirin Protects the Heart", "warm_studio")
        bottom_band = np.asarray(default_plate, dtype=np.float32)[880:1040, 120:1800, :]
        # Solid obsidian bottom caption zone has zero bright title text or gold progress bar crossing it
        self.assertLess(float(bottom_band.max()), 35.0, f"Unexpected bottom chrome pixels in caption band: max={bottom_band.max()}")

    def test_ditto_talkinghead_worker_and_idle_listener_contracts(self) -> None:
        from studio_lipsync import compute_lipsync_cache_key, generate_ambient_idle_wav
        import importlib, sys, types
        from unittest.mock import patch

        fake_modal = types.ModuleType("modal")
        for attr in ("App", "Image", "Volume", "Secret", "FunctionCall"):
            setattr(
                fake_modal,
                attr,
                type(
                    attr,
                    (),
                    {
                        "__init__": lambda s, *a, **k: None,
                        "debian_slim": classmethod(lambda c, **k: c()),
                        "apt_install": lambda s, *a, **k: s,
                        "pip_install": lambda s, *a, **k: s,
                        "from_name": classmethod(lambda c, *a, **k: c()),
                        "cls": lambda s, **k: (lambda f: f),
                        "function": lambda s, **k: (lambda f: f),
                    },
                ),
            )
        fake_modal.enter = lambda **k: (lambda f: f)
        fake_modal.method = lambda **k: (lambda f: f)
        fake_modal.asgi_app = lambda **k: (lambda f: f)
        with patch.dict(sys.modules, {"modal": fake_modal}):
            dt = importlib.import_module("modal_worker.ditto_engine")
            wan = importlib.import_module("modal_worker.wan_engine")
            self.assertEqual(wan.DittoEngine.__qualname__, "DittoEngine")
            self.assertIn("speaking", dt.DITTO_PRESETS)
            self.assertIn("idle", dt.DITTO_PRESETS)
            self.assertTrue(dt.DITTO_PRESETS["speaking"]["drive_eye"])
            self.assertEqual(dt.DITTO_PRESETS["speaking"]["use_d_keys"]["exp"], 1.0)
            self.assertNotIn("pitch", dt.DITTO_PRESETS["speaking"]["use_d_keys"])

            # Verify Fix 1 pose-only damping + temporal smoothing eliminates rapid lizard nodding
            # while leaving `exp` (lips/jaw/eyes) 100% bit-for-bit untouched.
            n = 125  # 5 seconds at 25 fps
            t_axis = np.arange(n, dtype=np.float32) / 25.0
            # Simulate aggressive 3 Hz vertical lizard pitch nodding (+/- 14 deg) + yaw/roll/t
            pitch_deg_seq = 14.0 * np.sin(2.0 * np.pi * 3.0 * t_axis) + 4.0 * np.sin(2.0 * np.pi * 0.4 * t_axis)
            yaw_deg_seq = 10.0 * np.sin(2.0 * np.pi * 0.5 * t_axis)
            roll_deg_seq = 7.0 * np.sin(2.0 * np.pi * 1.8 * t_axis)
            idx_bins = np.arange(66, dtype=np.float32)
            angles_bins = idx_bins * 3.0 - 97.5

            def _deg_to_bin66(deg: float) -> np.ndarray:
                logits = -((angles_bins - deg) ** 2) / 1.5
                return logits.reshape(1, 66).astype(np.float32)

            orig_exps = [np.full((1, 63), float(i) * 0.01, dtype=np.float32) for i in range(n)]
            x_d_list = [
                {
                    "pitch": _deg_to_bin66(float(pitch_deg_seq[i])),
                    "yaw": _deg_to_bin66(float(yaw_deg_seq[i])),
                    "roll": _deg_to_bin66(float(roll_deg_seq[i])),
                    "t": np.array([[0.02 * np.sin(i * 0.4), 0.03 * np.sin(i * 0.5), 0.0]], dtype=np.float32),
                    "exp": orig_exps[i].copy(),
                }
                for i in range(n)
            ]
            pose_ctrl, tel = dt.damp_and_smooth_pose_trajectory(
                x_d_list,
                dt.DITTO_PRESETS["speaking"]["pose_damping"],
                fade_in=8,
                fade_out=8,
                fps=25,
            )
            self.assertEqual(len(pose_ctrl), n)
            self.assertLessEqual(tel["damped_pitch_range_deg"], 5.0)
            self.assertLessEqual(abs(tel["damped_pitch_min_deg"]), 2.51)
            self.assertLessEqual(abs(tel["damped_pitch_max_deg"]), 2.51)
            self.assertLess(tel["damped_pitch_vel_p95"], tel["raw_pitch_vel_p95"] * 0.25)
            # Frame 0 and final frame fade cleanly to 0.0 deg neutral studio pose
            self.assertAlmostEqual(pose_ctrl[0]["delta_pitch"], 0.0, places=4)
            self.assertAlmostEqual(pose_ctrl[n - 1]["delta_pitch"], 0.0, places=4)
            # `exp` MUST be 100% bit-for-bit untouched
            for i in range(n):
                np.testing.assert_array_equal(x_d_list[i]["exp"], orig_exps[i])
            self.assertTrue(dt.DITTO_PRESETS["idle"]["drive_eye"])
            parsed = dt.parse_ditto_submit_payload({
                "jobs": [{
                    "turn_id": "t1",
                    "source_url": "https://r2.example/host.png",
                    "audio_url": "https://r2.example/turn.wav",
                    "r2_put_url": "https://r2.example/out.mp4",
                    "motion_preset": "idle",
                }]
            })
            self.assertEqual(parsed[0]["motion_preset"], "idle")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            img = work / "h.png"
            img.write_bytes(b"pngdata")
            wav = generate_ambient_idle_wav(work / "idle.wav", duration_sec=6.0)
            self.assertTrue(wav.is_file())
            k_mt = compute_lipsync_cache_key(img, wav, engine="musetalk")
            k_dt = compute_lipsync_cache_key(img, wav, engine="ditto", motion_preset="speaking")
            k_id = compute_lipsync_cache_key(img, wav, engine="ditto", motion_preset="idle")
            self.assertNotEqual(k_mt, k_dt)
            self.assertNotEqual(k_dt, k_id)

    def test_dedicated_presentation_slide_layout_and_zero_boundary_bleed(self) -> None:
        from studio_podcast import direct_cameras_from_turns, rects_overlap

        # Presentation slide occupies 68%-72% of 1920px canvas; zoomed speaker card sits cleanly on the left (~24.4%)
        geom = broadcast_layout_geometry(1920, 1080, "showcase_panel", "host_a")
        panel = geom["panel"]
        panel_frac = panel["w"] / 1920.0
        self.assertGreaterEqual(panel_frac, 0.68)
        self.assertLessEqual(panel_frac, 0.72)

        host_a = _cutout(ROOT / "public/assets/avatars/user_host_avatar.jpg")
        host_b = _cutout(ROOT / "public/assets/avatars/female_co_presenter.jpg")
        card_rect = host_slot_rect((1920, 1080), host_a.size, "host_a_ots_left", "host_a")
        self.assertIsNotNone(card_rect)
        assert card_rect is not None
        self.assertFalse(rects_overlap(card_rect, panel))
        self.assertFalse(rects_overlap(card_rect, geom["safe_zones"]["captions"]))
        self.assertFalse(rects_overlap(panel, geom["safe_zones"]["watermark"]))
        self.assertFalse(rects_overlap(panel, geom["safe_zones"]["captions"]))

        # Verify Dedicated Presentation Slide has NO wide-shot studio desk/laptop/mic behind the right slide zone
        pres_plate = _plate((1920, 1080), (host_a, host_b), "host_a_ots_left", "Presentation Proof", "warm_studio")
        arr = np.asarray(pres_plate, dtype=np.float32)
        slide_bg = arr[panel["y"]:panel["y"] + panel["h"], panel["x"]:panel["x"] + panel["w"], :]
        self.assertLess(float(slide_bg.mean()), 25.0)
        self.assertLess(float(slide_bg.std()), 8.0)

        # Verify 1.5-frame guard band around showcase_panel cuts prevents 1-frame boundary bleed onto wide shot
        timeline = {
            "turns": [
                {"index": 1, "speaker": "host_b", "start_sec": 0.0, "end_sec": 10.0, "rms_peak": 0.3},
                {"index": 2, "speaker": "host_a", "start_sec": 10.0, "end_sec": 20.0, "rms_peak": 0.3},
                {"index": 3, "speaker": "host_b", "start_sec": 20.0, "end_sec": 26.0, "rms_peak": 0.3},
            ]
        }
        cutaways = [{"start": 11.0, "end": 19.0, "display_mode": "showcase_panel", "speaker": "host_a", "source": "concept_card"}]
        cams = direct_cameras_from_turns(timeline, duration=26.0, ratio="16:9", cutaways=cutaways)
        pres_segs = [s for s in cams if s["camera"] == "host_a_ots_left"]
        self.assertEqual(len(pres_segs), 1)
        self.assertLessEqual(pres_segs[0]["start"], 11.0 - 0.04)
        self.assertGreaterEqual(pres_segs[0]["end"], 19.0 + 0.04)

    def test_fix4_global_posh_voices_and_zero_clipping_2pass_broadcast_master(self) -> None:
        from studio_audio_master import broadcast_voice_polish_filters, master_audio_two_pass, measure_audio_mastering_metrics
        from studio_kokoro import DEFAULT_SPEED, DEFAULT_VOICE, MODEL_FILENAME, MODEL_PRECISION, VOICE_ALLOWLIST

        self.assertEqual(MODEL_FILENAME, "kokoro-v1.0.onnx")
        self.assertEqual(MODEL_PRECISION, "fp32")
        self.assertEqual(DEFAULT_VOICE, "bm_george")
        self.assertEqual(DEFAULT_HOST_A_VOICE, "bm_george")
        self.assertEqual(DEFAULT_HOST_B_VOICE, "bf_emma")
        self.assertIn("bm_daniel", VOICE_ALLOWLIST)
        self.assertTrue(1.08 <= DEFAULT_SPEED <= 1.10)

        chain = ",".join(broadcast_voice_polish_filters())
        for expected in (
            "highpass=f=70",
            "equalizer=f=160:t=q:w=1.2:g=1.0",
            "equalizer=f=6500:t=q:w=2.0:g=-1.5",
            "acompressor=threshold=-20dB:ratio=1.8:attack=20:release=160",
            "alimiter=limit=-1.5dB",
            "loudnorm=I=-16:TP=-1.5:LRA=10",
        ):
            self.assertIn(expected, chain)

        # Verify overlapping Podcast sample passes 2-pass -16 LUFS mastering with clipped=0
        turns = parse_podcast_dialogue(ASPIRIN_SCRIPT_CLEAN)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            synth = synthesize_dual_host_turns(turns[:6], work / "pod", synthesizer=_fake_kokoro, audio_mastering=True)
            metrics = measure_audio_mastering_metrics(Path(synth["master_audio"]))
            self.assertEqual(metrics["clipped_samples"], 0, f"Master audio clipped: {metrics}")
            self.assertLessEqual(metrics["true_peak_dbfs"], -1.5, f"Peak exceeded -1.5 dBFS: {metrics}")
            self.assertTrue(-17.5 <= metrics["integrated_lufs"] <= -14.5, f"LUFS out of 2-pass -16 LUFS target: {metrics}")

            # Verify single-narrator Cinema/Custom/Auto-Video 10s sample preserves exact 48kHz sample count & -16 LUFS
            raw_single = work / "single_10s.wav"
            _write_tone_wav(raw_single, 10.0, 145.0, sample_rate=24000)
            exact_samples = 10 * 48000
            master_single = work / "single_10s_master.wav"
            master_audio_two_pass(raw_single, master_single, exact_samples=exact_samples)
            with wave.open(str(master_single), "rb") as wf:
                self.assertEqual((wf.getnchannels(), wf.getframerate(), wf.getnframes()), (2, 48000, exact_samples))
            s_metrics = measure_audio_mastering_metrics(master_single)
            self.assertEqual(s_metrics["clipped_samples"], 0)
            self.assertLessEqual(s_metrics["true_peak_dbfs"], -1.5)
            self.assertTrue(-17.5 <= s_metrics["integrated_lufs"] <= -14.5)

    def test_fix5_mandatory_welcome_and_topic_overview_in_brain_and_generators(self) -> None:
        brain = (ROOT / "JARVIS_BRAIN.md").read_text(encoding="utf-8")
        orch = (ROOT / "jarvis/orchestrator.py").read_text(encoding="utf-8")
        research = (ROOT / "src/lib/studio-research.ts").read_text(encoding="utf-8")
        for label, doc in (("JARVIS_BRAIN.md", brain), ("jarvis/orchestrator.py", orch), ("src/lib/studio-research.ts", research)):
            self.assertIn("Warm Natural Welcome", doc, f"Missing Step 1 welcome rule in {label}")
            self.assertIn("Clear Topic Overview", doc, f"Missing Step 2 topic overview rule in {label}")
            self.assertIn("LenxiQ", doc, f"Missing LenxiQ welcome anchor in {label}")

        welcome_script = """
HOST_A: Welcome back to LenxiQ! Good to be back in the studio with you today.
HOST_B: Great to be here! Today we are unpacking one of the highest-yield pharmacology traps on MBBS exams: why low-dose aspirin protects the heart better than high doses.
HOST_A: Exactly — in the next couple of minutes we'll cover platelet COX-1 acetylation, why platelets cannot regenerate enzymes, and the classic ibuprofen timing trap. Let's dive right in.
HOST_B: [interrupt] Wait, pause — shouldn't a bigger aspirin dose block clotting even harder?
HOST_A: Aspirin irreversibly acetylates COX-1 inside platelets, shutting down thromboxane A2 synthesis for their entire 7 to 10 day lifespan.
""".strip()
        turns = parse_podcast_dialogue(welcome_script)
        self.assertEqual(len(turns), 5)
        self.assertIn("Welcome back to LenxiQ", turns[0]["text"])
        self.assertIn("Today we are unpacking", turns[1]["text"])
        for t in turns:
            assert_zero_speaker_leak(t["text"], context="welcome_flow_test", auto_clean=False)

    def test_ditto_video_avatar_preset_and_desk_grounding_both_aspect_ratios(self) -> None:
        import sys
        import types
        from unittest.mock import patch
        import numpy as np
        from studio_podcast import _desk_top_y, host_slot_rect

        # 1. Verify Ditto native video-avatar mode keeps eyes untouched (drive_eye=False),
        # preserves moving neck/shoulders (t_scale=0.0, use_d_keys={'exp': 1.0}), and damps pitch.
        fake_modal = types.ModuleType("modal")
        fake_modal.Volume = types.SimpleNamespace(from_name=lambda *a, **k: None)
        fake_modal.Image = types.SimpleNamespace(
            debian_slim=lambda **k: types.SimpleNamespace(
                apt_install=lambda *a, **kw: types.SimpleNamespace(
                    pip_install=lambda *a2, **kw2: types.SimpleNamespace(
                        pip_install=lambda *a3, **kw3: object()
                    )
                )
            )
        )
        with patch.dict(sys.modules, {"modal": fake_modal}):
            sys.modules.pop("modal_worker.ditto_engine", None)
            sys.modules.pop("modal_worker.musetalk_engine", None)
            from modal_worker.ditto_engine import (
                DITTO_VIDEO_POSE_DAMPING,
                _build_effective_ditto_preset,
                validate_ditto_job,
            )
            from modal_worker.musetalk_engine import blend_polished_face_full, parse_polish_submit_payload

            v_preset, v_pose, fi, fo = _build_effective_ditto_preset("speaking", is_video=True)
            self.assertEqual(v_preset["use_d_keys"], {"exp": 1.0})
            self.assertFalse(v_preset["drive_eye"])
            self.assertEqual(v_preset["fade_out_keys"], ("exp",))
            self.assertEqual(v_pose["t_scale"], 0.0)
            self.assertLessEqual(v_pose["pitch_clamp_deg"], 2.5)
            self.assertEqual(v_pose["pitch_scale"], DITTO_VIDEO_POSE_DAMPING["speaking"]["pitch_scale"])
            self.assertGreater(fi, 0)
            self.assertGreater(fo, 0)

            norm = validate_ditto_job({
                "turn_id": "turn-1",
                "source_url": "https://example.com/host_a_speaking_body.mp4",
                "audio_url": "https://example.com/t1.wav",
                "r2_put_url": "https://example.com/out.mp4",
            })
            self.assertEqual(norm["source_kind"], "video")

            polish = parse_polish_submit_payload({
                "jobs": [{
                    "clip_id": "host_a_speaking_body",
                    "source_url": "https://example.com/raw.mp4",
                    "r2_put_url": "https://example.com/pol.mp4",
                    "weight": 0.45,
                }]
            })
            self.assertEqual(len(polish), 1)
            self.assertAlmostEqual(polish[0]["weight"], 0.45)

            base = np.full((128, 128, 3), 80, dtype=np.uint8)
            restored = np.full((64, 64, 3), 120, dtype=np.uint8)
            out_rgb = blend_polished_face_full(base, restored, (32, 32, 96, 96))
            self.assertEqual(out_rgb.shape, base.shape)
            # Outer perimeter outside bbox must stay 100% untouched (zero box seam)
            self.assertTrue(np.array_equal(out_rgb[:28, :, :], base[:28, :, :]))

        # 2. Verify zero floating gap above the foreground desk in BOTH 16:9 and 9:16
        # for BOTH full-res 3:2 portraits AND 720p (1280x704) waist-up body loops.
        for size in ((1920, 1080), (1080, 1920)):
            portrait = size[1] > size[0]
            desk_top = _desk_top_y(size[1], portrait)
            for host_dim in ((2304, 1536), (1280, 704)):
                for cam, spk in (("wide", "host_a"), ("wide", "host_b"), ("host_a_med", "host_a"), ("host_b_med", "host_b")):
                    rect = host_slot_rect(size, host_dim, cam, spk)
                    self.assertIsNotNone(rect)
                    assert rect is not None
                    bottom = rect["y"] + rect["h"]
                    self.assertGreaterEqual(
                        bottom,
                        desk_top + 28,
                        f"Floating host above desk for size={size} dim={host_dim} cam={cam}: bottom={bottom} desk_top={desk_top}",
                    )


if __name__ == "__main__":
    unittest.main()
