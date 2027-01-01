"""Unit tests for Phase 2 Dual-Host Kokoro Podcast Engine, 3-Tier Cutaways & Broadcast Safe Zones."""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from studio_podcast import (
    broadcast_layout_geometry,
    build_podcast_overlay_filtergraph,
    direct_cameras_from_turns,
    rects_overlap,
    render_podcast_studio,
    safe_zones,
)
from studio_podcast_cutaways import (
    evaluate_podcast_asset_match,
    is_specific_medical_concept,
    resolve_podcast_cutaways,
)
from studio_podcast_engine import (
    DEFAULT_HOST_A_VOICE,
    DEFAULT_HOST_B_VOICE,
    conversational_gap_ms,
    parse_podcast_dialogue,
    synthesize_dual_host_turns,
    write_podcast_captions_ass,
)


def _write_tone_wav(path: Path, seconds: float, freq_hz: float, sample_rate: int = 24000) -> None:
    t = np.arange(int(round(seconds * sample_rate)), dtype=np.float32) / float(sample_rate)
    wave_pcm = (0.38 * np.sin(2.0 * math.pi * freq_hz * t) * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(wave_pcm.tobytes())


def _fake_kokoro(text: str, wav_path: Path, voice: str):
    words = text.split()
    dur = max(1.2, min(4.2, len(words) * 0.22))
    freq = 135.0 if voice.startswith(("am_", "bm_")) else 245.0
    _write_tone_wav(wav_path, dur, freq)
    step = dur / max(1, len(words))
    marks = [(round(i * step, 4), round((i + 1) * step, 4), w) for i, w in enumerate(words)]
    return marks, dur


def _sample_verified_assets() -> list[dict]:
    return [
        {
            "id": "11111111-1111-4111-8111-111111111111",
            "r2_key": "podcast-assets/respiratory/histology_slide/trachea-he-aabbccddeeff.png",
            "title": "Pseudostratified Ciliated Columnar Epithelium (Trachea, H&E)",
            "category": "histology_slide",
            "organ_system": "Respiratory",
            "stain_or_modality": "H&E",
            "primary_concepts": ["pseudostratified ciliated columnar epithelium", "trachea histology"],
            "synonyms": ["respiratory epithelium", "pcce"],
            "visible_structures": ["cilia", "goblet cells", "basement membrane"],
            "negative_tags": ["stratified squamous", "simple columnar epithelium", "transitional epithelium"],
            "caption_label": "Trachea — Respiratory Epithelium (H&E)",
            "exam_notes": "All cells touch the basement membrane.",
            "copyright_status": "personal_study",
            "verified": True,
            "usage_count": 0,
        },
        {
            "id": "22222222-2222-4222-8222-222222222222",
            "r2_key": "podcast-assets/renal/histology_slide/glomerulus-unverified-112233445566.png",
            "title": "Renal Glomerulus (PAS) — Unverified Draft",
            "category": "histology_slide",
            "organ_system": "Renal",
            "stain_or_modality": "PAS",
            "primary_concepts": ["renal glomerulus", "bowman capsule"],
            "synonyms": ["renal corpuscle"],
            "visible_structures": ["podocytes", "glomerular basement membrane"],
            "negative_tags": ["distal convoluted tubule"],
            "caption_label": "Renal Corpuscle (PAS)",
            "copyright_status": "personal_study",
            "verified": False,
            "usage_count": 0,
        },
        {
            "id": "33333333-3333-4333-8333-333333333333",
            "r2_key": "podcast-assets/cardiovascular/anatomy_model/mitral-valve-998877665544.png",
            "title": "Mitral Valve 3D Model (Textbook Restricted)",
            "category": "anatomy_model",
            "organ_system": "Cardiovascular",
            "primary_concepts": ["mitral valve", "bicuspid valve"],
            "synonyms": ["left atrioventricular valve"],
            "visible_structures": ["chordae tendineae", "papillary muscles"],
            "negative_tags": ["tricuspid valve"],
            "caption_label": "Mitral Valve Model",
            "copyright_status": "restricted",
            "verified": True,
            "usage_count": 0,
        },
    ]


class DualHostKokoroEngineTests(unittest.TestCase):
    def test_dialogue_parser_extracts_speakers_inline_cues_and_strips_tags(self) -> None:
        script = (
            "HOST_A: Welcome back! Let's examine the trachea slide closely. [ASSET: Trachea H&E | detail_pip]\n"
            "HOST_B: Notice the pseudostratified ciliated columnar epithelium and goblet cells. [DISPLAY: showcase_panel]\n"
            "Dr. Leo: Every cell touches the basement membrane, even though nuclei appear staggered.\n"
            "Dr. Ada: Right, never confuse it with stratified squamous epithelium!\n"
        )
        turns = parse_podcast_dialogue(
            script,
            host_a_name="Dr. Leo",
            host_b_name="Dr. Ada",
            host_a_voice="bm_george",
            host_b_voice="bf_emma",
        )
        self.assertEqual(len(turns), 4)
        self.assertEqual([t["speaker"] for t in turns], ["host_a", "host_b", "host_a", "host_b"])
        self.assertEqual(turns[0]["voice"], "bm_george")
        self.assertEqual(turns[1]["voice"], "bf_emma")
        self.assertEqual(turns[0]["asset_cue"], "Trachea H&E")
        self.assertEqual(turns[0]["display_mode"], "detail_pip")
        self.assertEqual(turns[1]["display_mode"], "showcase_panel")
        for turn in turns:
            self.assertNotIn("[ASSET", turn["text"])
            self.assertNotIn("[DISPLAY", turn["text"])

    def test_conversational_gaps_and_isolated_turn_synthesis_timeline(self) -> None:
        turns = parse_podcast_dialogue(
            "HOST_A: How does tracheal epithelium protect our airways?\n"
            "HOST_B: Pseudostratified ciliated columnar epithelium traps debris in mucus from goblet cells and sweeps it upward.\n"
            "HOST_A: That mucociliary escalator is high-yield for exams.\n",
            host_a_voice=DEFAULT_HOST_A_VOICE,
            host_b_voice=DEFAULT_HOST_B_VOICE,
        )
        for idx, turn in enumerate(turns[:-1]):
            gap = conversational_gap_ms(turn, turns[idx + 1], turn_index=idx + 1)
            self.assertGreaterEqual(gap, 150)
            self.assertLessEqual(gap, 380)
        self.assertEqual(conversational_gap_ms(turns[-1], None, turn_index=len(turns)), 0)

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = synthesize_dual_host_turns(
                turns,
                work,
                host_a_name="Host A",
                host_b_name="Host B",
                audio_mastering=True,
                synthesizer=_fake_kokoro,
            )
            self.assertTrue(Path(result["master_audio"]).is_file())
            timeline_path = Path(result["timeline_path"])
            self.assertTrue(timeline_path.is_file())
            loaded = json.loads(timeline_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["engine"], "dual_kokoro")
            self.assertEqual(len(loaded["turns"]), 3)
            # Verify isolated per-turn WAVs exist; starts advance monotonically and
            # quick exchanges overlap (NotebookLM pacing) by at most the 280ms cap.
            prev_end_ms = -1
            prev_start_ms = -1
            for idx, item in enumerate(loaded["turns"], start=1):
                self.assertTrue(Path(item["audio_file"]).is_file())
                self.assertIn(f"turn_{idx:03d}_{item['speaker']}.wav", item["audio_relpath"])
                self.assertGreater(item["rms_mean"], 0.05)
                self.assertTrue(len(item["energy_30fps"]) > 10)
                self.assertGreater(item["start_ms"], prev_start_ms)
                self.assertGreaterEqual(item["start_ms"], prev_end_ms - 300)
                prev_start_ms = item["start_ms"]
                prev_end_ms = item["end_ms"]
            # First exchange is a short question -> overlap pacing must engage.
            self.assertGreater(int(loaded["turns"][0].get("overlap_after_ms") or 0), 0)

            ass_path = write_podcast_captions_ass(loaded, work / "captions.ass", width=1920, height=1080)
            ass_text = ass_path.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 1920", ass_text)
            self.assertIn("Dialogue: 0,", ass_text)
            self.assertIn("mucociliary", ass_text)


class StrictThreeTierCutawayTests(unittest.TestCase):
    def test_unverified_negative_tags_restricted_and_below_threshold_fallback(self) -> None:
        assets = _sample_verified_assets()

        # 1. Unverified slide must NEVER match when verified_only=True
        ev_unverified = evaluate_podcast_asset_match("renal glomerulus and podocytes in bowman capsule", assets[1], verified_only=True)
        self.assertFalse(ev_unverified["eligible"])
        self.assertEqual(ev_unverified["rejected_reason"], "unverified")

        # 2. Negative tag hard-blocks trachea slide even when epithelium + basement membrane appear
        ev_neg = evaluate_podcast_asset_match(
            "Unlike respiratory airways, the esophagus uses stratified squamous epithelium over a basement membrane.",
            assets[0],
            verified_only=True,
        )
        self.assertFalse(ev_neg["eligible"])
        self.assertEqual(ev_neg["rejected_reason"], "negative_tag")
        self.assertEqual(ev_neg["rejected_by_negative_tag"], "stratified squamous")

        # 3. Restricted copyright asset excluded on public YouTube renders
        ev_restricted = evaluate_podcast_asset_match("mitral valve with chordae tendineae", assets[2], verified_only=True, exclude_restricted=True)
        self.assertFalse(ev_restricted["eligible"])
        self.assertEqual(ev_restricted["rejected_reason"], "restricted")

        # 4. Full 3-tier resolution across 5 turns
        turns = [
            # Turn 1: Broad intro -> eligible for Tier 2 Pixabay popup_callout
            {"index": 1, "speaker": "host_a", "start_sec": 0.0, "end_sec": 5.0,
             "text": "Welcome to today's study session on medical exam strategy and memory recall."},
            # Turn 2: Matches verified trachea slide -> Tier 1 showcase_panel
            {"index": 2, "speaker": "host_b", "start_sec": 5.2, "end_sec": 10.5,
             "text": "In the trachea, pseudostratified ciliated columnar epithelium moves mucus with cilia and goblet cells."},
            # Turn 3: Mentions stratified squamous (negative tag) -> MUST NOT show trachea slide AND MUST NOT use Pixabay (specific histology!)
            {"index": 3, "speaker": "host_a", "start_sec": 10.8, "end_sec": 16.0,
             "text": "Compare that to non-keratinized stratified squamous epithelium lining the esophagus."},
            # Turn 4: Specific renal glomerulus (unverified only) -> MUST NOT show unverified slide AND MUST NOT substitute Pixabay!
            {"index": 4, "speaker": "host_b", "start_sec": 16.3, "end_sec": 21.5,
             "text": "Next, look at the renal glomerulus and podocytes inside Bowman's capsule on PAS stain."},
            # Turn 5: Mitral valve (restricted) -> blocked on public mode -> Tier 3 Studio Anchor
            {"index": 5, "speaker": "host_a", "start_sec": 21.8, "end_sec": 26.0,
             "text": "Finally, the mitral valve attaches to papillary muscles via chordae tendineae."},
        ]
        self.assertTrue(is_specific_medical_concept(turns[2]["text"]))
        self.assertTrue(is_specific_medical_concept(turns[3]["text"]))
        self.assertFalse(is_specific_medical_concept(turns[0]["text"]))

        pix_calls: list[str] = []

        def fake_pixabay(text: str):
            pix_calls.append(text)
            return {"local_path": "/tmp/fake_broll.jpg", "title": "study notebook", "caption_label": "", "score": 25}

        res = resolve_podcast_cutaways(
            turns,
            assets,
            cutaway_mode="verified_and_pixabay",
            default_display_mode="showcase_panel",
            exclude_restricted=True,
            pixabay_resolver=fake_pixabay,
        )
        by_turn = {d["turn_index"]: d for d in res["decisions"]}
        self.assertEqual(by_turn[1]["tier"], "tier_2_pixabay")
        self.assertEqual(by_turn[1]["display_mode"], "popup_callout")
        self.assertEqual(by_turn[2]["tier"], "tier_1_verified")
        self.assertEqual(by_turn[2]["asset_id"], assets[0]["id"])
        # Zero-mismatch rule: specific concepts with no cleared verified asset get a
        # programmatic concept card — never the blocked slide, never Pixabay.
        self.assertEqual(by_turn[3]["tier"], "concept_card")
        self.assertEqual(by_turn[4]["tier"], "concept_card")
        self.assertEqual(by_turn[5]["tier"], "concept_card")
        self.assertEqual(res["used_asset_ids"], [assets[0]["id"]])
        # Pixabay must ONLY have been called for Turn 1 (never for medical turns 3, 4, 5!)
        self.assertEqual(len(pix_calls), 1)

        # verified_only mode never invokes Pixabay even on Turn 1
        pix_calls.clear()
        res_verified_only = resolve_podcast_cutaways(
            turns, assets, cutaway_mode="verified_only", exclude_restricted=True, pixabay_resolver=fake_pixabay,
        )
        self.assertEqual(len(pix_calls), 0)
        # 1 verified cutaway + 3 programmatic concept cards (no external asset involved).
        self.assertEqual(len(res_verified_only["cutaways"]), 4)


class BroadcastSafeZoneAndFiltergraphTests(unittest.TestCase):
    def test_all_three_broadcast_modes_never_overlap_watermark_or_captions_in_16x9_and_9x16(self) -> None:
        for width, height in ((1920, 1080), (1080, 1920)):
            zones = safe_zones(width, height)
            wm = zones["watermark"]
            caps = zones["captions"]
            for mode in ("showcase_panel", "popup_callout", "detail_pip"):
                for speaker in ("host_a", "host_b"):
                    geom = broadcast_layout_geometry(width, height, mode, speaker)
                    panel = geom["panel"]
                    # Panel stays strictly inside frame bounds with even dimensions
                    self.assertGreaterEqual(panel["x"], 0)
                    self.assertGreaterEqual(panel["y"], 0)
                    self.assertLessEqual(panel["x"] + panel["w"], width)
                    self.assertLessEqual(panel["y"] + panel["h"], height)
                    self.assertEqual(panel["w"] % 2, 0)
                    self.assertEqual(panel["h"] % 2, 0)
                    # Zero overlap with top-right watermark and bottom captions
                    self.assertFalse(rects_overlap(panel, wm), f"{mode} ({width}x{height}, {speaker}) panel overlapped watermark")
                    self.assertFalse(rects_overlap(panel, caps), f"{mode} ({width}x{height}, {speaker}) panel overlapped captions")
                    if mode == "detail_pip":
                        pip = geom["pip"]
                        self.assertIsNotNone(pip)
                        self.assertFalse(rects_overlap(pip, wm), f"detail_pip ({width}x{height}) PiP overlapped watermark")
                        self.assertFalse(rects_overlap(pip, caps), f"detail_pip ({width}x{height}) PiP overlapped captions")
                    else:
                        self.assertIsNone(geom["pip"])

    def test_filtergraph_and_real_ffmpeg_broadcast_render_16x9_and_9x16(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Create synthetic host avatars & verified histology slide
            host_a = root / "host_a.png"
            host_b = root / "host_b.png"
            slide = root / "trachea_slide.png"
            Image.new("RGB", (320, 320), (50, 95, 140)).save(host_a)
            Image.new("RGB", (320, 320), (145, 75, 95)).save(host_b)
            Image.new("RGB", (960, 600), (225, 185, 210)).save(slide)

            turns = parse_podcast_dialogue(
                "HOST_A: Look at the tracheal epithelium slide with apical cilia.\n"
                "HOST_B: Now let's zoom in closely on the goblet cells and basement membrane.\n"
            )
            synth = synthesize_dual_host_turns(turns, root / "audio", synthesizer=_fake_kokoro)
            timeline = synth["timeline"]
            t0 = timeline["turns"][0]
            t1 = timeline["turns"][1]

            cutaways = [
                {
                    "local_path": str(slide),
                    "display_mode": "showcase_panel",
                    "caption_label": "Trachea — Respiratory Epithelium (H&E)",
                    "speaker": "host_a",
                    "start": t0["start_sec"] + 0.15,
                    "end": t0["end_sec"] - 0.1,
                },
                {
                    "local_path": str(slide),
                    "display_mode": "detail_pip",
                    "caption_label": "Goblet Cells & Cilia Detail",
                    "speaker": "host_b",
                    "start": t1["start_sec"] + 0.15,
                    "end": t1["end_sec"] - 0.1,
                },
            ]

            # Verify camera direction switches cleanly to OTS plates during showcase_panel
            cams_16x9 = direct_cameras_from_turns(timeline, duration=timeline["total_duration_sec"], ratio="16:9", cutaways=cutaways)
            self.assertTrue(any(seg["camera"] == "host_a_ots_left" for seg in cams_16x9))
            cams_9x16 = direct_cameras_from_turns(timeline, duration=timeline["total_duration_sec"], ratio="9:16", cutaways=cutaways)
            self.assertTrue(any(seg["camera"] == "host_a_lower" for seg in cams_9x16))

            # Verify filtergraph structure directly
            ass_16 = write_podcast_captions_ass(timeline, root / "cap16.ass", width=1920, height=1080)
            steps, out_lbl = build_podcast_overlay_filtergraph(
                "[base]",
                [
                    {"input_index": 1, "rect": broadcast_layout_geometry(1920, 1080, "showcase_panel", "host_a")["panel"], "start": 0.2, "end": 1.6, "is_video": False},
                    {"input_index": 2, "rect": broadcast_layout_geometry(1920, 1080, "popup_callout", "host_b")["panel"], "start": 1.7, "end": 2.4, "is_video": False},
                    {
                        "input_index": 3,
                        "rect": broadcast_layout_geometry(1920, 1080, "detail_pip", "host_b")["panel"],
                        "pip_input_index": 4,
                        "pip_rect": broadcast_layout_geometry(1920, 1080, "detail_pip", "host_b")["pip"],
                        "start": 2.5,
                        "end": 3.5,
                        "is_video": False,
                    },
                ],
                wm_input_index=5,
                width=1920,
                height=1080,
                captions_ass=ass_16,
            )
            joined_fc = ";".join(steps)
            self.assertEqual(out_lbl, "[vfinal]")
            self.assertIn("enable='between(t,0.200,1.600)'", joined_fc)
            self.assertIn("enable='between(t,2.500,3.500)'", joined_fc)
            self.assertIn("[pip_2]", joined_fc)
            self.assertIn("subtitles='", joined_fc)
            self.assertIn("[wm_5]", joined_fc)

            # Real FFmpeg end-to-end render in both 16:9 and 9:16
            for ratio, expected_dim in (("16:9", "1920x1080"), ("9:16", "1080x1920")):
                w, h = (1080, 1920) if ratio == "9:16" else (1920, 1080)
                ass = write_podcast_captions_ass(timeline, root / f"cap_{w}x{h}.ass", width=w, height=h)
                out_mp4 = root / f"podcast_{w}x{h}.mp4"
                render_podcast_studio(
                    Path(synth["master_audio"]),
                    out_mp4,
                    male_source=host_a,
                    female_source=host_b,
                    ratio=ratio,
                    cutaways=cutaways,
                    turns_timeline=timeline,
                    captions_ass=ass,
                    title="Respiratory Histology Podcast",
                )
                self.assertTrue(out_mp4.is_file())
                probe = subprocess.check_output(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(out_mp4)],
                    text=True,
                ).strip()
                self.assertEqual(probe, expected_dim)

    def test_portrait_clinical_image_is_not_cropped_in_podcast_or_video_render(self) -> None:
        from studio_podcast import _render_glass_card_png
        from worker import render_scene

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Tall portrait clinical image (300x900) with bright red top band and bright green bottom band.
            # Any cover/crop scaling into a 16:9 canvas would chop off both the top and bottom bands.
            portrait = root / "leprosy_clinical.png"
            img = Image.new("RGB", (300, 900), (140, 140, 140))
            for y in range(0, 75):
                for x in range(300):
                    img.putpixel((x, y), (240, 20, 20))
            for y in range(825, 900):
                for x in range(300):
                    img.putpixel((x, y), (20, 235, 40))
            img.save(portrait)

            # 1. Podcast glass card (16:9-ish showcase panel) preserves both top red and bottom green bands
            card_out = root / "card.png"
            _render_glass_card_png(portrait, (740, 460), card_out, caption_label="Lepromatous Leprosy")
            rendered_card = np.asarray(Image.open(card_out).convert("RGB"))
            self.assertTrue(bool(((rendered_card[:, :, 0] > 180) & (rendered_card[:, :, 1] < 80) & (rendered_card[:, :, 2] < 80)).any()), "Top edge was cropped in podcast glass card")
            self.assertTrue(bool(((rendered_card[:, :, 1] > 170) & (rendered_card[:, :, 0] < 80) & (rendered_card[:, :, 2] < 90)).any()), "Bottom edge was cropped in podcast glass card")

            # 2. Standard video render_scene with still image into 16:9 preserves both top red and bottom green bands
            audio = root / "voice.wav"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=1", "-ac", "1", str(audio)],
                check=True,
            )
            srt = root / "sub.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nClinical finding.\n", encoding="utf-8")
            clip = render_scene({"scene_number": 1, "format": "16:9"}, portrait, audio, srt, root, duration=1.0, size=(640, 360))
            frame_png = root / "frame.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", "0.5", "-i", str(clip), "-frames:v", "1", str(frame_png)],
                check=True,
            )
            rendered_frame = Image.open(frame_png).convert("RGB")
            # Sample center column where the portrait image sits inside the 16:9 letterboxed frame
            cx = rendered_frame.width // 2
            col_pixels = [rendered_frame.getpixel((cx, y)) for y in range(rendered_frame.height)]
            self.assertTrue(any(r > 170 and g < 90 and b < 90 for r, g, b in col_pixels[:45]), "Top of portrait image was cropped in render_scene")
            self.assertTrue(any(g > 160 and r < 90 and b < 100 for r, g, b in col_pixels[-45:]), "Bottom of portrait image was cropped in render_scene")

    def test_fetch_verified_podcast_assets_paginates_past_500_rows(self) -> None:
        from worker import fetch_verified_podcast_assets

        rows = [
            {
                "id": f"asset-{i:04d}",
                "owner_email": "creator@lenxiq.test",
                "title": "Lepromatous Leprosy" if i == 1016 else f"Slide {i}",
                "verified": True,
                "updated_at": "2026-12-30T00:00:00Z",
            }
            for i in range(1020)
        ]
        seen_ranges: list[tuple[int, int]] = []

        class _Resp:
            def __init__(self, data):
                self.data = data

        class _Query:
            def __init__(self, data):
                self._data = data
                self._start = 0
                self._end = len(data) - 1

            def select(self, *_args, **_kwargs):
                return self

            def eq(self, col, val):
                self._data = [r for r in self._data if r.get(col) == val]
                return self

            def order(self, *_args, **_kwargs):
                return self

            def range(self, start: int, end: int):
                self._start = start
                self._end = end
                seen_ranges.append((start, end))
                return self

            def execute(self):
                return _Resp(self._data[self._start : self._end + 1])

        class _Client:
            def table(self, _name: str):
                return _Query(rows)

        fetched = fetch_verified_podcast_assets(_Client(), owner_email="creator@lenxiq.test")
        self.assertEqual(seen_ranges, [(0, 499), (500, 999), (1000, 1499)])
        self.assertEqual(len(fetched), 1020)
        self.assertTrue(any(item["id"] == "asset-1016" for item in fetched))


if __name__ == "__main__":
    unittest.main()
