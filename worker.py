"""LenxiQ Studio background renderer.

Run locally with `python worker.py --once` or continuously with `python worker.py`.
The process is intentionally outside Vercel: it needs FFmpeg, local disk, and CPU audio models.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import shlex
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager, contextmanager
import os
import subprocess
import unicodedata
import wave
import time
from pathlib import Path
from typing import Any, Sequence

import httpx
from dotenv import load_dotenv
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from supabase import create_client
from studio_media import (contextual_searches, extract_video_frame_thumbnail, footage_intent, footage_relevance,
                          prepare_stock_image, verify_thumbnail, visual_words)
from studio_brand import BRAND_VERSION, branded_thumbnail, read_phonemes
from studio_presenter import VERSION as PRESENTER_VERSION, presenter_clip
from studio_audio import (BACKUP_VOICE, MIN_NARRATION_WPM, PITCH, RATE, VOICE, NarrationUnavailable,
                          make_audio, narration_gain, probe, retime_srt, scale_captions, timed_caption_cues, validate_audio)
from studio_maintenance import metadata as stored_metadata, preview_filename
from studio_master import OBJECT_LIMIT, bucket_exists, check_media_budget, download_upload_master, preflight_long_video_storage, remove_upload_master, save_upload_master
from studio_publish import credential_version, has_approval, is_thumbnail_locked, parse_timestamp, publication_due, thumbnail_due
from studio_subscription import is_subscription_prompt, subscription_scenes, presenter_shot_plan
from studio_revision import prepare_revision, extract_audio, footage_history, read_footage_ledger, save_footage_ledger, picture_track, stitch_revision
from studio_pipeline import scene_pipeline, render_parallelism
from studio_podcast import render_podcast_studio, render_podcast_thumbnail
from studio_render_recovery import preserve_recovery, recovery_exists, restore_recovery, remove_recovery, recovery_dir
from studio_retry import RENDER_STALE_SECONDS, REVISION_STALE_SECONDS, TemporaryRenderError, retry_io, transient
from studio_watermark import resolve_watermark_asset, watermark_overlay_filter

load_dotenv()
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
YOUTUBE_OAUTH_CONSENT_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
ROOT = Path(os.getenv("WORKER_OUTPUT_DIR", "output_run"))
POLL_SECONDS = int(os.getenv("WORKER_POLL_SECONDS", "20"))
SHOT_SECONDS = max(3, min(8, float(os.getenv("STUDIO_SHOT_SECONDS", "5"))))


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


R2_ENV_NAMES = ("CLOUDFLARE_R2_ACCOUNT_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID",
                "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "CLOUDFLARE_R2_BUCKET_NAME")


def r2_credentials(*, required: bool = False) -> tuple[str, str, str, str]:
    """Return the canonical private R2 S3 credentials used by every worker path."""
    values = tuple(os.getenv(name, "").strip() for name in R2_ENV_NAMES)
    if required and not all(values):
        missing = ", ".join(name for name, value in zip(R2_ENV_NAMES, values) if not value)
        raise RuntimeError("Missing required R2 environment variable(s): " + missing)
    return values


def run(command: list[str], *, timeout: int = 180) -> None:
    result = subprocess.run(command, check=False, timeout=timeout, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True)
    if result.returncode != 0:
        raise RuntimeError("FFmpeg exited " + str(result.returncode) + ": " + result.stderr[-1200:])


def ffprobe_duration(path: Path) -> float:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)], check=True, capture_output=True, text=True)
    return max(0.5, float(result.stdout.strip()))


def usable_footage(path: Path) -> bool:
    """Reject unkeyed green-screen assets rather than showing them to viewers."""
    from collections import Counter
    for seconds in (.5, min(2.0, ffprobe_duration(path) / 2)):
        result = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(path),
            "-frames:v", "1", "-vf", "scale=64:64", "-pix_fmt", "rgb24", "-threads", "1", "-f", "rawvideo", "-"],
            capture_output=True, timeout=30)
        pixels = result.stdout
        if result.returncode or len(pixels) != 64 * 64 * 3:
            return False
        colors = Counter((pixels[i] // 32, pixels[i + 1] // 32, pixels[i + 2] // 32)
                         for i in range(0, len(pixels), 3))
        for (red, green, blue), count in colors.items():
            if green >= 5 and red <= 3 and blue <= 3 and green > red + 1 and green > blue + 1 and count > 4096 * .4:
                return False
    return True


def frame_coverage(source: tuple[int, int], output: tuple[int, int]) -> float:
    """Native pixels available after cropping to the output framing."""
    return min(source[0] / output[0], source[1] / output[1])


def stock_video_variants(hit: dict, output: tuple[int, int]):
    variants = hit.get("videos")
    if not isinstance(variants, dict):
        return []
    ranked = []
    for variant in variants.values():
        if not isinstance(variant, dict) or not variant.get("url"):
            continue
        width, height = (int(variant.get(key, 0) or 0) for key in ("width", "height"))
        coverage = frame_coverage((width, height), output)
        size = int(variant.get("size", 0) or 0)
        if coverage < .62 or size > 60_000_000:
            continue
        # Prefer the least expensive native-resolution variant. Below native,
        # prefer the largest usable crop. Anything larger than native is a tie.
        same_orientation = (width < height) == (output[0] < output[1])
        ranked.append((min(coverage, 1), same_orientation, size or math.inf, width * height, variant))
    return sorted(ranked, key=lambda item: (-item[0], not item[1], item[2], item[3]))


def prioritize_footage(candidates, tried, limit: int):
    """Try alternate assets before trying another encoding of the same stock clip."""
    eligible = [candidate for candidate in sorted(candidates, key=lambda item: item[:-2])
                if candidate[-1] not in tried]
    unique = set()
    first, alternate = [], []
    for candidate in eligible:
        clip_id = candidate[-2]
        if clip_id in unique:
            alternate.append(candidate)
        else:
            unique.add(clip_id)
            first.append(candidate)
    return (first + alternate)[:limit]


@asynccontextmanager
async def stock_http_client(shared=None):
    if shared is not None:
        yield shared
    else:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10, connect=4), follow_redirects=True) as client:
            yield client


@contextmanager
def stock_session():
    # One event loop and connection pool per video. No shared mutable state
    # across videos; selection stays serialized to preserve deduplication.
    with asyncio.Runner() as runner:
        client = httpx.AsyncClient(timeout=httpx.Timeout(10, connect=4), follow_redirects=True)
        try:
            yield runner, client
        finally:
            runner.run(client.aclose())


def narration_duration(path: Path) -> float:
    # make_audio already validates the PCM and captions. Its WAV header gives
    # the exact sample duration without spawning another ffprobe per scene.
    try:
        with wave.open(str(path), "rb") as stream:
            seconds = stream.getnframes() / stream.getframerate()
        if math.isfinite(seconds) and seconds > 0:
            return max(.5, seconds)
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        pass
    return ffprobe_duration(path)


async def fetch_pixabay(scene: dict[str, Any], target: Path, used: set[str], recent: set[str], catalog: dict, *, shared_client=None) -> str | None:
    """Choose stock media by relevance and usable detail after cropping."""
    key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not key:
        raise ValueError("Stock media key is missing. No text-only video will be produced.")
    if catalog.get("pixabay_unavailable"):
        raise ValueError("Stock media authorization is unavailable. Restore Pixabay access before retrying.")
    output = scene.get("picture_size") or video_size(scene)
    portrait = output[1] > output[0]
    narration = scene["narration"]
    override = bool(scene.get("footage_override"))
    queries, subjects, local = footage_intent(scene.get("spoken", narration), narration, scene["search_queries"], override)
    contextual = [] if override else contextual_searches(scene.get("spoken", narration), narration, scene.get("video_title", ""))
    interrupted = False
    tried = set()
    async with stock_http_client(shared_client) as client:
        async def search(kind: str, query: str, page: int = 1) -> list:
            nonlocal interrupted
            cache_key = (kind, query, page)
            if cache_key in catalog:
                hits = catalog[cache_key]
                if hits and page < 3 and all((f"photo-{hit.get('id')}" if kind == "image" else str(hit.get("id"))) in used | recent for hit in hits):
                    return await search(kind, query, page + 1)
                return hits
            if catalog.get("pixabay_unavailable") or catalog.get("pixabay_cooldown", 0) > time.monotonic():
                return []
            endpoint = "https://pixabay.com/api/" + ("videos/" if kind == "video" else "")
            try:
                response = await client.get(endpoint, params={
                    "key": key, "q": query[:100], "safesearch": "true", "per_page": 40, "page": page,
                    **({"video_type": "all"} if kind == "video" else {"image_type": "all"}),
                })
                if response.status_code == 429:
                    reset = response.headers.get("X-RateLimit-Reset", "60")
                    seconds = min(120, max(1, int(reset))) if reset.isdigit() else 60
                    catalog["pixabay_cooldown"] = time.monotonic() + seconds
                    interrupted = True
                    return []
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("hits"), list):
                    raise ValueError("Invalid Pixabay search response.")
                catalog[cache_key] = payload["hits"]
            except httpx.HTTPStatusError as error:
                if error.response.status_code in (401, 403):
                    catalog["pixabay_unavailable"] = True
                    raise ValueError("Stock media authorization failed. No text-only video will be produced.") from None
                interrupted |= transient(error)
            except (httpx.TransportError, ValueError):
                interrupted = True
            hits = catalog.get(cache_key, [])
            if hits and page < 3 and all((f"photo-{hit.get('id')}" if kind == "image" else str(hit.get("id"))) in used | recent for hit in hits):
                return await search(kind, query, page + 1)
            return hits

        async def video(terms: list[str], groups: list, words: set, contextual_match: bool) -> str | None:
            nonlocal interrupted
            for query in terms:
                hits = await search("video", query)
                candidates = []
                for hit in hits:
                    if not isinstance(hit, dict):
                        continue
                    tags = str(hit.get("tags", ""))
                    score = footage_relevance(tags, groups, words, query, override or contextual_match, contextual=contextual_match)
                    clip_id = str(hit.get("id") or "")
                    if not score or not clip_id or clip_id in used or clip_id in recent:
                        continue
                    duration = float(hit.get("duration") or 0)
                    if 0 < duration < 2.5:
                        continue
                    for coverage, oriented, size, pixels, variant in stock_video_variants(hit, output):
                        candidates.append((-score, -coverage, not oriented, size, pixels, clip_id, variant["url"]))
                for *_, clip_id, url in prioritize_footage(candidates, tried, 6):
                    tried.add(url)
                    count = 0
                    usable = False
                    try:
                        async with client.stream("GET", url) as download:
                            download.raise_for_status()
                            with target.open("wb") as handle:
                                async for chunk in download.aiter_bytes(chunk_size=262144):
                                    count += len(chunk)
                                    if count > 60_000_000:
                                        raise ValueError("Pixabay footage exceeds 60 MB safety limit")
                                    handle.write(chunk)
                        if count > 10000:
                            track = picture_track(target)
                            width, height = int(track["width"]), int(track["height"])
                            rotation = next((int(item["rotation"]) for item in track.get("side_data_list", [])
                                             if "rotation" in item), 0)
                            if rotation % 180 == 90:
                                width, height = height, width
                            usable = (frame_coverage((width, height), output) >= .62
                                      and ffprobe_duration(target) > .5 and usable_footage(target))
                        if usable:
                            silent = target.with_suffix(".silent.mp4")
                            run(["ffmpeg", "-y", "-v", "error", "-i", str(target), "-map", "0:v:0", "-an", "-c:v", "copy", str(silent)], timeout=120)
                            silent.replace(target)
                            return clip_id
                    except (OSError, ValueError, StopIteration, httpx.HTTPError, subprocess.SubprocessError, RuntimeError) as error:
                        interrupted |= transient(error)
                        print(f"[b-roll] skipping unusable clip ({type(error).__name__})", flush=True)
                    finally:
                        if not usable:
                            target.unlink(missing_ok=True)
                        target.with_suffix(".silent.mp4").unlink(missing_ok=True)
            return None

        async def photo(terms: list[str], groups: list, words: set, contextual_match: bool) -> str | None:
            nonlocal interrupted
            for query in terms[:3]:
                candidates = []
                for hit in await search("image", query):
                    if not isinstance(hit, dict):
                        continue
                    score = footage_relevance(str(hit.get("tags", "")), groups, words, query, override or contextual_match, contextual=contextual_match)
                    url = hit.get("largeImageURL") or hit.get("webformatURL")
                    clip_id = f"photo-{hit.get('id', '')}"
                    width, height = hit.get("imageWidth"), hit.get("imageHeight")
                    if (score and url and re.fullmatch(r"photo-\d+", clip_id) and clip_id not in used
                            and clip_id not in recent and width and height):
                        candidates.append((-score, portrait != (height > width), clip_id, url))
                for *_, clip_id, url in prioritize_footage(candidates, tried, 3):
                    tried.add(url)
                    try:
                        async with client.stream("GET", url) as download:
                            download.raise_for_status()
                            data = bytearray()
                            async for chunk in download.aiter_bytes(chunk_size=262144):
                                data.extend(chunk)
                                if len(data) > 10_000_000:
                                    raise ValueError("Pixabay image exceeds the size limit")
                        prepare_stock_image(data, target.with_suffix(".png"), output)
                        return clip_id
                    except (OSError, ValueError, httpx.HTTPError) as error:
                        interrupted |= transient(error)
                        print(f"[b-roll] skipping unusable photo ({type(error).__name__})", flush=True)
            return None

        # Never silently reuse stock from a recent production. A timed local
        # presenter is preferable to recycled or irrelevant footage.
        if scene.get("thumbnail_search"):
            # The cover is its own visual asset, not a random opening frame.
            return await photo(queries, subjects, local, False) or await video(queries, subjects, local, False)
        # Alternate stills and footage for visual rhythm. Both use the same
        # bounded, per-render search cache and independent reuse ledger.
        photo_first = int(scene.get("scene_number", 1)) % 2 == 0
        result = ((await photo(queries, subjects, local, False) or await video(queries, subjects, local, False)) if photo_first
                  else (await video(queries, subjects, local, False) or await photo(queries, subjects, local, False)))
        if result:
            return result
        for query in contextual:
            words = set(visual_words(query))
            result = (await video([query], [], words, True)
                      or await photo([query], [], words, True))
            if result:
                print("[b-roll] selected contextual stock media", flush=True)
                return result
    if interrupted or catalog.get("pixabay_cooldown", 0) > time.monotonic():
        raise TemporaryRenderError("Pixabay search or download was interrupted.",
                                   retry_after=max(0, math.ceil(catalog.get("pixabay_cooldown", 0) - time.monotonic())))
    return None


def fetch_broll(scene: dict[str, Any], directory: Path, used: set[str], recent: set[str], catalog: dict, shot: int, *, session=None):
    target = directory / f"raw_{int(scene['scene_number']):02d}_{shot:02d}.mp4"
    receipt = target.with_suffix(".pixabay")
    fingerprint = hashlib.sha256(json.dumps([
        "narration-match-v5", scene.get("picture_size"), scene.get("format"), scene["narration"], scene.get("spoken"), scene.get("video_title"),
        scene["search_queries"], bool(scene.get("footage_override")),
    ]).encode()).hexdigest()
    if receipt.is_file():
        cached, _, saved = receipt.read_text().strip().partition(":")
        source = target.with_suffix(".png") if cached.startswith("photo-") else target
        if saved == fingerprint and re.fullmatch(r"(?:photo-)?\d+", cached) and cached not in used and cached not in recent and source.is_file():
            used.add(cached)
            return source, cached
    receipt.unlink(missing_ok=True)
    target.unlink(missing_ok=True)
    target.with_suffix(".png").unlink(missing_ok=True)
    if session is None:
        clip_id = asyncio.run(fetch_pixabay(scene, target, used, recent, catalog))
    else:
        runner, client = session
        clip_id = runner.run(fetch_pixabay(scene, target, used, recent, catalog, shared_client=client))
    if clip_id:
        receipt.write_text(f"{clip_id}:{fingerprint}")
        used.add(clip_id)
        return (target.with_suffix(".png") if clip_id.startswith("photo-") else target), clip_id
    return None


def video_size(scene):
    return (1080, 1920) if scene.get("format") == "9:16" else (1920, 1080)


def validate_visual_coverage(windows):
    """Measure actual screen time, not scene count. No media is uploaded on failure."""
    total = fallback = run = longest = 0.0
    for seconds, stock in windows:
        total += seconds
        if stock:
            run = 0.0
        else:
            fallback += seconds
            run += seconds
            longest = max(longest, run)
    fraction = fallback / total if total else 1.0
    if fraction > .25 or longest > 20:
        raise ValueError(f"Visual quality check: {fraction:.0%} presenter fallback, longest run {longest:.0f}s. "
                         "Not saved as a finished video. Retry with more concrete scene searches.")
    return {"stock_fraction": round(1 - fraction, 4), "fallback_seconds": round(fallback, 2),
            "longest_fallback_seconds": round(longest, 2)}


def scene_durations(natural: list[float], target: float | None, *, approximate: bool = False,
                    ceiling: float | None = None, words: int = 0) -> list[float]:
    if not natural or any(not math.isfinite(seconds) or seconds <= 0 for seconds in natural):
        raise ValueError("Narration has invalid scene durations.")
    natural_total = sum(natural)
    if approximate:
        upper = target + min(90, max(5, target * .10)) if target is not None else math.inf
        target = min(natural_total, max(upper, natural_total / 1.10))
        if words:
            target = min(target, max(words * 60 / MIN_NARRATION_WPM, natural_total / 1.18))
        if ceiling is not None:
            target = min(ceiling, target)
    if target is None:
        return [math.ceil(seconds * 30) / 30 for seconds in natural]
    tempo = natural_total / target
    if not .80 <= tempo <= 1.25:
        raise ValueError(f"The narration is about {natural_total:.0f}s at normal speed, too far from the "
                         f"{target:g}s target. Adjust the script length or choose a closer target duration.")
    target_frames = round(target * 30)
    boundaries = [0]
    elapsed = 0.0
    for seconds in natural[:-1]:
        elapsed += seconds
        boundaries.append(round(elapsed / natural_total * target_frames))
    boundaries.append(target_frames)
    return [(right - left) / 30 for left, right in zip(boundaries, boundaries[1:])]


def verify_render_geometry(path: Path, size: tuple[int, int] | None = None, seconds: float | None = None) -> tuple[str, float]:
    info = probe(path)
    picture = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
    width, height = int(picture["width"]), int(picture["height"])
    if size and (width, height) != size:
        raise ValueError(f"Rendered picture has unexpected dimensions ({width}×{height}).")
    if picture.get("sample_aspect_ratio") not in (None, "N/A", "1:1"):
        raise ValueError("Rendered picture has non-square pixels.")
    duration = float(info["format"]["duration"])
    if seconds is not None:
        expected_frames = round(seconds * 30)
        if int(picture.get("nb_frames") or 0) != expected_frames or abs(duration - seconds) > 1 / 30:
            raise ValueError(f"Rendered duration is {duration:.3f}s; expected {seconds:.3f}s.")
        if height > width and seconds <= 180 < duration:
            raise ValueError("The portrait render exceeds the Shorts duration limit.")
    return ("9:16" if height > width else "16:9"), duration


def video_encoder(custom_creation=False, ai_cinema=False):
    # Better quality per bit without increasing the long-form size limit.
    # Preserve B-frame and timestamp behavior for frame-accurate stitching.
    preset = "fast" if custom_creation else "medium"
    crf = "17" if ai_cinema else ("19" if custom_creation else "18")
    gop = ["-g", "60", "-keyint_min", "60", "-sc_threshold", "0"] if ai_cinema else []
    return ["-c:v", "libx264", "-threads", "2", "-preset", preset, "-crf", crf,
            "-bf", "0", *gop, "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-video_track_timescale", "90000"]


CUSTOM_FILL_MODES = ("smart_pixabay", "custom_only_cycle", "strict_manual")
CUSTOM_SEMANTIC_THRESHOLD = 2.5
_R2_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_R2_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
_R2_UUID_PREFIX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-", re.I)
_R2_NOTE_TAG_PREFIX = "__note:"
_CUSTOM_STOP_WORDS = frozenset(
    "a an and are as at be been being but by can clip clips custom do does file for from had has have "
    "her here his how image img in into is it its jpg jpeg just like make may more most mov mp4 not now "
    "of on one only or our out over photo pic png scene she should show some such than that the their "
    "them then there these they this those through to too up use used using very vid video was way we "
    "webm webp were what when where which while who why will with would you your".split()
)


def normalize_custom_fill_mode(custom_fill_mode: Any = None, legacy_footage_fill_mode: Any = None) -> str:
    """Resolve canonical Custom Video fill mode with backwards-compatible legacy mapping."""
    if custom_fill_mode in CUSTOM_FILL_MODES:
        return str(custom_fill_mode)
    if legacy_footage_fill_mode in ("custom_only", "custom_only_cycle"):
        return "custom_only_cycle"
    if legacy_footage_fill_mode == "strict_manual":
        return "strict_manual"
    return "smart_pixabay"


def _is_r2_image(key: str) -> bool:
    return Path(key.split("?")[0]).suffix.lower() in _R2_IMAGE_EXTS


def _extract_r2_filename(key: str) -> str:
    base = Path(key).name or key
    stripped = _R2_UUID_PREFIX.sub("", base).strip()
    return stripped or base


def _split_r2_tags_and_notes(raw_tags: Any, raw_notes: Any) -> tuple[list[str], str]:
    tags: list[str] = []
    embedded_note = ""
    if isinstance(raw_tags, list):
        for item in raw_tags:
            if not isinstance(item, str):
                continue
            text = item.strip()
            if not text:
                continue
            if text.startswith(_R2_NOTE_TAG_PREFIX):
                if not embedded_note:
                    embedded_note = text[len(_R2_NOTE_TAG_PREFIX):].strip()
            else:
                tags.append(text)
    explicit_notes = raw_notes.strip() if isinstance(raw_notes, str) else ""
    return tags, explicit_notes or embedded_note


def _semantic_stem(token: str) -> str:
    t = token.lower().strip()
    if len(t) <= 3:
        return t
    if t.endswith("ies") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith("ing") and len(t) > 5:
        return t[:-3]
    if t.endswith("ied") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith("ed") and len(t) > 4 and not t.endswith("eed"):
        return t[:-2]
    if t.endswith("es") and len(t) > 4 and re.search(r"(?:ch|sh|x|z|s)es$", t):
        return t[:-2]
    if t.endswith("s") and len(t) > 3 and not t.endswith(("ss", "is", "us")):
        return t[:-1]
    return t


def _semantic_tokens(text: str) -> list[str]:
    expanded = re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "")
    expanded = re.sub(r"\.(?:mp4|mov|webm|m4v|mkv|png|jpe?g|webp|gif)\b", " ", expanded, flags=re.I)
    seen: set[str] = set()
    out: list[str] = []
    for raw in re.findall(r"[a-z0-9]{2,}", expanded.lower()):
        if raw in _CUSTOM_STOP_WORDS or raw.isdigit():
            continue
        stemmed = _semantic_stem(raw)
        if not stemmed or len(stemmed) < 2 or stemmed in _CUSTOM_STOP_WORDS or stemmed in seen:
            continue
        seen.add(stemmed)
        out.append(stemmed)
    return out


def _normalized_phrase(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def score_custom_asset_for_scene(
    scene: dict[str, Any],
    asset: dict[str, Any],
    *,
    previous_key: str | None = None,
    use_count: int = 0,
    asset_count: int = 1,
) -> tuple[float, float, list[str]]:
    """Deterministic weighted token scorer mirroring the TS storyboard matcher."""
    queries = scene.get("search_queries")
    query_text = " ".join(str(q) for q in queries) if isinstance(queries, list) else str(queries or "")
    scene_text = " ".join(filter(None, [
        str(scene.get("narration") or ""),
        str(scene.get("visual_notes") or ""),
        query_text,
        str(scene.get("chapter_title") or ""),
    ]))
    scene_tokens = set(_semantic_tokens(scene_text))
    scene_norm = f" {_normalized_phrase(scene_text)} "
    matched: list[str] = []
    raw_score = 0.0

    label = str(asset.get("label") or "")
    for token in _semantic_tokens(label):
        if token in scene_tokens:
            raw_score += 4.0
            if token not in matched:
                matched.append(token)
    label_phrase = _normalized_phrase(label)
    if len(label_phrase) >= 4 and f" {label_phrase} " in scene_norm:
        raw_score += 3.0

    for tag in asset.get("tags") or []:
        tag_str = str(tag)
        for token in _semantic_tokens(tag_str):
            if token in scene_tokens:
                raw_score += 3.2
                if token not in matched:
                    matched.append(token)
        tag_phrase = _normalized_phrase(tag_str)
        if len(tag_phrase) >= 3 and f" {tag_phrase} " in scene_norm:
            raw_score += 2.5

    for token in _semantic_tokens(str(asset.get("filename") or "")):
        if token in scene_tokens:
            raw_score += 1.8
            if token not in matched:
                matched.append(token)

    for token in _semantic_tokens(str(asset.get("notes") or "")):
        if token in scene_tokens:
            raw_score += 1.6
            if token not in matched:
                matched.append(token)

    adjusted = raw_score
    if asset_count > 1 and previous_key and previous_key == asset.get("key"):
        adjusted = adjusted * 0.35 - 5.5
    if use_count > 0:
        adjusted -= use_count * 1.5
    return raw_score, adjusted, matched[:5]


def _load_custom_clip_catalog(client) -> list[dict[str, Any]]:
    rows = None
    for fields in ("file_key,display_name,tags,notes", "file_key,display_name,tags", "file_key"):
        try:
            result = (client.table("r2_assets").select(fields).eq("folder", "custom-clips")
                      .eq("status", "active").order("created_at").limit(5000).execute())
            rows = result.data or []
            break
        except Exception as error:
            if fields == "file_key":
                print(f"[r2] Could not load uploaded scene assets ({type(error).__name__})", flush=True)
                return []
    catalog: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = row.get("file_key")
        if not (isinstance(key, str) and key.startswith("custom-clips/")
                and re.fullmatch(r"custom-clips/[A-Za-z0-9._/-]{1,240}", key)
                and ".." not in key.split("/") and "//" not in key):
            continue
        ext = Path(key).suffix.lower()
        if ext not in _R2_IMAGE_EXTS and ext not in _R2_VIDEO_EXTS:
            continue
        filename = _extract_r2_filename(key)
        label = str(row.get("display_name") or "").strip() or filename
        tags, notes = _split_r2_tags_and_notes(row.get("tags"), row.get("notes"))
        catalog.append({
            "key": key,
            "filename": filename,
            "label": label,
            "tags": tags,
            "notes": notes,
            "is_image": ext in _R2_IMAGE_EXTS,
        })
    return catalog


def _scene_existing_asset_key(scene: dict[str, Any]) -> str | None:
    for field in ("r2_asset_key", "custom_clip", "custom_image"):
        value = scene.get(field)
        if (isinstance(value, str) and value.startswith("custom-clips/")
                and re.fullmatch(r"custom-clips/[A-Za-z0-9._/-]{1,240}", value)
                and ".." not in value.split("/") and "//" not in value):
            return value
    return None


def _apply_custom_asset_to_scene(
    scene: dict[str, Any],
    key: str,
    match_source: str,
    *,
    variant_index: int = 0,
    score: float | None = None,
    manual_pin: bool | None = None,
) -> None:
    scene.pop("custom_clip", None)
    scene.pop("custom_image", None)
    scene["r2_asset_key"] = key
    if _is_r2_image(key):
        scene["custom_image"] = key
        scene["source_override"] = "custom_image"
    else:
        scene["custom_clip"] = key
        scene["source_override"] = "custom_clip"
    scene["asset_match_source"] = match_source
    scene["asset_variant_index"] = max(0, int(variant_index))
    if manual_pin is not None:
        scene["asset_manual_pin"] = manual_pin
    if score is not None:
        scene["asset_match_score"] = round(float(score), 2)


def assign_uploaded_assets(
    client,
    scenes: list[dict[str, Any]],
    footage_fill_mode: str,
    *,
    custom_fill_mode: str | None = None,
) -> int:
    """Assign R2 assets semantically, honoring manual pins first and fill-mode contracts."""
    mode = normalize_custom_fill_mode(custom_fill_mode, footage_fill_mode)
    legacy_shortage_mode = custom_fill_mode is None and footage_fill_mode == "auto_fill_shortage"

    use_counts: dict[str, int] = {}
    previous_key: str | None = None

    # Pass 1: normalize pre-assigned scenes (manual pins or storyboard semantic matches)
    # and never overwrite them.
    unassigned_indices: list[int] = []
    for idx, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            continue
        existing = _scene_existing_asset_key(scene)
        if existing:
            is_manual = (scene.get("asset_manual_pin") is True
                         or scene.get("asset_match_source") == "manual"
                         or not scene.get("asset_match_source"))
            source = str(scene.get("asset_match_source") or ("manual" if is_manual else "semantic_llm"))
            variant_idx = use_counts.get(existing, 0)
            _apply_custom_asset_to_scene(scene, existing, source, variant_index=variant_idx, manual_pin=is_manual)
            use_counts[existing] = variant_idx + 1
            previous_key = existing
            print(f"[r2] scene {scene.get('scene_number', idx + 1)}: {source} -> {existing}", flush=True)
            continue
        source_override = scene.get("source_override")
        if source_override == "avatar_full" or scene.get("avatar_full") is True:
            previous_key = None
            continue
        if source_override == "pixabay_fallback" or scene.get("pixabay_fallback") is True:
            if not scene.get("asset_match_source"):
                scene["asset_match_source"] = "pixabay_fallback"
            previous_key = None
            continue
        unassigned_indices.append(idx)

    if mode == "strict_manual" or not unassigned_indices:
        return 0

    catalog = _load_custom_clip_catalog(client)
    if not catalog:
        if mode == "smart_pixabay":
            for idx in unassigned_indices:
                scenes[idx]["asset_match_source"] = "pixabay_fallback"
                scenes[idx]["pixabay_fallback"] = True
        return 0

    def compatible(pool: list[dict[str, Any]], source_override: Any) -> list[dict[str, Any]]:
        if source_override == "custom_image":
            return [a for a in pool if a["is_image"]]
        if source_override == "custom_clip":
            return [a for a in pool if not a["is_image"]]
        return pool

    # Re-walk scenes in narrative order so previous_key tracks adjacent scenes accurately.
    assigned = 0
    previous_key = None
    running_counts: dict[str, int] = {}
    for idx, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            continue
        existing = _scene_existing_asset_key(scene)
        if existing:
            previous_key = existing
            running_counts[existing] = running_counts.get(existing, 0) + 1
            continue
        if idx not in unassigned_indices:
            previous_key = None
            continue

        source_override = scene.get("source_override")
        pool = compatible(catalog, source_override)
        if not pool:
            if mode == "smart_pixabay":
                scene["asset_match_source"] = "pixabay_fallback"
                scene["pixabay_fallback"] = True
            previous_key = None
            continue

        has_semantic_context = bool(
            str(scene.get("narration") or "").strip()
            or str(scene.get("visual_notes") or "").strip()
            or scene.get("search_queries")
        )

        # Backwards compatibility for legacy bare scenes without narration/search terms
        if not has_semantic_context:
            unused = [asset for asset in pool if running_counts.get(asset["key"], 0) == 0]
            chosen = unused[0] if unused else None
            if chosen is None and mode == "custom_only_cycle":
                non_adj = [a for a in pool if a["key"] != previous_key] if len(pool) > 1 else pool
                candidates = non_adj or pool
                chosen = min(candidates, key=lambda a: (running_counts.get(a["key"], 0), pool.index(a)))
            elif chosen is None and not legacy_shortage_mode:
                scene["asset_match_source"] = "pixabay_fallback"
                scene["pixabay_fallback"] = True
                previous_key = None
                continue
            if chosen is None:
                scene["asset_match_source"] = "pixabay_fallback"
                previous_key = None
                continue
            use_idx = running_counts.get(chosen["key"], 0)
            match_src = "custom_cycle" if mode == "custom_only_cycle" else "semantic_keyword"
            _apply_custom_asset_to_scene(scene, chosen["key"], match_src, variant_index=use_idx, manual_pin=False)
            running_counts[chosen["key"]] = use_idx + 1
            previous_key = chosen["key"]
            assigned += 1
            print(f"[r2] scene {scene.get('scene_number', idx + 1)}: {match_src} -> {chosen['key']}", flush=True)
            continue

        scored = []
        for order_index, asset in enumerate(pool):
            cnt = running_counts.get(asset["key"], 0)
            raw_score, adj_score, terms = score_custom_asset_for_scene(
                scene, asset, previous_key=previous_key, use_count=cnt, asset_count=len(pool),
            )
            scored.append((asset, order_index, cnt, raw_score, adj_score, terms))

        if mode == "smart_pixabay":
            qualified = [entry for entry in scored if entry[3] >= CUSTOM_SEMANTIC_THRESHOLD]
            qualified.sort(key=lambda e: (-e[4], e[2], -e[3], e[1]))
            if not qualified:
                scene["asset_match_source"] = "pixabay_fallback"
                scene["pixabay_fallback"] = True
                previous_key = None
                print(f"[r2] scene {scene.get('scene_number', idx + 1)}: pixabay_fallback", flush=True)
                continue
            chosen_asset, _, use_idx, raw_score, _, _ = qualified[0]
            _apply_custom_asset_to_scene(
                scene, chosen_asset["key"], "semantic_keyword",
                variant_index=use_idx, score=raw_score, manual_pin=False,
            )
            running_counts[chosen_asset["key"]] = use_idx + 1
            previous_key = chosen_asset["key"]
            assigned += 1
            print(f"[r2] scene {scene.get('scene_number', idx + 1)}: semantic_keyword ({raw_score:.1f}) -> {chosen_asset['key']}", flush=True)
            continue

        # custom_only_cycle: use unused clips first by semantic relevance, then cycle least-used avoiding back-to-back repeats.
        unused_scored = [entry for entry in scored if entry[2] == 0]
        if unused_scored:
            unused_scored.sort(key=lambda e: (-e[4], -e[3], e[1]))
            chosen_entry = unused_scored[0]
        else:
            non_adj = [e for e in scored if e[0]["key"] != previous_key] if len(scored) > 1 else scored
            candidates = non_adj or scored
            candidates.sort(key=lambda e: (e[2], -e[3], -e[4], e[1]))
            chosen_entry = candidates[0]
        chosen_asset, _, use_idx, raw_score, _, _ = chosen_entry
        match_src = "semantic_keyword" if use_idx == 0 and raw_score >= CUSTOM_SEMANTIC_THRESHOLD else "custom_cycle"
        _apply_custom_asset_to_scene(
            scene, chosen_asset["key"], match_src,
            variant_index=use_idx, score=raw_score, manual_pin=False,
        )
        running_counts[chosen_asset["key"]] = use_idx + 1
        previous_key = chosen_asset["key"]
        assigned += 1
        print(f"[r2] scene {scene.get('scene_number', idx + 1)}: {match_src} (variant={use_idx}) -> {chosen_asset['key']}", flush=True)
    return assigned


def r2_download_asset(file_key: str, directory: Path) -> Path:
    """Fetch a validated private R2 key to a deterministic per-job cache path."""
    if (not isinstance(file_key, str) or not re.fullmatch(r"(?:custom-clips|audio-library|avatars|podcasts|podcast-assets)/[A-Za-z0-9._/-]{1,240}", file_key)
            or ".." in file_key.split("/") or "//" in file_key):
        raise ValueError("The selected R2 asset key is invalid.")
    account, access, secret, bucket = r2_credentials()
    if not all((account, access, secret, bucket)):
        raise RuntimeError("Custom creation needs the R2 credentials configured in GitHub Actions.")
    import boto3
    import hashlib
    target = directory / ("r2_asset_" + hashlib.sha256(file_key.encode()).hexdigest()[:20] + Path(file_key).suffix.lower())
    if not target.exists():
        client = boto3.client("s3", region_name="auto", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                              aws_access_key_id=access, aws_secret_access_key=secret)
        client.download_file(bucket, file_key, str(target))
    return target


def mark_r2_assets_used(client, keys: set[str]) -> None:
    for key in keys:
        try:
            found = client.table("r2_assets").select("id,use_count").eq("file_key", key).limit(1).execute().data or []
            if found:
                client.table("r2_assets").update({"last_used_at": datetime.now(timezone.utc).isoformat(),
                    "use_count": int(found[0].get("use_count") or 0) + 1}).eq("id", found[0]["id"]).execute()
        except Exception as error:
            print(f"[r2] Usage accounting unavailable for {key}: {type(error).__name__}", flush=True)


def r2_store_render(db, video_id: str, path: Path) -> None:
    """Mirror completed masters to R2 only after checking the tracked 9 GB ceiling."""
    account, access, secret, bucket = r2_credentials()
    if not any((account, access, secret, bucket)):
        return
    if not all((account, access, secret, bucket)):
        raise RuntimeError("R2 render storage credentials are incomplete.")
    import boto3
    s3 = boto3.client("s3", region_name="auto", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                      aws_access_key_id=access, aws_secret_access_key=secret)
    objects = []
    token = None
    while True:
        page = s3.list_objects_v2(Bucket=bucket, ContinuationToken=token) if token else s3.list_objects_v2(Bucket=bucket)
        objects.extend((item["Key"], int(item.get("Size") or 0)) for item in page.get("Contents", []) if item.get("Key"))
        if not page.get("IsTruncated"): break
        token = page.get("NextContinuationToken")
    usage = sum(size for _, size in objects)
    key = f"renders/{video_id}.mp4"
    incoming = path.stat().st_size
    current = next((size for item_key, size in objects if item_key == key), 0)
    if usage - current + incoming > 9_663_676_416:
        assets = db.table("r2_assets").select("id,file_key,folder,size_bytes,created_at,last_used_at,use_count,is_pinned,eviction_warning_at").limit(5000).execute().data or []
        active = db.table("videos").select("id,scenes,script").in_("status", ["pending", "rendering"]).limit(500).execute().data or []
        refs = set()
        for job in active:
            refs.add(f"renders/{job.get('id')}.mp4")
            refs.update(re.findall(r"(?:avatars|audio-library|custom-clips|podcasts|renders)/[A-Za-z0-9._/-]+", json.dumps([job.get("scenes"), job.get("script")])) )
        completed = db.table("videos").select("id").eq("status", "completed").limit(500).execute().data or []
        completed_ids = {str(row.get("id")) for row in completed}
        object_sizes = dict(objects)
        eligible = [asset for asset in assets if not asset.get("is_pinned") and asset.get("folder") not in ("avatars", "audio-library")
                    and asset.get("file_key") in object_sizes and asset.get("file_key") not in refs]
        completed_renders = sorted((a for a in eligible if a.get("folder") == "renders" and Path(a["file_key"]).stem in completed_ids),
                                   key=lambda a: a.get("created_at") or "")
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=48)).timestamp()
        warned_clips = sorted((a for a in eligible if a.get("folder") == "custom-clips" and a.get("eviction_warning_at") and
                               (datetime.fromisoformat(a["eviction_warning_at"].replace("Z", "+00:00")).timestamp() < cutoff)),
                              key=lambda a: (a.get("last_used_at") or a.get("created_at") or "", int(a.get("use_count") or 0)))
        other_clips = sorted((a for a in eligible if a.get("folder") == "custom-clips" and a not in warned_clips),
                             key=lambda a: (a.get("last_used_at") or a.get("created_at") or "", int(a.get("use_count") or 0)))
        for asset in completed_renders + warned_clips + other_clips:
            if usage - current + incoming <= 8_589_934_592: break
            s3.delete_object(Bucket=bucket, Key=asset["file_key"])
            db.table("r2_assets").delete().eq("id", asset["id"]).execute()
            usage -= object_sizes.get(asset["file_key"], int(asset.get("size_bytes") or 0))
        if usage - current + incoming > 9_663_676_416:
            raise RuntimeError("R2 storage is at the hard 9.0 GB cap; protected or active assets prevent render upload.")
    s3.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": "video/mp4"})
    db.table("r2_assets").upsert({"file_key": key, "folder": "renders", "display_name": f"{video_id}.mp4",
        "tags": [], "size_bytes": incoming, "status": "active", "is_pinned": False, "use_count": 0}, on_conflict="file_key").execute()


def prepare_scene_audio(audio, path, duration, *, normalize=True, tempo=1):
    from studio_audio_master import broadcast_voice_polish_filters, ffmpeg_resample_48k_filter
    from studio_kokoro import speech_pitch_semitones

    resample_48k = ffmpeg_resample_48k_filter()
    filters = []
    if normalize:
        # Linear EQ polish (+ optional formant-preserving rubberband pitch) per scene preserves
        # relative dynamics; gentle compression + true 2-pass linear -16 LUFS mastering run once
        # continuously on the stitched master bus (zero 1-pass dynamic pumping across all modes).
        filters += broadcast_voice_polish_filters(
            include_resample=True,
            include_compressor=False,
            include_limiter=False,
            include_loudnorm=False,
            pitch_semitones=speech_pitch_semitones(),
        )
    if abs((tempo - 1) * duration) > 1 / 30:
        while tempo > 2:
            filters.append("atempo=2")
            tempo /= 2
        while tempo < .5:
            filters.append("atempo=0.5")
            tempo *= 2
        filters.append(f"atempo={tempo:.6f}")
    if normalize:
        filters += [resample_48k, "aformat=channel_layouts=stereo"]
        gain = narration_gain(audio, filters)
        filters.append(f"volume={gain:.3f}dB")
    samples = round(duration * 48000)
    filters += [resample_48k, f"apad=whole_len={samples}", f"atrim=end_sample={samples}", "asetpts=N/SR/TB"]
    if normalize:
        filters += ["afade=t=in:d=0.015", f"afade=t=out:st={max(0, duration - .028):.6f}:d=0.028"]
    run(["ffmpeg", "-y", "-v", "error", "-xerror", "-i", str(audio), "-map", "0:a:0", "-af", ",".join(filters),
         "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(path)])
    validate_audio(path, expected=duration)


def _extract_exact_scene_audio(video: Path, output: Path, samples: int) -> Path:
    """Keep the decoded scene mix on the exact sample clock used by its 30-fps picture."""
    run(["ffmpeg", "-y", "-v", "error", "-xerror", "-i", str(video), "-map", "0:a:0",
         "-af", f"aresample=48000,aformat=channel_layouts=stereo,apad=whole_len={samples},"
               f"atrim=end_sample={samples},asetpts=N/SR/TB",
         "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output)], timeout=120)
    with wave.open(str(output), "rb") as pcm:
        if (pcm.getnchannels(), pcm.getsampwidth(), pcm.getframerate(), pcm.getnframes()) != (2, 2, 48000, samples):
            raise ValueError("Rendered scene audio could not be aligned to its picture frame count.")
    return output


def _callout_card_filters(
    visual_label: str,
    layout: dict[str, Any] | None,
    *,
    custom_creation: bool,
    ai_cinema: bool,
    width: int,
    height: int,
) -> tuple[list[str], str]:
    """Emit a callout box ONLY in Custom Video when explicit non-empty callout text is rendered inside it."""
    if not custom_creation or ai_cinema or not isinstance(layout, dict):
        return [], visual_label
    if str(layout.get("display_type") or "") != "text_callout_card":
        return [], visual_label
    raw_text = str(layout.get("callout_text") or layout.get("overlay_text") or "").strip()
    if not raw_text:
        # Never draw an empty semi-transparent dark horizontal stripe without actual callout text.
        return [], visual_label
    safe_text = raw_text[:120].replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
    font_file = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    font_arg = f"fontfile='{font_file}':" if Path(font_file).is_file() else ""
    font_size = max(24, round(min(width, height) * 0.048))
    return [
        f"{visual_label}drawbox=x=70:y=ih*0.38:w=iw-140:h=ih*0.24:color=black@0.68:t=fill,"
        f"drawtext={font_arg}text='{safe_text}':fontcolor=white:fontsize={font_size}:"
        f"x=(w-text_w)/2:y=(h-text_h)/2[callout]"
    ], "[callout]"


def mix_scene_sfx(pcm: Path, sfx: Path | None, duration: float, *, volume: float = 0.22) -> Path:
    """Optionally overlay a short sound effect onto prepared scene PCM audio (no-op when omitted)."""
    if sfx is None or not sfx.is_file():
        return pcm
    mixed_pcm = pcm.with_name(f"{pcm.stem}_sfx.wav")
    sfx_len = min(2.5, max(0.3, duration * 0.4))
    fade_start = max(0.05, sfx_len - 0.25)
    safe_vol = max(0.01, min(1.0, float(volume)))
    run([
        "ffmpeg", "-y", "-v", "error", "-xerror",
        "-i", str(pcm), "-i", str(sfx),
        "-filter_complex",
        f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{sfx_len:.2f},"
        f"volume={safe_vol:.2f},afade=t=out:st={fade_start:.2f}:d=0.25[fx];"
        "[0:a][fx]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]",
        "-map", "[aout]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(mixed_pcm),
    ])
    mixed_pcm.replace(pcm)
    return pcm


def render_scene(scene: dict[str, Any], raw: Path | list[Path], audio: Path, srt: Path, directory: Path,
                 *, duration: float | None = None, normalized_audio=False, size=None, bitrate=None, tempo=1, shot_frames=None,
                 music: Path | None = None, avatar: Path | None = None, custom_creation=False, ai_cinema=False,
                 clip_audio_mode: str = "replace_tts", layout: dict[str, Any] | None = None,
                 sfx: Path | None = None) -> Path:
    output = directory / f"rendered_{int(scene['scene_number']):02d}.mp4"
    escaped = str(srt.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    width, height = size or video_size(scene)
    # Timed callers have already verified the source during synthesis or extraction.
    # The prepared PCM and encoded output are both validated below.
    if duration is None:
        duration = math.ceil(validate_audio(audio) * 30) / 30
    frames = max(1, round(duration * 30))
    duration = frames / 30
    pcm = output.with_suffix(".wav")
    prepare_scene_audio(audio, pcm, duration, normalize=not normalized_audio, tempo=tempo)
    if sfx is not None and sfx.is_file():
        mix_scene_sfx(pcm, sfx, duration)
    sources = raw if isinstance(raw, list) else [raw]
    command = ["ffmpeg", "-y", "-v", "error"]
    filters = []
    elapsed_frames = 0
    phonemes = read_phonemes(audio, tempo) if any(source.name.startswith("presenter_") for source in sources) else []
    for i, source in enumerate(sources):
        length = shot_frames[i] if shot_frames is not None else round((i + 1) * frames / len(sources)) - round(i * frames / len(sources))
        presenter = source.name.startswith("presenter_")
        is_ai_clip = source.name.startswith("ai_")
        if presenter:
            presenter_clip(source, pcm, elapsed_frames, length, height > width, phonemes=phonemes)
        elapsed_frames += length
        still = source.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
        ai_pts_stretch = ""
        use_loop = not still
        if is_ai_clip:
            try:
                clip_seconds = ffprobe_duration(source)
                target_seconds = length / 30.0
                if clip_seconds > 0.5 and target_seconds > clip_seconds and target_seconds <= clip_seconds * 1.15:
                    stretch = target_seconds / clip_seconds
                    ai_pts_stretch = f"setpts={stretch:.6f}*PTS,"
                    use_loop = False
                elif clip_seconds >= target_seconds:
                    use_loop = False
            except Exception:
                pass
        input_options = ["-loop", "1", "-framerate", "30"] if still else (["-stream_loop", "-1"] if use_loop else [])
        command += [*input_options, "-i", str(source)]
        display_type = str((layout or {}).get("display_type") or "")
        variant = max(0, int(scene.get("asset_variant_index") or 0))
        zoom = 1 if (still or presenter or is_ai_clip) else (1.12 if display_type == "zoom_punch" else (1.03 + 0.03 * (variant % 3)))
        scaled_w, scaled_h = int(width * zoom) // 2 * 2, int(height * zoom) // 2 * 2
        if still:
            # Aspect-preserving contain fit with centered dark backdrop so clinical faces,
            # histology slides, and diagram labels are never cropped during video rendering.
            trim_filter = f"trim=end_frame={length}"
            filters.append(
                f"[{i}:v:0]scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#0c1118,"
                f"setsar=1,fps=30,{trim_filter},setpts=PTS-STARTPTS,format=yuv420p[v{i}]"
            )
            continue
        start_frame = 0
        if variant > 0 and not presenter and not is_ai_clip and source.name.startswith("r2_asset_"):
            try:
                clip_frames = max(0, int(ffprobe_duration(source) * 30))
                if clip_frames > 60:
                    start_frame = min(int(clip_frames * ((variant * 0.31) % 0.7)), clip_frames - 30)
            except Exception:
                start_frame = 0
        trim_filter = (f"trim=start_frame={start_frame}:end_frame={start_frame + length}"
                       if start_frame > 0 else f"trim=end_frame={length}")
        pan_phase = i + variant * 1.3
        if is_ai_clip:
            # Pure clean aspect-preserving Lanczos upscale into explicit BT.709 TV range
            # with ZERO aggressive sharpening/saturation distortion so native 720p Wan2.2
            # cinema detail and color grading stay razor-sharp and faithful.
            crop_expr = f"crop={width}:{height}:(iw-ow)/2:(ih-oh)/2"
            filters.append(
                f"[{i}:v:0]{ai_pts_stretch}scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
                f"{crop_expr},setsar=1,fps=30,tpad=stop_mode=clone:stop_duration=0.2,"
                f"{trim_filter},setpts=PTS-STARTPTS,format=yuv420p[v{i}]"
            )
        else:
            filters.append(f"[{i}:v:0]scale={scaled_w}:{scaled_h}:force_original_aspect_ratio=increase:force_divisible_by=2:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
                           f"crop={width}:{height}:x='(iw-ow)*(0.5+0.45*sin(t/3+{pan_phase:.2f}))':y='(ih-oh)/2',"
                           f"setsar=1,fps=30,{trim_filter},setpts=PTS-STARTPTS,format=yuv420p[v{i}]")
    labels = "".join(f"[v{i}]" for i in range(len(sources)))
    filters.append(labels + f"concat=n={len(sources)}:v=1:a=0[visuals]")
    visual_label = "[visuals]"
    avatar_input = None
    if avatar:
        avatar_input = len(sources)
        image_avatar = avatar.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
        command += (["-loop", "1", "-framerate", "30"] if image_avatar else ["-stream_loop", "-1"]) + ["-i", str(avatar)]
        filters += [f"[{avatar_input}:v:0]scale={max(2, width // 4)}:{max(2, height // 4)}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                    f"pad={max(2, width // 4)}:{max(2, height // 4)}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,trim=end_frame={frames},setpts=PTS-STARTPTS[avatarpip]",
                    f"[visuals][avatarpip]overlay=W-w-40:H-h-40:eof_action=repeat[withavatar]"]
        visual_label = "[withavatar]"
    callout_steps, visual_label = _callout_card_filters(
        visual_label, layout, custom_creation=custom_creation, ai_cinema=ai_cinema, width=width, height=height,
    )
    filters.extend(callout_steps)
    font_size, margin_v = (64, 300) if height > width else (54, 100)
    filters.append(f"{visual_label}fps=30,tpad=stop_mode=clone:stop_duration=0.2,"
                   f"trim=end_frame={frames},setpts=N/(30*TB),subtitles='" + escaped + "':force_style='"
                   f"PlayResX={width},PlayResY={height},FontName=DejaVu Sans,FontSize={font_size},"
                   "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=1,"
                   f"Alignment=2,MarginV={margin_v},MarginL=80,MarginR=80'[vout]")
    bitrate_args = ["-maxrate", f"{bitrate}k", "-bufsize", f"{bitrate * 2}k"] if bitrate else []
    narration_input = len(sources) + (1 if avatar else 0)
    first_source = sources[0]
    native_audio = bool(
        clip_audio_mode in ("keep_native", "hybrid") and len(sources) == 1
        and first_source.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp")
        and not first_source.name.startswith("presenter_")
        and any(track.get("codec_type") == "audio" for track in probe(first_source).get("streams", []))
    )
    music_input = None
    if music and not native_audio:
        music_input = narration_input
        command += ["-stream_loop", "-1", "-i", str(music)]
        narration_input += 1
        filters += [f"[{music_input}:a:0]aresample=48000,aformat=channel_layouts=stereo,volume=-20dB[background]",
                    f"[background][{narration_input}:a:0]sidechaincompress=threshold=0.025:ratio=12:attack=20:release=700[ducked]",
                    f"[{narration_input}:a:0][ducked]amix=inputs=2:duration=first:normalize=0,alimiter=limit=-1.5dB:attack=5:release=50:level=0[aout]"]
    audio_label = "[aout]" if music and not native_audio else f"{narration_input}:a:0"
    if native_audio:
        pcm_input = narration_input + 1 if music else narration_input
        filters.append("[0:a:0]aresample=48000,aformat=channel_layouts=stereo,alimiter=limit=-1.5dB:attack=5:release=50:level=0[native]")
        if clip_audio_mode == "hybrid":
            filters.append(f"[native][{pcm_input}:a:0]amix=inputs=2:duration=first:normalize=0,afade=t=in:d=0.15,afade=t=out:st={max(0, duration - .15):.6f}:d=.15[voice]")
        else:
            filters.append("[native]anull[voice]")
        audio_label = "[voice]"
        if music:
            music_input = narration_input
            command += ["-stream_loop", "-1", "-i", str(music)]
            filters.extend([
                f"[{music_input}:a:0]aresample=48000,aformat=channel_layouts=stereo,volume=-20dB[background_native]",
                f"[background_native][voice]sidechaincompress=threshold=0.025:ratio=12:attack=20:release=700[ducked_native]",
                "[voice][ducked_native]amix=inputs=2:duration=first:normalize=0,alimiter=limit=-1.5dB:attack=5:release=50:level=0[aout_native]",
            ])
            audio_label = "[aout_native]"
    watermark_path = resolve_watermark_asset()
    wm_input = len(sources) + int(bool(avatar)) + int(bool(music)) + 1
    wm_steps, wm_label = watermark_overlay_filter("[vout]", wm_input, width, height, output_label="[wmout]")
    filters.extend(wm_steps)
    filters.append(f"{wm_label}format=yuv420p[vfinal]")
    video_label = "[vfinal]"
    command += ["-i", str(pcm), "-i", str(watermark_path), "-filter_complex_threads", "1", "-filter_complex", ";".join(filters),
                "-map", video_label, "-map", audio_label, "-frames:v", str(frames), "-r", "30", "-fps_mode", "cfr",
                *video_encoder(custom_creation, ai_cinema=ai_cinema), *bitrate_args, "-c:a", "aac", "-b:a", "192k", str(output)]
    run(command, timeout=max(300, int(duration * 20)))
    validate_audio(output, expected=duration)
    mixed_pcm = output.with_suffix(".mixed.wav")
    _extract_exact_scene_audio(output, mixed_pcm, frames * 1600)
    mixed_pcm.replace(pcm)
    return output


def presenter_visual_quality(windows, cta_seconds, *, allow_ai_cinema_cta: bool = False):
    """Only full-frame cuts: count CTA and fallback against one presenter cap."""
    quality = validate_visual_coverage(windows)
    presenter_seconds = quality["fallback_seconds"]
    if allow_ai_cinema_cta:
        quality["cta_mode"] = "ai_cinema"
        quality["presenter_seconds"] = round(presenter_seconds, 3)
        quality["presenter_version"] = "ai-cinema-cta-v1"
        quality["subscription_presenter_seconds"] = 0.0
        quality["fallback_seconds"] = round(presenter_seconds, 2)
        return quality
    if cta_seconds <= 0 or presenter_seconds <= 0:
        raise ValueError("The required spoken subscription presenter shot was not rendered.")
    quality["presenter_seconds"] = round(presenter_seconds, 3)
    quality["presenter_version"] = PRESENTER_VERSION
    quality["subscription_presenter_seconds"] = round(cta_seconds, 3)
    quality["fallback_seconds"] = round(max(0.0, presenter_seconds-cta_seconds), 2)
    return quality


def keyframe_options(durations):
    offsets = [0.0]
    for duration in durations:
        offsets.append(offsets[-1] + duration)
    return ["-force_key_frames", ",".join(f"{offset:.6f}" for offset in offsets[:-1])] if durations else []


def _master_stitched_audio_two_pass(
    narration: Path,
    output_wav: Path,
    exact_samples: int,
    *,
    music: Path | None = None,
    music_volume: float = 0.18,
    music_ducking: float = 12,
) -> Path:
    """Apply canonical 2-pass transparent -16 LUFS mastering across Auto-Long, Auto-Short, AI Cinema & Custom Videos.

    Preserves exact 48 kHz sample count so per-scene A/V alignment stays frame-exact.
    """
    from studio_audio_master import master_audio_two_pass, master_audio_with_bed_two_pass

    timeout = max(240, round((exact_samples / 48000.0) * 5))
    if music and Path(music).is_file():
        safe_vol = min(1.0, max(0.0, float(music_volume)))
        safe_duck = min(24.0, max(1.0, float(music_ducking)))
        return master_audio_with_bed_two_pass(
            narration,
            Path(music),
            output_wav,
            duration_sec=exact_samples / 48000.0,
            apply_voice_polish=False,
            apply_compressor=True,
            bed_volume=f"{safe_vol:.3f}",
            duck_ratio=safe_duck,
            exact_samples=exact_samples,
            timeout=timeout,
        )
    return master_audio_two_pass(
        narration,
        output_wav,
        apply_voice_polish=False,
        apply_compressor=True,
        channels=2,
        sample_rate=48000,
        exact_samples=exact_samples,
        timeout=timeout,
    )


def _rebuild_stitched_picture(rendered: list[Path], lengths: list[float], mastered_audio: Path,
                              output: list[str]) -> None:
    """Re-encode scene pictures on one exact 30-fps clock while retaining the 2-pass mastered audio mix."""
    independent = ["ffmpeg", "-y", "-v", "error", "-xerror"]
    filters = []
    for index, (clip, length) in enumerate(zip(rendered, lengths)):
        independent += ["-threads", "1", "-i", str(clip)]
        filters.append(f"[{index}:v:0]fps=30,tpad=stop_mode=clone:stop_duration=0.2,"
                       f"trim=end_frame={round(length * 30)},setpts=N/(30*TB),"
                       f"setsar=1,format=yuv420p[v{index}]")
    labels = "".join(f"[v{index}]" for index in range(len(rendered)))
    filters.append(labels + f"concat=n={len(rendered)}:v=1:a=0,setpts=N/(30*TB)[picture]")
    narration_index = len(rendered)
    independent += ["-i", str(mastered_audio)]
    frame_count = sum(round(length * 30) for length in lengths)
    run([*independent, "-filter_complex_threads", "1", "-filter_complex", ";".join(filters),
         "-map", "[picture]", "-map", f"{narration_index}:a:0", "-r", "30", "-fps_mode", "cfr",
         "-frames:v", str(frame_count), *video_encoder(), *keyframe_options(lengths), *output],
        timeout=max(600, round(sum(lengths) * 5)))


def stitch(rendered: list[Path], directory: Path, *, music: Path | None = None,
           music_volume: float = 0.18, music_ducking: float = 12) -> Path:
    if not rendered:
        raise ValueError("Cannot join an empty video")
    final = directory / "final_video.mp4"
    concat = directory / "concat.txt"
    narration = directory / "master.wav"
    mastered = directory / "master_2pass.wav"
    lengths = []
    total_samples = 0
    with wave.open(str(narration), "wb") as master:
        master.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
        for clip in rendered:
            with wave.open(str(clip.with_suffix(".wav")), "rb") as pcm:
                if (pcm.getnchannels(), pcm.getsampwidth(), pcm.getframerate()) != (2, 2, 48000):
                    raise ValueError("Scene narration does not match the master audio format")
                nframes = pcm.getnframes()
                total_samples += nframes
                lengths.append(nframes / 48000)
                master.writeframes(pcm.readframes(nframes))
    _master_stitched_audio_two_pass(
        narration,
        mastered,
        total_samples,
        music=music,
        music_volume=music_volume,
        music_ducking=music_ducking,
    )
    concat.write_text("".join(f"file '{clip.resolve()}'\nduration {length:.6f}\n" for clip, length in zip(rendered, lengths)), encoding="utf-8")
    inputs = ["ffmpeg", "-y", "-v", "error", "-xerror", "-f", "concat", "-safe", "0", "-i", str(concat),
              "-i", str(mastered), "-map", "0:v:0", "-map", "1:a:0"]
    output = ["-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(final)]
    picture_clock = [] if picture_track(rendered[0]).get("has_b_frames") else [
        "-bsf:v", "setts=pts=N*3000:dts=N*3000:duration=3000:time_base=1/90000",
        "-video_track_timescale", "90000",
    ]
    try:
        run([*inputs, "-c:v", "copy", *picture_clock, *output], timeout=600)
    except RuntimeError as error:
        if "non-monoton" not in str(error).lower():
            raise
        # Mixed encoder timestamps can cross a cut. Rebuild the picture timestamps
        # from frame order while retaining the separate, sample-accurate 2-pass mastered audio.
        print("[stitch] rebuilding video timestamps from independent scene streams", flush=True)
        _rebuild_stitched_picture(rendered, lengths, mastered, output)
    validate_audio(final, expected=sum(lengths))
    media = probe(final)
    video = next((track for track in media.get("streams", []) if track.get("codec_type") == "video"), {})
    picture_duration = float(video.get("duration", 0))
    expected_duration = sum(lengths)
    if abs(picture_duration - expected_duration) > .12:
        # Stream-copy muxing can preserve a scene's container timestamp gap/overlap
        # even when every scene has the correct frames. Rebuild once on the same
        # 30-fps clock used to generate the audio PCM so the final streams align.
        print(f"[stitch] normalizing picture clock ({picture_duration:.3f}s video, "
              f"{expected_duration:.3f}s narration)", flush=True)
        _rebuild_stitched_picture(rendered, lengths, mastered, output)
        validate_audio(final, expected=expected_duration)
        media = probe(final)
        video = next((track for track in media.get("streams", []) if track.get("codec_type") == "video"), {})
        picture_duration = float(video.get("duration", 0))
        if abs(picture_duration - expected_duration) > .12:
            raise ValueError(f"Final picture duration ({picture_duration:.3f}s) does not match "
                             f"narration ({expected_duration:.3f}s) after timestamp repair")
    return final


def youtube_credentials() -> Credentials:
    token_json = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    if not credential_version():
        raise RuntimeError("invalid_youtube_credentials")
    credentials = Credentials.from_authorized_user_info(json.loads(token_json), SCOPES)
    if not credentials.valid or credentials.expiry is None:
        credentials.refresh(GoogleAuthRequest())
    if not credentials.valid:
        raise RuntimeError("invalid_grant: YouTube authorization must be renewed")
    return credentials


def youtube_chapters(scenes, timeline, duration) -> list[dict]:
    if duration < 30 or not isinstance(scenes, list) or not isinstance(timeline, list):
        return []
    starts = {}
    for entry in timeline:
        if isinstance(entry, dict) and isinstance(entry.get("start"), (int, float)) and math.isfinite(entry["start"]):
            starts.setdefault(entry.get("scene_number"), int(entry["start"]))
    chapters = []
    for index, scene in enumerate(scenes, 1):
        label = scene.get("chapter_title") if isinstance(scene, dict) else None
        start = starts.get(index)
        if not isinstance(label, str) or start is None or not 0 <= start <= duration - 10:
            continue
        label = " ".join(re.sub(r"[<>\x00-\x1f]", " ", label).split())[:80]
        if label and (not chapters or start - chapters[-1]["start"] >= 10):
            chapters.append({"start": start, "title": label})
    return chapters if len(chapters) >= 3 and chapters[0]["start"] == 0 else []


def youtube_filename(title: str) -> str:
    name = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    return (re.sub(r"[^a-z0-9]+", "-", name).strip("-")[:90].rstrip("-") or "lenxiq-video") + ".mp4"


def youtube_snippet(video: dict[str, Any]) -> dict[str, Any]:
    def clean(value: Any) -> str:
        return re.sub(r"[<>\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value or "")).strip()

    title = " ".join(clean(video["title"]).split())[:100] or "LenxiQ Studio video"
    description = clean(video.get("description"))
    summary, divider, sources = description.rpartition("\n\nSources\n")
    if not divider:
        summary = description
    sections = []
    chapters = video.get("youtube_chapters") or []
    if chapters and not re.search(r"^0{1,2}:00\s+\S", summary, re.M):
        entries = [f'{chapter["start"] // 60:02d}:{chapter["start"] % 60:02d} {clean(chapter["title"])}'
                   for chapter in chapters]
        sections.append("Chapters\n" + "\n".join(entries))
    if divider:
        sections.append("Sources\n" + sources)
    footer = ("\n\n" + "\n\n".join(sections)) if sections else ""
    if len(footer.encode()) >= 5000:
        footer = ("\n\nSources\n" + sources) if divider else ""
    if len(footer.encode()) >= 5000:
        footer = footer.encode()[:4950].decode(errors="ignore").rsplit("\n", 1)[0]
    budget = 5000 - len(footer.encode())
    description = (summary.encode()[:budget].decode(errors="ignore").rstrip() + footer).strip()
    tags = []
    remaining = 500
    values = video.get("tags")
    for value in values if isinstance(values, list) else []:
        tag = " ".join(clean(value).split())
        length = len(tag) + int(" " in tag) * 2 + int(bool(tags))
        if tag and tag not in tags and length <= remaining:
            tags.append(tag)
            remaining -= length
    return {"title": title, "description": description, "tags": tags, "categoryId": "27"}


class PublishTimePassed(ValueError):
    """An approved release time elapsed before the upload could start."""


def enforce_min_schedule_buffer(publish_at: Any, now: datetime | None = None, *, min_minutes: int = 60) -> str | None:
    """Guarantee a private upload has a Public schedule at least +min_minutes away."""
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    floor = ref + timedelta(minutes=max(1, int(min_minutes)))
    requested = parse_timestamp(publish_at) if isinstance(publish_at, str) and publish_at.strip() else None
    effective = max(requested, floor) if requested is not None else floor
    return effective.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def dispatch_jarvis_wakeup(
    video: dict[str, Any],
    youtube_id: str,
    *,
    status: str = "uploaded",
    request_fn=None,
) -> bool:
    """Notify GitHub Actions Jarvis loop right after a confirmed YouTube upload (best-effort)."""
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        return False
    details = stored_metadata(video)
    mode = (
        "podcast" if details.get("podcast_mode") is True
        else "ai_cinema" if details.get("ai_cinema_mode") is True
        else "custom" if details.get("custom_creation") is True
        else "auto"
    )
    payload = {
        "event_type": "jarvis_wakeup",
        "client_payload": {
            "video_id": str(video.get("id") or ""),
            "youtube_video_id": str(youtube_id),
            "mode": mode,
            "status": str(status),
            **({"ticket_ids": [str(details["jarvis_ticket_id"])]} if details.get("jarvis_ticket_id") else {}),
        },
    }
    url = f"https://api.github.com/repos/{repo}/dispatches"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    try:
        if request_fn is not None:
            resp = request_fn(url, payload, headers)
            code = getattr(resp, "status_code", None) or getattr(resp, "status", 204)
            return int(code) < 300
        import urllib.request
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status < 300
    except Exception as error:
        print(f"[jarvis] wakeup dispatch deferred ({type(error).__name__})", flush=True)
        return False


def youtube_upload_status(video=None, now=None):
    """Never upload public. The exact +60m publishAt is applied after upload completion."""
    return {"privacyStatus": "private", "selfDeclaredMadeForKids": False}


class UploadOutcomeUncertain(RuntimeError):
    """A resumable request may have reached YouTube without a final response."""


class PublishScheduleError(RuntimeError):
    """Upload succeeded privately, but YouTube did not accept its scheduled release time."""
    def __init__(self, video_id: str, publish_at: str):
        super().__init__("YouTube upload is private; its +60-minute schedule update must be retried.")
        self.video_id = video_id
        self.publish_at = publish_at


def youtube_publish_at_after_upload(upload_finished_at: datetime) -> str:
    """The public release is exactly one hour after the upload request completes."""
    if upload_finished_at.tzinfo is None:
        upload_finished_at = upload_finished_at.replace(tzinfo=timezone.utc)
    return (upload_finished_at.astimezone(timezone.utc) + timedelta(minutes=60)).isoformat().replace("+00:00", "Z")


def activate_private_schedule(youtube, video_id: str, upload_finished_at: datetime | None = None) -> str:
    finished = upload_finished_at or datetime.now(timezone.utc)
    publish_at = youtube_publish_at_after_upload(finished)
    try:
        result = youtube.videos().update(part="status", body={"id": video_id, "status": {
            "privacyStatus": "private", "publishAt": publish_at, "selfDeclaredMadeForKids": False,
        }}).execute()
    except Exception as error:
        raise PublishScheduleError(video_id, publish_at) from error
    actual = (result.get("status") or {}).get("publishAt")
    return str(actual or publish_at)


def upload_youtube(video: dict[str, Any], file_path: Path, on_progress=None) -> tuple[str, str | None, str]:
    # Insert is private without publishAt; after transfer completion, set exact +60m.
    status = youtube_upload_status(video, datetime.now(timezone.utc))
    youtube = build("youtube", "v3", credentials=youtube_credentials())
    request = youtube.videos().insert(part="snippet,status", body={"snippet": youtube_snippet(video), "status": status},
        media_body=MediaFileUpload(str(file_path), mimetype="video/mp4", chunksize=16 * 1024 * 1024, resumable=True))
    response = None
    failures = 0
    while response is None:
        try:
            progress, response = request.next_chunk()
        except Exception as error:
            status_code = getattr(getattr(error, "resp", None), "status", None)
            if status_code is not None and status_code not in (408, 429, 500, 502, 503, 504):
                if status_code == 404 and request.resumable_uri:
                    raise UploadOutcomeUncertain from error
                raise
            if failures >= 3:
                if request.resumable_uri and status_code != 429:
                    raise UploadOutcomeUncertain from error
                raise
            time.sleep(2 ** failures)
            failures += 1
            continue
        failures = 0
        if progress and on_progress:
            on_progress(round(progress.progress() * 100))
    video_id = response.get("id")
    if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise UploadOutcomeUncertain
    finished = datetime.now(timezone.utc)
    publish_at = activate_private_schedule(youtube, video_id, finished)
    return video_id, "private", publish_at


def set_youtube_thumbnail(video_id: str, image_path: Path) -> None:
    """Apply the custom JPEG to the uploaded YouTube video if the channel permits it."""
    youtube = build("youtube", "v3", credentials=youtube_credentials())
    youtube.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(str(image_path), mimetype="image/jpeg", resumable=False),
    ).execute()


def cleanup_after_upload(client):
    try:
        from studio_maintenance import cleanup_uploaded_productions
        cleanup_uploaded_productions(client)
    except Exception as error:
        print(f"[retention] immediate cleanup deferred: {type(error).__name__}", flush=True)


def cleanup_podcast_source(client, video: dict[str, Any]) -> bool:
    """Retain completed Podcast input so the source can be reused for revisions.

    Podcast sources are user library assets, not temporary render files. The asset
    manager already provides an explicit Delete action, so successful rendering must
    not silently remove the source from the user's library.
    """
    row = video
    try:
        current = client.table("videos").select("*").eq("id", video["id"]).limit(1).execute().data
        if isinstance(current, list) and current and isinstance(current[0], dict):
            row = current[0]
    except Exception:
        # Checkpoint unit tests and lightweight callers may not expose a queryable
        # videos table; the already-loaded row remains sufficient for the guard.
        row = video
    details = stored_metadata(row)
    key = details.get("podcast_source_key")
    if row.get("status") != "completed" or details.get("podcast_mode") is not True:
        return False
    if not isinstance(key, str) or not key.startswith("podcasts/"):
        return False
    print(f"[r2] Retaining completed podcast source for reuse: {key}", flush=True)
    return False


class _ExternalPodcastAvatarProvider:
    """Optional adapter for a configured neural avatar/lip-sync service."""
    def __init__(self, command: str):
        self.command = command

    def render(self, audio: Path, output: Path, host_a: Path, host_b: Path, ratio: str) -> Path:
        command = self.command.format(audio=shlex.quote(str(audio)), output=shlex.quote(str(output)),
                                      host_a=shlex.quote(str(host_a)), host_b=shlex.quote(str(host_b)), ratio=shlex.quote(ratio))
        subprocess.run(command, shell=True, check=True, timeout=max(600, round(ffprobe_duration(audio) * 20)))
        if not output.is_file() or output.stat().st_size < 1024:
            raise RuntimeError("Configured Podcast avatar provider did not produce a valid output video.")
        return output


def configured_podcast_avatar_provider():
    command = os.getenv("STUDIO_PODCAST_AVATAR_COMMAND", "").strip()
    return _ExternalPodcastAvatarProvider(command) if command else None


def apply_uploaded_thumbnail(video, client, youtube_id, thumbnail=None) -> bool:
    details = stored_metadata(video)
    if is_thumbnail_locked(details):
        print(f"[youtube] Thumbnail protected (manual override/already applied) for {video.get('id')}; skipping overwrite.", flush=True)
        return False
    attempts = int(details.get("thumbnail_publish_attempts") or 0) + 1
    try:
        if thumbnail is None:
            directory = ROOT / str(video["id"])
            directory.mkdir(parents=True, exist_ok=True)
            thumbnail = directory / "thumbnail.jpg"
            if details.get("thumbnail_brand") == BRAND_VERSION or details.get("thumbnail_kind") == "video_frame":
                thumbnail.write_bytes(client.storage.from_(
                    os.getenv("SUPABASE_THUMBNAIL_BUCKET", "thumbnails")).download(str(video["id"]) + ".jpg"))
            else:
                headline = details.get("thumbnail_title") or video.get("title") or details.get("title") or "LenxiQ"
                ratio = details.get("actual_format") or details.get("format") or details.get("aspect_ratio") or "16:9"
                branded_thumbnail(headline, thumbnail, ratio, title=video.get("title") or details.get("title"))
                url = upload_thumbnail(client, thumbnail, str(video["id"]))
                save_fields(client, video, thumbnail_url=url, thumbnail_brand=BRAND_VERSION)
        verify_thumbnail(thumbnail, details.get("actual_format"))
        set_youtube_thumbnail(youtube_id, thumbnail)
    except Exception as error:
        detail = type(error).__name__
        retryable = transient(error)
        if isinstance(error, HttpError):
            try:
                reason = json.loads(error.content)["error"]["errors"][0]["reason"]
            except (ValueError, KeyError, IndexError, TypeError):
                reason = ""
            detail = f"HTTP {error.resp.status}"
            retryable = error.resp.status in (404, 429, 500, 502, 503, 504)
            if isinstance(reason, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,50}", reason):
                detail += " " + reason
        waiting = retryable and attempts < 5
        note = ("YouTube thumbnail will retry automatically" if waiting else "Video uploaded. YouTube thumbnail could not be applied") + " (" + detail + ")."
        save_fields(client, video, thumbnail_publish_status="retry" if waiting else "failed",
                    thumbnail_publish_attempts=attempts,
                    thumbnail_retry_at=(datetime.fromtimestamp(time.time() + min(3600, 60 * 2 ** attempts), timezone.utc).isoformat()
                                        if waiting else None),
                    progress_note=note)
        print("[youtube]", note, flush=True)
        cleanup_after_upload(client)
        return False
    save_fields(client, video, thumbnail_publish_status="uploaded", thumbnail_publish_attempts=attempts,
                thumbnail_retry_at=None, progress_note="YouTube accepted the custom thumbnail.")
    print("[youtube] Custom thumbnail confirmed:", video["id"], flush=True)
    # Release every confirmed media object. Keep the text-only promotion
    # record until the owner finishes or skips. Never delete from YouTube.
    cleanup_after_upload(client)
    return True


def redesign_uploaded_thumbnail(video_id: str, client) -> None:
    """Replace the already-uploaded original PWS video's thumbnail, never reupload its MP4."""
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", video_id, re.I):
        raise ValueError("Invalid Studio video ID")
    rows = client.table("videos").select("*").eq("id", video_id).eq("status", "completed").limit(1).execute().data or []
    if not rows:
        raise ValueError("Completed Studio video not found")
    video = rows[0]
    details = stored_metadata(video)
    youtube_id = details.get("youtube_id") or details.get("youtube_video_id")
    title = str(details.get("title") or video.get("title") or "").lower().replace("-", "–")
    if not ("prader" in title and "willi" in title):
        raise ValueError("Selected video is not the Prader–Willi story")
    if details.get("revision"):
        raise ValueError("The original upload is required, not a revised version")
    if (not has_approval(details) or details.get("publish_status") != "uploaded"
            or not isinstance(youtube_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id)):
        raise ValueError("Only an already-approved and successfully uploaded video can change thumbnails")
    directory = ROOT / video_id
    directory.mkdir(parents=True, exist_ok=True)
    ratio = details.get("actual_format")
    if ratio not in ("9:16", "16:9"):
        # Older jobs didn't record measured geometry. Read the same preview that went to YouTube.
        saved_video = directory / "thumbnail_source.mp4"
        saved_video.write_bytes(client.storage.from_(
            os.getenv("SUPABASE_VIDEO_BUCKET", "renders")).download(preview_filename(video)))
        ratio, _ = verify_render_geometry(saved_video)
    path = branded_thumbnail(details.get("thumbnail_title") or video["title"], directory / "thumbnail.jpg", ratio, title=video["title"])
    # Keep Studio's saved thumbnail in sync so later retries restore the NEW image.
    new_url = upload_thumbnail(client, path, video_id)
    save_fields(client, video, thumbnail_url=new_url, thumbnail_brand=BRAND_VERSION,
                thumbnail_publish_status="pending", thumbnail_publish_attempts=0, thumbnail_retry_at=None,
                progress_note="Replacing custom YouTube thumbnail")
    if not apply_uploaded_thumbnail(video, client, youtube_id, path):
        raise RuntimeError("New design saved but YouTube rejected the thumbnail; retry from Studio")
    print("[thumbnail] Redesigned original Prader-Willi video:", video_id, flush=True)


