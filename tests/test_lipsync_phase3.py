"""Unit & integration tests for Phase 3: Budget-Safe MuseTalk v1.5 Lip-Sync Worker."""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import studio_lipsync as lipsync
import studio_podcast as podcast
import studio_podcast_engine as engine


def _write_sine_wav(path: Path, duration: float, freq: float = 220.0, amp: float = 0.35, rate: int = 24000) -> Path:
    n = max(1, int(round(duration * rate)))
    t = np.arange(n, dtype=np.float32) / rate
    pcm = (np.sin(2.0 * np.pi * freq * t) * amp * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return path


def _write_test_mp4(path: Path, width: int, height: int, duration: float, fps: int = 25, color: str = "0x385880") -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={width}x{height}:r={fps}:d={duration:.3f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            str(path),
        ],
        check=True,
        timeout=60,
    )
    return path


def _load_modal_modules():
    """Import modal_worker.musetalk_engine & modal_worker.wan_engine without GPU or live Modal SDK."""
    fake_modal = types.ModuleType("modal")

    class _FakeImage:
        @classmethod
        def debian_slim(cls, **_kwargs):
            return cls()

        def apt_install(self, *_args, **_kwargs):
            return self

        def pip_install(self, *_args, **_kwargs):
            return self

    class _FakeApp:
        def __init__(self, name):
            self.name = name

        def cls(self, **_kwargs):
            return lambda target: target

        def function(self, **_kwargs):
            return lambda target: target

    class _FakeVolume:
        @classmethod
        def from_name(cls, *_args, **_kwargs):
            return cls()

        def reload(self):
            return None

        def commit(self):
            return None

    class _FakeSecret:
        @classmethod
        def from_name(cls, *_args, **_kwargs):
            return cls()

    class _FakeFunctionCall:
        @classmethod
        def from_id(cls, _call_id):
            raise RuntimeError("stubbed")

    fake_modal.App = _FakeApp
    fake_modal.Image = _FakeImage
    fake_modal.Volume = _FakeVolume
    fake_modal.Secret = _FakeSecret
    fake_modal.FunctionCall = _FakeFunctionCall
    fake_modal.enter = lambda **_kwargs: (lambda fn: fn)
    fake_modal.method = lambda **_kwargs: (lambda fn: fn)
    fake_modal.asgi_app = lambda **_kwargs: (lambda fn: fn)

    with patch.dict(sys.modules, {"modal": fake_modal}):
        mt = importlib.import_module("modal_worker.musetalk_engine")
        wan = importlib.import_module("modal_worker.wan_engine")
        return mt, wan


class ModalMuseTalkWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mt, cls.wan = _load_modal_modules()

    def test_musetalk_engine_is_defined_in_module_global_scope(self) -> None:
        cls_obj = self.wan.MuseTalkEngine
        self.assertEqual(cls_obj.__qualname__, "MuseTalkEngine")
        self.assertEqual(cls_obj.__module__, "modal_worker.wan_engine")
        self.assertNotIn("<locals>", cls_obj.__qualname__)

    def test_payload_validation_and_authenticated_fastapi_endpoints(self) -> None:
        valid_payload = {
            "jobs": [
                {
                    "turn_id": "vid1-t001",
                    "source_url": "https://acct.r2.cloudflarestorage.com/b/src.png?X-Amz-Signature=abc",
                    "source_kind": "image",
                    "audio_url": "https://acct.r2.cloudflarestorage.com/b/aud.wav?X-Amz-Signature=def",
                    "r2_put_url": "https://acct.r2.cloudflarestorage.com/b/out.mp4?X-Amz-Signature=ghi",
                    "fps": 25,
                    "bbox_shift": 0,
                    "batch_size": 8,
                }
            ]
        }
        parsed = self.mt.parse_lipsync_submit_payload(valid_payload)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["turn_id"], "vid1-t001")

        # Reject non-HTTPS, bad fps, bad bbox_shift, empty batch
        with self.assertRaises(ValueError):
            self.mt.parse_lipsync_submit_payload({"jobs": []})
        with self.assertRaises(ValueError):
            bad = dict(valid_payload["jobs"][0], source_url="http://insecure.example/a.png")
            self.mt.validate_lipsync_job(bad)
        with self.assertRaises(ValueError):
            bad = dict(valid_payload["jobs"][0], fps=60)
            self.mt.validate_lipsync_job(bad)

        # Verify FastAPI /lipsync/submit & /lipsync/status reuse LENXIQ_MODAL_AUTH_TOKEN
        from fastapi.testclient import TestClient

        fake_call = types.SimpleNamespace(object_id="fc-lipsync123")
        spawn_mock = Mock(return_value=fake_call)
        get_call_mock = Mock(
            return_value=types.SimpleNamespace(
                get=lambda timeout=0: [{"turn_id": "vid1-t001", "status": "uploaded", "gpu_seconds": 2.5, "estimated_cost_usd": 0.000555}]
            )
        )
        web = self.wan._create_fastapi_app(spawn_lipsync=spawn_mock, get_function_call=get_call_mock)
        client = TestClient(web)

        with patch.dict(os.environ, {"LENXIQ_MODAL_AUTH_TOKEN": "super-secret-token"}):
            unauth = client.post("/lipsync/submit", json=valid_payload)
            self.assertEqual(unauth.status_code, 401)

            ok_sub = client.post(
                "/lipsync/submit",
                headers={"Authorization": "Bearer super-secret-token"},
                json=valid_payload,
            )
            self.assertEqual(ok_sub.status_code, 200)
            self.assertEqual(ok_sub.json()["call_id"], "fc-lipsync123")
            spawn_mock.assert_called_once()

            ok_stat = client.get(
                "/lipsync/status",
                headers={"Authorization": "Bearer super-secret-token"},
                params={"call_id": "fc-lipsync123"},
            )
            self.assertEqual(ok_stat.status_code, 200)
            self.assertEqual(ok_stat.json()["status"], "completed")
            self.assertEqual(ok_stat.json()["results"][0]["status"], "uploaded")

    def test_feathered_lower_face_blend_preserves_upper_face_and_bt709_encoding(self) -> None:
        base = np.full((256, 256, 3), 40, dtype=np.uint8)
        synth = np.full((128, 128, 3), 220, dtype=np.uint8)
        blended = self.mt.blend_lipsync_face(base, synth, (64, 64, 192, 192))

        # Background outside bbox is untouched.
        self.assertTrue(np.array_equal(blended[:64, :], base[:64, :]))
        # Upper face (eyes/forehead top 30% of bbox) stays locked to original frame for stability.
        self.assertTrue(np.allclose(blended[64:96, 64:192], 40, atol=2))
        # Outer 2px seam border stays locked to base plate (no hard rectangular seam).
        self.assertTrue(np.array_equal(blended[64:66, 64:192], base[64:66, 64:192]))
        # Mouth center in lower face reflects synthesized pixels smoothly.
        mouth_center = int(blended[154, 128, 0])
        self.assertGreater(mouth_center, 180)

        with tempfile.TemporaryDirectory() as tmp:
            out_mp4 = Path(tmp) / "bt709.mp4"
            self.mt.encode_lipsync_h264([blended] * 10, out_mp4, 256, 256, 25)
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", str(out_mp4)],
                capture_output=True, text=True, check=True,
            )
            stream = json.loads(probe.stdout)["streams"][0]
            self.assertEqual(stream.get("color_space"), "bt709")
            self.assertEqual(stream.get("color_primaries"), "bt709")
            self.assertEqual(stream.get("color_transfer"), "bt709")
            self.assertEqual(stream.get("color_range"), "tv")


