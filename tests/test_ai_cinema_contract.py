import importlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import studio_modal_video as modal_client


def _load_wan_engine():
    """Import modal_worker.wan_engine without requiring the live Modal SDK in CI."""
    if "modal_worker.wan_engine" in sys.modules:
        return sys.modules["modal_worker.wan_engine"]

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
        return importlib.import_module("modal_worker.wan_engine")


class AiCinemaContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wan = _load_wan_engine()

    def test_worker_payload_contract_accepted_by_modal_parser_for_all_tiers_and_formats(self):
        # Exact beat shape emitted by Cloudflare Worker directAiCinema() + safeInsertVideo()
        scene_beats = [
            {
                "beat_index": 1,
                "source": "ai_t2v",
                "prompt": "Camera move: slow push-in. Subject & action: scientist inspects a culture tray. Setting: calm clinical lab. Lighting: soft practical lamps. Style: documentary realism, no text.",
                "duration_sec": 5,
            },
            {
                "beat_index": 2,
                "source": "pixabay",
                "prompt": "clinical lab researcher",
                "duration_sec": 5,
            },
            {
                "beat_index": 3,
                "source": "ai_i2v_chain",
                "prompt": "Camera move: gentle lateral drift. Subject & action: close-up of gloved hands placing slide under microscope. Setting: same clinical lab. Lighting: soft practical lamps. Style: documentary realism, no text.",
                "duration_sec": 5,
            },
        ]
        filtered = modal_client.filter_ai_beats(scene_beats)
        self.assertEqual([slot for slot, _ in filtered], [0, 2])
        ai_only = [beat for _, beat in filtered]

        for quality in ("eco_480p", "balanced", "hd_720p"):
            expected_frames = 97 if quality == "eco_480p" else 121
            for portrait in (False, True):
                payload = modal_client.build_modal_submit_payload(
                    "81cc5198-e9eb-5a20-9c12-c59af2bb01be",
                    1,
                    ai_only,
                    quality,
                    portrait=portrait,
                    presign_put=lambda item: f"https://acct.r2.cloudflarestorage.com/bucket/renders/ai-tmp/vid/s001_b{item['beat_index']:02d}.mp4?X-Amz-Signature=deadbeef",
                )
                # Round-trip through JSON to verify wire serialization parity.
                wire_payload = json.loads(json.dumps(payload))
                parsed = self.wan.parse_submit_payload(wire_payload)
                self.assertEqual(len(parsed), 2)
                self.assertEqual([job["beat_id"] for job in parsed], [
                    "81cc5198-e9eb-5a20-9c12-c59af2bb01be-1-1",
                    "81cc5198-e9eb-5a20-9c12-c59af2bb01be-1-3",
                ])
                expected_dims = (704, 1280) if portrait else (1280, 704)
                self.assertTrue(all((job["width"], job["height"]) == expected_dims for job in parsed))
                self.assertTrue(all(job["width"] % 32 == 0 and job["height"] % 32 == 0 for job in parsed))
                self.assertTrue(all(job["fps"] == 24 and job["frames"] == expected_frames for job in parsed))
                self.assertEqual([job["seed"] for job in parsed], [1, 3])
                self.assertEqual(self.wan._flow_shift_for(expected_dims[0], expected_dims[1]), 5.0)

    def test_modal_http_endpoints_return_structured_json_errors_and_redact_secrets(self):
        try:
            from fastapi.testclient import TestClient
        except Exception:
            self.skipTest("fastapi TestClient is not installed in this Python environment")

        spawned = []

        def ok_spawn(jobs):
            spawned.append(jobs)
            return Mock(object_id="fc-contract123")

        with patch.dict(os.environ, {"LENXIQ_MODAL_AUTH_TOKEN": "super-secret-token-value"}):
            app = self.wan._create_fastapi_app(spawn_render=ok_spawn)
            client = TestClient(app, raise_server_exceptions=False)

            payload = modal_client.build_modal_submit_payload(
                "video-1",
                1,
                [{"beat_index": 1, "source": "ai_t2v", "prompt": "Camera move: steady glide. Subject & action: ocean waves."}],
                "eco_480p",
                presign_put=lambda _item: "https://acct.r2.cloudflarestorage.com/bucket/clip.mp4?X-Amz-Signature=TOPSECRET",
            )
            ok = client.post("/submit", json=payload, headers={"Authorization": "Bearer super-secret-token-value"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json(), {"call_id": "fc-contract123"})
            self.assertEqual(len(spawned), 1)

            # Invalid dimensions return structured 400 JSON with stage + error
            bad_payload = {"jobs": [{**payload["jobs"][0], "width": 830}]}
            bad = client.post("/submit", json=bad_payload, headers={"Authorization": "Bearer super-secret-token-value"})
            self.assertEqual(bad.status_code, 400)
            bad_body = bad.json()
            self.assertEqual(bad_body["ok"], False)
            self.assertEqual(bad_body["stage"], "validate_payload")
            self.assertIn("multiples of 32", bad_body["error"])

            # Spawn exception returns structured 500 JSON (never bare Internal Server Error, never leaks secrets)
            def crashing_spawn(_jobs):
                raise RuntimeError(
                    "PUT failed for https://acct.r2.cloudflarestorage.com/b/c.mp4?X-Amz-Signature=TOPSECRET with Bearer super-secret-token-value"
                )

            failing_app = self.wan._create_fastapi_app(spawn_render=crashing_spawn)
            failing_client = TestClient(failing_app, raise_server_exceptions=False)
            crash = failing_client.post("/submit", json=payload, headers={"Authorization": "Bearer super-secret-token-value"})
            self.assertEqual(crash.status_code, 500)
            crash_body = crash.json()
            self.assertEqual(crash_body["ok"], False)
            self.assertEqual(crash_body["stage"], "spawn_render")
            self.assertNotIn("TOPSECRET", crash_body["error"])
            self.assertNotIn("super-secret-token-value", crash_body["error"])
            self.assertIn("?<redacted>", crash_body["error"])

    def test_modal_http_client_surfaces_upstream_error_body_and_normalizes_endpoint(self):
        class ErrorResponse:
            status_code = 500
            reason = "Internal Server Error"
            text = json.dumps({"ok": False, "stage": "spawn_render", "error": "GPU pool unavailable"})

            def json(self):
                return json.loads(self.text)

            def raise_for_status(self):
                raise RuntimeError("500")

        class FakeSession:
            def __init__(self):
                self.urls = []

            def post(self, url, **_kwargs):
                self.urls.append(url)
                return ErrorResponse()

        session = FakeSession()
        client = modal_client.ModalHttpClient("https://modal.example/submit/", "  tok  ", session=session)
        with self.assertRaises(modal_client.ModalVideoError) as ctx:
            client.submit([{"beat_id": "v-1-1", "prompt": "scene"}])
        self.assertEqual(session.urls, ["https://modal.example/submit"])
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertIn("[spawn_render] GPU pool unavailable", str(ctx.exception))

    def test_upload_r2_sends_bytes_with_content_length_and_no_url_leak(self):
        captured = {}

        class FakeResponse:
            status_code = 403

        def fake_put(url, *, content, headers, timeout, follow_redirects):
            captured["content_type"] = type(content)
            captured["headers"] = headers
            captured["follow_redirects"] = follow_redirects
            return FakeResponse()

        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory) / "clip.mp4"
            clip.write_bytes(b"mp4-bytes")
            fake_httpx = types.SimpleNamespace(put=fake_put, Timeout=lambda *args, **kwargs: (args, kwargs))
            with patch.dict(sys.modules, {"httpx": fake_httpx}):
                with self.assertRaises(RuntimeError) as ctx:
                    self.wan._upload_r2(
                        {
                            "r2_put_url": "https://acct.r2.cloudflarestorage.com/b/c.mp4?X-Amz-Signature=SECRET",
                            "r2_put_headers": {"Content-Type": "video/mp4"},
                        },
                        clip,
                    )
        self.assertIs(captured["content_type"], bytes)
        self.assertFalse(captured["follow_redirects"])
        self.assertIn("HTTP 403", str(ctx.exception))
        self.assertNotIn("SECRET", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
