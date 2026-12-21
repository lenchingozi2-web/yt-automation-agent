import math
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

from PIL import Image

from studio_podcast import render_podcast_studio, speaker_windows


class PodcastStudioTests(unittest.TestCase):
    def _audio(self, path: Path, seconds: float = 1.2) -> None:
        rate = 16000
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(rate)
            for index in range(round(rate * seconds)):
                value = round(9000 * math.sin(2 * math.pi * 220 * index / rate))
                stream.writeframes(value.to_bytes(2, "little", signed=True))

    def test_speaker_windows_are_bounded_and_deterministic(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "source.wav"
            self._audio(audio)
            first = speaker_windows(audio, 36)
            second = speaker_windows(audio, 36)
            self.assertEqual(first, second)
            self.assertEqual(len(first), 36)
            self.assertTrue(all(item in (-1, 0, 1) for item in first))

    def test_render_supports_landscape_and_portrait(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "source.wav"
            male = root / "male.webp"
            female = root / "female.webp"
            self._audio(audio, 0.6)
            male_image = Image.new("RGBA", (640, 480), (120, 80, 70, 255))
            female_image = Image.new("RGBA", (640, 480), (70, 90, 120, 255))
            # A transparent edge marks these synthetic fixtures as already-cut-out
            # sources; model inference is covered by the cached production assets.
            male_image.putpixel((0, 0), (0, 0, 0, 0))
            female_image.putpixel((0, 0), (0, 0, 0, 0))
            male_image.save(male, "WEBP")
            female_image.save(female, "WEBP")
            for ratio, size in (("16:9", (1920, 1080)), ("9:16", (1080, 1920))):
                output = root / (ratio.replace(":", "_") + ".mp4")
                render_podcast_studio(audio, output, male_source=male, female_source=female, ratio=ratio)
                probe = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate", "-of", "csv=p=0", str(output)], text=True)
                width, height, frame_rate = probe.strip().split(",")
                self.assertEqual((int(width), int(height)), size)
                self.assertEqual(frame_rate, "30/1")


if __name__ == "__main__":
    unittest.main()