class SelectiveTurnAndFallbackTests(unittest.TestCase):
    def test_selective_router_skips_silence_listener_reactions_and_off_camera_cutaways(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            wav_a = _write_sine_wav(work / "turn_001_host_a.wav", 6.0)
            wav_b = _write_sine_wav(work / "turn_002_host_b.wav", 4.0)
            wav_c = _write_sine_wav(work / "turn_003_host_a.wav", 3.0)
            wav_silent = _write_sine_wav(work / "turn_004_host_b.wav", 2.0, amp=0.0)

            timeline = {
                "engine": "dual_kokoro",
                "turns": [
                    {"index": 1, "speaker": "host_a", "start_ms": 0, "end_ms": 6000, "audio_file": str(wav_a), "rms_mean": 0.2},
                    # 350ms conversational silence gap between turn 1 (6000ms) and turn 2 (6350ms)
                    {"index": 2, "speaker": "host_b", "start_ms": 6350, "end_ms": 10350, "audio_file": str(wav_b), "rms_mean": 0.22},
                    {"index": 3, "speaker": "host_a", "start_ms": 10600, "end_ms": 13600, "audio_file": str(wav_c), "rms_mean": 0.25},
                    {"index": 4, "speaker": "host_b", "start_ms": 14000, "end_ms": 16000, "audio_file": str(wav_silent), "rms_mean": 0.0},
                ],
            }
            director = [
                {"start": 0.0, "end": 2.5, "camera": "host_a_med"},
                # Listener reaction shot of Host B while Host A is still speaking!
                {"start": 2.5, "end": 4.0, "camera": "host_b_med"},
                {"start": 4.0, "end": 6.0, "camera": "host_a_tight"},
                # Pure off-camera legacy cutaway during first half of Host B's turn
                {"start": 6.35, "end": 8.35, "camera": "cutaway"},
                {"start": 8.35, "end": 10.35, "camera": "host_b_ots_right"},
                # detail_pip cutaway during Host A's turn 3 (Host A IS visible in PiP bubble)
                {"start": 10.6, "end": 13.6, "camera": "wide"},
            ]
            cutaways = [
                {"start": 10.6, "end": 13.6, "display_mode": "detail_pip", "speaker": "host_a", "local_path": "slide.png"},
            ]

            selected, skipped = lipsync.select_podcast_lipsync_windows(timeline, director, cutaways)
            skip_reasons = [item["reason"] for item in skipped]
            self.assertIn("listener_reaction", skip_reasons)
            self.assertIn("off_camera_cutaway", skip_reasons)
            self.assertIn("silence_or_short", skip_reasons)

            # Turn 1 splits cleanly around listener reaction: [0.0, 2.5] and [4.0, 6.0]
            t1_wins = [w for w in selected if w["turn_index"] == 1]
            self.assertEqual(len(t1_wins), 2)
            self.assertAlmostEqual(t1_wins[0]["audio_offset_sec"], 0.0, places=2)
            self.assertAlmostEqual(t1_wins[1]["audio_offset_sec"], 4.0, places=2)

            # Turn 2 only lip-syncs the visible OTS half [8.35, 10.35]
            t2_wins = [w for w in selected if w["turn_index"] == 2]
            self.assertEqual(len(t2_wins), 1)
            self.assertAlmostEqual(t2_wins[0]["start"], 8.35, places=2)
            self.assertAlmostEqual(t2_wins[0]["audio_offset_sec"], 2.0, places=2)

            # Turn 3 routes cleanly to detail_pip placement
            t3_wins = [w for w in selected if w["turn_index"] == 3]
            self.assertEqual(len(t3_wins), 1)
            self.assertEqual(t3_wins[0]["placement"], "detail_pip")

    def test_content_hash_cache_transient_retries_budget_cap_and_no_face_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cache_dir = work / "cache"
            src_png = work / "host_a.png"
            Image.new("RGB", (256, 256), (90, 70, 60)).save(src_png)
            aud_wav = _write_sine_wav(work / "turn_1.wav", 1.5)
            rendered_mp4 = _write_test_mp4(work / "modal_out.mp4", 256, 256, 1.5, fps=25)

            # 1. Transient 503 retry succeeds on ModalLipsyncClient
            post_attempts = {"count": 0}
            fake_session = Mock()

            def _fake_post(_url, **_kwargs):
                post_attempts["count"] += 1
                resp = Mock()
                if post_attempts["count"] == 1:
                    resp.status_code = 503
                    resp.text = "temporarily unavailable"
                    resp.json.side_effect = ValueError("not json")
                    return resp
                resp.status_code = 200
                resp.json.return_value = {"call_id": "fc-retryok1"}
                return resp

            fake_session.post.side_effect = _fake_post
            client = lipsync.ModalLipsyncClient("https://example.modal.run/submit", "tok123", session=fake_session, retry_backoff=0.0)
            self.assertEqual(client.submit([{"turn_id": "a"}]), "fc-retryok1")
            self.assertEqual(post_attempts["count"], 2)

            # 2. First run hits Modal & writes ledger; second run hits content-hash cache with 0 GPU calls!
            fake_s3 = Mock()
            fake_s3.generate_presigned_url.side_effect = lambda _op, Params, ExpiresIn=900: f"https://r2.example/{Params['Key']}?sig=1"

            def _fake_download(_bucket, _key, target):
                Path(target).write_bytes(rendered_mp4.read_bytes())

            fake_s3.download_file.side_effect = _fake_download

            ledger_updates: list[dict] = []

            class _FakeQuery:
                def __init__(self, rows):
                    self._rows = rows

                def select(self, *_a):
                    return self

                def eq(self, *_a):
                    return self

                def limit(self, *_a):
                    return self

                def update(self, payload):
                    ledger_updates.append(payload)
                    return self

                def execute(self):
                    return types.SimpleNamespace(data=self._rows)

            class _FakeDb:
                def __init__(self, monthly_usd: float, allow_reserve: bool = True):
                    self.monthly_usd = monthly_usd
                    self.allow_reserve = allow_reserve

                def table(self, _name):
                    return _FakeQuery([{"actual_usd": self.monthly_usd, "estimated_usd": self.monthly_usd, "status": "completed"}])

                def rpc(self, _fn, _params):
                    return types.SimpleNamespace(
                        execute=lambda: types.SimpleNamespace(
                            data=[{"allowed": self.allow_reserve, "reservation_id": "res-001" if self.allow_reserve else None}]
                        )
                    )

            mock_modal = Mock()
            mock_modal.submit.return_value = "fc-batch1"
            mock_modal.status.return_value = [
                {
                    "turn_id": "vid42-t001",
                    "status": "uploaded",
                    "gpu_type": "L4",
                    "gpu_seconds": 1.25,
                    "estimated_cost_usd": round(1.25 * lipsync.MUSETALK_GPU_RATE_USD_PER_SEC, 6),
                    "face_detected": True,
                }
            ]

            window = [{"window_id": "t001", "source_path": src_png, "source_kind": "image", "audio_path": aud_wav, "duration_sec": 1.5}]
            r1 = lipsync.lipsync_turn_windows(
                "vid42", window, work_dir=work / "run1", cache_dir=cache_dir, modal=mock_modal, db=_FakeDb(1.0), s3=fake_s3, bucket="bkt",
            )
            self.assertEqual(r1["rendered"], 1)
            self.assertEqual(r1["cache_hits"], 0)
            self.assertTrue(r1["clips"]["t001"].is_file())
            self.assertEqual(len(ledger_updates), 1)
            self.assertAlmostEqual(ledger_updates[0]["gpu_seconds"], 1.25, places=2)

            # Second call with identical (visual, audio) hits cache — Modal submit is NOT called again!
            mock_modal.submit.reset_mock()
            r2 = lipsync.lipsync_turn_windows(
                "vid42", window, work_dir=work / "run2", cache_dir=cache_dir, modal=mock_modal, db=_FakeDb(1.0), s3=fake_s3, bucket="bkt",
            )
            self.assertEqual(r2["cache_hits"], 1)
            self.assertEqual(r2["rendered"], 0)
            mock_modal.submit.assert_not_called()

            # 3. Budget cap reached degrades gracefully without crashing
            aud_wav2 = _write_sine_wav(work / "turn_2.wav", 1.8, freq=330.0)
            window2 = [{"window_id": "t002", "source_path": src_png, "source_kind": "image", "audio_path": aud_wav2, "duration_sec": 1.8}]
            r_cap = lipsync.lipsync_turn_windows(
                "vid42", window2, work_dir=work / "run_cap", cache_dir=cache_dir, modal=mock_modal, db=_FakeDb(26.50, allow_reserve=False), s3=fake_s3, bucket="bkt",
            )
            self.assertTrue(r_cap["budget_cap_reached"])
            self.assertEqual(r_cap["fallback_count"], 1)
            self.assertEqual(r_cap["clips"], {})

            # 4. AI Cinema talking close-up returns status="no_face" -> graceful skip keeping original Wan2.2 clip
            wan_clip = _write_test_mp4(work / "wan_beat.mp4", 320, 180, 1.5, fps=24)
            no_face_modal = Mock()
            no_face_modal.submit.return_value = "fc-noface"
            no_face_modal.status.return_value = [
                {
                    "turn_id": "vid42-cinema_s001_b02",
                    "status": "no_face",
                    "gpu_type": "L4",
                    "gpu_seconds": 0.0,
                    "estimated_cost_usd": 0.0,
                    "face_detected": False,
                }
            ]
            cinema_res = lipsync.lipsync_ai_cinema_beat(
                "vid42", 1, 2, wan_clip, aud_wav2, duration_sec=1.5,
                work_dir=work / "cinema_ls", cache_dir=work / "cinema_cache",
                modal=no_face_modal, db=_FakeDb(1.0), s3=fake_s3, bucket="bkt",
            )
            self.assertFalse(cinema_res["applied"])
            self.assertEqual(cinema_res["reason"], "no_face")
            self.assertEqual(cinema_res["output_path"], wan_clip)
            # No wasted retries on explicit no_face
            self.assertEqual(no_face_modal.submit.call_count, 1)


class PodcastZeroDriftLipsyncRenderTests(unittest.TestCase):
    def test_filtergraph_ordering_and_real_ffmpeg_lipsync_broadcast_render(self) -> None:
        # 1. Verify filtergraph composites lip-sync at exact PTS BEFORE cutaways & watermark.
        steps, final_label = podcast.build_podcast_overlay_filtergraph(
            "[base]",
            overlay_specs=[
                {"input_index": 3, "rect": {"x": 960, "y": 150, "w": 880, "h": 620}, "start": 0.5, "end": 2.0, "is_video": False}
            ],
            wm_input_index=4,
            width=1920,
            height=1080,
            lipsync_overlays=[
                {"input_index": 1, "rect": {"x": 120, "y": 200, "w": 420, "h": 540}, "start": 0.0, "end": 2.0},
                {"input_index": 2, "rect": {"x": 1100, "y": 200, "w": 420, "h": 540}, "start": 2.25, "end": 4.25},
            ],
        )
        joined = ";".join(steps)
        self.assertEqual(final_label, "[vfinal]")
        self.assertIn("setpts=PTS-STARTPTS+(0.000000/TB)", joined)
        self.assertIn("setpts=PTS-STARTPTS+(2.250000/TB)", joined)
        self.assertLess(joined.index("[stage_ls_1]"), joined.index("[stage_0]"))
        self.assertLess(joined.index("[stage_0]"), joined.index("[wmout]"))

        # 2. Full end-to-end FFmpeg render with selective mocked lip-sync + fallback turn + cutaways
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            host_a_png = work / "host_a.png"
            host_b_png = work / "host_b.png"
            slide_png = work / "slide.png"
            Image.new("RGBA", (320, 420), (160, 120, 95, 255)).save(host_a_png)
            Image.new("RGBA", (320, 420), (120, 140, 165, 255)).save(host_b_png)
            Image.new("RGB", (800, 600), (220, 200, 210)).save(slide_png)

            turns = engine.parse_podcast_dialogue(
                "HOST_A: Welcome to LenxiQ histology studio!\n"
                "HOST_B: Look at the pseudostratified ciliated epithelium on the slide.\n",
            )

            def _fake_tts(text: str, out_wav: Path, _voice: str):
                dur = 1.4
                _write_sine_wav(out_wav, dur, freq=210.0 if "Welcome" in text else 310.0)
                words = text.split()
                step = dur / max(1, len(words))
                marks = [(i * step, (i + 1) * step, w) for i, w in enumerate(words)]
                return marks, dur

            synth = engine.synthesize_dual_host_turns(turns, work / "audio", synthesizer=_fake_tts)
            timeline = synth["timeline"]
            t1, t2 = timeline["turns"][0], timeline["turns"][1]

            def _fake_lipsync_runner(_video_id, runner_windows, *, work_dir, **_kwargs):
                # Lip-sync the first window; simulate graceful fallback on any second window.
                clips = {}
                for idx, win in enumerate(runner_windows):
                    if idx == 0:
                        mp4 = work_dir / f"{win['window_id']}_synced.mp4"
                        with Image.open(win["source_path"]) as im:
                            w, h = im.size
                        _write_test_mp4(mp4, max(64, w - (w % 2)), max(64, h - (h % 2)), float(win["duration_sec"]), fps=25)
                        clips[win["window_id"]] = mp4
                return {
                    "clips": clips,
                    "cache_hits": 0,
                    "rendered": len(clips),
                    "no_face": 0,
                    "fallback_count": max(0, len(runner_windows) - len(clips)),
                    "budget_cap_reached": False,
                    "total_gpu_seconds": 1.1,
                    "total_cost_usd": 0.000244,
                    "warnings": [],
                }

            out_mp4 = work / "podcast_lipsync.mp4"
            podcast.render_podcast_studio(
                Path(synth["master_audio"]),
                out_mp4,
                male_source=host_a_png,
                female_source=host_b_png,
                ratio="16:9",
                turns_timeline=timeline,
                cutaways=[
                    {
                        "start": t2["start_ms"] / 1000.0,
                        "end": t2["end_ms"] / 1000.0,
                        "display_mode": "showcase_panel",
                        "speaker": "host_b",
                        "local_path": str(slide_png),
                        "caption_label": "Trachea H&E",
                    }
                ],
                lipsync_enabled=True,
                lipsync_video_id="ep-phase3-test",
                lipsync_runner=_fake_lipsync_runner,
            )
            self.assertTrue(out_mp4.is_file())
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out_mp4)],
                capture_output=True, text=True, check=True,
            )
            info = json.loads(probe.stdout)
            vstream = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual((int(vstream["width"]), int(vstream["height"])), (1920, 1080))
            dur = float(info["format"]["duration"])
            expected_dur = float(timeline.get("duration_sec") or (t2["end_ms"] / 1000.0))
            self.assertAlmostEqual(dur, expected_dur, delta=0.35)


if __name__ == "__main__":
    unittest.main()
