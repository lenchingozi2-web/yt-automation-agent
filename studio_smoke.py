"""Disposable REAL render smoke test (Supabase + Edge TTS + FFmpeg + JPEG).
Creates an isolated test row directly in rendering state so the scheduled worker
does not take it. Always removes the row and uploaded test media. Does not
publish to YouTube or use the user's real drafts.
"""
from __future__ import annotations

import os
from copy import deepcopy
import shutil
import sys
import traceback
from unittest.mock import patch
from pathlib import Path

from supabase import create_client
from studio_maintenance import metadata
from studio_media import verify_thumbnail
from studio_master import MASTER_BUCKET, download_upload_master, remove_upload_master
from studio_publish import has_approval
from studio_retry import TemporaryRenderError
from worker import ROOT, fetch_broll, process, render_job, verify_render_geometry, video_details
# Verify multi-scene neural narration, montage, final audio and real storage.


def main() -> int:
    # Structural long-form check: inspect a 20-minute, 100-scene production without
    # rendering an expensive long video or creating multiple queue rows.
    long_scenes = [
        {"scene_number": index, "narration": f"Chapter {index} continues the same video with a distinct lesson.",
         "search_queries": ["educational video"],
         **({"_studio": {"duration_seconds": 1200, "format": "16:9"}} if index == 1 else {})}
        for index in range(1, 101)
    ]
    checked, ratio, metadata_values = video_details({"title": "One continuous masterclass", "scenes": long_scenes})
    assert metadata_values["duration_seconds"] == 1200 and ratio == "16:9"
    assert [scene["logical_scene"] for scene in checked] == list(range(1, 101))
    print("PASS: 100 logical scenes remain one 20-minute production, in original order.")

    url = os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY")
    if not url or not key:
        print("BLOCKED: GitHub Actions Supabase credentials missing")
        return 2
    client = create_client(url, key)
    os.environ.pop("YOUTUBE_TOKEN_JSON", None)  # Never publish a smoke test.
    user_id = None
    try:
        users = client.auth.admin.list_users(page=1, per_page=1)
        candidates = users.users if hasattr(users, "users") else users if isinstance(users, list) else []
        if candidates:
            user_id = str(candidates[0].id)
    except Exception:
        pass
    draft = [{
        "scene_number": 1, "narration": "Ocean waves roll toward the beach and wash over the sand.",
        "search_queries": ["ocean waves"], "format": "16:9",
        "_studio": {"aspect_ratio": "16:9", "thumbnail_title": "STUDIO VIDEO TEST", "duration_seconds": 10},
    }, {
        "scene_number": 2, "narration": "Forest trees shade the woodland path along the hillside.",
        "search_queries": ["forest trees", "woodland path"], "format": "16:9",
    }]
    base = {"title": "Studio disposable rendering test", "status": "rendering",
            "description": "Temporary integration test. Removed after validation.",
            "scenes": draft}
    options = [{**base, "user_id": user_id}, base] if user_id else [base]
    row = None
    for payload in options:
        try:
            reply = client.table("videos").insert(payload).execute()
            if reply.data:
                row = reply.data[0]
                break
        except Exception as error:
            print("Schema insert candidate rejected:", type(error).__name__, str(error)[:220])
    if row is None:
        print("BLOCKED: Could not insert a schema-compatible disposable test job")
        return 3

    video_id = str(row["id"])
    disposable_ids = [video_id]
    try:
        process(row, client)
        result = client.table("videos").select("*").eq("id", video_id).single().execute()
        updated = result.data
        stored = metadata(updated)
        assert updated["status"] == "completed", "worker did not mark job completed"
        assert stored.get("video_url"), "no playable MP4 URL was saved"
        assert stored.get("thumbnail_url"), "no JPEG thumbnail URL was saved"
        assert stored.get("render_version") == "studio-v9"
        from studio_audio import PITCH, RATE
        assert stored.get("narration_pitch") == PITCH and stored.get("narration_rate") == RATE
        assert len(stored["scene_timeline"]) == 2 and not has_approval(stored)
        assert stored["scene_timeline"][0]["footage"], "the ocean narration selected no related stock media"
        # Simulate missing direct matches while exercising the real contextual stock lookup.
        with patch("worker.footage_intent", return_value=([], [], set())):
            contextual = fetch_broll({"scene_number": 99, "narration": "Ocean waves approach the beach.",
                                      "search_queries": ["ocean waves"], "format": "16:9"},
                                     ROOT / video_id, set(), set(), {}, 0)
        assert contextual and contextual[0].is_file(), "contextual ocean stock was not selected"
        print("PASS: The worker selected contextual stock media when direct matches were unavailable.")
        from studio_audio import validate_audio
        for scene_file in (ROOT / video_id).glob("rendered_*.mp4"):
            validate_audio(scene_file)
        validate_audio(ROOT / video_id / "final_video.mp4")
        mp4 = client.storage.from_(os.getenv("SUPABASE_VIDEO_BUCKET", "renders")).download(video_id + ".mp4")
        jpg = client.storage.from_(os.getenv("SUPABASE_THUMBNAIL_BUCKET", "thumbnails")).download(video_id + ".jpg")
        assert len(mp4) > 10000 and b"ftyp" in mp4[:64], "MP4 not playable"
        assert jpg[:2] == bytes.fromhex("ffd8"), "invalid JPEG thumbnail"
        for ratio, target, size in [("16:9", 10, (1920, 1080)), ("9:16", 14, (1080, 1920))]:
            render_id = video_id
            if ratio == "9:16":
                portrait_draft = deepcopy(draft)
                portrait_draft[0]["_studio"]["aspect_ratio"] = ratio
                portrait_draft[0]["_studio"]["duration_seconds"] = target
                portrait = client.table("videos").insert({**base, **({"user_id": row["user_id"]} if row.get("user_id") else {}),
                                                            "scenes": portrait_draft}).execute().data[0]
                render_id = str(portrait["id"])
                disposable_ids.append(render_id)
                from worker import run
                def portrait_review_copy(master, timeline):
                    review = master.with_name("test_review.mp4")
                    run(["ffmpeg", "-y", "-v", "error", "-i", str(master), "-vf",
                         "scale=720:1280:flags=lanczos,setsar=1", "-c:v", "libx264", "-c:a", "copy", str(review)])
                    return review

                with (
                    patch("worker.storage_preview", side_effect=portrait_review_copy),
                    patch("studio_master.PART_BYTES", 500_000),
                ):
                    process(portrait, client)
                    portrait_meta = metadata(client.table("videos").select("*").eq("id", render_id).single().execute().data)
                    assert portrait_meta["upload_master"]["parts"] > 1
                    approved_file = ROOT / render_id / "recovered_master.mp4"
                    download_upload_master(client, render_id, portrait_meta["upload_master"], approved_file)
                    assert approved_file.read_bytes() == (ROOT / render_id / "final_video.mp4").read_bytes()
                    verify_render_geometry(approved_file, (1080, 1920))
                    assert client.storage.get_bucket(MASTER_BUCKET).public is False
                    print("PASS: Multi-part 1080p upload master restored byte for byte from private storage.")
                size = (720, 1280)
                portrait_meta = metadata(client.table("videos").select("*").eq("id", render_id).single().execute().data)
                assert portrait_meta["scene_timeline"][1]["footage"]
                assert portrait_meta["visual_quality"]["stock_fraction"] >= .75
                from worker import validate_visual_coverage
                try:
                    validate_visual_coverage([(8, True), (8, False)])
                except ValueError:
                    print("PASS: Excessive fallback text is rejected before storage upload.")
                else:
                    raise AssertionError("The visual-quality guard accepted a half-text video")
            path = ROOT / render_id / "preview_from_storage.mp4"
            path.write_bytes(client.storage.from_(os.getenv("SUPABASE_VIDEO_BUCKET", "renders")).download(render_id + ".mp4"))
            poster = path.with_suffix(".jpg")
            poster.write_bytes(client.storage.from_(os.getenv("SUPABASE_THUMBNAIL_BUCKET", "thumbnails")).download(render_id + ".jpg"))
            verify_thumbnail(poster, ratio)
            measured_ratio, measured_seconds = verify_render_geometry(path, size)
            assert measured_ratio == ratio
            if ratio == "9:16":
                assert 5 <= measured_seconds < target - .1, f"expected a shorter natural runtime, got {measured_seconds:.3f}s"
                assert abs(measured_seconds - portrait_meta["actual_duration_seconds"]) < .05, "review compression changed the runtime"
            else:
                assert abs(measured_seconds - target) <= 5, f"unexpected runtime {measured_seconds:.3f}s"
            print(f"PASS: Stored {measured_ratio} MP4, {size[0]}×{size[1]}, {measured_seconds:.3f}s against {target}s target, and matching thumbnail.")
        revised_draft = deepcopy(draft)
        revised_draft[0]["_studio"]["revision"] = {"parent_id": video_id, "scene_number": 2,
                                                     "mode": "audio", "original_media": True}
        payload = {**base, "scenes": revised_draft}
        if row.get("user_id"):
            payload["user_id"] = row["user_id"]
        revision = client.table("videos").insert(payload).execute().data[0]
        revision_id = str(revision["id"])
        disposable_ids.append(revision_id)
        process(revision, client)
        revised = metadata(client.table("videos").select("*").eq("id", revision_id).single().execute().data)
        assert revised["status"] == "completed" and revised["publish_status"] == "awaiting_review"
        assert not has_approval(revised) and not revised.get("youtube_url")
        assert revised["narration_voice"] == stored["narration_voice"] and revised["narration_pitch"] == stored["narration_pitch"]
        assert revised["scene_timeline"] == stored["scene_timeline"], "an audio repair moved the scene or changed footage"
        assert client.storage.from_(os.getenv("SUPABASE_VIDEO_BUCKET", "renders")).download(video_id + ".mp4") == mp4
        validate_audio(ROOT / revision_id / "final_video.mp4")
        visual_draft = deepcopy(draft)
        visual_draft[0]["_studio"]["revision"] = {"parent_id": video_id, "scene_number": 2,
                                                   "mode": "visual", "original_media": True}
        visual_draft[1]["search_queries"] = ["mountain waterfall", "waterfall"]
        visual_draft[1]["footage_override"] = True
        visual_row = client.table("videos").insert({**payload, "scenes": visual_draft}).execute().data[0]
        visual_id = str(visual_row["id"])
        disposable_ids.append(visual_id)
        def intermittent_footage(*args, **kwargs):
            if footage.call_count == 1:
                raise TemporaryRenderError("Injected provider timeout for the retry check.")
            return fetch_broll(*args, **kwargs)

        with (
            patch("worker.make_audio", side_effect=AssertionError("Footage-only edits must reuse narration")),
            patch("worker.fetch_broll", side_effect=intermittent_footage) as footage,
        ):
            assert render_job(visual_row, client), "worker did not recover the footage-only revision"
            assert footage.call_count >= 2 and all(call.args[0]["logical_scene"] == 2 for call in footage.call_args_list)
        visual_meta = metadata(client.table("videos").select("*").eq("id", visual_id).single().execute().data)
        assert visual_meta["status"] == "completed" and visual_meta["publish_status"] == "awaiting_review"
        assert visual_meta["scene_timeline"][0] == stored["scene_timeline"][0]
        assert not has_approval(visual_meta) and not visual_meta.get("youtube_url")
        assert visual_meta["scene_timeline"][1]["footage"]
        assert visual_meta["scene_timeline"][1]["footage"] != stored["scene_timeline"][1]["footage"]
        print("PASS: Footage-only edit recovered within one worker run, changed scene 2, and reused the original narration and scene 1.")
        print("PASS: Real MP4, thumbnail and targeted voice repair saved and validated without YouTube approval.")
        return 0
    except Exception as error:
        print("FAILED: Real render:", type(error).__name__, str(error)[-1200:])
        traceback.print_exc()
        return 4
    finally:
        for disposable_id in reversed(disposable_ids):
            from studio_render_recovery import remove_recovery
            remove_recovery(disposable_id)
            # Every completed render now checkpoints a master, including the
            # landscape smoke job. Do not leave its private parts behind.
            try:
                remove_upload_master(client, disposable_id)
            except Exception:
                print("WARNING: Could not remove disposable upload master", disposable_id)
            for bucket, suffix in (("renders", ".mp4"), ("thumbnails", ".jpg")):
                try:
                    client.storage.from_(os.getenv("SUPABASE_VIDEO_BUCKET" if bucket == "renders" else "SUPABASE_THUMBNAIL_BUCKET", bucket)).remove([disposable_id + suffix])
                except Exception:
                    print("WARNING: Could not remove disposable", bucket, "media")
            try:
                client.table("videos").delete().eq("id", disposable_id).execute()
            except Exception:
                print("WARNING: Could not remove disposable test row", disposable_id)
            shutil.rmtree(ROOT / disposable_id, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