def decode(value: Any) -> dict[str, Any]:
    if isinstance(value, dict): return value
    if isinstance(value, str):
        try:
            item = json.loads(value)
            return item if isinstance(item, dict) else {}
        except ValueError: return {}
    return {}


def video_details(row: dict[str, Any]) -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
    script = decode(row.get("script"))
    scenes = row.get("scenes")
    if isinstance(scenes, str):
        try: scenes = json.loads(scenes)
        except ValueError: scenes = None
    metadata = decode(row.get("metadata"))
    if isinstance(scenes, dict):
        metadata.update(scenes)
        scenes = scenes.get("scenes")
    if not isinstance(scenes, list):
        scenes = script.get("scenes", metadata.get("scenes", []))
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("This video has no scenes; submit it from Scene Editor.")
    if len(scenes) > 160:
        raise ValueError("This production contains more than 160 logical scenes. Shorten or combine scenes before rendering.")
    first_metadata = decode(scenes[0].get("_studio")) if isinstance(scenes, list) and scenes and isinstance(scenes[0], dict) else {}
    merged = {**first_metadata, **metadata, **script, **{k: v for k, v in row.items() if v is not None and v != ""}}
    ratios = (first_metadata.get("format"), first_metadata.get("aspect_ratio"),
              merged.get("format"), merged.get("aspect_ratio"), decode(scenes[0]).get("format"))
    ratio = next((value for value in ratios if value in ("16:9", "9:16")), "16:9")
    target = first_metadata.get("duration_seconds") or first_metadata.get("duration") or merged.get("duration_seconds") or merged.get("duration")
    if target is not None:
        seconds = float(target)
        if not math.isfinite(seconds) or seconds <= 0 or seconds > 1800:
            raise ValueError("The saved video duration is invalid.")
        merged["duration_seconds"] = seconds
    use_custom_template = merged.get("custom_creation") is True and merged.get("podcast_mode") is not True
    template = merged.get("template") if use_custom_template and isinstance(merged.get("template"), dict) else {}
    scene_layouts = template.get("scene_layouts") if isinstance(template.get("scene_layouts"), list) else []
    clip_audio_mode = str(merged.get("clip_audio_mode") or template.get("default_clip_audio_mode") or "replace_tts")
    if clip_audio_mode not in ("keep_native", "replace_tts", "hybrid"):
        clip_audio_mode = "replace_tts"
    result = []
    for i, raw in enumerate(scenes):
        item = raw if isinstance(raw, dict) else {"narration": str(raw)}
        narration = str(item.get("narration") or item.get("voiceover") or item.get("text") or "").strip()
        if not narration: raise ValueError(f"Scene {i + 1} is missing narration.")
        queries = item.get("search_queries", [])
        if isinstance(queries, str):
            queries = queries.split(",")
        queries = [str(q).strip() for q in queries if str(q).strip()] if isinstance(queries, list) else []
        ai_beats = item.get("ai_beats", [])
        if not isinstance(ai_beats, list):
            ai_beats = []
        chunks, current = [], []
        for sentence in re.split(r"(?<=[.!?])\s+", narration):
            words = sentence.split()
            while len(words) > 40:
                if current:
                    chunks.append(" ".join(current)); current = []
                chunks.append(" ".join(words[:35])); words = words[35:]
            if len(current) + len(words) > 40 and current:
                chunks.append(" ".join(current)); current = []
            current.extend(words)
        if current:
            chunks.append(" ".join(current))
        for chunk in chunks:
            layout = scene_layouts[i] if i < len(scene_layouts) and isinstance(scene_layouts[i], dict) else None
            extra_fields = {key: item[key] for key in (
                "custom_image", "custom_clip", "r2_asset_key", "asset_manual_pin", "asset_match_source",
                "asset_match_score", "asset_match_reason", "visual_notes", "chapter_title",
                "avatar_full", "pixabay_fallback", "source_override",
            ) if key in item}
            if extra_fields.get("r2_asset_key") and not (extra_fields.get("custom_image") or extra_fields.get("custom_clip")):
                key_val = str(extra_fields["r2_asset_key"])
                if _is_r2_image(key_val):
                    extra_fields["custom_image"] = key_val
                    extra_fields.setdefault("source_override", "custom_image")
                else:
                    extra_fields["custom_clip"] = key_val
                    extra_fields.setdefault("source_override", "custom_clip")
            result.append({"scene_number": len(result) + 1, "narration": chunk,
                           "search_queries": queries, "format": ratio, "logical_scene": i + 1,
                           "clip_audio_mode": clip_audio_mode, "layout": layout,
                           "footage_override": item.get("footage_override") is True,
                           "ai_beats": ai_beats,
                           **extra_fields})
    return result, ratio, merged


