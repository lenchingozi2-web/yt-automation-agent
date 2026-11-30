import asyncio
from io import BytesIO
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from PIL import Image
from studio_media import footage_relevance, prepare_stock_image
from studio_retry import TemporaryRenderError
from worker import (fetch_pixabay, validate_visual_coverage, add_presenter_intro,
                    ensure_presenter_presence, presenter_intro_frames, verify_render_geometry)
from research_fetcher import Source, appropriate_beat


class VisualQualityTests(unittest.TestCase):
    def test_search_moves_past_used_first_page_and_accepts_illustrations(self):
        pages = []
        image = BytesIO()
        Image.new("RGB", (1280, 720), "blue").save(image, "JPEG")

        def respond(request):
            if request.url.host == "pixabay.com":
                self.assertEqual(request.url.params["image_type"], "all")
                page = int(request.url.params["page"])
                pages.append(page)
                return httpx.Response(200, json={"hits": [{"id": page, "tags": "ocean wave", "imageWidth": 1280,
                    "imageHeight": 720, "largeImageURL": "https://stock.invalid/photo.jpg"}]})
            return httpx.Response(200, content=image.getvalue())

        async def perform():
            with TemporaryDirectory() as tmp:
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    return await fetch_pixabay({"scene_number": 2, "format": "9:16", "narration": "Ocean waves.",
                        "search_queries": ["ocean wave"], "thumbnail_search": True, "footage_override": True},
                        Path(tmp) / "stock.mp4", set(), {"photo-1"}, {}, shared_client=client)

        with patch.dict(os.environ, {"PIXABAY_API_KEY": "fixture"}):
            self.assertEqual(asyncio.run(perform()), "photo-2")
        self.assertEqual(pages, [1, 2])

    def test_landscape_photos_can_fill_portrait_without_losing_subject(self):
        image = Image.new("RGB", (1280, 720), "red")
        data = BytesIO()
        image.save(data, "JPEG")
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "portrait.png"
            prepare_stock_image(data.getvalue(), output, (1080, 1920))
            with Image.open(output) as rendered:
                self.assertEqual(rendered.size, (1080, 1920))
                self.assertGreater(rendered.getpixel((540, 960))[0], 240)

    def test_context_tags_need_one_anchor_but_explicit_replacement_needs_exact_subject(self):
        self.assertGreater(footage_relevance("laboratory, scientist", [], {"laboratory", "equipment"}, "laboratory equipment", True, contextual=True), 0)
        self.assertEqual(footage_relevance("mountain, landscape", [], {"mountain", "waterfall"}, "mountain waterfall", True), 0)
        self.assertEqual(footage_relevance("mountain", [], {"laboratory"}, "laboratory equipment", True, contextual=True), 0)

    def test_visual_quality_is_weighted_by_duration_and_checks_consecutive_cards(self):
        self.assertEqual(validate_visual_coverage([(80, True), (20, False)])["stock_fraction"], .8)
        for windows in [[(20, True), (30, False)], [(90, True), (11, False), (11, False)]]:
            with self.assertRaisesRegex(ValueError, "Visual quality check"):
                validate_visual_coverage(windows)

    def test_complete_stock_coverage_gets_one_short_inset(self):
        clips = [Path("first.mp4"), Path("second.mp4")]
        timeline = [{}, {}]
        audio_plan = [(Path("first.wav"), None, 25), (Path("second.wav"), None, 35)]
        with patch("worker.add_presenter_intro") as intro:
            quality = ensure_presenter_presence(clips, timeline, [(25, True), (35, True)], audio_plan, [25, 35])
        intro.assert_called_once_with(clips[0], Path("first.wav"), Path("first.wav"), 1.0, 120, None)
        self.assertEqual(quality["stock_fraction"], 1)
        self.assertEqual(quality["fallback_seconds"], 0)
        self.assertEqual(quality["presenter_intro_seconds"], 4)
        self.assertEqual(quality["presenter_seconds"], 4)
        self.assertEqual(timeline, [{"presenter_intro_seconds": 4}, {}])
        self.assertEqual(presenter_intro_frames(60, 1), 30)
        self.assertEqual(presenter_intro_frames(30, 10), 72)

    def test_real_fallback_needs_no_extra_presenter(self):
        with patch("worker.add_presenter_intro") as intro:
            quality = ensure_presenter_presence([Path("clip.mp4")], [{}], [(55, True), (5, False)], [], [60])
        intro.assert_not_called()
        self.assertEqual(quality["presenter_seconds"], 5)
        self.assertEqual(quality["presenter_intro_seconds"], 0)

    def test_inset_is_visible_only_during_intro_and_retains_audio(self):
        def ffmpeg(*args):
            return subprocess.check_output(["ffmpeg", "-v", "error", "-y", *args], stderr=subprocess.PIPE)
        def image_at(path, time):
            return Image.open(BytesIO(ffmpeg("-ss", str(time), "-i", str(path),
                "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-threads", "1", "-")))
        def audio_hash(path):
            return ffmpeg("-i", str(path), "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-")
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            pcm = directory / "narration.wav"
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=4", "-ac", "1", str(pcm))
            for width, height in [(640, 360), (360, 640)]:
                with self.subTest(dimensions=(width, height)):
                    clip = directory / f"stock-{width}.mp4"
                    ffmpeg("-f", "lavfi", "-i", f"color=c=blue:s={width}x{height}:r=30:d=4",
                           "-i", str(pcm), "-c:v", "libx264", "-threads", "1", "-bf", "0", "-pix_fmt", "yuv420p",
                           "-c:a", "aac", "-b:a", "160k", "-t", "4", str(clip))
                    before = audio_hash(clip)
                    add_presenter_intro(clip, pcm, pcm, 1, 60)
                    self.assertEqual(verify_render_geometry(clip, (width, height), 4)[1], 4)
                    self.assertEqual(audio_hash(clip), before)
                    # The face must be visible in the inset, not merely recorded in metadata.
                    intro = image_at(clip, .7).convert("RGB")
                    after = image_at(clip, 3).convert("RGB")
                    side = round(min(width*.29, height*.42)/2)*2
                    margin = max(8, round(min(width,height)*.025/2)*2)
                    area = intro.crop((width-margin-side, margin, width-margin, margin+side))
                    self.assertGreater(sum(1 for r,g,b in area.getdata() if r > 35 or g > 35), side*side*.25)
                    self.assertGreater(intro.getpixel((10,height-10))[2], 200)
                    self.assertGreater(after.getpixel((width-margin-side//2, margin+side//2))[2], 200)

    def test_rate_limit_is_retryable_instead_of_becoming_text_cards(self):
        async def perform():
            with TemporaryDirectory() as tmp:
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(429, headers={"X-RateLimit-Reset": "30"}))) as client:
                    await fetch_pixabay({"narration": "A student studies in class.", "search_queries": ["student classroom"]},
                                        Path(tmp) / "stock.mp4", set(), set(), {}, shared_client=client)
        with patch.dict(os.environ, {"PIXABAY_API_KEY": "fixture"}), self.assertRaises(TemporaryRenderError) as caught:
            asyncio.run(perform())
        self.assertGreaterEqual(caught.exception.retry_after, 29)

    def test_worker_respects_media_rate_limit_before_retrying_cached_work(self):
        from worker import render_job
        with (patch("worker.process", side_effect=[TemporaryRenderError("Rate limited", retry_after=30), None]),
              patch("worker.save_fields"), patch("worker.time.sleep") as sleep):
            self.assertTrue(render_job({"id": "fixture", "status": "rendering"}, None))
        sleep.assert_called_once_with(30)

    def test_medical_ai_benchmark_does_not_fill_education_slot(self):
        benchmark = Source("1", "Medical image reasoning", "Journal", "2026", "Radiologists benchmark AI diagnosis.")
        learning = Source("2", "Learning with feedback", "Journal", "2026", "Students used retrieval practice.")
        self.assertFalse(appropriate_beat(benchmark, "education"))
        self.assertTrue(appropriate_beat(learning, "education"))
        self.assertTrue(appropriate_beat(benchmark, "health"))


if __name__ == "__main__":
    unittest.main()
