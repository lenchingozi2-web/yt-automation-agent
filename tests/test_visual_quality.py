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
from worker import (fetch_pixabay, validate_visual_coverage, presenter_visual_quality, render_scene, verify_render_geometry)
from studio_subscription import presenter_shot_plan
from studio_audio import write_srt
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

    def test_presenter_only_at_real_cta_even_with_complete_stock(self):
        narration = "Here is the evidence. If this helped, like this video and subscribe to LenxiQ. Now the conclusion."
        cues=[(0,2,"Here is the evidence."),(2,4,"If this helped, like this video"),(4,6,"and subscribe to LenxiQ."),(6,8,"Now the conclusion.")]
        windows = presenter_shot_plan(cues,8,5,narration)
        self.assertEqual([(frames,presenter) for frames,_,presenter in windows],[(60,False),(120,True),(60,False)])
        self.assertEqual(sum(frames for frames,_,_ in windows),240)
        quality=presenter_visual_quality([(25,True),(4,False),(31,True)],4)
        self.assertEqual(quality["stock_fraction"],round(56/60,4))
        self.assertEqual(quality["fallback_seconds"],0)
        self.assertEqual(quality["subscription_presenter_seconds"],4)
        self.assertEqual(quality["presenter_seconds"],4)
        self.assertNotIn("presenter_intro_seconds",quality)

    def test_cta_counts_against_total_presenter_time_cap(self):
        quality=presenter_visual_quality([(40,True),(5,False),(10,True),(5,False)],5)
        self.assertEqual(quality["fallback_seconds"],5)
        self.assertEqual(quality["presenter_seconds"],10)
        with self.assertRaisesRegex(ValueError,"required spoken subscription"):
            presenter_visual_quality([(60,True)],0)
        with self.assertRaisesRegex(ValueError,"Visual quality check"):
            presenter_visual_quality([(40,True),(15,False),(5,False)],5)

    @patch("worker.presenter_clip")
    def test_actual_full_screen_cut_and_stock_before_and_after(self, render_host):
        def ffmpeg(*args):
            return subprocess.check_output(["ffmpeg","-v","error","-y",*args],stderr=subprocess.PIPE)
        def image_at(path,time):
            return Image.open(BytesIO(ffmpeg("-ss",str(time),"-i",str(path),"-frames:v","1",
                "-f","image2pipe","-vcodec","png","-threads","1","-"))).convert("RGB")
        # This integration test isolates editing and original narration muxing.
        # Neural inference is covered by the separate real-model workflow.
        def fixture_host(path, pcm, start_frame, frames, portrait, **kwargs):
            size = "432x768" if portrait else "768x432"
            ffmpeg("-f","lavfi","-i",f"color=c=0x987754:s={size}:r=30",
                   "-frames:v",str(frames),"-c:v","libx264","-threads","1","-pix_fmt","yuv420p",str(path))
        render_host.side_effect = fixture_host
        with TemporaryDirectory() as tmp:
            directory=Path(tmp)
            pcm=directory/"narration.wav"
            ffmpeg("-f","lavfi","-i","sine=frequency=220:sample_rate=48000:duration=4","-ac","1",str(pcm))
            text="Before. Like this video and subscribe to LenxiQ. After."
            cues=[(0,1,"Before."),(1,3,"Like this video and subscribe to LenxiQ."),(3,4,"After.")]
            srt=directory/"caption.srt"; write_srt(cues,srt)
            for number,(width,height) in enumerate([(640,360),(360,640)],1):
                with self.subTest(dimensions=(width,height)):
                    before=directory/f"stock-before-{width}.mp4"
                    after=directory/f"stock-after-{width}.mp4"
                    for path,color in [(before,"blue"),(after,"red")]:
                        ffmpeg("-f","lavfi","-i",f"color=c={color}:s={width}x{height}:r=30:d=1",
                               "-c:v","libx264","-threads","1","-bf","0","-pix_fmt","yuv420p",str(path))
                    avatar=directory/f"presenter_{number}.mp4"
                    plan=presenter_shot_plan(cues,4,5,text)
                    self.assertEqual([(frames,host) for frames,_,host in plan],[(30,False),(60,True),(30,False)])
                    clip=render_scene({"scene_number":number,"format":"9:16" if height>width else "16:9"},
                        [before,avatar,after],pcm,srt,directory,duration=4,size=(width,height),
                        shot_frames=[frames for frames,_,_ in plan])
                    self.assertEqual(verify_render_geometry(clip,(width,height),4)[1],4)
                    first,host,last=(image_at(clip,t) for t in (.35,1.6,3.6))
                    self.assertGreater(first.getpixel((10,10))[2],200)
                    self.assertGreater(last.getpixel((10,10))[0],200)
                    # Both left and right sides change: not a picture-in-picture.
                    for x,y in [(10,10),(width-11,10),(10,height//2),(width-11,height//2)]:
                        r,g,b=host.getpixel((x,y))
                        self.assertFalse(b>200 and r<25 and g<25)
                        self.assertFalse(r>200 and g<25 and b<25)
                    self.assertGreater(host.getpixel((width//2,height//3))[0],host.getpixel((width//2,height//3))[2])
                    self.assertTrue(clip.with_suffix(".wav").exists())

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
