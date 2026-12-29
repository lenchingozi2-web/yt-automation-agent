"""Unit & integration tests for AI Cinema Full Cinema CTA/routing, global watermark, thumbnail selector, and Podcast fixes."""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import numpy as np
from PIL import Image

import studio_media
import studio_modal_video
import studio_podcast
import studio_watermark
import worker
from tests.test_ai_cinema_contract import _load_wan_engine

wan_engine = _load_wan_engine()


def _make_test_video(path: Path, width: int = 640, height: int = 360) -> None:
    """Create a 6s video: 1.5s black -> 3.0s crisp colorful pattern -> 1.5s black."""
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=24:d=1.5",
            "-f", "lavfi", "-i", f"testsrc2=s={width}x{height}:r=24:d=3.0",
            "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=24:d=1.5",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            str(path),
        ],
        check=True,
        timeout=30,
    )


def _make_solid_clip(path: Path, color: str = "0x101820", width: int = 640, height: int = 360, duration: float = 2.0) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={width}x{height}:r=24:d={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            str(path),
        ],
        check=True,
        timeout=20,
    )


def _make_wav(path: Path, duration: float = 2.0, freq: int = 440) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={duration}",
            "-ac", "2", "-c:a", "pcm_s16le", str(path),
        ],
        check=True,
        timeout=20,
    )


class WatermarkTests(unittest.TestCase):
    def test_brand_watermark_asset_is_valid_rgba_png(self):
        asset = studio_watermark.resolve_watermark_asset()
        self.assertIsNotNone(asset)
        assert asset is not None
        self.assertTrue(asset.exists())
        self.assertEqual(asset.name, "watermark.png")
        with Image.open(asset) as img:
            self.assertEqual(img.mode, "RGBA")
            self.assertGreater(img.width, 100)
            self.assertGreater(img.height, 30)
            arr = np.asarray(img)
            alpha = arr[:, :, 3]
            self.assertEqual(int(alpha.min()), 0)
            self.assertGreater(int(alpha.max()), 150)

    def test_watermark_geometry_and_filter_for_landscape_and_portrait(self):
        geo_l = studio_watermark.watermark_geometry(1920, 1080)
        geo_p = studio_watermark.watermark_geometry(1080, 1920)
        self.assertGreaterEqual(geo_l["width"], 160)
        self.assertLessEqual(geo_l["width"], 260)
        self.assertGreaterEqual(geo_p["width"], 170)
        self.assertLessEqual(geo_p["width"], 260)
        self.assertGreaterEqual(geo_l["pad_x"], 18)
        self.assertGreaterEqual(geo_l["pad_y"], 18)
        self.assertGreaterEqual(geo_p["pad_x"], 18)
        self.assertGreaterEqual(geo_p["pad_y"], 22)
        self.assertEqual(geo_l["corner"], "top_right")

        wm_filters, wm_out = studio_watermark.watermark_overlay_filter("[base]", 3, 1920, 1080, output_label="[out]")
        joined = ";".join(wm_filters)
        self.assertEqual(wm_out, "[out]")
        self.assertIn("[3:v]scale=", joined)
        self.assertIn("flags=lanczos", joined)
        self.assertIn("overlay=W-w-", joined)

    def test_render_scene_applies_watermark_in_top_right_corner(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "bg.mp4"
            pcm = root / "voice.wav"
            srt = root / "subs.srt"
            _make_solid_clip(clip, color="0x101820", width=640, height=360, duration=2.0)
            _make_wav(pcm, duration=2.0)
            srt.write_text("1\n00:00:00,000 --> 00:00:01,800\nTesting watermark placement.\n", encoding="utf-8")

            out = worker.render_scene(
                {"scene_number": 1, "format": "16:9", "narration": "Testing watermark placement."},
                [clip],
                pcm,
                srt,
                root,
                duration=2.0,
                size=(640, 360),
                shot_frames=[60],
            )
            self.assertTrue(out.exists())
            frame_png = root / "frame.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", "1.0", "-i", str(out), "-frames:v", "1", str(frame_png)],
                check=True,
                timeout=20,
            )
            with Image.open(frame_png) as img:
                rgb = np.asarray(img.convert("RGB"))
            geo = studio_watermark.watermark_geometry(640, 360)
            wm_w, pad_x, pad_y = geo["width"], geo["pad_x"], geo["pad_y"]
            wm_region = rgb[pad_y : pad_y + 30, 640 - pad_x - wm_w : 640 - pad_x]
            bg_color = np.array([16, 24, 32], dtype=np.int16)
            diff = np.abs(wm_region.astype(np.int16) - bg_color).max(axis=2)
            self.assertGreater(int((diff > 30).sum()), 30, "Watermark should be visibly composited in top-right corner")


