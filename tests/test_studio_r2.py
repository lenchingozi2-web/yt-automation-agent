from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import studio_r2


class TestStudioR2(unittest.TestCase):
    def test_hard_limit_is_safely_below_10gb(self):
        self.assertEqual(studio_r2.R2_HARD_LIMIT_BYTES, 9_000_000_000)
        self.assertLess(studio_r2.R2_HARD_LIMIT_BYTES, 10_000_000_000)

    def test_fetch_custom_r2_broll_prefers_matching_tag_and_converts_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            target = tmp_dir / "raw_02_00.mp4"
            inventory = {
                "image": [
                    {"key": "images/11111111-desk-study.jpg", "size": 1000, "tags": {"desk", "study"}, "ext": ".jpg"},
                    {"key": "images/22222222-ocean-waves.jpg", "size": 1000, "tags": {"ocean", "wave"}, "ext": ".jpg"},
                ],
                "video": [],
                "sfx": [],
            }

            def fake_download(key: str, dest: Path) -> Path:
                Image.new("RGB", (64, 64), color=(10, 20, 30)).save(dest, format="JPEG")
                return dest

            scene = {
                "scene_number": 2,
                "narration": "Sit at your study desk and focus.",
                "search_queries": ["study desk"],
                "custom_media": {"enabled": True},
            }
            used: set[str] = set()
            with patch.dict("os.environ", {"R2_ACCOUNT_ID": "acct", "R2_ACCESS_KEY_ID": "id", "R2_SECRET_ACCESS_KEY": "sec"}), \
                 patch("studio_r2.download_r2_object", side_effect=fake_download):
                result = studio_r2.fetch_custom_r2_broll(scene, target, used, {"r2_inventory": inventory})

            self.assertIsNotNone(result)
            out_path, clip_id = result
            self.assertEqual(clip_id, "r2:images/11111111-desk-study.jpg")
            self.assertEqual(out_path.suffix, ".png")
            self.assertTrue(out_path.is_file())
            self.assertIn("r2:images/11111111-desk-study.jpg", used)

    def test_fetch_custom_r2_sfx_returns_matching_cue(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            inventory = {
                "image": [],
                "video": [],
                "sfx": [
                    {"key": "sfx/aaaaaaaa-whoosh-fast.mp3", "size": 500, "tags": {"whoosh", "fast"}, "ext": ".mp3"},
                    {"key": "sfx/bbbbbbbb-chime-soft.wav", "size": 500, "tags": {"chime", "soft"}, "ext": ".wav"},
                ],
            }

            def fake_download(key: str, dest: Path) -> Path:
                dest.write_bytes(b"fake-audio")
                return dest

            scene = {
                "narration": "A fast transition to the next step.",
                "search_queries": ["whoosh"],
                "custom_media": {"enabled": True, "include_sfx": True},
            }
            with patch.dict("os.environ", {"R2_ACCOUNT_ID": "acct", "R2_ACCESS_KEY_ID": "id", "R2_SECRET_ACCESS_KEY": "sec"}), \
                 patch("studio_r2.download_r2_object", side_effect=fake_download):
                sfx_path = studio_r2.fetch_custom_r2_sfx(scene, tmp_dir, {"r2_inventory": inventory}, 0)

            self.assertIsNotNone(sfx_path)
            self.assertEqual(sfx_path.name, "sfx_00.mp3")
            self.assertTrue(sfx_path.is_file())


if __name__ == "__main__":
    unittest.main()
