import tempfile
import unittest
from pathlib import Path
from jarvis.phase2 import reserve_quota, record_comment_signals

class Phase2QuotaTests(unittest.TestCase):
    def test_hygiene_preserves_upload_headroom(self):
        budget = {"youtube_data_api": {"estimated_units": 8200, "reserved_units": 0}}
        with self.assertRaises(RuntimeError): reserve_quota(budget, "commentThreads.insert")
    def test_upload_reserve_can_be_consumed_by_non_hygiene(self):
        budget = {"youtube_data_api": {"estimated_units": 8200, "reserved_units": 0}}
        reserve_quota(budget, "videos.insert", hygiene=False)
        self.assertEqual(budget["youtube_data_api"]["estimated_units"], 9800)
    def test_comment_signals_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audience.json"
            one = {"id":"c1", "text":"Please explain this exam topic", "video_id":"abcdefghijk"}
            record_comment_signals(path, [one, one], day="2027-01-01")
            import json
            self.assertEqual(len(json.loads(path.read_text())["signals"]), 1)

if __name__ == "__main__": unittest.main()
