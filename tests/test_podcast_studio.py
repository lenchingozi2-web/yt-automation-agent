import math
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from studio_podcast import direct_cameras, render_podcast_studio, speaker_windows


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

    def _two_speaker_audio(self, path: Path) -> None:
        rate = 16000
        samples = bytearray()
        for index in range(rate * 4):
            second = index // rate
            frequency = 110 if second % 2 == 0 else 220
            time_s = index / rate
            envelope = 0 if time_s % .8 < .08 else 9000
            value = round(envelope * math.sin(2 * math.pi * frequency * time_s))
            samples.extend(value.to_bytes(2, "little", signed=True))
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(rate)
            stream.writeframes(samples)

    def test_speaker_windows_are_bounded_and_deterministic(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "source.wav"
            self._audio(audio)
            first = speaker_windows(audio, 36)
            second = speaker_windows(audio, 36)
            self.assertEqual(first, second)
            self.assertEqual(len(first), 36)
            self.assertTrue(all(item in (-1, 0, 1) for item in first))

    def test_pitch_clusters_follow_alternating_host_turns(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "two-speakers.wav"
            self._two_speaker_audio(audio)
            speakers = speaker_windows(audio, 120)
            self.assertEqual(sum(speaker == 0 for speaker in speakers[12:25]), 13)
            self.assertEqual(sum(speaker == 1 for speaker in speakers[42:55]), 13)
            self.assertEqual(sum(speaker == 0 for speaker in speakers[72:85]), 13)
            self.assertEqual(sum(speaker == 1 for speaker in speakers[102:115]), 13)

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

    def test_director_has_bookends_and_minimum_dwell(self):
        voiced = np.ones(120 * 30, dtype=np.float32)
        energy = np.ones_like(voiced) * .4
        speakers = [0 if (index // 90) % 2 == 0 else 1 for index in range(len(voiced))]
        timeline = direct_cameras(voiced, energy, speakers, duration=120, speaker_count=2)
        self.assertEqual(timeline[0]["camera"], "wide")
        self.assertEqual(timeline[-1]["camera"], "wide")
        self.assertTrue(all(item["end"] - item["start"] >= 2.0 for item in timeline if item["camera"] != "cutaway"))

    def test_director_adds_one_reaction_to_long_turn(self):
        voiced = np.ones(40 * 30, dtype=np.float32)
        energy = np.ones_like(voiced) * .3
        speakers = [0] * len(voiced)
        timeline = direct_cameras(voiced, energy, speakers, duration=40, speaker_count=2)
        self.assertTrue(any(item["camera"] == "cutaway" and 2.2 <= item["end"] - item["start"] <= 3.2 for item in timeline))


if __name__ == "__main__":
    unittest.main()