def guard_video_snapshot(query, row: dict[str, Any]):
    query = query.eq("status", row["status"])
    # Guard operational fields without placing a full production script in the REST URL.
    fields = ("publish_status", "publish_approved_at", "published_at", "publish_heartbeat_at",
              "worker_heartbeat_at", "thumbnail_publish_status", "thumbnail_publish_attempts",
              "render_version", "video_url", "storage_url", "thumbnail_url", "youtube_url", "discard_requested_at", "promotion_status")
    for container in ("scenes", "metadata", "script"):
        value = row.get(container)
        prefix = container
        if container == "scenes" and isinstance(value, list):
            value = decode(value[0].get("_studio")) if value and isinstance(value[0], dict) else {}
            prefix += "->0->_studio"
        if not isinstance(value, dict):
            continue
        for field in fields:
            column = f"{prefix}->>{field}"
            current = value.get(field)
            query = query.is_(column, "null") if current is None else query.eq(column, str(current))
    for field in fields:
        if field in row:
            value = row[field]
            query = query.is_(field, "null") if value is None else query.eq(field, value)
    return query


def save_fields(client, row: dict[str, Any], *, guard_preview: bool = False,
                guard_snapshot: bool = False, **changes: Any) -> None:
    """Update existing columns and embed optional fields in available JSON."""
    if "progress_note" in changes:
        changes["worker_heartbeat_at"] = datetime.now(timezone.utc).isoformat()
    known = set(row.keys())
    payload = {k: v for k, v in changes.items() if k in known}
    extras = {k: v for k, v in changes.items() if k not in known}
    if extras and "metadata" in known:
        payload["metadata"] = {**decode(row.get("metadata")), **extras}
    elif extras and "script" in known:
        existing = {**decode(row.get("script")), **extras}
        payload["script"] = json.dumps(existing) if isinstance(row.get("script"), str) else existing
    elif extras and "scenes" in known:
        original_scenes = row.get("scenes")
        scenes = original_scenes
        if isinstance(scenes, str):
            try:
                scenes = json.loads(scenes)
            except ValueError:
                scenes = None
        if isinstance(scenes, list) and scenes and isinstance(scenes[0], dict):
            scenes = [dict(x) for x in scenes]
            scenes[0]["_studio"] = {**decode(scenes[0].get("_studio")), **extras}
            payload["scenes"] = json.dumps(scenes) if isinstance(original_scenes, str) else scenes
        elif isinstance(scenes, dict):
            merged_scenes = {**scenes, **extras}
            payload["scenes"] = json.dumps(merged_scenes) if isinstance(original_scenes, str) else merged_scenes
    if not payload: raise RuntimeError("videos table has no supported status column.")
    for attempt in range(3):
        try:
            query = client.table("videos").update(payload).eq("id", row["id"])
            if guard_snapshot:
                query = guard_video_snapshot(query, row)
            if guard_preview:
                scenes = row["scenes"]
                query = query.eq("status", "completed")
                if isinstance(scenes, str):
                    query = query.eq("scenes", scenes)
                else:
                    data = stored_metadata(row)
                    query = (query.is_("scenes->0->_studio->>publish_approved_at", "null")
                             .is_("scenes->0->_studio->>narration_pace_version", "null")
                             .eq("scenes->0->_studio->>video_url", data["video_url"]))
            answer = query.execute()
            if not answer.data:
                if guard_preview:
                    raise ValueError("This preview changed during the pacing repair. Refresh Studio before retrying.")
                if guard_snapshot:
                    raise ValueError("The production changed during cleanup.")
                raise RuntimeError("Could not persist video status.")
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    row.update(payload)


