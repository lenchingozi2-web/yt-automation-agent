"""Authenticated checkpoint storage and cross-run restore regression."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio_render_recovery import preserve_recovery, recovery_exists, recovery_path, remove_recovery, restore_recovery

ID = "11111111-2222-4333-8444-555555555555"
OTHER = "11111111-2222-4333-8444-555555555556"
CHECKPOINT = {"version": 1, "fingerprint": "selected-script", "master": None, "headline": "Private draft title"}


class RenderRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"STUDIO_RENDER_RECOVERY_DIR": str(self.root / "cache"),
                                          "STUDIO_RECOVERY_KEY": "fixture-private-secret"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.source = self.root / "joined.mp4"
        self.content = b"Private rendered video bytes" * 100_000
        self.source.write_bytes(self.content)
        self.target = self.root / "restored.mp4"

    def test_cross_runner_restore_only_ciphertext_cached_and_remove_on_success(self):
        encrypted = preserve_recovery(ID, self.source, CHECKPOINT)
        self.assertTrue(recovery_exists(ID))
        raw = encrypted.read_bytes()
        self.assertNotIn(b"Private rendered video bytes", raw)
        self.assertNotIn(b"Private draft title", raw)
        self.assertNotIn(b"fixture-private-secret", raw)
        self.source.unlink()  # simulate the runner and its original MP4 being destroyed
        self.assertEqual(restore_recovery(ID, "selected-script", self.target), CHECKPOINT)
        self.assertEqual(self.target.read_bytes(), self.content)
        remove_recovery(ID)
        self.assertFalse(encrypted.exists())

    def test_wrong_script_or_video_or_key_cannot_restore(self):
        encrypted = preserve_recovery(ID, self.source, CHECKPOINT)
        with self.assertRaisesRegex(ValueError, "No new render"):
            restore_recovery(ID, "edited-script", self.target)
        self.assertFalse(self.target.exists())
        other = recovery_path(OTHER)
        other.write_bytes(encrypted.read_bytes())
        with self.assertRaisesRegex(ValueError, "No new render"):
            restore_recovery(OTHER, "selected-script", self.target)
        with patch.dict(os.environ, {"STUDIO_RECOVERY_KEY": "wrong-key"}):
            with self.assertRaisesRegex(ValueError, "No new render"):
                restore_recovery(ID, "selected-script", self.target)
        self.assertFalse(self.target.exists())
        self.assertTrue(encrypted.exists())

    def test_tampering_and_missing_backup_never_release_unverified_media(self):
        encrypted = preserve_recovery(ID, self.source, CHECKPOINT)
        raw = bytearray(encrypted.read_bytes()); raw[60] ^= 1
        encrypted.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "No new render"):
            restore_recovery(ID, "selected-script", self.target)
        self.assertFalse(self.target.exists())
        remove_recovery(ID)
        with self.assertRaisesRegex(ValueError, "backup is unavailable"):
            restore_recovery(ID, "selected-script", self.target)
        self.assertEqual(list(self.target.parent.glob("*.recovery-*")), [])
