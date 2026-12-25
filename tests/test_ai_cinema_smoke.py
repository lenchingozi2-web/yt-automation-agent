from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from studio_ai_cinema_smoke import LedgerUsage, SmokeAdapters, SmokeCheckError, run_ai_cinema_smoke


class AiCinemaSmokeTests(unittest.TestCase):
    def make_adapters(self, *, fail_media=False):
        events = []
        staging = ["renders/ai-tmp/test/beat.mp4"]
        def audio(video_id, seconds, target):
            events.append("kokoro")
            target.write_bytes(b"wav")
            return target
        def modal(video_id, strategy, seconds, quality):
            events.append("modal")
            self.assertEqual((strategy, seconds, quality), ("hook_only", 60, "eco_480p"))
            self.assertEqual(events, ["kokoro", "modal"])
            staging.append("renders/ai-tmp/test/beat.mp4")
            return {"audio_completed_before_submit": True, "published": False}
        def probe(path, is_review):
            if fail_media:
                return {"width": 1280}
            return {"width": 1280 if is_review else 1920, "height": 720 if is_review else 1080,
                    "video_codec": "h264", "audio_codec": "aac", "separate": is_review}
        def purge(video_id):
            events.append("purge")
            staging.clear()
        deleted = []
        adapters = SmokeAdapters(audio, modal, lambda _: LedgerUsage(16.6, .0115), probe,
                                  lambda _: list(staging), purge, lambda _: True,
                                  lambda video_id: deleted.append(video_id))
        return adapters, events, deleted

    def test_smoke_enforces_audio_before_modal_and_cleans_up(self):
        adapters, events, deleted = self.make_adapters()
        with tempfile.TemporaryDirectory() as directory:
            result = run_ai_cinema_smoke(adapters, video_id="test", work_dir=Path(directory))
        self.assertEqual(result["quality"], "eco_480p")
        self.assertEqual(events, ["kokoro", "modal", "purge", "purge"])
        self.assertEqual(deleted, ["test"])

    def test_failure_after_submission_still_purges_and_deletes(self):
        adapters, events, deleted = self.make_adapters(fail_media=True)
        with self.assertRaises(SmokeCheckError):
            run_ai_cinema_smoke(adapters, video_id="test")
        self.assertIn("purge", events)
        self.assertEqual(deleted, ["test"])

    def test_unpublished_is_required(self):
        adapters, _, _ = self.make_adapters()
        published = SmokeAdapters(adapters.synthesize_kokoro, adapters.submit_modal,
                                  adapters.read_ledger, adapters.validate_media,
                                  adapters.staging_keys, adapters.purge_staging,
                                  lambda _: False, adapters.delete_test_data)
        with self.assertRaises(SmokeCheckError):
            run_ai_cinema_smoke(published, video_id="test")


if __name__ == "__main__":
    unittest.main()
