"""Regressions for real media streams, cache integrity and unattended production."""
import asyncio
import json
import math
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from googleapiclient.errors import HttpError
from studio_audio import make_audio, phrase_cues, retime_srt, validate_audio, write_srt
from studio_automation import generate_researched_draft
from worker import prepare_scene_audio, render_scene, scene_durations, stitch, verify_render_geometry, video_details, safe_publish_error, save_fields, usable_footage, run
from studio_publish import publication_due, thumbnail_due
from studio_revision import stitch_revision

from studio_retry import retry_io



class DailyAutomationSlotRegression(unittest.TestCase):
    def test_background_requests_cannot_create_or_research_a_video(self):
        from studio_automation import queue_daily, main
        for event, confirmation, topic in [
            ("schedule", "true", "Named topic"), ("repository_dispatch", "true", "Named topic"),
            ("", "true", "Named topic"), ("workflow_dispatch", "false", "Named topic"),
            ("workflow_dispatch", "true", "auto"), ("workflow_dispatch", "true", " "),
        ]:
            with self.subTest(event=event, confirmation=confirmation, topic=topic), patch.dict(os.environ, {
                "GITHUB_EVENT_NAME": event, "STUDIO_EXPLICIT_PRODUCTION": confirmation, "VIDEO_TOPIC": topic,
            }, clear=True):
                client = Mock()
                with patch("studio_automation.generate_researched_draft") as generate, patch("studio_automation.create_client") as connect:
                    self.assertIsNone(queue_daily(client))
                    main()
                    client.table.assert_not_called()
                    generate.assert_not_called()
                    connect.assert_not_called()

    def test_legacy_production_requires_explicit_selection(self):
        from studio_automation import explicit_production_requested
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch",
                                     "STUDIO_EXPLICIT_PRODUCTION": "true", "VIDEO_TOPIC": "Learning methods"}, clear=True):
            self.assertTrue(explicit_production_requested())

    def test_workflows_keep_research_separate_from_production(self):
        root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        self.assertNotIn("schedule:", (root / "daily_video.yml").read_text())
        self.assertNotIn("push:", (root / "studio_e2e.yml").read_text())
        self.assertIn("schedule:", (root / "nightly_research.yml").read_text())

    def test_six_distinct_local_windows_and_stable_retries(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from studio_automation import daily_automation_key
        zone = ZoneInfo("Africa/Lagos")
        slots = [daily_automation_key(datetime(2026, 11, 23, hour, 17, tzinfo=zone), "schedule")
                 for hour in (0, 4, 8, 12, 16, 20)]
        self.assertEqual(len(set(slots)), 6)
        self.assertEqual(daily_automation_key(datetime(2026, 11, 23, 4, 17, tzinfo=zone), "schedule"),
                         daily_automation_key(datetime(2026, 11, 23, 7, 59, tzinfo=zone), "schedule"))
        self.assertNotEqual(slots[0], daily_automation_key(
            datetime(2026, 11, 24, 0, 17, tzinfo=zone), "schedule"))

    def test_manual_dispatched_runs_do_not_reuse_scheduled_slot(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from studio_automation import daily_automation_key
        now = datetime(2026, 11, 23, 12, 17, tzinfo=ZoneInfo("Africa/Lagos"))
        self.assertEqual(daily_automation_key(now, "workflow_dispatch", "1001"), "manual:1001")
        self.assertEqual(daily_automation_key(now, "workflow_dispatch", "1001"),
                         daily_automation_key(now, "workflow_dispatch", "1001"))
        self.assertNotEqual(daily_automation_key(now, "workflow_dispatch", "1001"),
                            daily_automation_key(now, "workflow_dispatch", "1002"))
        self.assertNotEqual(daily_automation_key(now, "schedule"),
                            daily_automation_key(now, "workflow_dispatch", "1001"))


class UploadRegression(unittest.TestCase):
    def test_youtube_metadata_preserves_source_urls_within_byte_limit(self):
        from worker import youtube_snippet
        sources = "\n\nSources\nJournal — https://example.org/study"
        snippet = youtube_snippet({"title": "<AI> Study", "description": "é" * 3000 + sources,
                                   "tags": ["learning", "learning", "x" * 510, "health"]})
        self.assertEqual(snippet["title"], "AI Study")
        self.assertTrue(snippet["description"].endswith(sources))
        self.assertLessEqual(len(snippet["description"].encode()), 5000)
        self.assertEqual(snippet["tags"], ["learning", "health"])

    def test_youtube_chapters_use_rendered_timestamps_and_keep_sources(self):
        from worker import youtube_chapters, youtube_filename, youtube_snippet
        scenes = [{"chapter_title": "The study question"}, {}, {"chapter_title": "The findings"},
                  {"chapter_title": "Putting it into practice"}]
        timeline = [{"scene_number": i + 1, "start": t} for i, t in enumerate([0, 8, 143.75, 281.4])]
        chapters = youtube_chapters(scenes, timeline, 695)
        self.assertEqual([chapter["start"] for chapter in chapters], [0, 143, 281])
        snippet = youtube_snippet({"title": "The Study", "description": "é" * 3000 + "\n\nSources\nhttps://example.org/study",
                                  "youtube_chapters": chapters})
        self.assertIn("00:00 The study question\n02:23 The findings\n04:41 Putting it into practice", snippet["description"])
        self.assertTrue(snippet["description"].endswith("https://example.org/study"))
        self.assertLessEqual(len(snippet["description"].encode()), 5000)
        self.assertEqual(youtube_filename("À study about AI & health"), "a-study-about-ai-health.mp4")

    def test_every_upload_starts_private_and_public_time_is_upload_completion_plus_60(self):
        from datetime import datetime, timedelta, timezone
        from worker import activate_private_schedule, youtube_upload_status
        now = datetime(2026, 11, 13, tzinfo=timezone.utc)
        self.assertEqual(youtube_upload_status({}, now), {"privacyStatus": "private", "selfDeclaredMadeForKids": False})
        self.assertEqual(youtube_upload_status({"publish_at": "2000-01-01T00:00:00Z"}, now)["privacyStatus"], "private")
        fake = type("YouTube", (), {})()
        fake.videos = lambda: type("Videos", (), {"update": lambda self, **kwargs: type("Req", (), {"execute": lambda self: kwargs["body"]})()})()
        result = activate_private_schedule(fake, "dQw4w9WgXcQ", now)
        self.assertEqual(result, (now + timedelta(minutes=60)).isoformat().replace("+00:00", "Z"))

    @patch("worker.time.sleep")
    @patch("worker.MediaFileUpload")
    @patch("worker.youtube_credentials")
    @patch("worker.build")
    def test_lost_response_after_upload_session_started_requires_reconciliation(self, build, credentials, media, sleep):
        from worker import UploadOutcomeUncertain, upload_youtube
        request = build.return_value.videos.return_value.insert.return_value
        request.resumable_uri = "fixture"
        request.next_chunk.side_effect = TimeoutError()
        with self.assertRaises(UploadOutcomeUncertain) as result:
            upload_youtube({"title": "Saved production"}, Path("fixture.mp4"))
        self.assertEqual(safe_publish_error(result.exception)[0], "upload_uncertain")
        self.assertEqual(request.next_chunk.call_count, 4)




class PixabayInterruptionRegression(unittest.TestCase):
    def test_broken_video_and_photo_downloads_raise_retryable_error(self):
        """A network reset must not shadow the enclosing interrupted flag."""
        import httpx
        from unittest.mock import AsyncMock, MagicMock
        from studio_retry import TemporaryRenderError
        from worker import fetch_pixabay

        for media_type in ("video", "image"):
            with self.subTest(media_type=media_type), TemporaryDirectory() as tmp:
                video_hit = {"id": 12, "tags": "learning", "duration":6,
                             "videos": {"hd": {"url": "https://example.invalid/clip.mp4",
                                               "width": 1920, "height": 1080, "size": 2_000_000}}}
                photo_hit = {"id": 13, "tags": "learning",
                             "largeImageURL": "https://example.invalid/photo.jpg",
                             "imageWidth": 1920, "imageHeight": 1080}
                client = MagicMock()
                client.__aenter__ = AsyncMock(return_value=client)
                client.__aexit__ = AsyncMock(return_value=False)

                async def get_stock(endpoint, **kwargs):
                    is_video = endpoint.endswith("/videos/")
                    selected = media_type == ("video" if is_video else "image")
                    hits = [video_hit if is_video else photo_hit] if selected else []
                    return Mock(status_code=200, json=lambda: {"hits": hits},
                                raise_for_status=lambda: None)

                client.get = AsyncMock(side_effect=get_stock)
                broken_stream = MagicMock()
                broken_stream.__aenter__ = AsyncMock(side_effect=httpx.ReadError("simulated disconnect"))
                broken_stream.__aexit__ = AsyncMock(return_value=False)
                client.stream.return_value = broken_stream
                scene = {"narration": "Learning improves through examples.",
                         "search_queries": ["learning"], "picture_size": (1920, 1080)}
                with (patch.dict(os.environ, {"PIXABAY_API_KEY": "test-key"}),
                      patch("worker.httpx.AsyncClient", return_value=client),
                      patch("worker.footage_intent", return_value=(["learning"], [], {"learning"})),
                      patch("worker.contextual_searches", return_value=[]),
                      patch("worker.footage_relevance", return_value=5)):
                    with self.assertRaisesRegex(TemporaryRenderError, "interrupted"):
                        asyncio.run(fetch_pixabay(scene, Path(tmp) / "raw.mp4", set(), set(), {}))
                self.assertTrue(client.stream.called)


class PictureQualityRegression(unittest.TestCase):
    def test_stock_selection_ranks_the_detail_remaining_after_the_crop(self):
        from worker import stock_video_variants

        def variant(url, width, height, size):
            return {"url": url, "width": width, "height": height, "size": size}

        clip = {"videos": {
            "tiny": variant("Tiny", 480, 854, 1_000_000),
            "wide": variant("Wide", 1920, 1080, 5_000_000),
            "mid": variant("Small HD", 720, 1280, 6_000_000),
            "native": variant("Full HD", 1080, 1920, 12_000_000),
            "large": variant("4K", 2160, 3840, 45_000_000),
            "oversize": variant("Oversize", 2160, 3840, 75_000_000),
        }}
        ranked = [entry[-1]["url"] for entry in stock_video_variants(clip, (1080, 1920))]
        self.assertEqual(ranked, ["Full HD", "4K", "Small HD"])

    def test_private_master_round_trip_and_corrupt_part_detection(self):
        from studio_master import MASTER_BUCKET, download_upload_master, remove_upload_master, save_upload_master
        with TemporaryDirectory() as tmp, patch("studio_master.PART_BYTES", 8):
            directory = Path(tmp)
            master, preview, restored = [directory / name for name in ("master.mp4", "preview.mp4", "restored.mp4")]
            master.write_bytes(b"abcdefghijk")
            preview.write_bytes(b"preview")
            client = Mock()
            objects = {}
            bucket = client.storage.from_.return_value
            bucket.list.side_effect = lambda *_: [
                {"id": name, "name": name, "metadata": {"size": len(data)}} for name, data in objects.items()]
            bucket.upload.side_effect = lambda name, data, **_: objects.update({name: data})
            bucket.download.side_effect = objects.__getitem__
            bucket.remove.side_effect = lambda paths: [objects.pop(name) for name in paths]
            with patch("studio_master.bucket_exists", return_value=False):
                manifest = save_upload_master(client, "example", master, preview, "renders", "example.mp4")
            client.storage.create_bucket.assert_called_once_with(MASTER_BUCKET, options={"public": False})
            self.assertEqual(manifest["parts"], 2)
            download_upload_master(client, "example", manifest, restored)
            self.assertEqual(restored.read_bytes(), master.read_bytes())
            first = next(iter(objects))
            objects[first] = b"corrupt!"
            restored.unlink()
            with self.assertRaisesRegex(ValueError, "checksum"):
                download_upload_master(client, "example", manifest, restored)
            self.assertFalse(restored.exists())
            self.assertEqual(remove_upload_master(client, "example", has_bucket=True), 2)
            self.assertFalse(objects)

    def test_approved_upload_uses_the_private_master_instead_of_the_review_file(self):
        from worker import publish_saved
        manifest = {"sha256": "master"}
        row = {"id": "job", "status": "completed", "scenes": [{"_studio": {
            "title": "New video", "upload_master": manifest, "publish_status": "pending",
            "publish_approved_at": "2026-11-14T13:00:00Z", "publish_approved_by": "owner",
        }}]}
        client = Mock()
        with (
            TemporaryDirectory() as tmp,
            patch("worker.ROOT", Path(tmp)),
            patch("worker.save_fields"),
            patch("worker.credential_version", return_value="connected"),
            patch("worker.picture_track", return_value={"width": 1920, "height": 1080}),
            patch("worker.validate_audio"),
            patch("worker.download_upload_master", side_effect=lambda _, __, ___, path: path.write_bytes(b"master")) as download,
            patch("worker.upload_youtube", return_value=("example12345", "private", "2026-11-14T14:00:00Z")) as upload,
            patch("worker.apply_uploaded_thumbnail"),
        ):
            publish_saved(row, client)
            target = Path(tmp) / "job" / "new-video.mp4"
            download.assert_called_once_with(client, "job", manifest, target)
            self.assertEqual(upload.call_args.args[1], target)
            client.storage.from_.assert_not_called()


class ThumbnailRetryRegression(unittest.TestCase):
    @patch("worker.verify_thumbnail")
    @patch("worker.save_fields")
    @patch("worker.set_youtube_thumbnail")
    def test_reports_thumbnail_error_separately_from_the_video_upload(self, set_thumbnail, save, verify):
        from worker import apply_uploaded_thumbnail
        set_thumbnail.side_effect = HttpError(
            SimpleNamespace(status=403, reason="Forbidden"),
            b'{"error":{"message":"Forbidden","errors":[{"reason":"forbidden"}]}}',
        )
        row = {"id": "already-uploaded"}
        self.assertFalse(apply_uploaded_thumbnail(row, object(), "AbCdEf12345", Path("cover.jpg")))
        self.assertEqual(save.call_args.kwargs["thumbnail_publish_status"], "failed")
        self.assertIn("HTTP 403 forbidden", save.call_args.kwargs["progress_note"])
        self.assertNotIn("publish_status", save.call_args.kwargs)

    @patch("worker.verify_thumbnail")
    @patch("worker.save_fields")
    @patch("worker.set_youtube_thumbnail")
    def test_processing_delay_schedules_only_thumbnail_retry(self, set_thumbnail, save, verify):
        from datetime import datetime, timedelta, timezone
        from worker import apply_uploaded_thumbnail
        set_thumbnail.side_effect = HttpError(SimpleNamespace(status=404, reason="Not Found"),
            b'{"error":{"message":"Not found","errors":[{"reason":"videoNotFound"}]}}')
        now = datetime.now(timezone.utc)
        row = {"id": "uploaded", "status": "completed", "scenes": [{"_studio": {
            "publish_status": "uploaded", "publish_approved_at": now.isoformat(), "publish_approved_by": "owner",
            "youtube_id": "AbCdEf12345", "thumbnail_url": "https://example.org/cover.jpg",
        }}]}
        self.assertFalse(apply_uploaded_thumbnail(row, object(), "AbCdEf12345", Path("cover.jpg")))
        row["scenes"][0]["_studio"].update(save.call_args.kwargs)
        self.assertFalse(thumbnail_due(row, "auth", now))
        self.assertTrue(thumbnail_due(row, "auth", now + timedelta(minutes=5)))
        self.assertFalse(publication_due(row, "auth", now + timedelta(minutes=5)))


def ffmpeg(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True, timeout=90)


def energy(path, hz, start=0, seconds=.5):
    data = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(start), '-i', str(path),
        '-t', str(seconds), '-map', '0:a:0', '-ac', '1', '-ar', '8000', '-f', 'f32le', '-'])
    values = struct.unpack('<' + 'f' * (len(data) // 4), data)
    return abs(sum(v * complex(math.cos(2*math.pi*hz*i/8000), math.sin(2*math.pi*hz*i/8000)) for i,v in enumerate(values)))


class ExternalRetryRegression(unittest.TestCase):
    def test_storage_retry_recovers_from_service_error_and_skips_permanent_errors(self):
        from unittest.mock import Mock
        from storage3.exceptions import StorageApiError
        outage = StorageApiError("temporary", "unavailable", 503)
        service = Mock(side_effect=[outage, "saved"])
        with patch("studio_retry.time.sleep"):
            self.assertEqual(retry_io(service, "save preview"), "saved")
        self.assertEqual(service.call_count, 2)

        denied = Mock(side_effect=StorageApiError("denied", "forbidden", 403))
        with self.assertRaises(StorageApiError):
            retry_io(denied, "save preview")
        self.assertEqual(denied.call_count, 1)


class MediaRegression(unittest.TestCase):
    def test_fixed_narration_gain_keeps_the_speakers_relative_dynamics(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source, output = directory / "narration.wav", directory / "leveled.wav"
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
                   "-af", "volume='if(lt(t,2),0.22,2)':eval=frame", source)
            prepare_scene_audio(source, output, 4)
            quiet_change = energy(output, 440, 1) / energy(source, 440, 1)
            strong_change = energy(output, 440, 3) / energy(source, 440, 3)
            self.assertAlmostEqual(quiet_change / strong_change, 1, delta=.02)
            self.assertEqual(validate_audio(output), 4)

    def test_uploaded_custom_assets_fill_scenes_before_pixabay(self):
        from worker import assign_uploaded_assets
        assets = [
            {"file_key": "custom-clips/demo-a.mp4"},
            {"file_key": "custom-clips/demo-b.jpg"},
        ]
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = assets
        scenes = [{"scene_number": number} for number in range(1, 4)]
        self.assertEqual(assign_uploaded_assets(client, scenes, "auto_fill_shortage"), 2)
        self.assertEqual(scenes[0]["custom_clip"], assets[0]["file_key"])
        self.assertEqual(scenes[0]["source_override"], "custom_clip")
        self.assertEqual(scenes[1]["custom_image"], assets[1]["file_key"])
        self.assertEqual(scenes[1]["source_override"], "custom_image")
        self.assertNotIn("custom_clip", scenes[2])
        self.assertNotIn("custom_image", scenes[2])

    def test_custom_only_reuses_uploaded_assets_when_scenes_outnumber_uploads(self):
        from worker import assign_uploaded_assets
        assets = [
            {"file_key": "custom-clips/demo-a.mp4"},
            {"file_key": "custom-clips/demo-b.jpg"},
        ]
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = assets
        scenes = [{"scene_number": number} for number in range(1, 6)]
        self.assertEqual(assign_uploaded_assets(client, scenes, "custom_only"), 5)
        self.assertEqual([scene.get("custom_clip") or scene.get("custom_image") for scene in scenes],
                         [assets[0]["file_key"], assets[1]["file_key"], assets[0]["file_key"],
                          assets[1]["file_key"], assets[0]["file_key"]])

    def test_fresh_stock_beats_a_repeated_clip_across_search_terms(self):
        import httpx
        from worker import fetch_pixabay
        requests = []

        def variants(url):
            return {"large": {"width": 1920, "height": 1080, "size": 14000, "url": url}}

        def data(request):
            if request.url.host == "pixabay.com":
                query = request.url.params["q"]
                hits = []
                if request.url.path.endswith("/videos/"):
                    if query == "ocean waves":
                        hits = [{"id": 1, "duration": 8, "tags": "ocean wave beach", "videos": variants("https://stock.test/recent")}]
                    elif query == "sea waves":
                        hits = [{"id": 2, "duration": 8, "tags": "sea wave", "videos": variants("https://stock.test/fresh")}]
                return httpx.Response(200, json={"hits": hits})
            requests.append(request.url.path)
            return httpx.Response(200, content=b"x" * 14_000)

        client = httpx.AsyncClient(transport=httpx.MockTransport(data))
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"PIXABAY_API_KEY": "fixture"}),
            patch("worker.httpx.AsyncClient", return_value=client),
            patch("worker.picture_track", return_value={"width": 1920, "height": 1080}),
            patch("worker.ffprobe_duration", return_value=8),
            patch("worker.usable_footage", return_value=True),
            patch("worker.run", side_effect=lambda command, **options: Path(command[-1]).write_bytes(b"video")),
        ):
            scene = {"narration": "Ocean waves arrive at the coast.", "search_queries": ["ocean waves", "sea waves"],
                     "footage_override": True}
            selected = asyncio.run(fetch_pixabay(scene, Path(tmp) / "stock.mp4", set(), {"1"}, {}))
        self.assertEqual(selected, "2")
        self.assertEqual(requests, ["/fresh"])

    def test_recent_stock_is_never_recycled_even_when_no_fresh_match(self):
        import httpx
        from worker import fetch_pixabay

        def data(request):
            if request.url.host != "pixabay.com":
                self.fail("A previously used asset must not be downloaded")
            if request.url.path.endswith("/videos/"):
                hits = [{"id": 17, "duration": 8, "tags": "ocean wave",
                         "videos": {"large": {"width": 1920, "height": 1080,
                                               "size": 14000, "url": "https://stock.test/old"}}}]
            else:
                hits = [{"id": 18, "tags": "ocean wave", "imageWidth": 1920,
                         "imageHeight": 1080, "largeImageURL": "https://stock.test/old.jpg"}]
            return httpx.Response(200, json={"hits": hits})

        client = httpx.AsyncClient(transport=httpx.MockTransport(data))
        with (TemporaryDirectory() as tmp,
              patch.dict(os.environ, {"PIXABAY_API_KEY": "fixture"}),
              patch("worker.httpx.AsyncClient", return_value=client)):
            scene = {"narration": "Ocean waves arrive.", "search_queries": ["ocean waves"],
                     "footage_override": True}
            self.assertIsNone(asyncio.run(fetch_pixabay(scene, Path(tmp) / "stock.mp4",
                                                        set(), {"17", "photo-18"}, {})))

    def test_stock_history_survives_production_deletion(self):
        from unittest.mock import Mock
        from studio_revision import FOOTAGE_LEDGER, read_footage_ledger, save_footage_ledger
        client = Mock()
        bucket = client.storage.from_.return_value
        stored = {}
        bucket.upload.side_effect = lambda name, content, **kwargs: stored.update({name: content})
        bucket.list.side_effect = lambda *args: [{"name": name} for name in stored]
        bucket.download.side_effect = stored.__getitem__
        with patch("studio_revision.bucket_exists", return_value=True):
            self.assertEqual(read_footage_ledger(client), {})
            save_footage_ledger(client, {}, {"9"}, {"photo-18"})
            self.assertIn(FOOTAGE_LEDGER, stored)
            self.assertEqual(set(read_footage_ledger(client)), {"9", "photo-18"})
            client.table.assert_not_called()

    def test_requested_runtime_retimes_audio_and_captions_in_both_formats(self):
        self.assertEqual(sum(round(d * 30) for d in scene_durations([60.8, 61.9, 60.2], 180)), 5400)
        self.assertEqual(sum(round(d * 30) for d in scene_durations([234.1, 239.9, 242.7], 720)), 21600)
        with self.assertRaisesRegex(ValueError, "Adjust the script length"):
            scene_durations([15], 720)
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source, audio, srt = directory/"footage.mp4", directory/"voice.wav", directory/"voice.srt"
            ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30", "-t", "1", "-c:v", "libx264", source)
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "2.4", audio)
            write_srt([(0.6, 1.2, "This caption follows the voice.")], srt)
            timed = retime_srt(srt, directory/"timed.srt", 1.2, 2)
            self.assertIn("00:00:00,500 --> 00:00:01,000", timed.read_text())
            for ratio, size in [("9:16", (144, 256)), ("16:9", (256, 144))]:
                clip = render_scene({"scene_number": 1, "format": ratio}, source, audio, timed, directory,
                                    duration=2, size=size, tempo=1.2)
                final = stitch([clip], directory)
                actual_ratio, actual_duration = verify_render_geometry(final, size, 2)
                self.assertEqual(actual_ratio, ratio)
                self.assertAlmostEqual(actual_duration, 2, delta=1 / 30)
                self.assertGreater(energy(final, 440, start=1.45), energy(final, 880, start=1.45) * 10)

    def test_long_form_is_one_continuous_render_with_every_logical_scene(self):
        long_scenes = [
            {"narration": f"Chapter {number} explains the next step with uninterrupted narration.",
             "search_queries": ["educational technology"],
             **({"_studio": {"duration_seconds": 1200, "format": "16:9"}} if number == 1 else {})}
            for number in range(1, 101)
        ]
        parsed, ratio, meta = video_details({"title": "One complete masterclass", "scenes": long_scenes})
        self.assertEqual(ratio, "16:9")
        self.assertEqual(meta["duration_seconds"], 1200)
        self.assertEqual({scene["logical_scene"] for scene in parsed}, set(range(1, 101)))
        self.assertEqual(" ".join(scene["narration"] for scene in parsed),
                         " ".join(scene["narration"] for scene in long_scenes))
        self.assertEqual(sum(round(s * 30) for s in scene_durations([300, 300, 300, 300], 1200)), 36000)
        long_scenes[0]["_studio"]["duration_seconds"] = 1800
        self.assertEqual(video_details({"scenes": long_scenes})[2]["duration_seconds"], 1800)
        long_scenes[0]["_studio"]["duration_seconds"] = 1801
        with self.assertRaisesRegex(ValueError, "duration is invalid"):
            video_details({"scenes": long_scenes})
        long_scenes[0]["_studio"]["duration_seconds"] = 1200
        with self.assertRaisesRegex(ValueError, "160 logical scenes"):
            video_details({"scenes": long_scenes + [dict(long_scenes[1])] * 61})

    def test_approximate_runtime_respects_narration_and_short_cap(self):
        self.assertAlmostEqual(sum(scene_durations([260, 265, 245], 720, approximate=True)), 770)
        self.assertAlmostEqual(sum(scene_durations([140, 150], 720, approximate=True)), 290)
        self.assertAlmostEqual(sum(scene_durations([70, 70], 180, approximate=True, words=300)), 128.5667, places=3)
        self.assertAlmostEqual(sum(scene_durations([100, 98], 180, approximate=True, ceiling=180)), 180)

    def test_saved_preview_speedup_retimes_picture_audio_and_edit_points(self):
        from worker import speed_up_preview
        with TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "preview.mp4", Path(tmp) / "faster.mp4"
            ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30",
                   "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                   "-t", "4.4", "-c:v", "libx264", "-c:a", "aac", source)
            captions = "1\n00:00:00,550 --> 00:00:01,100\nHello.\n"
            timeline = [{"start": start, "duration": 2.2, "captions": captions} for start in (0, 2.2)]
            revised, duration = speed_up_preview(source, output, timeline, 1.1)
            self.assertEqual(duration, 4)
            self.assertEqual([entry["start"] for entry in revised], [0, 2])
            self.assertIn("00:00:00,500 --> 00:00:01,000", revised[0]["captions"])
            self.assertGreater(energy(output, 440), energy(output, 484) * 10)

    def test_scene_narration_has_exact_samples_at_fractional_frame_boundaries(self):
        with TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "source.wav", Path(tmp) / "scene.wav"
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "2.4", source)
            for frames in (46, 53, 73):
                prepare_scene_audio(source, output, frames / 30, tempo=1.25)
                with wave.open(str(output), "rb") as pcm:
                    self.assertEqual(pcm.getnframes(), frames * 1600)

    def test_decoded_scene_mix_is_trimmed_to_the_picture_frame_clock(self):
        from worker import _extract_exact_scene_audio
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            mixed = directory / "mixed.mp4"
            pcm = directory / "aligned.wav"
            ffmpeg("-f", "lavfi", "-i", "color=blue:s=320x180:r=30",
                   "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                   "-t", "1.2", "-c:v", "libx264", "-c:a", "aac", mixed)
            _extract_exact_scene_audio(mixed, pcm, 48_000)
            with wave.open(str(pcm), "rb") as audio:
                self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes()),
                                 (2, 2, 48_000, 48_000))

    def test_narration_beats_stock_audio_and_survives_all_cuts(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            red, blue = directory/'red.mp4', directory/'blue.mp4'
            # This stereo stock track used to override the mono narration.
            for path, color in ((red, 'red'), (blue, 'blue')):
                ffmpeg('-f','lavfi','-i',f'color={color}:s=320x180:r=30',
                    '-f','lavfi','-i','sine=frequency=880:sample_rate=48000',
                    '-t','1.6','-ac','2','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',path)
            rendered = []
            for number, hz in ((1,440),(2,660)):
                audio, srt = directory/f'voice{number}.wav', directory/f'voice{number}.srt'
                ffmpeg('-f','lavfi','-i',f'sine=frequency={hz}:sample_rate=24000','-t','1.6','-ac','1',audio)
                write_srt([(0,1.6,'Narration survives the cut.')],srt)
                output = render_scene({'scene_number':number,'format':'16:9'},[red,blue],audio,srt,directory)
                self.assertGreater(energy(output,hz), energy(output,880)*15)
                rendered.append(output)
            final = stitch(rendered,directory)
            validate_audio(final,expected=3.2)
            self.assertGreater(energy(final,440,start=.2), energy(final,880,start=.2)*15)
            self.assertGreater(energy(final,660,start=1.9), energy(final,880,start=1.9)*15)
            # A new shot really appears; no long frozen frame.
            from PIL import Image
            import io
            colors=[]
            for point in (.2,1.0):
                png=subprocess.check_output(['ffmpeg','-v','error','-ss',str(point),'-i',str(rendered[0]),'-frames:v','1','-f','image2pipe','-vcodec','png','-threads','1','-'])
                colors.append(Image.open(io.BytesIO(png)).getpixel((100,100)))
            self.assertGreater(colors[0][0],colors[0][2]+100)
            self.assertGreater(colors[1][2],colors[1][0]+100)
            self.assertIn(b'moov',final.read_bytes()[:10000])

    def test_selected_background_track_is_mixed_into_the_final_custom_video(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            footage, voice, music, captions = (directory / name for name in
                                               ("footage.mp4", "voice.wav", "music.wav", "voice.srt"))
            ffmpeg("-f", "lavfi", "-i", "color=blue:s=320x180:r=30", "-t", "2",
                   "-c:v", "libx264", footage)
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "2", voice)
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000", "-t", "0.4", music)
            write_srt([(0, 2, "Narration remains clear while music plays.")], captions)
            scene = render_scene({"scene_number": 1, "format": "16:9"}, footage, voice,
                                 captions, directory, duration=2)
            final = stitch([scene], directory, music=music)
            self.assertGreater(energy(final, 440), energy(final, 880) * 1.5)
            self.assertGreater(energy(final, 880), 0)
            validate_audio(final, expected=2)

    def test_neural_retry_rejects_partial_audio_and_preserves_timing(self):
        with TemporaryDirectory() as tmp:
            directory=Path(tmp)
            calls=[]
            async def fake(text,path):
                calls.append(text)
                if len(calls)==1:
                    path.write_bytes(b'partial audio')
                    raise ConnectionError('interrupted')
                ffmpeg('-f','lavfi','-i','sine=frequency=440:sample_rate=24000','-t','2',path)
                return [(i * .6, (i + 1) * .6, word) for i, word in enumerate(text.split())]
            scene={'scene_number':1,'narration':'Hello world'}
            with patch('studio_audio.synthesize',fake), patch('studio_audio.time.sleep'):
                audio,srt=make_audio(scene,directory)
                self.assertEqual(len(calls),2)
                self.assertIn('00:00:01,300',srt.read_text())
                make_audio(scene,directory)
                self.assertEqual(len(calls),2)
                make_audio({**scene,'narration':'New narration'},directory)
                self.assertEqual(len(calls),3)
                validate_audio(audio)

    def test_failed_full_scene_recovers_in_same_voice_with_continuous_captions(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            calls = []
            line = "These are the words in the first phrase. These are all the words in the second phrase."
            async def fake(text, path):
                calls.append(text)
                if text == line or text == "These are all the words in the second phrase.":
                    raise ValueError("fixture timing error")
                ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000", "-t", "2.2", path)
                return [(i * .2, (i + 1) * .2, word) for i, word in enumerate(text.split())]
            with patch("studio_audio.synthesize", fake), patch("studio_audio.time.sleep"):
                audio, srt = make_audio({"scene_number": 9, "narration": line}, directory)
            self.assertEqual(calls[:2], [line, line])
            self.assertEqual(calls.count("These are all the words in the second phrase."), 2)
            self.assertAlmostEqual(validate_audio(audio), 4.12, places=2)
            self.assertIn("00:00:01,840", srt.read_text())
            captions = " ".join(line for line in srt.read_text().splitlines() if line and "-->" not in line and not line.isdecimal())
            self.assertEqual(captions, line)

    def test_audio_repair_preserves_picture_and_surrounding_narration(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / 'stock.mp4'
            ffmpeg('-f', 'lavfi', '-i', 'color=blue:s=320x180:r=30', '-t', '2', '-c:v', 'libx264', source)
            rendered = []
            for number, hz in ((1, 440), (2, 660), (3, 550)):
                audio, srt = directory / f'voice{number}.wav', directory / f'voice{number}.srt'
                ffmpeg('-f', 'lavfi', '-i', f'sine=frequency={hz}:sample_rate=48000', '-t', '1.6', audio)
                write_srt([(0, 1.6, 'Keep the picture.')], srt)
                rendered.append(render_scene({'scene_number': number}, source, audio, srt, directory))
            parent = stitch(rendered, directory).rename(directory / 'parent.mp4')
            replacement = directory / 'repair.wav'
            ffmpeg('-f', 'lavfi', '-i', 'sine=frequency=770:sample_rate=48000', '-t', '1.6', replacement)
            ffmpeg('-i', replacement, '-ac', '2', directory / 'repair_stereo.wav')
            revised = stitch_revision(parent, 48, 96, [], [directory / 'repair_stereo.wav'], "audio", directory)
            self.assertGreater(energy(revised, 440, start=.3), energy(revised, 770, start=.3) * 10)
            self.assertGreater(energy(revised, 770, start=1.9), energy(revised, 660, start=1.9) * 10)
            self.assertGreater(energy(revised, 550, start=3.5), energy(revised, 770, start=3.5) * 10)
            def picture(path):
                return subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '2.3', '-i', str(path),
                    '-vf', 'scale=1:1', '-frames:v', '1', '-pix_fmt', 'rgb24', '-threads', '1', '-f', 'rawvideo', '-'])
            self.assertTrue(all(abs(a-b) <= 3 for a,b in zip(picture(parent), picture(revised))))

    def test_visual_revision_copies_approved_frames_and_entire_narration(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            parent = folder / 'parent.mp4'
            replacement = folder / 'replacement.mp4'
            ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=30',
                   '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000',
                   '-t', '3', '-c:v', 'libx264', '-bf', '0', '-g', '30',
                   '-video_track_timescale', '90000', '-ac', '2', '-c:a', 'aac', parent)
            ffmpeg('-f', 'lavfi', '-i', 'color=blue:s=320x180:r=30', '-frames:v', 29,
                   '-c:v', 'libx264', '-bf', '0', '-video_track_timescale', '90000', replacement)
            revised = stitch_revision(parent, 30, 60, [replacement], [], "visual", folder)
            def frame_hashes(path):
                return [line.split(',')[-1].strip() for line in subprocess.check_output(
                    ['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:v:0', '-f', 'framemd5', '-'],
                    text=True).splitlines() if not line.startswith('#')]
            before, after = frame_hashes(parent), frame_hashes(revised)
            self.assertEqual(before[:30], after[:30])
            self.assertEqual(before[60:], after[60:])
            self.assertNotEqual(before[30:60], after[30:60])
            def audio_packet_hashes(path):
                result = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'a:0',
                    '-show_packets', '-show_entries', 'packet=data_hash', '-show_data_hash', 'sha256',
                    '-of', 'json', str(path)])
                return [packet["data_hash"] for packet in json.loads(result)["packets"]]
            self.assertEqual(audio_packet_hashes(parent), audio_packet_hashes(revised))

    def test_twelve_minute_join_keeps_continuous_narration(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            clips = []
            for name, frequency in [('a', 440), ('b', 660)]:
                clip = directory / (name + '.mp4')
                ffmpeg('-f', 'lavfi', '-i', 'color=blue:s=320x180:r=30', '-t', '12',
                       '-an', '-c:v', 'libx264', '-video_track_timescale', '90000', clip)
                ffmpeg('-f', 'lavfi', '-i', f'sine=frequency={frequency}:sample_rate=48000',
                       '-t', '12', '-ac', '2', clip.with_suffix('.wav'))
                clips.append(clip)
            final = stitch(clips * 30, directory)
            validate_audio(final, expected=720)
            for index in (0, 1, 29, 30, 58, 59):
                start = index * 12 + .1
                expected, other = (440, 660) if index % 2 == 0 else (660, 440)
                self.assertGreater(energy(final, expected, start=start), energy(final, other, start=start) * 10)

    def test_stitch_recovers_from_non_monotonic_picture_timestamps(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            clips = []
            frames = (24, 37, 32)
            for number, count in enumerate(frames):
                clip = directory / f'clip{number}.mp4'
                ffmpeg('-f', 'lavfi', '-i', 'color=blue:s=320x180:r=30', '-frames:v', count,
                       '-an', '-c:v', 'libx264', '-colorspace', ('bt709' if number % 2 else 'bt470bg'),
                       '-video_track_timescale', '90000', clip)
                ffmpeg('-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000',
                       '-t', f'{count / 30:.6f}', '-ac', '2', clip.with_suffix('.wav'))
                clips.append(clip)
            def mux(command, **options):
                if command[command.index('-c:v') + 1] == 'copy':
                    raise RuntimeError('FFmpeg exited: Non-monotonic DTS')
                return run(command, **options)
            with patch('worker.run', side_effect=mux):
                final = stitch(clips, directory)
            validate_audio(final, expected=sum(frames) / 30)
            self.assertGreater(energy(final, 440, start=2), energy(final, 660, start=2) * 10)

    def test_stitch_repairs_video_duration_mismatch_after_stream_copy(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            clip = directory / 'clip.mp4'
            # Simulate a scene MP4 that carries extra timestamped frames beyond
            # its PCM narration; stream copy would otherwise preserve the excess.
            ffmpeg('-f', 'lavfi', '-i', 'color=blue:s=320x180:r=30', '-frames:v', 45,
                   '-an', '-c:v', 'libx264', '-bf', '0', '-video_track_timescale', '90000', clip)
            ffmpeg('-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000',
                   '-t', '1', '-ac', '2', clip.with_suffix('.wav'))
            final = stitch([clip], directory)
            import worker
            media = worker.probe(final)
            video = next(track for track in media['streams'] if track.get('codec_type') == 'video')
            self.assertEqual(int(video['nb_frames']), 30)
            self.assertAlmostEqual(float(video['duration']), 1, delta=1 / 30)
            validate_audio(final, expected=1)

    def test_captions_break_at_clauses_and_pauses(self):
        marks = [(0,.3,'Here'),(.3,.5,'it'),(.5,.9,'is,'),(1,1.25,'one'),(1.26,1.6,'example.'),(2.1,2.4,'Done.')]
        self.assertEqual([cue[2] for cue in phrase_cues(marks, 2.5)], ['Here it is,', 'one example.', 'Done.'])

    def test_green_screen_stock_is_rejected(self):
        with TemporaryDirectory() as tmp:
            source=Path(tmp)/'keyed.mp4'
            ffmpeg('-f','lavfi','-i','color=0x00ff00:s=320x180:r=30','-t','2','-c:v','libx264','-pix_fmt','yuv420p',source)
            self.assertFalse(usable_footage(source))
            ffmpeg('-f','lavfi','-i','color=0x14232b:s=320x180:r=30','-t','2','-c:v','libx264','-pix_fmt','yuv420p',source)
            self.assertTrue(usable_footage(source))

    def test_silent_audio_is_rejected(self):
        with TemporaryDirectory() as tmp:
            audio=Path(tmp)/'silent.wav'
            ffmpeg('-f','lavfi','-i','anullsrc=r=48000:cl=stereo','-t','1',audio)
            with self.assertRaisesRegex(ValueError,'silent'):
                validate_audio(audio)







class StoragePressureRecoveryRegression(unittest.TestCase):
    def test_never_downgrades_when_full_resolution_will_not_fit(self):
        from studio_master import save_upload_master

        with TemporaryDirectory() as tmp:
            master = Path(tmp) / "master.mp4"
            preview = Path(tmp) / "preview.mp4"
            master.write_bytes(b"M" * 20)
            preview.write_bytes(b"P" * 5)
            client = Mock()

            def inventory(_client, bucket, **kwargs):
                return [{"name": "other.mp4", "metadata": {"size": 90}}] if bucket == "renders" else []

            with (patch("studio_master.STORAGE_BUDGET", 100),
                  patch("studio_master.bucket_exists", return_value=True),
                  patch("studio_master.media_objects", side_effect=inventory),
                  patch("studio_master.reclaim_expired_uploaded_media", return_value=0) as cleanup):
                with self.assertRaisesRegex(ValueError, "nearly full"):
                    save_upload_master(client, "current", master, preview, "renders", "current.mp4")
                cleanup.assert_called_once_with(client, "current")
                client.storage.from_.assert_not_called()

    def test_expired_upload_reclamation_precedes_full_resolution_save(self):
        from studio_master import save_upload_master

        with TemporaryDirectory() as tmp:
            master = Path(tmp) / "master.mp4"
            preview = Path(tmp) / "preview.mp4"
            master.write_bytes(b"M" * 20)
            preview.write_bytes(b"P" * 5)
            client = Mock()
            usage = {"value": 90}

            def inventory(_client, bucket, **kwargs):
                return [{"name": "older.mp4", "metadata": {"size": usage["value"]}}] if bucket == "renders" else []

            def recover(_client, _video_id):
                usage["value"] = 20
                return 1

            with (patch("studio_master.STORAGE_BUDGET", 100),
                  patch("studio_master.bucket_exists", return_value=True),
                  patch("studio_master.media_objects", side_effect=inventory),
                  patch("studio_master.reclaim_expired_uploaded_media", side_effect=recover)):
                manifest = save_upload_master(
                    client, "current", master, preview, "renders", "current.mp4")
            self.assertIsNotNone(manifest)
            self.assertEqual(manifest["bytes"], 20)
            client.storage.from_.return_value.upload.assert_called_once()


class LongVideoPreflightRegression(unittest.TestCase):
    def test_obviously_full_storage_is_caught_before_generating_a_long_voice(self):
        from studio_master import preflight_long_video_storage
        from studio_master import STORAGE_BUDGET
        client = Mock()
        data = [{"name": "other-video.mp4", "metadata": {"size": STORAGE_BUDGET - 75_000_000}}]
        with (patch("studio_master.bucket_exists", return_value=False),
              patch("studio_master.media_objects", side_effect=lambda *a, **k: iter(data)),
              patch("studio_master.reclaim_expired_uploaded_media", return_value=0)):
            with self.assertRaisesRegex(ValueError, "Not enough Studio storage"):
                preflight_long_video_storage(client, "current-video", 1200)
        with (patch("studio_master.bucket_exists", return_value=False),
              patch("studio_master.media_objects", return_value=iter([]))):
            preflight_long_video_storage(client, "current-video", 1200)

    def test_30_minute_video_fits_remaining_storage_without_reducing_audio(self):
        from studio_master import long_video_bitrate, OBJECT_LIMIT
        available = 634 * 1024 * 1024
        cap = long_video_bitrate(available, 1800)
        self.assertGreater(cap, 1700)
        self.assertLess(cap, 2700)
        self.assertLess(int((cap + 160) * 1000 * 1800 / 8 * 1.12) + OBJECT_LIMIT + 24 * 1024 * 1024, available)

    def test_short_videos_skip_approximate_long_video_preflight(self):
        from studio_master import preflight_long_video_storage
        with patch("studio_master.media_objects") as listing:
            preflight_long_video_storage(Mock(), "new-video", 180)
            listing.assert_not_called()


class DailyStorageBudgetRegression(unittest.TestCase):
    def test_explicit_video_defers_when_private_masters_consume_headroom(self):
        from datetime import datetime, timezone
        from studio_automation import queue_daily
        from studio_master import STORAGE_BUDGET

        client = Mock()
        client.table.return_value.select.return_value.order.return_value.limit.return_value.execute.return_value = SimpleNamespace(data=[])
        client.table.return_value.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=[])
        client.table.return_value.select.return_value.gte.return_value.execute.return_value = SimpleNamespace(data=[], count=0)

        def inventory(_client, bucket):
            if bucket == "studio-masters":
                return [{"metadata": {"size": STORAGE_BUDGET - 150 * 1024 * 1024}}]
            return [{"metadata": {"size": 110 * 1024 * 1024}}]

        with (patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch", "STUDIO_EXPLICIT_PRODUCTION": "true", "VIDEO_TOPIC": "Learning methods"}),
              patch("studio_automation.media_objects", side_effect=inventory),
              patch("studio_automation.bucket_exists", return_value=True),
              patch("studio_automation.generate_researched_draft") as generate):
            result = queue_daily(client, now=datetime(2026, 11, 15, tzinfo=timezone.utc))
        self.assertIsNone(result)
        generate.assert_not_called()


class PipelineRegression(unittest.TestCase):
    def test_saved_settings_beat_conflicting_database_defaults(self):
        _, ratio, details = video_details({"format": "16:9", "duration_seconds": 180, "scenes": [
            {"narration": "Keep the selected settings.", "_studio": {"aspect_ratio": "9:16", "duration_seconds": 60}},
        ]})
        self.assertEqual(ratio, "9:16")
        self.assertEqual(details["duration_seconds"], 60)
    def test_legacy_metadata_keeps_ratio_and_every_word(self):
        narration='This is a complete sentence. '*25
        scenes,ratio,details=video_details({'title':'Saved job','scenes':[{'narration':narration,
            'search_queries':'hospital,doctor','_studio':{'aspect_ratio':'9:16','duration_seconds':90}}], 'format':None})
        self.assertEqual(ratio,'9:16')
        self.assertEqual(' '.join(s['narration'] for s in scenes),narration.strip())
        self.assertTrue(all(len(s['narration'].split())<=40 for s in scenes))
        self.assertEqual(scenes[0]['search_queries'],['hospital','doctor'])

    def test_daily_generation_uses_shared_research_engine(self):
        from subprocess import CompletedProcess
        with patch('studio_automation.subprocess.run', return_value=CompletedProcess([], 0, '{"title":"A researched topic"}', '')) as run:
            draft = generate_researched_draft('Study methods', 60, '9:16', ['Previous video'])
            self.assertEqual(draft['title'], 'A researched topic')
            args, kwargs = run.call_args
            self.assertTrue(args[0][-1].endswith('src/lib/studio-daily.ts'))
            self.assertEqual(json.loads(kwargs['input'])['recent'], ['Previous video'])

    def test_auth_failure_gives_reconnect_action(self):
        state,note=safe_publish_error(RuntimeError('invalid_grant expired or revoked'))
        self.assertEqual(state,'auth_required')
        self.assertIn('Reconnect YouTube',note)

    def test_progress_and_upload_state_persist_in_actual_schema(self):
        class Query:
            data=[{'id':'one'}]
            def update(self,payload): self.payload=payload; return self
            def eq(self,*args): return self
            def execute(self): return self
        class Client:
            query=Query()
            def table(self,name): return self.query
        row={'id':'one','status':'completed','scenes':[{'narration':'Hello','_studio':{'aspect_ratio':'9:16'}}]}
        save_fields(Client(),row,publish_status='auth_required',progress_note='Reconnect')
        self.assertEqual(row['scenes'][0]['_studio']['publish_status'],'auth_required')
        self.assertEqual(row['scenes'][0]['_studio']['aspect_ratio'],'9:16')
        self.assertIn('worker_heartbeat_at',row['scenes'][0]['_studio'])

    def test_saved_upload_retries_once_after_authorization_changes(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 12, tzinfo=timezone.utc)
        meta = {"publish_status": "auth_required", "publish_auth_version": "previous",
                "publish_attempts": 5, "video_url": "https://storage.example/video.mp4"}
        row = {"status": "completed", "scenes": [{"_studio": meta}]}
        self.assertFalse(publication_due(row, "", now))
        self.assertFalse(publication_due(row, "previous", now))
        self.assertFalse(publication_due(row, "replacement", now))
        meta.update(publish_approved_at=now.isoformat(), publish_approved_by="owner")
        self.assertFalse(publication_due(row, "previous", now))
        self.assertTrue(publication_due(row, "replacement", now))
        meta["youtube_video_id"] = "existing-upload"
        self.assertFalse(publication_due(row, "replacement", now))

    def test_interrupted_upload_is_flagged_without_automatic_reupload(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 12, 10, tzinfo=timezone.utc)
        meta = {"publish_status": "uploading", "worker_heartbeat_at": "2026-11-12T09:55:00Z",
                "publish_approved_at": now.isoformat(), "publish_approved_by": "owner",
                "video_url": "https://storage.example/video.mp4"}
        row = {"status": "completed", "scenes": [{"_studio": meta}]}
        self.assertFalse(publication_due(row, "credential", now))
        meta["worker_heartbeat_at"] = "2026-11-12T07:00:00Z"
        self.assertTrue(publication_due(row, "credential", now))
        meta["publish_status"] = "upload_uncertain"
        self.assertFalse(publication_due(row, "credential", now))
        meta["publish_requested"] = True
        self.assertTrue(publication_due(row, "credential", now))

    def test_saved_render_waits_for_user_approval_even_with_working_credentials(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 12, tzinfo=timezone.utc)
        meta = {"publish_status": "awaiting_review", "video_url": "https://storage.example/video.mp4"}
        row = {"status": "completed", "scenes": [{"_studio": meta}]}
        self.assertFalse(publication_due(row, "credential", now))
        meta["publish_requested"] = True
        self.assertFalse(publication_due(row, "credential", now))
        meta.update(publish_approved_at=now.isoformat(), publish_approved_by="owner")
        self.assertTrue(publication_due(row, "credential", now))

if __name__=='__main__': unittest.main()

class MasterCompressionQualityRegression(unittest.TestCase):
    def test_master_uses_medium_encoding_without_changing_timestamps(self):
        from worker import video_encoder
        args = video_encoder()
        self.assertEqual(args[args.index("-preset") + 1], "medium")
        self.assertEqual(args[args.index("-crf") + 1], "18")
        self.assertEqual(args[args.index("-bf") + 1], "0")
        self.assertEqual(args[args.index("-pix_fmt") + 1], "yuv420p")


class ScheduledResearchFailureRegression(unittest.TestCase):
    def test_verified_script_failure_is_classified_without_queuing(self):
        from studio_automation import generate_researched_draft, ResearchDeferred
        from subprocess import CompletedProcess
        from unittest.mock import patch
        with patch("studio_automation.subprocess.run", return_value=CompletedProcess([], 1, "",
                "trace\\nThe draft still made claims its sources did not support. No video was queued. Try a shorter length or another story.")):
            with self.assertRaises(ResearchDeferred):
                generate_researched_draft("AUTO", 60, "9:16", [])

    def test_unexpected_process_failure_remains_hard_error(self):
        from studio_automation import generate_researched_draft, ResearchDeferred
        from subprocess import CompletedProcess
        from unittest.mock import patch
        with patch("studio_automation.subprocess.run", return_value=CompletedProcess([], 1, "", "Unexpected crash")):
            with self.assertRaises(RuntimeError) as error:
                generate_researched_draft("AUTO", 60, "9:16", [])
            self.assertNotIsInstance(error.exception, ResearchDeferred)