def preview_bitrates(seconds: float, fraction: float = 1.0) -> tuple[int, int]:
    """Budget picture, AAC narration and MP4 overhead separately, in kb/s."""
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Invalid review duration")
    # Leave 4 MB below our conservative 48 MB ceiling; reserve additional
    # container/packet overhead instead of assuming the source audio is free.
    total = min(6500, int(min(44_000_000, OBJECT_LIMIT * .91) * 8 / seconds / 1000 * fraction))
    overhead = max(12, int(total * .035))
    # Very long Podcast Studio sources still need a playable review.  Prefer
    # good narration quality, then progressively spend the remaining budget on
    # picture.  AAC at 16 kb/s and H.264 at 12 kb/s are intentionally the hard
    # floor: this is a review copy, while the private multipart master remains
    # full quality.
    preferred_audio = 96 if total >= 450 else 64 if total >= 180 else 48 if total >= 100 else 32
    audio = min(preferred_audio, max(16, total - overhead - 12))
    video = min(6000, total - audio - overhead)
    if video < 12:
        # A final audio reduction can rescue durations close to the storage
        # boundary without producing a silent or unplayable review.
        audio = max(16, total - overhead - 12)
        video = total - audio - overhead
    if video < 12:
        raise ValueError("The requested duration exceeds the maximum supported review-copy length for the object limit.")
    return video, audio


