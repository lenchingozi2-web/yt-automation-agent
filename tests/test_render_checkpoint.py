"""Verify save-stage recovery without live credentials or publishing."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import worker
from studio_master import save_upload_master, download_upload_master

def fixture():
    row = {"id":"example", "status":"rendering", "title":"Example",
           "scenes":[{"narration":"A complete scene.", "search_queries":["laboratory"],
                      "_studio":{"duration_seconds":60,"format":"16:9"}}]}
    scenes, ratio, details = worker.video_details(row)
    cp = {"version":1, "fingerprint":worker.checkpoint_fingerprint(scenes,ratio,details),
          "master":{"sha256":"saved"}, "timeline":[{"duration":60,"start":0}],
          "seconds":60.02,"expected_seconds":60,"size":[1920,1080],"ratio":"16:9",
          "headline":"Example","chapters":[],"voice":"voice","engine":"kokoro","rate":"+0%","pitch":"+0Hz"}
    row["scenes"][0]["_studio"]["render_checkpoint"]=cp
    return row, cp

class CheckpointTest(unittest.TestCase):
    def test_background_audio_settings_invalidate_a_saved_render(self):
        scenes, ratio, details = worker.video_details({
            "title": "Music test", "scenes": [{"narration": "A complete scene.", "_studio": {
                "custom_creation": True, "audio_track_key": "audio-library/theme.mp3",
                "clip_audio_mode": "hybrid", "music_volume": 0.18, "music_ducking": 12,
            }}],
        })
        original = worker.checkpoint_fingerprint(scenes, ratio, details)
        for key, value in (("music_volume", 0.35), ("music_ducking", 6), ("clip_audio_mode", "replace_tts")):
            changed = worker.checkpoint_fingerprint(scenes, ratio, {**details, key: value})
            with self.subTest(setting=key):
                self.assertNotEqual(original, changed)

    def test_unverified_briefing_cannot_enter_render_stage(self):
        row = {"id":"fixture", "title":"Unverified", "status":"rendering",
               "scenes":[{"narration":"Unverified claim.", "_studio":{"briefing_production":True,"script_verified":False}}]}
        with self.assertRaisesRegex(ValueError, "claim check before rendering"):
            worker.prepare_briefing_script(row,Mock())

    def test_briefing_drafts_selected_duration_once_before_render(self):
        story = {"title":"A selected story","hook_summary":"Verified evidence","references":["lead","context"], "research_packet":{"version":1}}
        row = {"id":"fixture", "title":story["title"], "status":"rendering",
               "scenes":[{"_studio":{"briefing_request":story, "duration_seconds":1200, "format":"16:9"}}]}
        client = Mock()
        client.table.return_value.select.return_value.neq.return_value.order.return_value.limit.return_value.execute.return_value.data = []
        client.table.return_value.select.return_value.order.return_value.limit.return_value.execute.return_value.data = [{"title": "A previously published story"}]
        draft = {"title":"Reviewed story","duration_seconds":1200,"format":"16:9",
                 "scenes":[{"scene_number":1,"narration":"Verified narration."}]}
        with patch("worker.subprocess.run",return_value=Mock(returncode=0, stdout=json.dumps(draft))) as writer:
            worker.prepare_briefing_script(row,client)
            worker.prepare_briefing_script(row,client)
            writer.assert_called_once()
            request = json.loads(writer.call_args.kwargs["input"])
            self.assertEqual((request["briefing"],request["seconds"],request["ratio"]),(story,1200,"16:9"))
            self.assertIn("A previously published story", request["recent"])
            self.assertEqual(row["scenes"][0]["narration"],"Verified narration.")
            self.assertIsNone(row["scenes"][0]["_studio"]["briefing_request"])
            self.assertTrue(row["scenes"][0]["_studio"]["script_verified"])
            self.assertEqual(row["title"],draft["title"])

    def test_process_restores_without_generating_narration_or_scenes(self):
        row, cp=fixture()
        with tempfile.TemporaryDirectory() as tmp, patch("worker.ROOT",Path(tmp)), \
             patch("worker.prepare_revision") as render, patch("worker.resume_checkpoint") as resume:
            worker.process(row,Mock())
            resume.assert_called_once()
            self.assertEqual(resume.call_args.args[4],cp)
            render.assert_not_called()

    def test_recovery_checks_download_and_only_finishes(self):
        row, cp=fixture()
        client=Mock()
        client.storage.from_.return_value.download.return_value=b"thumbnail"
        with tempfile.TemporaryDirectory() as tmp, patch("worker.save_fields"), \
             patch("worker.download_upload_master") as download, \
             patch("worker.verify_render_geometry",return_value=("16:9",60.02)) as geometry, \
             patch("worker.validate_audio") as audio, patch("worker.verify_thumbnail"), \
             patch("worker.finish_checkpoint") as finish:
            worker.resume_checkpoint(client,row,Path(tmp),cp["fingerprint"],cp)
            download.assert_called_once()
            geometry.assert_called_once_with(Path(tmp)/"checkpoint_master.mp4",(1920,1080),60)
            audio.assert_called_once()
            finish.assert_called_once()

    def test_wrong_fingerprint_refuses_to_use_stale_render(self):
        row,cp=fixture()
        with patch("worker.download_upload_master") as download:
            with self.assertRaisesRegex(ValueError,"does not match"):
                worker.resume_checkpoint(Mock(),row,Path("."),"different",cp)
            download.assert_not_called()

    def test_joined_video_survives_failed_master_save_and_retry_does_not_render(self):
        from studio_render_recovery import preserve_recovery, recovery_exists
        row, cp = fixture()
        row["id"] = "11111111-2222-4333-8444-555555555555"
        cp = {**cp, "master": None}
        row["scenes"][0]["_studio"]["render_checkpoint"] = cp
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "STUDIO_RENDER_RECOVERY_DIR": str(Path(tmp) / "cache"),
            "STUDIO_RECOVERY_KEY": "fixture-private-key",
        }), patch("worker.ROOT", Path(tmp)), patch("worker.save_fields"), \
             patch("worker.bucket_exists", return_value=True), \
             patch("worker.save_upload_master", side_effect=[ValueError("storage full"), {"sha256": "saved"}]) as master, \
             patch("worker.prepare_revision") as prepare, patch("worker.verify_render_geometry", return_value=("16:9", 60.02)), \
             patch("worker.validate_audio"), patch("worker.finish_checkpoint") as finish:
            final = Path(tmp) / "joined.mp4"
            final.write_bytes(b"exact finished video")
            preserve_recovery(row["id"], final, cp)
            final.unlink()
            with self.assertRaisesRegex(ValueError, "storage full"):
                worker.process(row, Mock())
            self.assertTrue(recovery_exists(row["id"]))
            finish.assert_not_called()
            worker.process(row, Mock())
            self.assertEqual(master.call_count, 2)
            prepare.assert_not_called()
            restored = finish.call_args.args[2]
            self.assertEqual(restored.read_bytes(), b"exact finished video")
            self.assertEqual(finish.call_args.args[3]["master"], {"sha256": "saved"})
            self.assertFalse(recovery_exists(row["id"]))

    def test_missing_pre_save_checkpoint_never_restarts_render(self):
        row, cp = fixture()
        row["id"] = "11111111-2222-4333-8444-555555555555"
        row["scenes"][0]["_studio"]["render_checkpoint"] = {**cp, "master": None}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "STUDIO_RENDER_RECOVERY_DIR": str(Path(tmp) / "cache"),
            "STUDIO_RECOVERY_KEY": "fixture-private-key",
        }), patch("worker.ROOT", Path(tmp)), patch("worker.save_fields"), patch("worker.prepare_revision") as prepare:
            with self.assertRaisesRegex(ValueError, "backup is unavailable"):
                worker.process(row, Mock())
            prepare.assert_not_called()

    def test_failed_preview_keeps_checkpoint_then_success_clears_it(self):
        row,cp=fixture()
        client=Mock()
        client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data=[]
        with tempfile.TemporaryDirectory() as tmp:
            final=Path(tmp)/"master.mp4"
            thumb=Path(tmp)/"thumbnail.jpg"
            thumb.write_bytes(b"thumbnail")
            with patch("worker.save_fields") as save, patch("worker.verify_thumbnail"), \
                 patch("worker.upload_thumbnail",return_value="thumbnail"), \
                 patch("worker.upload_mp4",side_effect=[RuntimeError("failed save"),("preview",cp["master"],360)]) as upload:
                with self.assertRaisesRegex(RuntimeError,"failed save"):
                    worker.finish_checkpoint(client,row,final,cp,thumb)
                self.assertFalse(any(call.kwargs.get("status")=="completed" for call in save.call_args_list))
                self.assertEqual(row["scenes"][0]["_studio"]["render_checkpoint"],cp)
                worker.finish_checkpoint(client,row,final,cp,thumb)
                completed=save.call_args.kwargs
                self.assertEqual(completed["status"],"completed")
                self.assertIsNone(completed["render_checkpoint"])
                self.assertEqual(completed["upload_master"],cp["master"])
                self.assertEqual(completed["publish_status"],"awaiting_review")
                self.assertFalse(completed["publish_requested"])
                self.assertIsNone(completed["publish_approved_at"])
                self.assertEqual(upload.call_args.kwargs["checkpoint_master"],cp["master"])

    def test_preview_upload_failure_does_not_delete_saved_master(self):
        with tempfile.TemporaryDirectory() as tmp:
            final=Path(tmp)/"master.mp4"; final.write_bytes(b"master")
            client=Mock()
            client.storage.from_.return_value.upload.side_effect=RuntimeError("storage failure")
            with patch("worker.storage_preview",return_value=final),patch("worker.validate_audio"), \
                 patch("worker.ffprobe_duration",return_value=60),patch("worker.check_media_budget"), \
                 patch("worker.remove_upload_master") as remove,patch("worker.save_upload_master") as resave:
                with self.assertRaisesRegex(RuntimeError,"storage failure"):
                    worker.upload_mp4(client,final,"example",checkpoint_master={"sha256":"saved"})
                remove.assert_not_called()
                resave.assert_not_called()

    def test_force_master_even_if_source_is_small_then_checksum_restore(self):
        with tempfile.TemporaryDirectory() as tmp,patch("studio_master.PART_BYTES",8):
            path=Path(tmp)/"final.mp4"; path.write_bytes(b"hello world")
            client=Mock(); objects={}
            bucket=client.storage.from_.return_value
            bucket.list.return_value=[]
            bucket.upload.side_effect=lambda name,data,**kwargs:objects.update({name:data})
            bucket.download.side_effect=objects.__getitem__
            with patch("studio_master.bucket_exists",return_value=True):
                manifest=save_upload_master(client,"example",path,path,"renders","example.mp4",force_master=True,preview_reserve=11)
            restored=Path(tmp)/"restored.mp4"
            download_upload_master(client,"example",manifest,restored)
            self.assertEqual(path.read_bytes(),restored.read_bytes())
            self.assertEqual(manifest["parts"],2)

if __name__=="__main__":
    unittest.main()
