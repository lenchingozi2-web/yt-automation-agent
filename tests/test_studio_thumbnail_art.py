from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import wave
from array import array
from PIL import Image
from studio_brand import aligned_headline, branded_thumbnail, presenter_clip, presenter_poses, read_phonemes
from studio_thumbnail_art import make_prader_willi_thumbnail

class ThumbnailArtworkTests(unittest.TestCase):
    def test_channel_templates_keep_topic_in_a_separate_region(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cover.jpg"
            for ratio, size in [("16:9", (1280, 720)), ("9:16", (1080, 1920))]:
                branded_thumbnail("Why AI Misses Sepsis", path, ratio)
                with Image.open(path) as first:
                    original = first.copy()
                branded_thumbnail("Learning Without Notes", path, ratio)
                with Image.open(path) as second:
                    self.assertEqual(second.size, size)
                    region = (800, 0, 1280, 720) if ratio == "16:9" else (0, 960, 1080, 1920)
                    self.assertEqual(original.crop(region).tobytes(), second.crop(region).tobytes())
                    self.assertNotEqual(original.tobytes(), second.tobytes())
                    self.assertLess(path.stat().st_size, 2_000_000)

    def test_long_topic_is_not_replaced_by_an_unrelated_fragment(self):
        title = "How AI-Assisted Radiographs Are Improving Dental Caries Detection Accuracy"
        self.assertEqual(aligned_headline(title, "Automated Tooth Scan"), title)
        self.assertEqual(aligned_headline(title, "How Radiographs Improve Dental Caries Detection"),
                         "How Radiographs Improve Dental Caries Detection")
        from studio_brand import _headline_layout
        lines, font, _ = _headline_layout(title, 734, 518, 134)
        self.assertEqual(" ".join(lines), title)
        self.assertGreaterEqual(font.size, 68)

    def test_phoneme_alignment_respects_tempo_and_closed_consonants(self):
        import json
        with TemporaryDirectory() as directory:
            pcm = Path(directory) / "voice.wav"
            # Full-volume audio throughout, but bilabial closures must be closed.
            with wave.open(str(pcm), "wb") as audio:
                audio.setparams((1, 2, 48000, 0, "NONE", ""))
                audio.writeframes(array("h", [3000] * 48000).tobytes())
            pcm.with_suffix(".visemes.json").write_text(json.dumps([[0, .4, "m"], [.4, .8, "ɑ"], [.8, 1.2, "u"], [1.2, 2, "f"]]))
            poses = presenter_poses(pcm, 0, 30, read_phonemes(pcm, 2))
            self.assertEqual(len(poses), 30)
            self.assertTrue(all(level == 0 for _, level in poses[:6]))
            self.assertEqual(poses[9][0], "open")
            self.assertEqual(poses[15][0], "round")
            self.assertEqual(poses[22][0], "teeth")
            self.assertGreater(poses[9][1], poses[22][1])

    def test_presenter_uses_final_audio_offset_and_rests_during_silence(self):
        with TemporaryDirectory() as directory:
            pcm = Path(directory) / "scene.wav"
            clip = pcm.with_suffix(".mp4")
            with wave.open(str(pcm), "wb") as audio:
                audio.setparams((2, 2, 48000, 0, "NONE", ""))
                audio.writeframes(bytes(48000 * 4))
                audio.writeframes(array("h", [3000, -3000] * 24000).tobytes())
                audio.writeframes(bytes(24000 * 4))
            presenter_clip(clip, pcm, start_frame=30, frames=30, portrait=False)
            # Compare centre-mouth pixels early and late in this one-second cut.
            decoded = subprocess.check_output([
                "ffmpeg", "-v", "error", "-i", str(clip), "-vf", "crop=32:16:372:188",
                "-pix_fmt", "gray", "-threads", "1", "-f", "rawvideo", "-",
            ])
            stride = 32 * 16
            self.assertEqual(len(decoded), 30 * stride)
            speaking = decoded[5 * stride:6 * stride]
            silent = decoded[25 * stride:26 * stride]
            self.assertGreater(sum(abs(a - b) for a, b in zip(speaking, silent)), 1000)

    def test_prader_willi_thumbnail_is_supported_jpeg(self):
        with TemporaryDirectory() as directory:
            for ratio, size in [("16:9", (1280, 720)), ("9:16", (1080, 1920))]:
                image = Path(directory) / "thumbnail.jpg"
                make_prader_willi_thumbnail(image, ratio=ratio)
                with Image.open(image) as poster:
                    self.assertEqual(poster.size, size)
                    self.assertEqual(poster.format, "JPEG")
                self.assertGreater(image.stat().st_size, 0)
                self.assertLess(image.stat().st_size, 2_000_000)

if __name__ == "__main__":
    unittest.main()