class GlobalThumbnailModeTests(unittest.TestCase):
    def test_extract_video_frame_thumbnail_avoids_black_frames_and_meets_youtube_specs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "sample.mp4"
            _make_test_video(video, 640, 360)

            for ratio, expected_size in [("16:9", (1280, 720)), ("9:16", (1080, 1920))]:
                thumb = root / f"auto-{expected_size[0]}.jpg"
                studio_media.extract_video_frame_thumbnail(video, thumb, ratio=ratio)
                self.assertTrue(thumb.exists())
                self.assertLess(thumb.stat().st_size, 2_000_000)
                with Image.open(thumb) as img:
                    self.assertEqual(img.size, expected_size)
                    self.assertEqual(img.format, "JPEG")
                    mean_luma = float(np.asarray(img.convert("L")).mean())
                    self.assertGreater(mean_luma, 35.0, "Auto frame extractor must skip black intro/outro frames")
                studio_media.verify_thumbnail(thumb, ratio)

    def test_prepare_selected_thumbnail_respects_mode_and_falls_back_on_error(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "sample.mp4"
            _make_test_video(video, 640, 360)
            out_brand = root / "brand.jpg"
            out_auto = root / "auto.jpg"
            out_fallback = root / "fallback.jpg"
            video_meta = {"title": "Why Bridges Stay Standing"}

            kind_brand = worker.prepare_selected_thumbnail(
                {"thumbnail_mode": "brand", "thumbnail_title": "Why Bridges Stand"},
                video_meta,
                out_brand,
                "16:9",
                video_path=video,
            )
            self.assertEqual(kind_brand, "branded")
            studio_media.verify_thumbnail(out_brand, "16:9")

            kind_auto = worker.prepare_selected_thumbnail(
                {"thumbnail_mode": "video_frame", "thumbnail_title": "Why Bridges Stand"},
                video_meta,
                out_auto,
                "16:9",
                video_path=video,
            )
            self.assertEqual(kind_auto, "video_frame")
            studio_media.verify_thumbnail(out_auto, "16:9")

            with mock.patch.object(worker, "extract_video_frame_thumbnail", side_effect=RuntimeError("corrupt frame")):
                kind_fb = worker.prepare_selected_thumbnail(
                    {"thumbnail_mode": "video_frame", "thumbnail_title": "Why Bridges Stand"},
                    video_meta,
                    out_fallback,
                    "16:9",
                    video_path=video,
                )
            self.assertEqual(kind_fb, "branded")
            studio_media.verify_thumbnail(out_fallback, "16:9")


class FullCinemaAndModalTests(unittest.TestCase):
    def test_full_cinema_cta_never_uses_legacy_presenter_avatar(self):
        narration = "Like this video and subscribe to LenxiQ for more."
        self.assertTrue(worker.is_subscription_prompt(narration))
        cues = [(0.0, 4.5, narration)]

        # Standard Auto Video schedules CTA on legacy presenter
        auto_slots = worker.presenter_shot_plan(cues, 5.0, 5.0, narration, allow_cta=True)
        self.assertTrue(any(is_cta for _, _, is_cta in auto_slots))

        # Full Cinema passes allow_cta=False so legacy presenter avatar is never spliced in
        cinema_slots = worker.presenter_shot_plan(cues, 5.0, 5.0, narration, allow_cta=False)
        self.assertTrue(len(cinema_slots) >= 1)
        self.assertFalse(any(is_cta for _, _, is_cta in cinema_slots))

        # Presenter quality gate accepts 0 legacy CTA seconds when allow_ai_cinema_cta=True
        quality = worker.presenter_visual_quality([(5.0, True), (5.0, True)], 0.0, allow_ai_cinema_cta=True)
        self.assertEqual(quality["stock_fraction"], 1.0)
        self.assertEqual(quality["cta_mode"], "ai_cinema")
        self.assertEqual(quality["subscription_presenter_seconds"], 0.0)

    def test_cinema_beat_prompt_and_mode_selection(self):
        prompts = [
            studio_modal_video.build_cinema_beat_prompt(
                "Stonecutters carve a ventilation shaft deep underground.",
                "Anamorphic 35mm documentary realism",
                beat_offset=offset,
                include_presenter=False,
                is_cta=False,
            )
            for offset in range(4)
        ]
        # Story beats with include_presenter=False must NEVER emit face-suppressing "no presenter"
        for p in prompts:
            self.assertIn("Anamorphic 35mm documentary realism", p)
            self.assertNotIn("no presenter", p.lower())
            self.assertIn("crystal-clear air", p.lower())
            self.assertIn("visible faces", p.lower())
        # Consecutive beats must vary across wide, medium, medium close-up, and tight close-up
        joined = "\n".join(p.lower() for p in prompts)
        self.assertIn("wide establishing shot", joined)
        self.assertIn("medium shot", joined)
        self.assertIn("medium close-up", joined)
        self.assertIn("tight expressive close-up", joined)

        cta_prompt = studio_modal_video.build_cinema_beat_prompt(
            "Like this video and subscribe to LenxiQ for more.",
            "Anamorphic 35mm documentary realism",
            beat_offset=4,
            include_presenter=False,
            is_cta=True,
            title="Mirror Engineering",
        )
        self.assertIn("Anamorphic 35mm documentary realism", cta_prompt)
        self.assertIn("no studio host speaking to camera", cta_prompt.lower())
        self.assertIn("crystal-clear air", cta_prompt.lower())

        t2v_job = studio_modal_video.build_modal_job(
            "vid-1",
            1,
            {"beat_index": 1, "source": "ai_t2v", "prompt": prompts[0], "duration_sec": 5},
            "hd_720p",
            portrait=False,
            r2_put_url="https://r2.example/1",
        )
        i2v_job = studio_modal_video.build_modal_job(
            "vid-1",
            1,
            {"beat_index": 2, "source": "ai_i2v_chain", "prompt": "Follow-up shot", "duration_sec": 5},
            "hd_720p",
            portrait=False,
            r2_put_url="https://r2.example/2",
        )
        self.assertEqual(t2v_job["mode"], "t2v")
        self.assertEqual(i2v_job["mode"], "i2v")
        for term in ("hazy", "foggy", "blurry", "distant tiny figures", "faceless"):
            self.assertIn(term, t2v_job["negative_prompt"].lower())

    def test_no_empty_or_ai_cinema_drawbox_stripe_and_thumbnail_band_rejection(self):
        # 1. AI Cinema must NEVER emit a callout drawbox even if a stale template layout was attached
        steps, out_label = worker._callout_card_filters(
            "[visuals]",
            {"display_type": "text_callout_card", "callout_text": "Subscribe now"},
            custom_creation=False,
            ai_cinema=True,
            width=1920,
            height=1080,
        )
        self.assertEqual(steps, [])
        self.assertEqual(out_label, "[visuals]")

        # 2. Even in Custom Video, an empty text_callout_card (no callout_text) must NEVER emit an empty drawbox
        steps_empty, out_empty = worker._callout_card_filters(
            "[visuals]",
            {"display_type": "text_callout_card", "overlay_text_style": "high-contrast CTA card"},
            custom_creation=True,
            ai_cinema=False,
            width=1920,
            height=1080,
        )
        self.assertEqual(steps_empty, [])
        self.assertEqual(out_empty, "[visuals]")

        # 3. Custom Video with explicit callout_text emits BOTH drawbox AND drawtext together
        steps_text, out_text = worker._callout_card_filters(
            "[visuals]",
            {"display_type": "text_callout_card", "callout_text": "Key Takeaway"},
            custom_creation=True,
            ai_cinema=False,
            width=1920,
            height=1080,
        )
        self.assertEqual(out_text, "[callout]")
        self.assertIn("drawbox=", steps_text[0])
        self.assertIn("drawtext=", steps_text[0])

        # 4. Real AI Cinema render_scene with a stale Scene 4 text_callout_card layout must have NO dark horizontal stripe
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ai_clip = root / "ai_004_01.mp4"
            pcm = root / "voice.wav"
            srt = root / "subs.srt"
            _make_solid_clip(ai_clip, color="0xb8a890", width=640, height=360, duration=2.0)
            _make_wav(pcm, duration=2.0)
            srt.write_text("1\n00:00:00,000 --> 00:00:01,500\nClean cinema frame.\n", encoding="utf-8")

            rendered = worker.render_scene(
                {"scene_number": 4, "format": "16:9", "narration": "Clean cinema frame."},
                [ai_clip],
                pcm,
                srt,
                root,
                duration=2.0,
                size=(640, 360),
                shot_frames=[60],
                ai_cinema=True,
                custom_creation=False,
                layout={"display_type": "text_callout_card"},
            )
            frame_png = root / "frame.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", "1.0", "-i", str(rendered), "-frames:v", "1", str(frame_png)],
                check=True,
                timeout=20,
            )
            with Image.open(frame_png) as img:
                gray = np.asarray(img.convert("L"), dtype=np.float32)
            # Middle band (y=38%..62%) should remain bright (~170+), NOT darkened to ~55 by an empty drawbox!
            top_luma = float(gray[40:100, 120:520].mean())
            mid_luma = float(gray[145:215, 120:520].mean())
            self.assertLess(abs(top_luma - mid_luma), 12.0, "AI Cinema Scene 4 must not have a dark horizontal stripe")

        # 5. Thumbnail frame scorer must strongly penalize frames with a semi-transparent dark horizontal stripe
        clean_arr = np.zeros((360, 640, 3), dtype=np.uint8)
        yy, xx = np.mgrid[0:360, 0:640]
        clean_arr[:, :, 0] = np.clip(110 + 40 * np.sin(xx / 18.0) + 30 * np.cos(yy / 20.0), 30, 220).astype(np.uint8)
        clean_arr[:, :, 1] = np.clip(130 + 35 * np.cos(xx / 15.0) - 25 * np.sin(yy / 17.0), 30, 220).astype(np.uint8)
        clean_arr[:, :, 2] = np.clip(105 + 30 * np.sin((xx + yy) / 22.0), 30, 220).astype(np.uint8)
        striped_arr = clean_arr.copy()
        striped_arr[137:223, 35:605] = (striped_arr[137:223, 35:605].astype(np.float32) * 0.32).astype(np.uint8)
        clean_score = studio_media._score_video_frame(Image.fromarray(clean_arr, mode="RGB"))
        striped_score = studio_media._score_video_frame(Image.fromarray(striped_arr, mode="RGB"))
        self.assertGreater(clean_score - striped_score, 150.0, "Banded frame must be heavily penalized vs clean frame")

    def test_bt709_color_metadata_and_resolution_flow_shift(self):
        enc_args = worker.video_encoder(ai_cinema=True)
        self.assertIn("-colorspace", enc_args)
        self.assertIn("bt709", enc_args)
        self.assertIn("-color_range", enc_args)
        self.assertIn("tv", enc_args)
        self.assertEqual(wan_engine._flow_shift_for(832, 480), 3.0)
        self.assertEqual(wan_engine._flow_shift_for(1280, 704), 5.0)

        with TemporaryDirectory() as tmp:
            clip = Path(tmp) / "wan_bt709.mp4"
            frames = [np.full((64, 64, 3), 128, dtype=np.uint8) for _ in range(5)]
            wan_engine._encode_h264(frames, clip, 64, 64, 24)
            probe_out = subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=color_space,color_primaries,color_transfer,color_range",
                 "-of", "json", str(clip)],
                text=True,
                timeout=15,
            )
            stream = json.loads(probe_out)["streams"][0]
            self.assertEqual(stream.get("color_space"), "bt709")
            self.assertEqual(stream.get("color_primaries"), "bt709")
            self.assertEqual(stream.get("color_transfer"), "bt709")
            self.assertEqual(stream.get("color_range"), "tv")

    def test_wan_engine_respects_explicit_t2v_vs_i2v_mode(self):
        engine = wan_engine.Wan22Engine()
        calls: list[str] = []

        class _FakeEvent:
            def record(self):
                pass

            def elapsed_time(self, _other):
                return 100.0

        class _FakeGenerator:
            def __init__(self, device=None):
                self.device = device

            def manual_seed(self, _seed):
                return self

        class _FakeCuda:
            def reset_peak_memory_stats(self):
                pass

            def Event(self, enable_timing=True):
                return _FakeEvent()

            def synchronize(self):
                pass

            def max_memory_allocated(self):
                return 0

            def max_memory_reserved(self):
                return 0

            def empty_cache(self):
                pass

            def ipc_collect(self):
                pass

            def device(self, _dev):
                class _Ctx:
                    def __enter__(self):
                        return None
                    def __exit__(self, *args):
                        return False
                return _Ctx()

        class _FakeTorch:
            cuda = _FakeCuda()
            Generator = _FakeGenerator

        engine.torch = _FakeTorch()
        engine.device = "cpu"

        class _FakeOut:
            def __init__(self, frames):
                self.frames = [frames]

        def fake_t2v(**kwargs):
            calls.append("t2v")
            return _FakeOut(np.full((2, kwargs["height"], kwargs["width"], 3), 0.4, dtype=np.float32))

        def fake_i2v(**kwargs):
            calls.append("i2v")
            return _FakeOut(np.full((2, kwargs["height"], kwargs["width"], 3), 0.6, dtype=np.float32))

        engine.t2v = fake_t2v
        engine.i2v = fake_i2v

        jobs = [
            studio_modal_video.build_modal_job(
                "vid-1", 1, {"beat_index": 1, "source": "ai_t2v", "prompt": "Shot one", "duration_sec": 5},
                "eco_480p", portrait=False, r2_put_url="https://r2.example/1",
            ),
            studio_modal_video.build_modal_job(
                "vid-1", 2, {"beat_index": 2, "source": "ai_t2v", "prompt": "Unrelated cut two", "duration_sec": 5},
                "eco_480p", portrait=False, r2_put_url="https://r2.example/2",
            ),
            studio_modal_video.build_modal_job(
                "vid-1", 2, {"beat_index": 3, "source": "ai_i2v_chain", "prompt": "Continuation three", "duration_sec": 5},
                "eco_480p", portrait=False, r2_put_url="https://r2.example/3",
            ),
        ]

        with mock.patch.object(wan_engine, "_encode_h264", side_effect=lambda frames, out, w, h, fps: Path(out).write_bytes(b"mp4")), \
             mock.patch.object(wan_engine, "_upload_r2"):
            result = engine.render_chunk(jobs)
        self.assertEqual(calls, ["t2v", "t2v", "i2v"])
        self.assertEqual(len(result), 3)
        self.assertTrue(all(item["status"] == "uploaded" and item["error"] is None for item in result))

    def test_modal_http_client_retries_transient_503_then_succeeds(self):
        responses = [
            mock.Mock(status_code=503, text="temporarily overloaded", reason="Service Unavailable"),
            mock.Mock(status_code=200, text=json.dumps({"call_id": "fc-ok12345"}), json=lambda: {"call_id": "fc-ok12345"}),
        ]
        client = studio_modal_video.ModalHttpClient("https://modal.example", "secret-token")
        with mock.patch.object(client.session, "post", side_effect=responses) as post_mock, \
             mock.patch.object(studio_modal_video.time, "sleep"):
            call_id = client.submit([{"job_id": "j1", "chunk_index": 1, "beats": []}])
        self.assertEqual(call_id, "fc-ok12345")
        self.assertEqual(post_mock.call_count, 2)


