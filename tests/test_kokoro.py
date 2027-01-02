"""Unit tests for offline Kokoro speech; no provider or model downloads needed."""
from __future__ import annotations

import hashlib
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio_kokoro import (
    DEFAULT_FEMALE_VOICE,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    MAX_FRAGMENT_CHARS,
    MODEL_FILENAME,
    MODEL_PRECISION,
    SAFE_HEADROOM_PEAK,
    _boundaries,
    _fragments,
    assets_valid,
    parse_voice_blend,
    speech_speed,
    voice_blend_label,
    voice_profile,
)
from studio_audio import make_audio, validate_audio


class FakeKokoro:
    def __init__(self):
        self.calls = []

    def create_timed(self, text, *, voice, speed, lang, **kwargs):
        import numpy as np
        self.calls.append((text, voice, lang, speed))
        seconds = max(2.8, len(text.split()) / 2.5)
        samples = np.array([.18 * math.sin(2 * math.pi * 160 * n / 24000)
                            for n in range(round(seconds * 24000))], dtype="float32")
        return samples, 24000, []


class LocalKokoroTests(unittest.TestCase):
    def test_voice_fragments_preserve_the_complete_script(self):
        passage = " ".join("Narration number %s explains the problem clearly." % i for i in range(40))
        fragments = _fragments(passage)
        self.assertGreater(len(fragments), 1)
        self.assertEqual(" ".join(fragments), passage)
        self.assertTrue(all(len(fragment.split()) <= 52 for fragment in fragments))
        self.assertTrue(all(len(fragment) <= MAX_FRAGMENT_CHARS for fragment in fragments))

    def test_fp32_precision_and_posh_voice_blending(self):
        import numpy as np
        from studio_kokoro import generate

        self.assertEqual(MODEL_FILENAME, "kokoro-v1.0.onnx")
        self.assertEqual(MODEL_PRECISION, "fp32")
        self.assertNotIn("int8", MODEL_FILENAME)
        self.assertNotIn("fp16", MODEL_FILENAME)
        self.assertEqual(DEFAULT_VOICE, "bm_george")
        self.assertEqual(DEFAULT_FEMALE_VOICE, "bf_emma")
        self.assertIn("bm_george*0.78+am_michael*0.22", voice_blend_label("bm_george"))
        self.assertIn("bf_emma*0.65+af_heart*0.35", voice_blend_label("bf_emma"))
        primary, pairs = parse_voice_blend("bm_george:0.7+bm_daniel:0.3")
        self.assertEqual(primary, "bm_george")
        self.assertAlmostEqual(sum(w for _, w in pairs), 1.0, places=3)

        class BlendCapableKokoro(FakeKokoro):
            def __init__(self):
                super().__init__()
                self.voices = {
                    "bm_george": np.full((10, 256), 1.0, dtype=np.float32),
                    "am_michael": np.full((10, 256), 2.0, dtype=np.float32),
                    "bf_emma": np.full((10, 256), 3.0, dtype=np.float32),
                    "af_heart": np.full((10, 256), 5.0, dtype=np.float32),
                }

            def get_voice_style(self, name: str):
                return self.voices[name]

        model = BlendCapableKokoro()
        with tempfile.TemporaryDirectory() as tmp, patch("studio_kokoro._model", return_value=model):
            generate("Aspirin blocks platelet COX-1 irreversibly.", Path(tmp) / "m.wav", "bm_george")
            generate("Endothelial cells recover prostacyclin rapidly.", Path(tmp) / "f.wav", "bf_emma")
        # Male blend: 0.78 * 1.0 + 0.22 * 2.0 = 1.22, en-gb
        self.assertIsInstance(model.calls[0][1], np.ndarray)
        self.assertAlmostEqual(float(model.calls[0][1][0, 0]), 1.22, places=3)
        self.assertEqual(model.calls[0][2], "en-gb")
        # Female blend: 0.65 * 3.0 + 0.35 * 5.0 = 3.70, en-gb
        self.assertIsInstance(model.calls[1][1], np.ndarray)
        self.assertAlmostEqual(float(model.calls[1][1][0, 0]), 3.70, places=3)
        self.assertEqual(model.calls[1][2], "en-gb")

    def test_timed_captions_cover_all_words_even_if_phonemes_are_missing(self):
        passage = "A reliable narrator explains every detail, without losing context."
        results = _boundaries(passage.split(), 4.0, [])
        self.assertEqual(" ".join(piece[2] for piece in results), passage)
        self.assertAlmostEqual(results[-1][1], 4.0, places=4)

    def test_model_assets_validate_hashes_before_use(self):
        import studio_kokoro
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = studio_kokoro.FILES
            studio_kokoro.FILES = {
                "voice.bin": (hashlib.sha256(b"voice-data").hexdigest(), 4),
                "model.onnx": (hashlib.sha256(b"fake-model").hexdigest(), 4),
            }
            try:
                (root / "voice.bin").write_bytes(b"voice-data")
                (root / "model.onnx").write_bytes(b"fake-model")
                self.assertTrue(assets_valid(root))
                (root / "model.onnx").write_bytes(b"fake-model-corrupted")
                self.assertFalse(assets_valid(root))
            finally:
                studio_kokoro.FILES = original

    def test_kokoro_one_scene_audio_and_cache_are_consistent(self):
        model = FakeKokoro()
        scene = {"scene_number": 3, "narration": "Kokoro is speaking a complete sentence for this tutorial.",
                 "format": "16:9"}
        with tempfile.TemporaryDirectory() as tmp, patch("studio_kokoro._model", return_value=model):
            root = Path(tmp)
            audio, captions = make_audio(scene, root, "am_michael", engine="kokoro")
            self.assertGreater(validate_audio(audio), 2.5)
            self.assertTrue(captions.exists())
            self.assertIn("Kokoro is speaking", captions.read_text())
            audio_2, captions_2 = make_audio(scene, root, "am_michael", engine="kokoro")
            self.assertEqual(audio_2, audio)
            self.assertEqual(captions_2, captions)
            self.assertEqual(len(model.calls), 1)
            self.assertEqual(model.calls[0][1], "am_michael")
            self.assertEqual(model.calls[0][2], "en-us")

    def test_timed_phonemes_follow_cached_audio_and_fragment_offsets(self):
        from types import SimpleNamespace
        from studio_brand import read_phonemes
        class TimedModel(FakeKokoro):
            def create_timed(self, *args, **kwargs):
                data, rate, _ = super().create_timed(*args, **kwargs)
                return data, rate, [SimpleNamespace(start=0.1, end=0.2, phoneme="m"),
                                    SimpleNamespace(start=0.2, end=0.4, phoneme="ɑ")]
        model = TimedModel()
        passage = "Narration describes this scene in a clear voice. " * 14
        scene = {"scene_number": 5, "narration": passage, "format": "16:9"}
        with tempfile.TemporaryDirectory() as tmp, patch("studio_kokoro._model", return_value=model):
            path, _ = make_audio(scene, Path(tmp), "am_michael", engine="kokoro")
            marks = read_phonemes(path)
            self.assertEqual(len(marks), len(model.calls) * 2)
            self.assertEqual(marks[0], (0.1, 0.2, "m"))
            self.assertGreater(marks[2][0], 10)
            second, _ = make_audio(scene, Path(tmp), "am_michael", engine="kokoro")
            self.assertEqual(read_phonemes(second), marks)

    def test_faster_voice_settings_invalidate_previous_audio_cache(self):
        self.assertAlmostEqual(speech_speed(), DEFAULT_SPEED, places=2)
        self.assertIn(f"speed={DEFAULT_SPEED:.3f}", voice_profile())
        model = FakeKokoro()
        scene = {"scene_number": 18, "narration": "A slightly faster but consistent narrator.", "format": "16:9"}
        with tempfile.TemporaryDirectory() as tmp, patch("studio_kokoro._model", return_value=model):
            first, _ = make_audio(scene, Path(tmp), "am_michael", engine="kokoro")
            with patch.dict("os.environ", {"STUDIO_KOKORO_SPEED": "1.12"}):
                second, _ = make_audio(scene, Path(tmp), "am_michael", engine="kokoro")
                self.assertIn("speed=1.120", voice_profile())
            self.assertNotEqual(first, second)
            self.assertEqual(len(model.calls), 2)

    def test_same_voice_is_reused_across_long_scene_fragments(self):
        model = FakeKokoro()
        passage = " ".join("Each numbered example builds on the last." for _ in range(24))
        scene = {"scene_number": 4, "narration": passage, "format": "16:9"}
        with tempfile.TemporaryDirectory() as tmp, patch("studio_kokoro._model", return_value=model):
            audio, captions = make_audio(scene, Path(tmp), "am_michael", engine="kokoro")
            self.assertGreater(len(model.calls), 1)
            self.assertEqual({call[1] for call in model.calls}, {"am_michael"})
            self.assertIn("Each numbered example", captions.read_text())
            self.assertGreater(validate_audio(audio, words=len(passage.split())), 20)

    def test_pcm_has_smooth_boundaries_and_no_clipping(self):
        import wave
        import numpy as np
        from studio_kokoro import generate
        model = FakeKokoro()
        passage = " ".join("Each numbered example builds on the last." for _ in range(24))
        with tempfile.TemporaryDirectory() as tmp, patch("studio_kokoro._model", return_value=model):
            path = Path(tmp) / "voice.wav"
            marks, seconds = generate(passage, path)
            with wave.open(str(path), "rb") as audio:
                samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
            self.assertEqual((samples[0], samples[-1]), (0, 0))
            self.assertLessEqual(np.max(np.abs(samples.astype(np.int32))), round(SAFE_HEADROOM_PEAK * 32767) + 2)
            self.assertEqual(" ".join(mark[2] for mark in marks), passage)
            self.assertAlmostEqual(len(samples) / 24000, seconds, places=4)

    def test_british_voice_keeps_its_native_pronunciation(self):
        from studio_kokoro import generate
        model = FakeKokoro()
        with tempfile.TemporaryDirectory() as tmp, patch("studio_kokoro._model", return_value=model):
            generate("The teacher explains this example clearly.", Path(tmp) / "voice.wav", "bm_george")
        self.assertEqual(model.calls[0][2], "en-gb")


if __name__ == "__main__":
    unittest.main()