def storage_preview(path: Path, timeline=()) -> Path:
    """Encode only a browser review copy; the original master is never altered."""
    if path.stat().st_size < OBJECT_LIMIT:
        return path
    seconds = ffprobe_duration(path)
    track = picture_track(path)
    width, height = int(track["width"]), int(track["height"])
    short_side = min(width, height)
    # Preserve source CFR cleanly (25fps for Podcast Studio, 30fps for Auto/Cinema) so
    # review proxies never introduce VFR judder or B-frame tearing on Android/mobile decoders.
    raw_rate = str(track.get("avg_frame_rate") or track.get("r_frame_rate") or "30/1")
    try:
        num, den = (raw_rate.split("/", 1) + ["1"])[:2]
        src_fps = max(15, min(60, int(round(float(num) / max(1.0, float(den))))))
    except Exception:
        src_fps = 30
    gop = src_fps * 2
    preview = path.with_name("stream_preview.mp4")
    if preview == path:
        preview = path.with_name("stream_review_copy.mp4")
    duration = sum(float(item["duration"]) for item in timeline) or None
    # The first attempts preserve useful quality.  The final attempts are a
    # deterministic emergency ladder for long or unusually complex sources.
    for fraction in (1.0, .82, .65, .50, .35):
        bitrate, audio = preview_bitrates(seconds, fraction)
        target_short_side = (1080 if bitrate >= 2500 else 720 if bitrate >= 1150 else
                             540 if bitrate >= 570 else 480 if bitrate >= 320 else
                             360 if bitrate >= 175 else 270 if bitrate >= 105 else 180)
        scale = min(1, target_short_side / short_side)
        target_width, target_height = (max(2, round(side * scale / 2) * 2) for side in (width, height))
        # Do not reuse video_encoder(): its CRF mode overrides average bitrate.
        # AAC mono is sufficient for narration review; original stereo remains in the master.
        run(["ffmpeg", "-y", "-v", "error", "-threads", "2", "-i", str(path),
             "-map", "0:v:0", "-map", "0:a:0", "-map_metadata", "-1",
             "-vf", f"fps={src_fps},settb=AVTB,setpts=PTS-STARTPTS,scale={target_width}:{target_height}:flags=lanczos:out_color_matrix=bt709:out_range=tv,setsar=1",
             "-r", str(src_fps), "-fps_mode", "cfr",
             "-c:v", "libx264", "-threads", "2", "-preset", "fast", "-pix_fmt", "yuv420p",
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
             "-bf", "0", "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-video_track_timescale", "90000",
             "-b:v", f"{bitrate}k", "-maxrate", f"{bitrate}k", "-bufsize", f"{bitrate * 2}k",
             *keyframe_options([entry["duration"] for entry in timeline]),
             "-c:a", "aac", "-b:a", f"{audio}k", "-ac", "1", "-ar", "24000",
             *(["-t", f"{duration:.6f}"] if duration else []),
             "-movflags", "+faststart", str(preview)], timeout=max(1200, int(seconds * 3)))
        size = preview.stat().st_size
        print(f"[storage] review attempt: {target_width}x{target_height}, {bitrate}k video + {audio}k audio, {size:,} bytes / {OBJECT_LIMIT:,}", flush=True)
        if size < OBJECT_LIMIT:
            verify_render_geometry(preview, (target_width, target_height), duration)
            return preview
    raise RuntimeError("Could not save an MP4 review copy within the 50 MB storage limit after adaptive audio and picture compression." )


def upload_mp4(client, path: Path, video_id: str, timeline=(), *, pace_version=False, checkpoint_master=None):
    bucket = os.getenv("SUPABASE_VIDEO_BUCKET", "renders")
    try:
        client.storage.get_bucket(bucket)
    except Exception as err:
        if "404" in str(err) or "not found" in str(err).lower():
            client.storage.create_bucket(bucket, options={"public": True})
        else:
            raise
    suffix = "-pace-v1" if pace_version else ""
    filename = f"{video_id}{suffix}.mp4"
    preview = storage_preview(path, timeline)
    validate_audio(preview, expected=ffprobe_duration(path))
    data = preview.read_bytes()
    if checkpoint_master:
        check_media_budget(client, video_id, required=path.stat().st_size + len(data), preview_bucket=bucket,
                           preview_name=filename, master_digest=checkpoint_master['sha256'], has_master_bucket=True)
        manifest = checkpoint_master
    else:
        manifest = save_upload_master(client, video_id, path, preview, bucket, filename)
    try:
        retry_io(lambda: client.storage.from_(bucket).upload(filename, data,
            file_options={"content-type": "video/mp4", "cache-control": "21600", "upsert": "true"}), "save MP4 preview")
    except Exception:
        if manifest and not pace_version and not checkpoint_master:
            try:
                remove_upload_master(client, video_id)
            except Exception:
                print(f"[storage] could not remove upload master for {video_id}", flush=True)
        raise
    track = picture_track(preview)
    url = client.storage.from_(bucket).get_public_url(filename).rstrip("?")
    version = hashlib.sha256(data).hexdigest()[:12]
    return url + ("&" if "?" in url else "?") + "v=" + version, manifest, min(int(track["width"]), int(track["height"]))


def upload_thumbnail(client, path: Path, video_id: str) -> str:
    verify_thumbnail(path)
    bucket = os.getenv("SUPABASE_THUMBNAIL_BUCKET", "thumbnails")
    try:
        client.storage.get_bucket(bucket)
    except Exception as error:
        if "404" in str(error) or "not found" in str(error).lower():
            client.storage.create_bucket(bucket, options={"public": True})
        else:
            raise
    name = f"{video_id}.jpg"
    data = path.read_bytes()
    retry_io(lambda: client.storage.from_(bucket).upload(name, data,
        file_options={"content-type": "image/jpeg", "cache-control": "86400", "upsert": "true"}), "save thumbnail")
    url = client.storage.from_(bucket).get_public_url(name).rstrip("?")
    return url + ("&" if "?" in url else "?") + "v=" + hashlib.sha256(data).hexdigest()[:12]


def checkpoint_fingerprint(scenes, ratio, details):
    """Only immutable production inputs count; operational retry flags do not."""
    inputs = {"scenes": scenes, "ratio": ratio, "duration": details.get("duration_seconds"),
              "revision": details.get("revision"), "headline": details.get("thumbnail_title") or details.get("title"),
              "thumbnail_mode": "video_frame" if details.get("thumbnail_mode") == "video_frame" else "brand",
              "custom_creation": details.get("custom_creation"), "audio_track_key": details.get("audio_track_key"),
              "clip_audio_mode": details.get("clip_audio_mode"),
              "music_volume": details.get("music_volume", (details.get("template") or {}).get("music_volume", 0.18)),
              "music_ducking": details.get("music_ducking", (details.get("template") or {}).get("music_ducking", 12)),
              "avatar_mode": details.get("avatar_mode"), "avatar_asset_key": details.get("avatar_asset_key"),
              "podcast_source_key": details.get("podcast_source_key"), "podcast_mode": details.get("podcast_mode"),
              "thumbnail_asset_key": details.get("thumbnail_asset_key"),
              "podcast_cutaway_mode": details.get("podcast_cutaway_mode"),
              "podcast_host_a_asset_key": details.get("podcast_host_a_asset_key"),
              "podcast_host_b_asset_key": details.get("podcast_host_b_asset_key"),
              "speaker_count": details.get("speaker_count", 2), "speaker_layout": details.get("speaker_layout", "dynamic_studio"),
              "studio_wide_asset_key": details.get("studio_wide_asset_key"), "host_a_talk_asset_key": details.get("host_a_talk_asset_key"),
              "host_b_talk_asset_key": details.get("host_b_talk_asset_key"), "studio_theme": details.get("studio_theme", "warm_studio"),
              "cutaway_r2_keys": details.get("cutaway_r2_keys", []), "auto_cutaways": details.get("auto_cutaways", True),
              "show_waveform": details.get("show_waveform") is True, "show_captions": details.get("show_captions", False),
              "show_title_card": details.get("show_title_card") is True, "studio_grade": details.get("studio_grade", True),
              "listener_reactions": details.get("listener_reactions", True), "audio_mastering": details.get("audio_mastering", True)}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def podcast_thumbnail_hosts(details: dict[str, Any], directory: Path) -> tuple[Path, Path]:
    root = Path(__file__).resolve().parent
    bundled_male = root / "public" / "assets" / "avatars" / "user_host_avatar.jpg"
    if not bundled_male.is_file():
        bundled_male = root / "brand" / "presenter_seated.webp"
    bundled_female = root / "public" / "assets" / "avatars" / "female_co_presenter.jpg"
    if not bundled_female.is_file():
        bundled_female = root / "brand" / "presenter_female_seated.webp"
    try:
        male = r2_download_asset(details["podcast_host_a_asset_key"], directory) if isinstance(details.get("podcast_host_a_asset_key"), str) else bundled_male
    except Exception:
        male = bundled_male
    try:
        female = r2_download_asset(details["podcast_host_b_asset_key"], directory) if isinstance(details.get("podcast_host_b_asset_key"), str) else bundled_female
    except Exception:
        female = bundled_female
    if not male.is_file() or not female.is_file():
        raise ValueError("Podcast Studio presenter artwork is unavailable.")
    return male, female


def r2_store_thumbnail(video_id: str, path: Path) -> None:
    """Best-effort mirror of the finished JPEG thumbnail to private R2 storage."""
    account, access, secret, bucket = r2_credentials()
    if not all((account, access, secret, bucket)):
        return
    try:
        import boto3
        s3 = boto3.client("s3", region_name="auto", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                          aws_access_key_id=access, aws_secret_access_key=secret)
        s3.upload_file(str(path), bucket, f"renders/{video_id}-thumbnail.jpg", ExtraArgs={"ContentType": "image/jpeg"})
    except Exception as error:
        print(f"[r2] Thumbnail mirror skipped ({type(error).__name__})", flush=True)


def select_podcast_thumbnail_asset(
    supabase,
    details: dict[str, Any],
    video: dict[str, Any],
    *,
    owner_email: str = "lenchingozi2@gmail.com",
) -> dict[str, Any] | None:
    """Pick the best verified podcast_visual_assets match for a podcast thumbnail (respecting negative_tags)."""
    if supabase is None:
        return None
    owner = str(details.get("owner_email") or owner_email).strip().lower() or owner_email
    assets = fetch_verified_podcast_assets(supabase, owner_email=owner)
    if not assets:
        return None
    tags = details.get("tags") if isinstance(details.get("tags"), list) else []
    query_text = " ".join(str(x) for x in [
        video.get("title") or details.get("title") or "",
        details.get("thumbnail_title") or "",
        details.get("course") or "",
        details.get("description") or "",
        " ".join(str(t) for t in tags),
    ]).casefold()
    query_tokens = {tok for tok in re.findall(r"[a-z][a-z0-9]{2,}", query_text) if tok not in {"the", "and", "for", "with", "from", "exam", "review", "podcast", "lenxiq", "high", "yield"}}
    best_row: dict[str, Any] | None = None
    best_score = 0
    for row in assets:
        if row.get("verified") is not True:
            continue
        if str(row.get("copyright_status") or "").lower() == "restricted":
            continue
        r2_key = str(row.get("r2_key") or "").strip()
        if not r2_key.startswith("podcast-assets/"):
            continue
        neg_tags = [str(n).strip().casefold() for n in (row.get("negative_tags") or []) if str(n).strip()]
        if any(nt in query_text for nt in neg_tags):
            continue
        organ = str(row.get("organ_system") or "").casefold()
        title_str = str(row.get("title") or "").casefold()
        concepts = " ".join(str(c) for c in (row.get("primary_concepts") or [])).casefold()
        synonyms = " ".join(str(s) for s in (row.get("synonyms") or [])).casefold()
        haystack = f"{organ} {title_str} {concepts} {synonyms}"
        hay_tokens = set(re.findall(r"[a-z][a-z0-9]{2,}", haystack))
        overlap = len(query_tokens & hay_tokens)
        organ_bonus = 3 if organ and organ in query_text else 0
        score = overlap * 2 + organ_bonus
        if score > best_score:
            best_score = score
            best_row = row
    return best_row


def prepare_selected_thumbnail(
    details: dict[str, Any],
    video: dict[str, Any],
    thumbnail_path: Path,
    ratio: str,
    *,
    video_path: Path | None = None,
    timeline: list[dict[str, Any]] | None = None,
    supabase=None,
) -> str:
    """Create the requested thumbnail and return its source kind for metadata."""
    thumb_mode = "video_frame" if details.get("thumbnail_mode") == "video_frame" else "brand"
    if thumb_mode == "video_frame" and video_path is not None and Path(video_path).is_file():
        try:
            extract_video_frame_thumbnail(Path(video_path), thumbnail_path, ratio=ratio, timeline=timeline)
            return "video_frame"
        except Exception as error:
            print(f"[thumbnail] video_frame extraction fell back to brand thumbnail ({type(error).__name__})", flush=True)
    selected = details.get("thumbnail_asset_key")
    if (not isinstance(selected, str) or not selected) and details.get("podcast_mode") is True and supabase is not None:
        matched_asset = select_podcast_thumbnail_asset(supabase, details, video)
        if matched_asset and isinstance(matched_asset.get("r2_key"), str):
            selected = str(matched_asset["r2_key"])
    if isinstance(selected, str) and selected:
        try:
            source = r2_download_asset(selected, thumbnail_path.parent)
            from PIL import Image, ImageOps
            from studio_media import save_thumbnail, thumbnail_size
            target_size = thumbnail_size(ratio)
            with Image.open(source) as image:
                rgb = ImageOps.exif_transpose(image).convert("RGB")
                if selected.startswith("podcast-assets/"):
                    fitted = ImageOps.pad(rgb, target_size, method=Image.Resampling.LANCZOS, color=(14, 18, 26))
                else:
                    fitted = ImageOps.fit(rgb, target_size, method=Image.Resampling.LANCZOS)
                save_thumbnail(fitted, thumbnail_path, ratio)
            return "podcast_asset" if selected.startswith("podcast-assets/") else "custom"
        except Exception as error:
            print(f"[thumbnail] thumbnail_asset_key fell back ({type(error).__name__})", flush=True)
    if details.get("podcast_mode") is True:
        male, female = podcast_thumbnail_hosts(details, thumbnail_path.parent)
        render_podcast_thumbnail(male, female, thumbnail_path,
                                 title=str(details.get("thumbnail_title") or video.get("title") or "Podcast Studio"),
                                 ratio=ratio)
        return "podcast"
    branded_thumbnail(details.get("thumbnail_title") or video.get("title") or "LenxiQ", thumbnail_path,
                      ratio, title=video.get("title") or details.get("title"))
    return "branded"


def finish_checkpoint(client, video, final, checkpoint, thumbnail_path):
    """Resume just the saving stage; publish approval is always/reset to manual."""
    current = client.table("videos").select("id,status,scenes").eq("id", video["id"]).limit(1).execute().data or []
    if current:
        current_row = current[0]
        current_scenes = current_row.get("scenes")
        if isinstance(current_scenes, str):
            current_scenes = decode(current_scenes)
        current_meta = current_scenes[0].get("_studio", {}) if isinstance(current_scenes, list) and current_scenes and isinstance(current_scenes[0], dict) else {}
        if current_row.get("status") == "failed" or (isinstance(current_meta, dict) and current_meta.get("cancel_requested_at")):
            raise RuntimeError("Render canceled by user.")
    video_id = str(video["id"])
    timeline = checkpoint["timeline"]
    seconds = checkpoint["seconds"]
    ratio = checkpoint["ratio"]
    details = stored_metadata(video)
    thumbnail_kind = prepare_selected_thumbnail(details, video, thumbnail_path, ratio, video_path=final, timeline=timeline, supabase=client)
    verify_thumbnail(thumbnail_path, ratio)
    thumbnail_url = upload_thumbnail(client, thumbnail_path, video_id)
    r2_store_thumbnail(video_id, thumbnail_path)
    save_fields(client, video, progress_note="Saving MP4 preview from completed render")
    storage_url, upload_master, preview_resolution = upload_mp4(
        client, final, video_id, timeline, checkpoint_master=checkpoint["master"])
    r2_store_render(client, video_id, final)
    if details.get("ai_cinema_mode") is True:
        try:
            from studio_modal_video import purge_staging
            purge_staging(video_id)
        except Exception as error:
            print(f"[ai-cinema] staging purge deferred ({type(error).__name__})", flush=True)
    save_fields(client, video, status="completed", video_url=storage_url, storage_url=storage_url,
                thumbnail_url=thumbnail_url, thumbnail_brand=BRAND_VERSION, thumbnail_kind=thumbnail_kind,
                thumbnail_mode="video_frame" if details.get("thumbnail_mode") == "video_frame" else "brand",
                upload_master=upload_master, preview_resolution=preview_resolution,
                actual_duration_seconds=seconds, actual_format=ratio,
                completed_at=datetime.now(timezone.utc).isoformat(), render_version="studio-v9", scene_timeline=timeline,
                youtube_chapters=checkpoint["chapters"], narration_voice=checkpoint["voice"],
                narration_engine=checkpoint["engine"], narration_rate=checkpoint["rate"], narration_pitch=checkpoint["pitch"],
                render_checkpoint=None, publish_status="awaiting_review", publish_attempts=0, render_attempts=0,
                publish_requested=False, publish_approved_at=None, publish_approved_by=None,
                progress_note="MP4 and thumbnail ready for review.", error_message=None)
    print(f"[completed] {video_id}", flush=True)


def persist_prepared_checkpoint(client, video, final, checkpoint):
    """Only save the master. Never redo narration, footage, or scene rendering."""
    video_id = str(video["id"])
    preview_bucket = os.getenv("SUPABASE_VIDEO_BUCKET", "renders")
    if not bucket_exists(client, preview_bucket):
        client.storage.create_bucket(preview_bucket, options={"public": True})
    master = save_upload_master(client, video_id, final, final, preview_bucket, video_id + ".mp4",
                                force_master=True, preview_reserve=min(OBJECT_LIMIT, final.stat().st_size))
    saved = {**checkpoint, "master": master}
    save_fields(client, video, render_checkpoint=saved, progress_note="Full-quality render checkpoint saved")
    # The private, checksummed master and its DB pointer are now durable.
    remove_recovery(video_id)
    return saved


def validate_checkpoint(checkpoint, fingerprint):
    if not isinstance(checkpoint, dict) or checkpoint.get("version") != 1 or checkpoint.get("fingerprint") != fingerprint:
        raise ValueError("Saved render checkpoint does not match this production. No new render was started.")
    timeline = checkpoint["timeline"]
    if not timeline or round(sum(float(item["duration"]) for item in timeline) * 30) != round(float(checkpoint["expected_seconds"]) * 30):
        raise ValueError("Saved render checkpoint timeline is invalid. No new render was started.")



def resume_checkpoint(client, video, directory, fingerprint, checkpoint):
    video_id = str(video["id"])
    final = directory / "checkpoint_master.mp4"
    if checkpoint is not None:
        validate_checkpoint(checkpoint, fingerprint)
    save_fields(client, video, progress_note="Restoring completed render — skipping narration and scenes")
    # A checkpoint with no master pointer is the pre-save gate. Restore
    # the exact validated MP4 from encrypted recovery, not from the script.
    if checkpoint is None or not checkpoint.get("master"):
        checkpoint = restore_recovery(video_id, fingerprint, final)
        validate_checkpoint(checkpoint, fingerprint)
    else:
        try:
            download_upload_master(client, video_id, checkpoint["master"], final)
        except Exception:
            if not recovery_exists(video_id):
                raise
            checkpoint = restore_recovery(video_id, fingerprint, final)
            validate_checkpoint(checkpoint, fingerprint)
    actual_ratio, _ = verify_render_geometry(final, tuple(checkpoint["size"]), checkpoint["expected_seconds"])
    if actual_ratio != checkpoint["ratio"]:
        raise ValueError("Saved render checkpoint aspect ratio does not match.")
    validate_audio(final, expected=checkpoint["seconds"])
    if not checkpoint.get("master"):
        checkpoint = persist_prepared_checkpoint(client, video, final, checkpoint)
    else:
        remove_recovery(video_id)
    thumbnail_path = directory / "thumbnail.jpg"
    finish_checkpoint(client, video, final, checkpoint, thumbnail_path)
    cleanup_podcast_source(client, video)


PODCAST_ASSET_PAGE_SIZE = 500
PODCAST_ASSET_MAX_PAGES = 40


def fetch_verified_podcast_assets(
    supabase,
    owner_email: str | None = None,
    *,
    page_size: int = PODCAST_ASSET_PAGE_SIZE,
    max_pages: int = PODCAST_ASSET_MAX_PAGES,
) -> list[dict[str, Any]]:
    """Load all verified podcast_visual_assets rows across paginated ranges for strict Tier 1 cutaways."""
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    normalized_owner = owner_email.strip().lower() if owner_email and owner_email.strip() else None
    step = max(1, min(1000, int(page_size)))
    limit_pages = max(1, int(max_pages))
    try:
        for page in range(limit_pages):
            start = page * step
            end = start + step - 1
            query = supabase.table("podcast_visual_assets").select("*").eq("verified", True)
            if normalized_owner:
                query = query.eq("owner_email", normalized_owner)
            rows = (
                query.order("updated_at", desc=True)
                .order("id", desc=False)
                .range(start, end)
                .execute()
                .data
                or []
            )
            for row in rows:
                if not isinstance(row, dict) or row.get("verified") is not True:
                    continue
                row_id = str(row.get("id") or "")
                if row_id:
                    if row_id in seen_ids:
                        continue
                    seen_ids.add(row_id)
                results.append(row)
            if len(rows) < step:
                break
        return results
    except Exception:
        return results


def increment_podcast_asset_usage(supabase, asset_ids: Sequence[str]) -> None:
    """Increment usage_count for verified podcast_visual_assets used in a completed render."""
    for asset_id in dict.fromkeys(str(item).strip() for item in asset_ids if str(item).strip()):
        try:
            row = supabase.table("podcast_visual_assets").select("usage_count").eq("id", asset_id).limit(1).execute().data
            current = int((row[0] or {}).get("usage_count") or 0) if row else 0
            supabase.table("podcast_visual_assets").update({"usage_count": current + 1}).eq("id", asset_id).execute()
        except Exception:
            continue


def _podcast_pixabay_broll(turn_text: str, directory: Path, ratio: str) -> dict[str, Any] | None:
    """Fetch one contextual Pixabay B-roll clip/image for broad framing beats only."""
    try:
        queries = contextual_searches(turn_text, turn_text)
        if not queries:
            return None
        candidate = download_pixabay(queries[0], directory, ratio, used=set(), spoken=turn_text, narration=turn_text)
        if candidate and Path(candidate).is_file():
            return {"local_path": str(candidate), "title": queries[0], "caption_label": "", "score": 25}
    except Exception:
        return None
    return None