class PodcastQualityTests(unittest.TestCase):
    def test_direct_cameras_cutaways_never_overlap_or_drift_duration(self):
        # 45s single-speaker voiced stretch at studio_podcast.FPS (25 fps)
        n = 45 * studio_podcast.FPS
        voiced = np.ones(n, dtype=bool)
        energy = np.full(n, 0.5, dtype=float)
        speakers = [0] * n
        shots = studio_podcast.direct_cameras(
            voiced,
            energy,
            speakers,
            duration=45.0,
            speaker_count=2,
            listener_reactions=True,
            speaker_layout="dynamic_studio",
        )
        self.assertTrue(any(shot["camera"] == "cutaway" for shot in shots))
        prev_end = 0.0
        for shot in shots:
            self.assertAlmostEqual(shot["start"], prev_end, places=3)
            self.assertGreater(shot["end"], shot["start"])
            prev_end = shot["end"]
        self.assertAlmostEqual(prev_end, 45.0, places=3)

    def test_podcast_thumbnail_matches_youtube_resolution_in_landscape_and_portrait(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            host_a = root / "host_a.png"
            host_b = root / "host_b.png"
            Image.new("RGB", (400, 400), color=(45, 70, 95)).save(host_a)
            Image.new("RGB", (400, 400), color=(95, 65, 45)).save(host_b)

            for ratio, expected in [("16:9", (1280, 720)), ("9:16", (1080, 1920))]:
                thumb = root / f"pod-{expected[0]}.jpg"
                studio_podcast.render_podcast_thumbnail(
                    host_a, host_b, thumb, title="Future of Medical Robotics", ratio=ratio
                )
                with Image.open(thumb) as img:
                    self.assertEqual(img.size, expected)
                studio_media.verify_thumbnail(thumb, ratio)


if __name__ == "__main__":
    unittest.main()
