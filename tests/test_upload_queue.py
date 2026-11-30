import json
import unittest
from datetime import datetime, timezone

from studio_subscription import subscription_scenes, is_subscription_prompt, presenter_range
from studio_upload_probe import uploads_pending, queue_work


class UploadQueueTests(unittest.TestCase):
    def row(self, **metadata):
        return {"id":"fixture", "status":"completed", "scenes":[{"_studio":{
            "duration_seconds":600,"video_url":"https://example.invalid/approved.mp4",
            "publish_status":"pending","publish_approved_at":"2026-11-28T20:00:00Z",
            "publish_approved_by":"owner",**metadata}}]}

    def test_saved_approved_video_is_due_without_any_render_work(self):
        queries=[]
        def read(query):
            queries.append(query)
            return [self.row()]
        self.assertTrue(uploads_pending(read,"credentials",datetime.now(timezone.utc)))
        self.assertTrue(all("eq.completed" in q for q in queries))
        self.assertFalse(uploads_pending(lambda _: [self.row(publish_approved_at=None)],"credentials",datetime.now(timezone.utc)))

    def test_no_credentials_or_no_work_never_requires_model_dependencies(self):
        self.assertFalse(uploads_pending(lambda _: self.fail("unnecessary read"),"",datetime.now(timezone.utc)))
        self.assertFalse(uploads_pending(lambda _: [],"credentials",datetime.now(timezone.utc)))

    def test_one_lightweight_probe_separates_uploads_renders_and_empty_queue(self):
        def read(query):
            return [] if "pending,rendering" in query else [self.row()]
        self.assertEqual(queue_work(read,"credentials",datetime.now(timezone.utc)),(False,True))
        self.assertEqual(queue_work(lambda _: [],"credentials",datetime.now(timezone.utc)),(False,False))
        self.assertEqual(queue_work(lambda _: [],"",datetime.now(timezone.utc),True),(True,False))

    def test_missing_subscription_is_added_once_without_changing_logical_scenes(self):
        row={"status":"rendering","scenes":[{"narration":f"Original sentence {i}.","_studio":{"duration_seconds":600}} for i in range(4)]}
        updated=subscription_scenes(row)
        self.assertEqual(len(updated),4)
        self.assertEqual(updated[0],row["scenes"][0])
        self.assertEqual(sum("subscribe" in s["narration"] for s in updated),1)
        self.assertIsNone(subscription_scenes({**row,"scenes":updated}))
        self.assertEqual(row["scenes"][2]["narration"],"Original sentence 2.")

    def test_approved_completed_revision_and_checkpoint_assets_are_preserved(self):
        for overrides in [{"publish_approved_at":"2026-11-28T20:00:00Z"},{"revision":{"mode":"audio"}},{"render_checkpoint":{"stage":"saving"}}]:
            row={"status":"rendering","scenes":[{"narration":"Original narration.","_studio":{"duration_seconds":600,**overrides}} for _ in range(4)]}
            self.assertIsNone(subscription_scenes(row))
        self.assertIsNone(subscription_scenes(self.row()))

    def test_single_scene_short_also_gets_one_spoken_invitation(self):
        row={"status":"pending","scenes":[{"narration":"Researchers subscribe to journals.","_studio":{"duration_seconds":60}}]}
        updated=subscription_scenes(row)
        self.assertEqual(len(updated),1)
        self.assertTrue(updated[0]["narration"].endswith("subscribe to LenxiQ for more."))
        self.assertIsNone(subscription_scenes({**row,"scenes":updated}))
        self.assertFalse(is_subscription_prompt("Researchers subscribe to journals."))
        self.assertTrue(is_subscription_prompt("Please subscribe to our channel."))

    def test_existing_invitation_aligns_to_actual_saved_caption_cues(self):
        narration="If you’re fascinated by how AI is reshaping human biology, take a second to like this video and subscribe to LenxiQ."
        cues=[(0,2.470,"If you’re fascinated by how AI is"),(2.470,4.057,"reshaping human biology,"),
              (4.057,6.538,"take a second to like this video"),(6.538,8.333,"and subscribe to LenxiQ.")]
        self.assertEqual(presenter_range(cues,8.333333,narration),(0,250))

    def test_legacy_string_scenes_preserve_their_storage_type(self):
        row={"status":"pending","scenes":json.dumps([{"text":"Original narration.","_studio":{"duration_seconds":600}} for _ in range(4)])}
        self.assertIsInstance(subscription_scenes(row),str)


if __name__=="__main__":
    unittest.main()