def process_podcast(video: dict[str, Any], supabase, directory: Path, details: dict[str, Any], ratio: str, fingerprint: str) -> None:
    """Render a Podcast Studio episode via Dual-Host Kokoro scripts (primary) or uploaded audio (fallback)."""
    from studio_podcast_cutaways import (
        distill_cards_with_llm,
        normalize_cutaway_mode,
        normalize_display_mode,
        resolve_podcast_cutaways,
    )
    from studio_podcast_engine import (
        DEFAULT_HOST_A_VOICE,
        DEFAULT_HOST_B_VOICE,
        parse_podcast_dialogue,
        synthesize_dual_host_turns,
        validate_podcast_voice,
        write_podcast_captions_ass,
    )

    root = Path(__file__).resolve().parent
    bundled_male = root / "public" / "assets" / "avatars" / "user_host_avatar.jpg"
    if not bundled_male.is_file():
        bundled_male = root / "brand" / "presenter_seated.webp"
    bundled_female = root / "public" / "assets" / "avatars" / "female_co_presenter.jpg"
    if not bundled_female.is_file():
        bundled_female = root / "brand" / "presenter_female_seated.webp"
    try:
        male = r2_download_asset(details["podcast_host_a_asset_key"], directory) if isinstance(details.get("podcast_host_a_asset_key"), str) else bundled_male
    except Exception:
        male = bundled_male
    try:
        female = r2_download_asset(details["podcast_host_b_asset_key"], directory) if isinstance(details.get("podcast_host_b_asset_key"), str) else bundled_female
    except Exception:
        female = bundled_female
    if not male.is_file() or not female.is_file():
        raise ValueError("Podcast Studio presenter artwork is unavailable.")

    host_a_name = str(details.get("host_a_name") or "Host A")
    host_b_name = str(details.get("host_b_name") or "Host B")
    host_a_voice = validate_podcast_voice(details.get("host_a_voice"), DEFAULT_HOST_A_VOICE)
    host_b_voice = validate_podcast_voice(details.get("host_b_voice"), DEFAULT_HOST_B_VOICE)
    speaker_count = 1 if details.get("speaker_count") == 1 else 2
    cutaway_mode = normalize_cutaway_mode(details.get("podcast_cutaway_mode") or "verified_and_pixabay")
    display_mode = normalize_display_mode(details.get("podcast_display_mode") or "showcase_panel")

    source_key = details.get("podcast_source_key")
    has_uploaded_audio = isinstance(source_key, str) and source_key.startswith("podcasts/")
    use_uploaded_audio = has_uploaded_audio and details.get("podcast_script_mode") != "dual_kokoro"

    turns_timeline: dict[str, Any] | None = None
    captions_ass: Path | None = None
    resolved_cutaways: list[dict[str, Any]] = []
    used_asset_ids: list[str] = []
    voice_summary = "uploaded podcast"
    engine_summary = "source audio"

    if use_uploaded_audio:
        audio = r2_download_asset(source_key, directory)
    else:
        raw_turns = details.get("podcast_turns") if isinstance(details.get("podcast_turns"), list) else None
        raw_scenes = details.get("scenes") or video.get("scenes") or []
        if isinstance(raw_scenes, str):
            try:
                raw_scenes = json.loads(raw_scenes)
            except Exception:
                raw_scenes = []
        turns = parse_podcast_dialogue(
            raw_scenes if isinstance(raw_scenes, list) else str(raw_scenes or ""),
            host_a_name=host_a_name,
            host_b_name=host_b_name,
            host_a_voice=host_a_voice,
            host_b_voice=host_b_voice,
            speaker_count=speaker_count,
            structured_turns=raw_turns,
        )
        if not turns:
            raise ValueError("Podcast Studio needs either a dialogue script/scenes or an uploaded source audio file.")

        bed_audio = None
        if isinstance(details.get("audio_track_key"), str) and details["audio_track_key"].startswith("audio-library/"):
            try:
                bed_audio = r2_download_asset(details["audio_track_key"], directory)
            except Exception:
                bed_audio = None

        save_fields(supabase, video, progress_note=f"Synthesizing Dual-Host Kokoro voices ({len(turns)} turns)")
        _kokoro_t0 = time.monotonic()
        synth = synthesize_dual_host_turns(
            turns,
            directory / "podcast_audio",
            host_a_name=host_a_name,
            host_b_name=host_b_name,
            host_a_voice=host_a_voice,
            host_b_voice=host_b_voice,
            bed_audio=bed_audio,
            audio_mastering=details.get("audio_mastering") is not False,
        )
        print(f"[podcast:timing] kokoro_tts_overlap_mix={time.monotonic() - _kokoro_t0:.1f}s turns={len(turns)}", flush=True)
        audio = Path(synth["master_audio"])
        turns_timeline = synth["timeline"]
        voice_summary = f"{host_a_voice} + {host_b_voice}"
        engine_summary = "dual_kokoro"

        width, height = video_size({"format": ratio})
        if details.get("show_captions") is not False:
            captions_ass = write_podcast_captions_ass(
                turns_timeline,
                directory / "podcast_captions.ass",
                width=width,
                height=height,
            )

        if cutaway_mode != "hosts_only":
            _cutaway_t0 = time.monotonic()
            save_fields(supabase, video, progress_note="Matching verified Podcast Assets (strict negative-tag filter)")
            owner_email = os.getenv("STUDIO_OWNER_EMAIL") or (os.getenv("STUDIO_ALLOWED_EMAILS") or "").split(",")[0].strip() or None
            verified_assets = fetch_verified_podcast_assets(supabase, owner_email=owner_email)
            resolution = resolve_podcast_cutaways(
                turns_timeline.get("turns") or [],
                verified_assets,
                cutaway_mode=cutaway_mode,
                default_display_mode=display_mode,
                exclude_restricted=True,
                pixabay_resolver=(
                    (lambda text: _podcast_pixabay_broll(text, directory, ratio))
                    if cutaway_mode == "verified_and_pixabay"
                    else None
                ),
                editorial_distiller=distill_cards_with_llm,
            )
            used_asset_ids = list(resolution.get("used_asset_ids") or [])
            print(f"[podcast:timing] cutaway_match={time.monotonic() - _cutaway_t0:.1f}s", flush=True)
            for decision in resolution.get("decisions") or []:
                card_info = f" card={decision.get('card_layout')}:{decision.get('card_title')}" if decision.get("card_title") else ""
                print(
                    f"[podcast:visual] turn={decision.get('turn_index')} mode={decision.get('fallback_mode') or decision.get('tier')} "
                    f"asset={decision.get('asset_id') or '-'}{card_info} reason={str(decision.get('reason') or '')[:120]}",
                    flush=True,
                )
            for item in resolution.get("cutaways") or []:
                if str(item.get("source") or "") == "concept_card":
                    resolved_cutaways.append(item)
                    continue
                if item.get("r2_key") and not item.get("local_path"):
                    try:
                        local_file = r2_download_asset(str(item["r2_key"]), directory)
                        item["local_path"] = str(local_file)
                    except Exception:
                        continue
                if item.get("local_path") and Path(str(item["local_path"])).is_file():
                    resolved_cutaways.append(item)

    lipsync_enabled = details.get("lipsync_enabled") is not False and turns_timeline is not None
    save_fields(
        supabase,
        video,
        progress_note=(
            "Rendering Podcast Studio hosts, MuseTalk lip-sync & broadcast cutaways"
            if lipsync_enabled
            else "Rendering Podcast Studio hosts & broadcast cutaways"
        ),
    )
    # Permanent 720p GFPGAN-polished waist-up seated host loops (R2 podcast-assets/host-loops-v2/)
    # provide natural hand gestures, shoulder breathing, and crisp untouched eyes; Ditto TalkingHead
    # runs in native video-avatar mode on top so moving hands/body + calmed lip-sync render together.
    # Falls back cleanly to crisp static studio portraits if R2 loops are unreachable or opted out.
    host_loops: dict[str, dict[str, Path]] | None = None
    if details.get("disable_host_loops_v2") is not True:
        try:
            downloaded_loops: dict[str, dict[str, Path]] = {}
            for speaker_key in ("host_a", "host_b"):
                entry: dict[str, Path] = {}
                for kind, loop_name in (("listening", f"{speaker_key}_listening_body"), ("speaking", f"{speaker_key}_speaking_body")):
                    try:
                        loop_file = r2_download_asset(f"podcast-assets/host-loops-v2/{loop_name}.mp4", directory)
                        if loop_file is not None and Path(loop_file).is_file():
                            entry[kind] = Path(loop_file)
                    except Exception:
                        continue
                if entry:
                    downloaded_loops[speaker_key] = entry
            host_loops = downloaded_loops or None
            if host_loops:
                print(f"[podcast:loops] loaded 720p host-loops-v2 for {sorted(host_loops)}", flush=True)
            else:
                print("[podcast:studio] host-loops-v2 unavailable in R2; falling back to static studio portraits", flush=True)
        except Exception as loop_dl_err:
            print(f"[podcast:studio] host-loops-v2 load skipped ({loop_dl_err}); falling back to static studio portraits", flush=True)
            host_loops = None
    else:
        print("[podcast:studio] host-loops-v2 disabled by job flag; using static studio portraits", flush=True)

    final = directory / "final_video.mp4"
    render_podcast_studio(
        audio,
        final,
        male_source=male,
        female_source=female,
        ratio=ratio,
        title=str(details.get("thumbnail_title") or details.get("title") or "Podcast Studio"),
        avatar_provider=configured_podcast_avatar_provider(),
        cutaways=resolved_cutaways,
        turns_timeline=turns_timeline,
        captions_ass=captions_ass,
        speaker_count=speaker_count,
        speaker_layout=str(details.get("speaker_layout") or "dynamic_studio"),
        host_a_name=host_a_name,
        host_b_name=host_b_name,
        show_title_card=details.get("legacy_bottom_chrome") is True,
        studio_theme=str(details.get("studio_theme") or "warm_studio"),
        show_waveform=details.get("legacy_bottom_chrome") is True,
        audio_mastering=details.get("audio_mastering") is not False,
        studio_grade=details.get("studio_grade") is not False,
        listener_reactions=details.get("listener_reactions") is not False,
        lipsync_enabled=lipsync_enabled,
        lipsync_video_id=str(video.get("id") or "podcast"),
        lipsync_db=supabase,
        lipsync_cache_dir=directory / "lipsync_cache",
        lipsync_status_callback=lambda msg: save_fields(supabase, video, progress_note=msg),
        host_loops=host_loops,
    )
    actual_ratio, seconds = verify_render_geometry(final, video_size({"format": ratio}))
    if used_asset_ids:
        increment_podcast_asset_usage(supabase, used_asset_ids)
    timeline = [{"scene_number": 1, "start": 0.0, "duration": seconds, "captions": [], "footage": [],
                 "subscription_presenter_seconds": 0}]
    checkpoint = {"version": 2, "fingerprint": fingerprint, "master": None, "timeline": timeline,
                  "seconds": seconds, "expected_seconds": seconds, "ratio": actual_ratio,
                  "size": list(video_size({"format": ratio})),
                  "headline": str(details.get("thumbnail_title") or details.get("title") or "Podcast Studio"),
                  "chapters": [], "voice": voice_summary, "engine": engine_summary, "rate": 1, "pitch": "0Hz",
                  "podcast_cutaways_count": len(resolved_cutaways), "used_podcast_asset_ids": used_asset_ids}
    preserve_recovery(str(video["id"]), final, checkpoint)
    save_fields(supabase, video, render_checkpoint=checkpoint, progress_note="Podcast render preserved — saving master")
    checkpoint = persist_prepared_checkpoint(supabase, video, final, checkpoint)
    finish_checkpoint(supabase, video, final, checkpoint, directory / "thumbnail.jpg")
    cleanup_podcast_source(supabase, video)


class BriefingResearchPending(Exception):
    """A legacy queued job is waiting for the daily job, not the renderer."""


def prepare_briefing_script(video, client):
    details = stored_metadata(video)
    story = details.get("briefing_request")
    if not story:
        if details.get("briefing_production") and details.get("script_verified") is not True:
            raise ValueError("A briefing script must pass its claim check before rendering.")
        return
    if not story.get("research_packet"):
        # Jobs queued under the previous UI may not contain a packet. Fetch only
        # today's saved research; never search the literature from this worker.
        rows = client.table("research_ideas").select("research_packet, title, references").eq("id", video["id"]).limit(1).execute().data or []
        if not rows:
            raise ValueError("The unfinished daily research for this older story is no longer available.")
        if not rows[0].get("research_packet"):
            raise BriefingResearchPending()
        if rows[0]["title"] != story["title"] or rows[0]["references"] != story["references"]:
            raise ValueError("The saved daily research does not match the queued story.")
        story = {**story, "research_packet": rows[0]["research_packet"]}
        save_fields(client, video, briefing_request=story)
    save_fields(client, video, progress_note="Writing the selected video from completed daily research")
    recent = client.table("videos").select("title").neq("id", video["id"]).order("created_at", desc=True).limit(40).execute()
    archived = client.table("studio_upload_history").select("title").order("created_at", desc=True).limit(40).execute()
    settings = video["scenes"][0]["_studio"]
    request = {"brief": "Explain this briefing story and its verified evidence.",
               "briefing": story, "seconds": settings["duration_seconds"], "ratio": settings["format"],
               "podcast_mode": settings.get("podcast_mode") is True,
               "recent": [row["title"] for row in (recent.data or []) + (archived.data or []) if row.get("title")]}
    writer = Path(__file__).resolve().parent / "src/lib/studio-daily.ts"
    result = subprocess.run(["node", "--experimental-strip-types", str(writer)], input=json.dumps(request),
                            capture_output=True, text=True, timeout=1200)
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        reason = lines[-1][:300] if lines else "Research writer unavailable"
        if any(term in reason.lower() for term in ("timeout", "timed out", "unavailable", "fetch failed", "try again shortly", "could not be verified", "could not complete the source check")):
            raise TemporaryRenderError("Script provider temporarily unavailable: " + reason, retry_after=15)
        raise ValueError("Briefing script: " + reason)
    draft = json.loads(result.stdout)
    scenes = draft["scenes"]
    if not scenes or not all(scene.get("narration", "").strip() for scene in scenes):
        raise ValueError("The briefing writer returned an incomplete script")
    # Replace the request and verified script atomically, so a render retry skips drafting.
    scenes[0]["_studio"] = {**video["scenes"][0]["_studio"],
                           **{key: value for key, value in draft.items() if key != "scenes"},
                           "briefing_request": None, "briefing_production": True, "script_verified": True, "progress_note": "Script claims verified. Preparing narration."}
    changes = {key: draft[key] for key in ("title", "description", "tags", "format", "duration_seconds", "thumbnail_title")
               if key in video and key in draft}
    save_fields(client, video, guard_snapshot=True, scenes=scenes, **changes)


def process(video: dict[str, Any], supabase) -> None:
    video_id = str(video["id"])
    directory = ROOT / video_id
    directory.mkdir(parents=True, exist_ok=True)
    prepare_briefing_script(video, supabase)
    with_subscription = None if recovery_exists(video_id) else subscription_scenes(video)
    if with_subscription is not None:
        save_fields(supabase, video, guard_snapshot=True, scenes=with_subscription)
    scenes, ratio, details = video_details(video)
    custom_creation = details.get("custom_creation") is True
    template = details.get("template") if isinstance(details.get("template"), dict) else {}
    raw_legacy_fill = str(details.get("footage_fill_mode") or template.get("footage_fill_mode") or "auto_fill_shortage")
    if raw_legacy_fill not in ("custom_only", "auto_fill_shortage", "augment_scenes"):
        raw_legacy_fill = "auto_fill_shortage"
    explicit_custom_fill = details.get("custom_fill_mode") if details.get("custom_fill_mode") in CUSTOM_FILL_MODES else None
    custom_fill_mode = normalize_custom_fill_mode(explicit_custom_fill, raw_legacy_fill)
    if custom_creation and details.get("podcast_mode") is not True and not details.get("revision"):
        assigned_assets = assign_uploaded_assets(
            supabase, scenes, raw_legacy_fill, custom_fill_mode=explicit_custom_fill,
        )
        if assigned_assets:
            print(f"[r2] assigned {assigned_assets} uploaded custom asset(s) to unassigned scenes (mode={custom_fill_mode})", flush=True)
    fingerprint = checkpoint_fingerprint(scenes, ratio, details)
    saved_checkpoint = stored_metadata(video).get("render_checkpoint")
    if saved_checkpoint is not None or recovery_exists(video_id):
        resume_checkpoint(supabase, video, directory, fingerprint, saved_checkpoint)
        return
    if details.get("podcast_mode") is True:
        process_podcast(video, supabase, directory, details, ratio, fingerprint)
        return
    used_r2_keys: set[str] = set()
    music_path = r2_download_asset(details["audio_track_key"], directory) if custom_creation and details.get("audio_track_key") else None
    avatar_path = r2_download_asset(details["avatar_asset_key"], directory) if custom_creation and details.get("avatar_asset_key") else None
    if music_path: used_r2_keys.add(str(details["audio_track_key"]))
    if avatar_path: used_r2_keys.add(str(details["avatar_asset_key"]))
    revision = details.get("revision") or {}
    target_scene = revision.get("scene_number")
    mode = revision.get("mode")
    parent, original_scenes, used_footage = prepare_revision(supabase, video, details, directory)
    selected = [scene for scene in scenes if scene["logical_scene"] == target_scene] if parent else scenes
    original_timeline = [entry for entries in original_scenes.values() for entry in entries]
    originals = original_scenes.get(target_scene, [])
    size = None
    bitrate = None
    storage_cap = None
    target = details.get("duration_seconds")
    if not parent and target:
        storage_cap = preflight_long_video_storage(
            supabase, video_id, float(target),
            os.getenv("SUPABASE_VIDEO_BUCKET", "renders"),
        )
    phase_started = time.monotonic()
    audio_plan = []
    if parent:
        if not originals or not selected or mode not in ("audio", "visual", "rewrite"):
            raise ValueError("The selected scene has no saved edit points.")
        if mode in ("audio", "visual") and len(selected) != len(originals):
            raise ValueError("Saved edit points no longer match the selected scene.")
        source = picture_track(parent)
        size = (int(source["width"]), int(source["height"]))
        if mode == "rewrite":
            target = sum(round(float(item["duration"]) * 30) for item in originals) / 30
        print(f"[revision] scene {target_scene}: {mode}; reusing {len(original_scenes) - 1} other scenes", flush=True)
    parent_audio = {}
    if parent:
        parent_row = supabase.table("videos").select("*").eq("id", revision["parent_id"]).limit(1).execute().data or []
        parent_audio = stored_metadata(parent_row[0]) if parent_row else {}
    narration_engine = parent_audio.get("narration_engine") or "edge"
    narration_voice = parent_audio.get("narration_voice") or VOICE
    narration_rate = parent_audio.get("narration_rate") or RATE
    narration_pitch = parent_audio.get("narration_pitch") or ("+0Hz" if parent else PITCH)
    voice_options = ({"rate": narration_rate, "pitch": narration_pitch}
                     if (narration_rate, narration_pitch) != (RATE, PITCH) else {})

    if not parent or mode == "rewrite":
        from studio_kokoro import DEFAULT_VOICE as KOKORO_VOICE, available as kokoro_available, VOICE_ALLOWLIST
        from studio_speech_backup import VOICE as GEMINI_VOICE, available as gemini_available
        # The whole video uses ONE provider and ONE voice. Kokoro's downloaded
        # on-device model is primary; no speech API quota is consumed when it works.
        if parent:
            voices_to_try = [(narration_engine, narration_voice)]
        else:
            voices_to_try = []
            if kokoro_available():
                requested = str(details.get("narration_voice") or "").strip()
                chosen = requested if requested in VOICE_ALLOWLIST else os.getenv("STUDIO_KOKORO_VOICE", KOKORO_VOICE)
                if chosen not in VOICE_ALLOWLIST:
                    raise ValueError("The selected offline narration voice is not supported")
                voices_to_try.append(("kokoro", chosen))
            else:
                print("[narration] Offline Kokoro assets unavailable; trying online neural voices.", flush=True)
            voices_to_try.append(("edge", VOICE))
            if gemini_available():
                voices_to_try.append(("gemini", GEMINI_VOICE))
            elif BACKUP_VOICE and BACKUP_VOICE != VOICE:
                voices_to_try.append(("edge", BACKUP_VOICE))
        for index, (engine, voice) in enumerate(voices_to_try):
            audio_plan = []
            try:
                for number, scene in enumerate(selected, 1):
                    prefix = "Recovering narration" if index else "Preparing narration"
                    save_fields(supabase, video, progress_note=f"{prefix} {number} of {len(selected)} ({engine} voice)")
                    args = (voice,) if voice != VOICE else ()
                    provider_options = {"engine": engine} if engine != "edge" else voice_options
                    audio, srt = make_audio(scene, directory, *args, **provider_options)
                    audio_plan.append((audio, srt, narration_duration(audio)))
                narration_engine, narration_voice = engine, voice
                break
            except NarrationUnavailable:
                if index == len(voices_to_try) - 1:
                    raise
                next_engine, _ = voices_to_try[index + 1]
                print(f"[narration] {engine} speech unavailable; restarting all scenes with {next_engine} neural speech to keep the voice consistent.", flush=True)
        durations = scene_durations([item[2] for item in audio_plan], target, approximate=not parent,
                    ceiling=180 if not parent and ratio == "9:16" and (target or 180) <= 180 else (1800 if not parent else None))
    print(f"[timing] narration/preparation: {time.monotonic()-phase_started:.1f}s", flush=True)
    phase_started = time.monotonic()
    if mode != "audio":
        runtime = sum(float(item["duration"]) for item in original_timeline) if parent else sum(durations)
        # Keep long masters practical on a shared free storage budget.
        bitrate = min(8000, max(2700, int(260_000_000 * 8 / max(runtime, 1) / 1000 - 160)))
        # Narration determines the actual duration; check again before rendering.
        if not parent and (storage_cap is not None or runtime >= 600):
            storage_cap = preflight_long_video_storage(supabase, video_id, min(1800, max(600, runtime)),
                                                       os.getenv("SUPABASE_VIDEO_BUCKET", "renders"))
            bitrate = min(bitrate, storage_cap) if storage_cap is not None else bitrate
            print(f"[storage] final scene bitrate ceiling: {bitrate} kb/s; voice unchanged", flush=True)
    full_cinema = details.get("ai_cinema_mode") is True and str(details.get("ai_strategy") or "full_cinema") == "full_cinema"
    ai_cinema_active = details.get("ai_cinema_mode") is True
    ai_tier_selected = str(details.get("ai_video_tier") or "eco_480p").strip().lower()
    # Eco uses 97 frames (~4.04s @ 24fps) at native 720p; balanced/cinema use 121 frames (~5.04s @ 24fps).
    max_shot_seconds = (4.0 if ai_tier_selected in ("eco", "eco_480p") else 4.95) if ai_cinema_active else SHOT_SECONDS

    # Pre-plan exact scene audio, retimed captions, and shot windows before dispatching
    # Modal AI beats so Full Cinema covers 100% of actual spoken windows (plus any CTA).
    preplanned: dict[int, tuple[Path, Path, float, float, list[tuple[int, str, bool]]]] = {}
    cta_seen = False
    if not (parent and mode == "audio"):
        for index, scene in enumerate(selected):
            number = scene["scene_number"]
            entry = originals[index] if index < len(originals) else None
            keep_audio = bool(parent and mode == "visual")
            if keep_audio:
                audio = directory / f"source_audio_{number:02d}.wav"
                srt = audio.with_suffix(".srt")
                extract_audio(parent, entry, audio)
                srt.write_text(entry["captions"], encoding="utf-8")
                natural = float(entry["duration"])
            else:
                audio, srt, natural = audio_plan[index]
            seconds = float(entry["duration"]) if keep_audio else durations[index]
            tempo = natural / seconds if not keep_audio else 1
            if not keep_audio and abs(natural - seconds) > 1 / 30:
                srt = retime_srt(srt, srt.with_suffix(".timed.srt"), tempo, seconds)
            # In Full Cinema, NEVER schedule the legacy seated presenter avatar for the CTA;
            # the CTA window stays in the AI Cinema pipeline as a cinematic outro beat.
            windows = presenter_shot_plan(
                timed_caption_cues(srt), seconds, max_shot_seconds, scene["narration"],
                allow_cta=(not full_cinema and not cta_seen and not (parent and scene.get("footage_override"))),
            )
            cta_seen = cta_seen or any(presenter for _, _, presenter in windows)
            preplanned[index] = (audio, srt, seconds, tempo, windows)

    ai_sources: dict[int, dict[int, Path]] = {}
    ai_shot_cursor: dict[int, int] = {}
    ai_cap_fallback_active = False
    if ai_cinema_active and (not parent or mode != "audio"):
        from studio_modal_video import (AI_BEAT_SOURCES, ModalBudgetCapReached, ModalVideoError,
                                        build_cinema_beat_prompt, download_staged, filter_ai_beats, render_ai_beats)
        style_bible = str(details.get("ai_style_bible") or "")
        include_presenter = details.get("ai_include_presenter") is True
        ai_lipsync_enabled = details.get("ai_lipsync_enabled") is True
        video_title = str(details.get("title") or "")
        logical_order: list[int] = []
        logical_windows: dict[int, list[dict[str, Any]]] = {}
        logical_existing: dict[int, list[dict[str, Any]]] = {}
        for index, scene in enumerate(selected):
            logical_scene = int(scene["logical_scene"])
            if logical_scene not in logical_windows:
                logical_order.append(logical_scene)
                logical_windows[logical_scene] = []
                logical_existing[logical_scene] = list(scene.get("ai_beats") or [])
            scene_audio, _, _, scene_tempo, win_list = preplanned[index]
            cursor_sec = 0.0
            for win_frames, spoken_text, _ in win_list:
                win_dur = max(0.25, float(win_frames) / 30.0)
                logical_windows[logical_scene].append({
                    "scene": scene,
                    "spoken": spoken_text,
                    "audio": scene_audio,
                    "audio_offset": cursor_sec * max(0.25, float(scene_tempo or 1.0)),
                    "audio_duration": win_dur * max(0.25, float(scene_tempo or 1.0)),
                    "duration_sec": win_dur,
                })
                cursor_sec += win_dur

        def _beat_is_talking_closeup(beat_dict: dict[str, Any] | None, scene_ref: dict[str, Any] | None, spoken_text: str = "") -> bool:
            if not ai_lipsync_enabled:
                return False
            if isinstance(beat_dict, dict) and beat_dict.get("talking_closeup") is True:
                return True
            hay = " ".join([
                str(spoken_text or ""),
                str((scene_ref or {}).get("narration") or ""),
                str((scene_ref or {}).get("visual_notes") or ""),
                str((beat_dict or {}).get("prompt") or ""),
            ])
            return bool(re.search(r"\[\s*TALK\s*\]", hay, re.IGNORECASE))

        for logical_scene in logical_order:
            existing_beats = logical_existing[logical_scene]
            if full_cinema:
                # Guarantee 100% AI beat coverage across every actual shot window (including CTA).
                requested: list[tuple[int, dict[str, Any]]] = []
                ai_existing = [b for b in existing_beats if isinstance(b, dict)]
                for slot, win_info in enumerate(logical_windows[logical_scene]):
                    scene_ref = win_info["scene"]
                    spoken_text = win_info["spoken"]
                    is_cta_shot = is_subscription_prompt(spoken_text) or is_subscription_prompt(str(scene_ref.get("narration") or ""))
                    prior = ai_existing[slot] if slot < len(ai_existing) else None
                    is_talking = (not is_cta_shot) and _beat_is_talking_closeup(prior, scene_ref, spoken_text)
                    prior_prompt = str(prior.get("prompt") or "").strip() if isinstance(prior, dict) else ""
                    prior_source = str(prior.get("source") or "") if isinstance(prior, dict) else ""
                    use_prior = bool(prior_prompt) and prior_source in AI_BEAT_SOURCES and not (is_cta_shot and "subscribe" in prior_prompt.lower())
                    source_kind = ("ai_i2v_chain" if (slot > 0 and prior_source == "ai_i2v_chain" and not is_cta_shot) else "ai_t2v")
                    prompt_text = prior_prompt if use_prior else build_cinema_beat_prompt(
                        spoken_text, style_bible, title=video_title,
                        include_presenter=include_presenter, is_cta=is_cta_shot, beat_offset=slot,
                        talking_closeup=is_talking,
                    )
                    beat_idx = int(prior["beat_index"]) if (isinstance(prior, dict) and isinstance(prior.get("beat_index"), int)) else (slot + 1)
                    requested.append((slot, {
                        "beat_index": beat_idx,
                        "source": source_kind,
                        "prompt": prompt_text,
                        "duration_sec": 5.0,
                        **({"talking_closeup": True} if is_talking else {}),
                    }))
                # Ensure beat_index values are unique within the logical scene.
                seen_idx: set[int] = set()
                next_idx = max((int(b["beat_index"]) for _, b in requested), default=0) + 1
                for pos, (slot, beat) in enumerate(requested):
                    idx_val = int(beat["beat_index"])
                    if idx_val in seen_idx:
                        beat["beat_index"] = next_idx
                        next_idx += 1
                    seen_idx.add(int(beat["beat_index"]))
                    requested[pos] = (slot, beat)
            else:
                requested = filter_ai_beats(existing_beats)
            if not requested:
                continue
            try:
                save_fields(supabase, video, progress_note=f"Rendering AI Cinema scene {logical_scene} ({len(requested)} beats)")
                keys = render_ai_beats(video_id, [beat for _, beat in requested], str(details.get("ai_video_tier") or "eco_480p"),
                                       scene_number=logical_scene, portrait=ratio == "9:16", db=supabase)
                slot_paths: dict[int, Path] = {}
                for slot, beat in requested:
                    beat_index = int(beat["beat_index"])
                    key = keys.get(beat_index)
                    if not key:
                        raise ModalVideoError(f"AI Cinema beat {beat_index} for scene {logical_scene} did not return a staged clip.")
                    clip_file = download_staged(key, directory / f"ai_{logical_scene:03d}_{beat_index:02d}.mp4")
                    win_info = logical_windows[logical_scene][slot] if slot < len(logical_windows[logical_scene]) else None
                    if ai_lipsync_enabled and win_info is not None and _beat_is_talking_closeup(beat, win_info["scene"], win_info["spoken"]):
                        try:
                            from studio_lipsync import lipsync_ai_cinema_beat, slice_audio_window
                            beat_wav = directory / "ai_lipsync" / f"s{logical_scene:03d}_b{beat_index:02d}.wav"
                            slice_audio_window(
                                Path(win_info["audio"]),
                                beat_wav,
                                offset_sec=float(win_info["audio_offset"]),
                                duration_sec=float(win_info["audio_duration"]),
                            )
                            ls_res = lipsync_ai_cinema_beat(
                                video_id,
                                logical_scene,
                                beat_index,
                                clip_file,
                                beat_wav,
                                duration_sec=float(win_info["duration_sec"]),
                                work_dir=directory / "ai_lipsync",
                                cache_dir=directory / "lipsync_cache",
                                fps=24,
                                db=supabase,
                            )
                            if ls_res.get("applied") and Path(ls_res["output_path"]).is_file():
                                clip_file = Path(ls_res["output_path"])
                                print(
                                    f"[cinema:lipsync] scene={logical_scene} beat={beat_index} applied "
                                    f"({ls_res.get('reason')}, gpu_s={ls_res.get('gpu_seconds', 0):.2f})",
                                    flush=True,
                                )
                            else:
                                print(
                                    f"[cinema:lipsync] scene={logical_scene} beat={beat_index} skipped "
                                    f"({ls_res.get('reason')}); kept original Wan2.2 clip.",
                                    flush=True,
                                )
                        except Exception as ls_err:
                            print(
                                f"[cinema:lipsync] scene={logical_scene} beat={beat_index} non-fatal error ({ls_err}); kept original Wan2.2 clip.",
                                flush=True,
                            )
                    slot_paths[slot] = clip_file
                ai_sources[logical_scene] = slot_paths
            except ModalBudgetCapReached:
                if details.get("ai_fallback_on_cap") is False:
                    raise
                ai_cap_fallback_active = True
                save_fields(
                    supabase,
                    video,
                    fallback_used=True,
                    fallback_reason="Modal $26.50 monthly safe cap reached; remaining scenes used stock footage.",
                    progress_note="Modal $26.50 budget cap reached; remaining AI beats use Pixabay fallback",
                )
                print("[ai-cinema] FALLBACK_USED reason=modal_budget_cap", flush=True)
                break
    ledger = None if mode == "audio" else read_footage_ledger(supabase)
    recent_footage = set() if mode == "audio" else footage_history(supabase, video_id)
    recent_footage.update(ledger or {})
    catalog = {}
    rendered = []
    voices = []
    replacement_timeline = []
    visual_windows = []
    planned_presenter_seconds = 0.0
    def collect_scene(clip, metadata):
        # Only the coordinator updates the ordered timeline and removes input files.
        for footage in metadata["raw"]:
            if not parent and not footage.name.startswith("r2_asset_"):
                footage.unlink(missing_ok=True)
                footage.with_suffix(".pixabay").unlink(missing_ok=True)
        rendered.append(clip)
        voices.append(clip.with_suffix(".wav"))
        replacement_timeline.append({
            "scene_number": metadata["logical"],
            "duration": round(round(metadata["seconds"] * 30) / 30, 6),
            "captions": metadata["srt"].read_text(encoding="utf-8"),
            "footage": metadata["clip_ids"], "presenter_shots": metadata["presenter_shots"],
            "fallback_seconds": metadata["fallback_seconds"],
            "longest_fallback_seconds": metadata["longest_fallback_seconds"],
            "subscription_presenter_seconds": metadata["subscription_presenter_seconds"],
            **({"asset_match_source": metadata["asset_match_source"]} if metadata.get("asset_match_source") else {}),
        })
        visual_windows.extend(metadata["visual_windows"])

    workers = 1 if parent else render_parallelism()
    print(f"[pipeline] {workers} encoder(s); sequential stock selection, ordered output", flush=True)
    with scene_pipeline(workers) as pipeline, stock_session() as stock:
        for index, scene in enumerate(selected):
            if pipeline.full():
                collect_scene(*pipeline.pop())
            number = scene["scene_number"]
            logical = scene["logical_scene"]
            entry = originals[index] if index < len(originals) else None
            save_fields(supabase, video, progress_note=(f"Editing scene {logical}" if parent else f"Preparing scene {number} of {len(scenes)}"))
            if parent and mode == "audio":
                args = (narration_voice,) if narration_voice != VOICE else ()
                audio, _ = make_audio(scene, directory, *args,
                                      **({"engine": narration_engine} if narration_engine != "edge" else voice_options))
                duration = float(entry["duration"])
                voice = directory / f"revised_audio_{number:02d}.wav"
                prepare_scene_audio(audio, voice, duration, tempo=ffprobe_duration(audio) / duration)
                voices.append(voice)
                replacement_timeline.append(entry)
                continue
            keep_audio = bool(parent and mode == "visual")
            audio, srt, seconds, tempo, windows = preplanned[index]
            raw, clip_ids, lengths = [], [], []
            fallback_seconds = fallback_run = longest_fallback = cta_seconds = 0.0
            scene_windows = []
            for shot, (frames, spoken, is_cta) in enumerate(windows):
                if is_cta and not full_cinema:
                    source = directory / f"presenter_{number:02d}_{shot:02d}.mp4"
                    raw.append(source)
                    lengths.append(frames)
                    cta_seconds += frames / 30
                    fallback_run = 0.0
                    scene_windows.append((frames / 30, False))
                    continue
                source_override = scene.get("source_override")
                asset_key = (scene.get("custom_image") if source_override == "custom_image" else
                             scene.get("custom_clip") if source_override == "custom_clip" else
                             _scene_existing_asset_key(scene))
                scene_ai = ai_sources.get(int(logical), {})
                ai_slot = ai_shot_cursor.get(int(logical), 0)
                ai_shot_cursor[int(logical)] = ai_slot + 1
                if ai_slot in scene_ai:
                    source = scene_ai[ai_slot]
                    clip_ids.append("ai:" + source.name)
                    raw.append(source)
                    lengths.append(frames)
                    scene_windows.append((frames / 30, True))
                    fallback_run = 0.0
                    continue
                if full_cinema and not ai_cap_fallback_active:
                    from studio_modal_video import ModalVideoError
                    raise ModalVideoError(
                        f"Full Cinema scene {logical} beat {ai_slot + 1} was not rendered by Modal; "
                        "refusing silent Pixabay or presenter fallback."
                    )
                use_augmented_cutaway = (
                    custom_creation and explicit_custom_fill is None
                    and raw_legacy_fill == "augment_scenes" and shot > 0
                )
                allow_pixabay = (
                    scene.get("pixabay_fallback") is True
                    or source_override == "pixabay_fallback"
                    or (custom_creation and custom_fill_mode == "smart_pixabay")
                )
                if custom_creation and custom_fill_mode == "strict_manual" and not asset_key and source_override != "avatar_full" and not scene.get("avatar_full") and not allow_pixabay:
                    raise ValueError(f"Scene {logical} has no assigned R2 asset (strict_manual mode). Assign an asset in Scene Editor before rendering.")
                if custom_creation and custom_fill_mode == "custom_only_cycle" and not asset_key and source_override != "avatar_full" and not scene.get("avatar_full"):
                    raise ValueError(f"Scene {logical} needs an uploaded custom clip or image because Pixabay filling is disabled.")
                if custom_creation and source_override in ("custom_image", "custom_clip") and not asset_key and not allow_pixabay:
                    raise ValueError(f"Scene {logical} needs a selected R2 image or clip, or you must enable Pixabay fallback.")
                if custom_creation and (source_override == "avatar_full" or scene.get("avatar_full") or details.get("avatar_mode") == "full-scene"):
                    source = avatar_path or directory / f"presenter_{number:02d}_{shot:02d}.mp4"
                    if avatar_path:
                        clip_ids.append("r2:" + str(details["avatar_asset_key"]))
                    raw.append(source)
                    lengths.append(frames)
                    scene_windows.append((frames / 30, bool(avatar_path)))
                    continue
                if custom_creation and asset_key and not use_augmented_cutaway:
                    try:
                        source = r2_download_asset(str(asset_key), directory)
                        used_r2_keys.add(str(asset_key))
                        clip_ids.append("r2:" + str(asset_key))
                        raw.append(source)
                        lengths.append(frames)
                        scene_windows.append((frames / 30, True))
                        fallback_run = 0.0
                        continue
                    except Exception:
                        if not allow_pixabay:
                            raise
                try:
                    match = fetch_broll({**scene, "spoken": spoken, "picture_size": size or video_size(scene), "video_title": details.get("title", "")}, directory, used_footage, recent_footage, catalog, shot, session=stock)
                except TemporaryRenderError:
                    # The runner's bounded retry resumes cached audio/media.
                    # Retry an outage instead of filling the timeline with the presenter.
                    raise
                if match:
                    source, clip_id = match
                    clip_ids.append(clip_id)
                    fallback_run = 0.0
                else:
                    if full_cinema:
                        raise ValueError(f"Stock fallback could not match scene {logical} after Modal budget cap; legacy presenter avatar is disabled in Full Cinema.")
                    source = directory / f"presenter_{number:02d}_{shot:02d}.mp4"
                    fallback_seconds += frames / 30
                    fallback_run += frames / 30
                    longest_fallback = max(longest_fallback, fallback_run)
                raw.append(source)
                lengths.append(frames)
                scene_windows.append((frames / 30, bool(match)))
            if keep_audio and scene.get("footage_override") and not clip_ids:
                raise ValueError(f"No stock media matched your requested footage for scene {logical}. Try a different search term.")
            planned_presenter_seconds += sum(n/30 for source,n in zip(raw,lengths)
                                             if source.name.startswith("presenter_"))
            if planned_presenter_seconds > 30:
                raise ValueError("The seated presenter exceeds the 30-second CPU budget. More matching supporting footage is required.")
            metadata = {"raw": raw, "logical": logical, "seconds": seconds, "srt": srt,
                        "clip_ids": clip_ids, "presenter_shots": len(windows) - len(clip_ids),
                        "fallback_seconds": fallback_seconds, "longest_fallback_seconds": longest_fallback,
                        "subscription_presenter_seconds": cta_seconds,
                        "visual_windows": scene_windows,
                        "asset_match_source": scene.get("asset_match_source")}
            pipeline.submit(render_scene, metadata, scene, raw, audio, srt, directory, duration=seconds,
                            normalized_audio=keep_audio, size=size, bitrate=bitrate, tempo=tempo, shot_frames=lengths,
                            music=None,
                            avatar=avatar_path if custom_creation and details.get("avatar_mode") == "pip" else None,
                            custom_creation=custom_creation,
                            ai_cinema=ai_cinema_active,
                            clip_audio_mode=scene.get("clip_audio_mode", details.get("clip_audio_mode", "replace_tts")),
                            layout=scene.get("layout"))
        for result, metadata in pipeline.drain():
            collect_scene(result, metadata)
    print(f"[timing] footage and scene encoding: {time.monotonic()-phase_started:.1f}s", flush=True)
    if not parent:
        quality = presenter_visual_quality(
            visual_windows,
            sum(entry["subscription_presenter_seconds"] for entry in replacement_timeline),
            allow_ai_cinema_cta=full_cinema,
        )
        extra_meta: dict[str, Any] = {"visual_quality": quality}
        if ai_cinema_active:
            all_clip_ids = [cid for entry in replacement_timeline for cid in (entry.get("footage") or [])]
            ai_clips = [cid for cid in all_clip_ids if str(cid).startswith("ai:")]
            stock_clips = [cid for cid in all_clip_ids if not str(cid).startswith("ai:")]
            used_fallback = bool(ai_cap_fallback_active or (full_cinema and len(stock_clips) > 0))
            extra_meta["fallback_used"] = used_fallback
            extra_meta["fallback_clip_count"] = len(stock_clips) if used_fallback else 0
            if used_fallback and not details.get("fallback_reason"):
                extra_meta["fallback_reason"] = "Stock footage fallback was used for one or more AI Cinema scenes."
            extra_meta["ai_cinema_telemetry"] = {
                "tier": ai_tier_selected,
                "strategy": str(details.get("ai_strategy") or "full_cinema"),
                "ai_clip_count": len(ai_clips),
                "stock_clip_count": len(stock_clips),
                "fallback_used": used_fallback,
            }
            print(
                f"[ai-cinema] summary tier={ai_tier_selected} ai_clips={len(ai_clips)} "
                f"stock_clips={len(stock_clips)} fallback_used={used_fallback}",
                flush=True,
            )
        save_fields(supabase, video, **extra_meta)
    phase_started = time.monotonic()
    save_fields(supabase, video, progress_note="Joining scenes")
    if parent:
        start = round(float(originals[0]["start"]) * 30)
        last = originals[-1]
        end = round((float(last["start"]) + float(last["duration"])) * 30)
        final = stitch_revision(parent, start, end, rendered, voices, mode, directory)
        entries = ([entry for entry in original_timeline if entry["scene_number"] < target_scene] +
                   replacement_timeline + [entry for entry in original_timeline if entry["scene_number"] > target_scene])
    else:
        final = stitch(rendered, directory, music=music_path if custom_creation else None,
                       music_volume=float(details.get("music_volume", template.get("music_volume", 0.18))),
                       music_ducking=float(details.get("music_ducking", template.get("music_ducking", 12))))
        entries = replacement_timeline
    cursor = 0
    timeline = []
    for entry in entries:
        timeline.append({**entry, "start": round(cursor / 30, 6)})
        cursor += round(entry["duration"] * 30)
    expected_size = size if parent else video_size({"format": ratio})
    expected_seconds = int(picture_track(parent)["nb_frames"]) / 30 if parent else sum(round(seconds * 30) for seconds in durations) / 30
    actual_ratio, actual_seconds = verify_render_geometry(final, expected_size, expected_seconds)
    if cursor != round(expected_seconds * 30):
        raise ValueError("The saved scene timeline does not match the video duration.")
    print(f"[timing] joining and validation: {time.monotonic()-phase_started:.1f}s", flush=True)
    headline = str(details.get("thumbnail_title") or details.get("title") or "New story")
    # Save the original before thumbnail creation or preview compression can fail.
    # Existing private master parts become the final upload master: no duplicate HD copy.
    raw_scenes = video.get("scenes")
    if isinstance(raw_scenes, str):
        raw_scenes = json.loads(raw_scenes)
    if isinstance(raw_scenes, dict):
        raw_scenes = raw_scenes.get("scenes")
    if not isinstance(raw_scenes, list):
        raw_scenes = decode(video.get("script")).get("scenes")
    chapters = youtube_chapters(raw_scenes, timeline, actual_seconds)
    phase_started = time.monotonic()
    checkpoint = {"version": 1, "fingerprint": fingerprint, "master": None,
                  "timeline": timeline, "seconds": actual_seconds, "expected_seconds": expected_seconds, "ratio": actual_ratio,
                  "size": list(expected_size), "headline": headline, "chapters": chapters,
                  "voice": narration_voice, "engine": narration_engine, "rate": narration_rate, "pitch": narration_pitch}
    # Preserve the joined, validated MP4 BEFORE a single storage write.
    # On a failed save the workflow keeps only its encrypted recovery file.
    preserve_recovery(video_id, final, checkpoint)
    save_fields(supabase, video, render_checkpoint=checkpoint,
                progress_note="Completed render preserved — saving master")
    checkpoint = persist_prepared_checkpoint(supabase, video, final, checkpoint)
    if mode != "audio" and ledger is not None:
        save_footage_ledger(supabase, ledger, recent_footage,
                            {str(clip) for entry in timeline for clip in entry.get("footage", [])})
    thumbnail_path = directory / "thumbnail.jpg"
    finish_checkpoint(supabase, video, final, checkpoint, thumbnail_path)
    if used_r2_keys:
        mark_r2_assets_used(supabase, used_r2_keys)
    if details.get("podcast_mode") is True:
        cleanup_podcast_source(supabase, video)
    print(f"[timing] checkpoint and saving: {time.monotonic()-phase_started:.1f}s", flush=True)



def speed_up_preview(source: Path, target: Path, timeline: list[dict], speed: float) -> tuple[list[dict], float]:
    revised = []
    source_frames = 0
    frames = 0
    for entry in timeline:
        source_frames += round(float(entry["duration"]) * 30)
        end = round(source_frames / speed)
        duration = (end - frames) / 30
        revised.append({**entry, "start": round(frames / 30, 6), "duration": round(duration, 6),
                        "captions": scale_captions(entry["captions"], speed, duration)})
        frames = end
    track = picture_track(source)
    if not frames or abs(source_frames - int(track["nb_frames"])) > 1:
        raise ValueError("The saved edit points do not match the original video.")
    duration = frames / 30
    picture = target.with_suffix(".picture.mp4")
    # Keep the video transcode independent so audio filtering cannot stall the picture encoder.
    run(["ffmpeg", "-y", "-v", "error", "-xerror", "-threads", "2", "-filter_threads", "1", "-i", str(source),
         "-map", "0:v:0", "-an", "-vf", f"setpts=PTS/{speed:.8f},fps=30,tpad=stop_mode=clone:stop_duration=0.1",
         "-frames:v", str(frames), *video_encoder(), "-preset", "ultrafast", "-crf", "27",
         "-maxrate", "580k", "-bufsize", "1160k",
         *keyframe_options([item["duration"] for item in revised]), str(picture)], timeout=420)
    run(["ffmpeg", "-y", "-v", "error", "-xerror", "-filter_threads", "1", "-i", str(picture), "-i", str(source),
         "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
         "-af", f"atempo={speed:.8f},apad=whole_len={frames * 1600},atrim=end_sample={frames * 1600}",
         "-ar", "48000", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(target)], timeout=180)
    picture.unlink()
    verify_render_geometry(target, (int(track["width"]), int(track["height"])), duration)
    validate_audio(target, expected=duration)
    return revised, duration


def repair_preview_pace(client, video_id: str) -> None:
    """Speed up picture and narration together, then switch the unapproved preview."""
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", video_id, re.I):
        raise ValueError("Invalid Studio video ID")
    rows = client.table("videos").select("*").eq("id", video_id).eq("status", "completed").limit(1).execute().data or []
    if not rows:
        raise ValueError("Completed Studio video not found.")
    video = rows[0]
    details = stored_metadata(video)
    if (has_approval(details) or details.get("publish_approved_at") or details.get("publish_requested")
            or details.get("youtube_url") or details.get("youtube_id") or details.get("youtube_video_id")
            or details.get("publish_status") not in (None, "", "awaiting_review")):
        raise ValueError("Only an unapproved preview can be retimed.")
    if details.get("narration_pace_version") == 1:
        print("[pace] This preview already has the pacing fix.", flush=True)
        return
    timeline = details.get("scene_timeline")
    if not isinstance(timeline, list) or not timeline or not details.get("video_url"):
        raise ValueError("The preview has no saved edit points.")
    directory = ROOT / video_id
    directory.mkdir(parents=True, exist_ok=True)
    bucket = client.storage.from_(os.getenv("SUPABASE_VIDEO_BUCKET", "renders"))
    source = directory / "original_preview.mp4"
    if details.get("upload_master"):
        download_upload_master(client, video_id, details["upload_master"], source)
    else:
        source.write_bytes(retry_io(lambda: bucket.download(preview_filename(video)), "download original preview"))
    original_duration = ffprobe_duration(source)
    scenes, _, _ = video_details(video)
    words = sum(len(scene["narration"].split()) for scene in scenes)
    speed = min(1.18, max(1.10, MIN_NARRATION_WPM * original_duration / (words * 60)))
    adjusted = directory / "final_video.mp4"
    print(f"[pace] Retiming {original_duration:.2f}s at {speed:.3f}x.", flush=True)
    revised, duration = speed_up_preview(source, adjusted, timeline, speed)
    url, upload_master, preview_resolution = upload_mp4(client, adjusted, video_id, revised, pace_version=True)
    chapters = [{**chapter, "start": int(chapter["start"] / speed)} for chapter in details.get("youtube_chapters") or []]
    if any(right["start"] - left["start"] < 10 for left, right in zip(chapters, chapters[1:])):
        chapters = []
    save_fields(client, video, guard_preview=True, video_url=url, storage_url=url, scene_timeline=revised,
                upload_master=upload_master, preview_resolution=preview_resolution,
                youtube_chapters=chapters, actual_duration_seconds=duration, narration_pace_version=1,
                render_version="studio-v8-pace-v1", progress_note="Faster narration preview ready for review.")
    print(f"[pace] {video_id} preview ready; {speed:.3f}x, {original_duration:.2f}s to {duration:.2f}s, "
          f"{words * 60 / original_duration:.1f} to {words * 60 / duration:.1f} words per minute. Awaiting review.", flush=True)


def safe_publish_error(error: Exception) -> tuple[str, str]:
    if isinstance(error, PublishTimePassed):
        return "failed", "The scheduled time passed before upload. Choose a new release time or publish now."
    if isinstance(error, UploadOutcomeUncertain):
        return "upload_uncertain", "YouTube did not confirm the upload. Check YouTube Studio for an existing copy before retrying."
    text = str(error)
    if "invalid_youtube_credentials" in text or "invalid_client" in text or "unauthorized_client" in text:
        return "auth_required", "YouTube credentials are incomplete or invalid. Update YOUTUBE_TOKEN_JSON in GitHub Actions."
    if "invalid_grant" in text or "expired or revoked" in text:
        return "auth_required", "YouTube authorization expired or was revoked. Reconnect YouTube and update YOUTUBE_TOKEN_JSON in GitHub Actions."
    if "quotaExceeded" in text or "uploadLimitExceeded" in text:
        return "retry", "YouTube upload quota reached; the saved MP4 will be retried later."
    if any(reason in text for reason in ("insufficientPermissions", "youtubeSignupRequired", "channelRequired")):
        return "auth_required", "YouTube upload permission is missing. Reconnect with the youtube.upload scope."
    status = getattr(getattr(error, "resp", None), "status", None)
    if status in (400, 403, 404, 413):
        return "failed", f"YouTube rejected the upload (HTTP {status}). The MP4 remains available."
    return "retry", "YouTube upload temporarily unavailable (" + type(error).__name__ + "). The MP4 remains available."


def publish_saved(video: dict[str, Any], supabase, master: Path | None = None, thumbnail: Path | None = None) -> None:
    details = stored_metadata(video)
    if (not has_approval(details) or details.get("discard_requested_at") or details.get("youtube_url")
            or details.get("youtube_id") or details.get("youtube_video_id")):
        return
    directory = ROOT / str(video["id"])
    directory.mkdir(parents=True, exist_ok=True)
    version = credential_version()
    new_auth = details.get("publish_status") == "auth_required" and details.get("publish_auth_version") != version
    attempts = 1 if new_auth else int(details.get("publish_attempts") or 0) + 1
    try:
        save_fields(supabase, video, guard_snapshot=True, publish_status="uploading", publish_attempts=attempts,
                    publish_requested=False, publish_auth_version=version,
                    publish_error=None, publish_heartbeat_at=datetime.now(timezone.utc).isoformat(),
                    progress_note="MP4 ready. Preparing the YouTube upload.")
    except ValueError:
        return
    try:
        if master is None:
            master = directory / youtube_filename(str(details.get("title") or ""))
            if details.get("upload_master"):
                download_upload_master(supabase, str(video["id"]), details["upload_master"], master)
            else:
                # Legacy renders and masters small enough to use for review share this object.
                bucket = supabase.storage.from_(os.getenv("SUPABASE_VIDEO_BUCKET", "renders"))
                content = retry_io(lambda: bucket.download(preview_filename(video)), "download approved MP4")
                master.write_bytes(content)
            picture = picture_track(master)
            print(f"[youtube] approved file {picture['width']}x{picture['height']}, {master.stat().st_size:,} bytes", flush=True)
        validate_audio(master)
        last_update = 0.0
        def record_progress(percent):
            nonlocal last_update
            now = time.monotonic()
            if last_update and now - last_update < 10:
                return
            last_update = now
            try:
                save_fields(supabase, video, publish_heartbeat_at=datetime.now(timezone.utc).isoformat(),
                            progress_note=f"Uploading to YouTube · {percent}%")
            except Exception:
                # A lost progress update must never interrupt a YouTube upload.
                print("[youtube] Could not save upload progress.", flush=True)

        youtube_id, actual_visibility, publish_at = upload_youtube(details, master, on_progress=record_progress)
    except PublishScheduleError as error:
        retry_at = datetime.now(timezone.utc) + timedelta(minutes=5)
        save_fields(supabase, video, youtube_id=error.video_id, youtube_url="https://www.youtube.com/watch?v=" + error.video_id,
            publish_status="schedule_retry", publish_at=error.publish_at, published_at=datetime.now(timezone.utc).isoformat(),
            schedule_attempts=0, schedule_retry_at=retry_at.isoformat(), publish_error="Upload is private; schedule activation needs retry.",
            progress_note="Uploaded privately. Retrying the +60-minute public schedule.")
        print("[youtube] private upload saved; schedule activation will retry", flush=True)
        return
    except Exception as error:
        state, message = safe_publish_error(error)
        if state == "retry" and attempts >= 5:
            state = "failed"
            message = "Automatic upload retries were exhausted. You can retry from the saved preview."
        base_delay = 900 if "quota" in message.lower() else 60
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=min(86400, base_delay * 2 ** min(attempts, 6)))
        save_fields(supabase, video, publish_status=state, publish_error=message,
                    publish_retry_at=retry_at.isoformat() if state == "retry" else None,
                    progress_note="MP4 ready. " + message)
        print("[youtube]", message, flush=True)
        return
    # A failed database write after YouTube accepts a video must never trigger a duplicate upload.
    save_fields(supabase, video, youtube_id=youtube_id,
                youtube_url="https://www.youtube.com/watch?v=" + youtube_id,
                publish_status="uploaded", publish_at=publish_at, published_at=datetime.now(timezone.utc).isoformat(),
                promotion_status="awaiting_decision",
                thumbnail_publish_status="pending", thumbnail_publish_attempts=0, thumbnail_retry_at=None,
                publish_error=None, youtube_visibility_at_upload=actual_visibility,
                progress_note=f"MP4 ready. Private; scheduled Public for {publish_at} (upload completion + 60 minutes).")
    print("[youtube] Upload confirmed:", video["id"], "visibility:", actual_visibility or "unreported", flush=True)
    apply_uploaded_thumbnail(video, supabase, youtube_id, thumbnail)
    dispatch_jarvis_wakeup(video, youtube_id, status="uploaded")


def repair_private_schedule(video: dict[str, Any], supabase) -> None:
    """Retry schedule activation without re-uploading a video that is already private on YouTube."""
    details = stored_metadata(video)
    video_id = str(details.get("youtube_id") or video.get("youtube_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        save_fields(supabase, video, publish_status="schedule_failed", publish_error="Missing confirmed YouTube ID for private schedule repair.")
        return
    attempts = int(details.get("schedule_attempts") or 0) + 1
    try:
        youtube = build("youtube", "v3", credentials=youtube_credentials())
        publish_at = activate_private_schedule(youtube, video_id, datetime.now(timezone.utc))
        save_fields(supabase, video, publish_status="uploaded", publish_at=publish_at, schedule_attempts=attempts,
            schedule_retry_at=None, publish_error=None, progress_note=f"Private upload scheduled Public for {publish_at}.")
        apply_uploaded_thumbnail(video, supabase, video_id)
        dispatch_jarvis_wakeup(video, video_id, status="render_completed")
    except PublishScheduleError as error:
        terminal = attempts >= 2
        retry_at = None if terminal else (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        save_fields(supabase, video, publish_status="schedule_failed" if terminal else "schedule_retry",
            schedule_attempts=attempts, schedule_retry_at=retry_at,
            publish_error="Private upload remains unlisted from Public; schedule activation needs owner attention." if terminal else "Schedule update failed; retry is queued.")
        print("[youtube] private schedule activation failed; retry state saved", flush=True)


def publish_due(client, limit: int = 3) -> None:
    version = credential_version()
    if not version:
        return
    rows = client.table("videos").select("*").eq("status", "completed").order("created_at", desc=True).limit(100).execute().data or []
    rows.sort(key=lambda row: not stored_metadata(row).get("publish_requested"))
    now = datetime.now(timezone.utc)
    done = 0
    for row in rows:
        details = stored_metadata(row)
        state = details.get("publish_status")
        if state == "schedule_retry":
            due = parse_timestamp(details.get("schedule_retry_at"))
            if due is None or due <= now:
                repair_private_schedule(row, client)
            continue
        if state == "schedule_failed":
            continue
        if not publication_due(row, version, now):
            continue
        if state == "uploading":
            message = "The upload was interrupted. Check YouTube Studio for an existing copy before retrying."
            save_fields(client, row, publish_status="upload_uncertain", publish_error=message, progress_note=message)
            continue
        publish_saved(row, client)
        done += 1
        if done >= limit:
            break
    for row in [row for row in rows if thumbnail_due(row, version, now)][:limit]:
        details = stored_metadata(row)
        apply_uploaded_thumbnail(row, client, details.get("youtube_id") or details.get("youtube_video_id"))



def render_failure_progress(video):
    checkpoint = stored_metadata(video).get("render_checkpoint")
    if recovery_exists(str(video["id"])) or (isinstance(checkpoint, dict) and checkpoint.get("master")):
        return "Completed render retained; retry resumes saving"
    if checkpoint:
        return "Completed render recovery is unavailable; no new render was started"
    return "Rendering failed; open the video to retry"


def render_job(video, client) -> bool:
    """Retry transient errors in the same runner and retain its downloaded assets."""
    attempts = int(stored_metadata(video).get("render_attempts") or 0)
    while attempts < 3:
        attempts += 1
        save_fields(client, video, render_attempts=attempts)
        try:
            process(video, client)
            return True
        except BriefingResearchPending:
            save_fields(client, video, status="pending", render_attempts=attempts - 1,
                        progress_note="Waiting for the daily research job to finish; video preparation will resume automatically")
            return True
        except Exception as error:
            if video.get("status") == "completed":
                return True
            if attempts < 3 and transient(error) and not isinstance(error, NarrationUnavailable):
                # Every configured neural provider has already been attempted by
                # process(). Do not regenerate the entire voice track three times
                # during a provider-wide outage. Keep the saved job retryable.
                print(f"[retry] {video['id']}: {type(error).__name__}; retrying in this run", flush=True)
                save_fields(client, video, progress_note="Retrying completed-render save" if stored_metadata(video).get("render_checkpoint") or recovery_exists(str(video["id"])) else "Retrying a temporary render error")
                time.sleep(max(2 ** attempts, getattr(error, "retry_after", 0)))
                continue
            print(f"[failed] {video['id']}: {type(error).__name__}: {str(error)[:300]}", flush=True)
            save_fields(client, video, status="failed", error_message=str(error)[:700],
                        progress_note=render_failure_progress(video))
            return False
    save_fields(client, video, status="failed", error_message="The render exhausted its automatic retry attempts.",
                progress_note=render_failure_progress(video))
    return False


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--drain", action="store_true")
    parser.add_argument("--publish-only", action="store_true")
    parser.add_argument("--retry-narration", metavar="STUDIO_VIDEO_ID")
    parser.add_argument("--repair-pace", metavar="STUDIO_VIDEO_ID")
    parser.add_argument("--thumbnail-only", metavar="STUDIO_VIDEO_ID")
    parser.add_argument("--redesign-thumbnail", metavar="ORIGINAL_STUDIO_VIDEO_ID")
    parser.add_argument("--max-jobs", type=int, default=3)
    parser.add_argument("--max-uploads", type=int, default=8)
    args = parser.parse_args(argv)
    url = os.getenv("SUPABASE_URL") or require_env("NEXT_PUBLIC_SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or require_env("SUPABASE_KEY")
    supabase = create_client(url, key)
    ROOT.mkdir(parents=True, exist_ok=True)
    if not args.publish_only:
        # A completed or deleted production no longer needs a recovery copy.
        for backup in recovery_dir().glob("*.enc"):
            try:
                rows = supabase.table("videos").select("id,status").eq("id", backup.stem).limit(1).execute().data or []
                if not rows or rows[0].get("status") == "completed":
                    remove_recovery(backup.stem)
            except Exception:
                print("[recovery] Could not verify backup ownership; retaining encrypted copy.", flush=True)
    if args.redesign_thumbnail:
        redesign_uploaded_thumbnail(args.redesign_thumbnail, supabase)
        return
    if args.thumbnail_only:
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", args.thumbnail_only, re.I):
            parser.error("Select a valid Studio video ID")
        rows = supabase.table("videos").select("*").eq("id", args.thumbnail_only).eq("status", "completed").limit(1).execute().data or []
        details = stored_metadata(rows[0]) if rows else {}
        youtube_id = details.get("youtube_id") or details.get("youtube_video_id")
        if not has_approval(details) or details.get("publish_status") != "uploaded" or not isinstance(youtube_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id):
            parser.error("Select a Studio video with a confirmed, approved YouTube upload")
        save_fields(supabase, rows[0], thumbnail_publish_attempts=0)
        if not apply_uploaded_thumbnail(rows[0], supabase, youtube_id):
            raise SystemExit(1)
        return
    if args.repair_pace:
        repair_preview_pace(supabase, args.repair_pace)
        return
    if args.retry_narration:
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", args.retry_narration, re.I):
            parser.error("Select a valid Studio video ID")
        rows = supabase.table("videos").select("*").eq("id", args.retry_narration).limit(1).execute().data or []
        if not rows:
            parser.error("Saved production not found")
        row = rows[0]
        details = stored_metadata(row)
        if row["status"] == "completed" and details.get("video_url"):
            print("[recovery] Saved preview is already complete.", flush=True)
            return
        error_message = str(details.get("error_message") or "")
        recoverable = (error_message.startswith("Neural narration unavailable")
                       or error_message == "The saved scene timeline does not match the video duration.")
        if row["status"] != "failed" or has_approval(details) or not recoverable:
            parser.error("Select an unapproved production with a recoverable render failure")
        changed = supabase.table("videos").update({"status": "rendering"}).eq("id", row["id"]).eq("status", "failed").execute().data or []
        if not changed:
            parser.error("The render status changed")
        row = changed[0]
        save_fields(supabase, row, render_attempts=0, render_started_at=datetime.now(timezone.utc).isoformat(),
                    progress_note="Retrying narration and rendering the saved script")
        if not render_job(row, supabase):
            raise SystemExit(1)
        print("[recovery] Saved MP4 ready for review; duration:",
              stored_metadata(row).get("actual_duration_seconds"), "seconds", flush=True)
        return
    if args.publish_only:
        publish_due(supabase, max(1, min(12, args.max_uploads)))
        return
    processed, failures = 0, 0
    drain_started = time.monotonic()
    while True:
        result = supabase.table("videos").select("*").eq("status", "pending").order("created_at").limit(10).execute()
        candidates = result.data or []
        oldest = parse_timestamp(candidates[0].get("created_at")) if candidates else None
        if oldest and (datetime.now(timezone.utc) - oldest).total_seconds() < 600:
            candidates.sort(key=lambda row: not bool(stored_metadata(row).get("revision")))
        video = None
        for candidate in candidates:
            changed = supabase.table("videos").update({"status": "rendering"}).eq("id", candidate["id"]).eq("status", "pending").execute()
            if changed.data:
                video = changed.data[0]
                resume = bool(stored_metadata(video).get("render_checkpoint") or recovery_exists(str(video["id"])))
                save_fields(supabase, video, render_started_at=datetime.now(timezone.utc).isoformat(),
                            progress_note="Resuming completed render — saving only" if resume else "Starting narration and footage preparation")
                break
        if not video:
            # All production workflows share one concurrency group. A stale heartbeat
            # recovers a killed runner, rather than judging a newly-started old draft by creation time.
            stale = supabase.table("videos").select("*").eq("status", "rendering").order("created_at").limit(20).execute()
            for candidate in stale.data or []:
                data = stored_metadata(candidate)
                try:
                    started = datetime.fromisoformat(str(data.get("worker_heartbeat_at") or data.get("render_started_at") or candidate["created_at"]).replace("Z", "+00:00"))
                    if started.tzinfo is None:
                        started = started.replace(tzinfo=timezone.utc)
                    stale_after = REVISION_STALE_SECONDS if data.get("revision") else RENDER_STALE_SECONDS
                    if (datetime.now(timezone.utc) - started).total_seconds() > stale_after:
                        if int(data.get("render_attempts") or 0) >= 3:
                            save_fields(supabase, candidate, status="failed", error_message="Render interrupted repeatedly. Retry after checking the worker logs.")
                            continue
                        video = candidate
                        break
                except (KeyError, TypeError, ValueError):
                    continue
        if video:
            if not render_job(video, supabase):
                failures += 1
            processed += 1
        elif args.once or args.drain:
            break
        else:
            time.sleep(POLL_SECONDS)
        # Leave time for a second long render; never start another near the runner deadline.
        if args.once or (args.drain and (processed >= args.max_jobs or time.monotonic() - drain_started >= 65 * 60)):
            break
    if failures:
        raise SystemExit(1)  # CI must not report a failed render as green.


if __name__ == "__main__":
    main()
