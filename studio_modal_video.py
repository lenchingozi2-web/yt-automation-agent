"""AI Cinema's HTTP-only Modal Wan client.

This module deliberately contains no ML dependencies.  It is imported only by
AI Cinema code; Auto Video, Custom Video, and Podcast Studio never call it.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import requests

APP_CAP_USD = 26.50
GPU_RATE_USD_PER_SEC = 0.000553
SAFETY_MULTIPLIER = 1.25
MAX_CONCURRENT_CHUNKS = 4
MAX_RETRIES = 2
MAX_CLIPS = {"eco_480p": 5, "balanced": 5, "hd_720p": 5}
# Wan2.2-TI2V-5B-Turbo is strictly 720p-native (1280x704 landscape / 704x1280 portrait).
# Never run eco below native 720p — 480x832 causes melted rainbow/oil-paint corruption.
DIMENSIONS = {"eco_480p": (1280, 704), "balanced": (1280, 704), "hd_720p": (1280, 704)}
TIER_FRAMES = {"eco_480p": 97, "balanced": 121, "hd_720p": 121}
TIER_GPU_SECONDS = {"eco_480p": 31.0, "balanced": 37.7, "hd_720p": 37.7}
FPS = 24
FRAMES = 121
AI_BEAT_SOURCES = frozenset({"ai_t2v", "ai_i2v_chain"})
_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


class ModalVideoError(RuntimeError):
    pass


class ModalBudgetCapReached(ModalVideoError):
    pass


@dataclass(frozen=True)
class Beat:
    beat_index: int
    source: str
    prompt: str
    duration_sec: float = 5.0
    scene_number: int = 1


def _sanitize_error_detail(raw: str, limit: int = 300) -> str:
    cleaned = _HTML_TAG_RE.sub(" ", str(raw or ""))
    cleaned = _URL_QUERY_RE.sub(r"\1?<redacted>", cleaned)
    cleaned = _BEARER_RE.sub("Bearer <redacted>", cleaned)
    token = os.getenv("LENXIQ_MODAL_AUTH_TOKEN", "").strip()
    if token:
        cleaned = cleaned.replace(token, "<redacted>")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def _extract_upstream_error(response: Any) -> str:
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        stage = str(payload.get("stage") or "").strip()
        detail = payload.get("error") or payload.get("detail") or payload.get("message")
        if isinstance(detail, dict):
            stage = stage or str(detail.get("stage") or "").strip()
            detail = detail.get("error") or detail.get("detail") or detail.get("message")
        if detail:
            prefix = f"[{stage}] " if stage else ""
            return _sanitize_error_detail(prefix + str(detail))
    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return _sanitize_error_detail(text)
    reason = getattr(response, "reason", None)
    if isinstance(reason, str) and reason.strip():
        return _sanitize_error_detail(reason)
    return "No upstream error detail returned."


def _normalize_endpoint(endpoint: str) -> str:
    normalized = endpoint.strip().rstrip("/")
    for suffix in ("/submit", "/status"):
        if normalized.endswith(suffix):
            normalized = normalized[:-len(suffix)].rstrip("/")
    return normalized


def filter_ai_beats(beats: Iterable[Beat | dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """Return (0-based beat slot, beat dict) pairs for Modal-rendered AI beats only."""
    selected: list[tuple[int, dict[str, Any]]] = []
    for slot, beat in enumerate(beats):
        item = beat if isinstance(beat, dict) else beat.__dict__.copy()
        source = item.get("source")
        if source is None or source == "" or source in AI_BEAT_SOURCES:
            selected.append((slot, item))
    return selected


def normalize_quality(quality: str) -> str:
    q = str(quality or "").strip().lower()
    if q in ("hd_720p", "cinema", "cinema_720p"):
        return "hd_720p"
    if q in ("balanced", "balanced_720p"):
        return "balanced"
    if q in ("eco_480p", "eco", "eco_720p"):
        return "eco_480p"
    raise ValueError("quality must be eco_480p, balanced, or hd_720p")


def chunk_beats(beats: Iterable[Beat | dict[str, Any]], quality: str) -> list[list[dict[str, Any]]]:
    """Split beats while keeping each t2v seed and following i2v chain together."""
    quality = normalize_quality(quality)
    items = [b if isinstance(b, dict) else b.__dict__.copy() for b in beats]
    groups: list[list[dict[str, Any]]] = []
    index = 0
    limit = MAX_CLIPS[quality]
    while index < len(items):
        item = items[index]
        if not isinstance(item.get("beat_index"), int):
            raise ValueError("beat_index must be an integer")
        group = [item]
        index += 1
        if item.get("source") in ("ai_t2v", "ai_i2v_chain"):
            while index < len(items) and items[index].get("source") == "ai_i2v_chain":
                if not isinstance(items[index].get("beat_index"), int):
                    raise ValueError("beat_index must be an integer")
                group.append(items[index])
                index += 1
        if len(group) > limit:
            raise ValueError("ai_i2v_chain group exceeds the quality chunk limit")
        groups.append(group)
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for group in groups:
        if current and len(current) + len(group) > limit:
            chunks.append(current)
            current = []
        current.extend(group)
    if current:
        chunks.append(current)
    return chunks


def _dimensions(quality: str, portrait: bool = False) -> tuple[int, int]:
    width, height = DIMENSIONS[normalize_quality(quality)]
    return (height, width) if portrait else (width, height)


def _frames_for(quality: str) -> int:
    return TIER_FRAMES[normalize_quality(quality)]


def _safe_id(value: str) -> str:
    if not value or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in value):
        raise ValueError("Invalid Modal beat id")
    return value


ANTI_HAZE_NEGATIVE_PROMPT = (
    "blurry, hazy, melted, psychedelic, rainbow glitch, oil painting, distorted, "
    "distant tiny figures, faceless, deformed face, extra limbs, low quality, oversaturated, "
    "morphing blobs, cartoon, text, watermark, compression artifacts, foggy, misty, muddy, "
    "washed out, black bar, horizontal stripe, overlay box, subtitle, legible text"
)
_SHOT_PROFILES = (
    (
        "Wide establishing shot (35mm lens), slow steady dolly-in with level horizon and deep sharp focus",
        "clear architectural and environmental scale with crisp foreground-to-background separation",
    ),
    (
        "Medium shot (50mm lens), smooth restrained lateral tracking glide on a stabilized gimbal",
        "waist-up framing keeping human subjects large, well-lit, and clearly readable in purposeful physical motion",
    ),
    (
        "Medium close-up (65mm lens), subtle controlled push-in with razor-sharp focus on the subject's eyes and expression",
        "chest-up portrait framing with clean directional key light on the face, visible eyes, natural human expression, and rich skin texture",
    ),
    (
        "Tight expressive close-up (85mm lens), gentle controlled arc highlighting intricate tactile detail",
        "close-up of face, eyes, hands, or physical mechanism filling the frame cleanly with zero tiny distant figures",
    ),
)
_TRANSIENT_STATUS_CODES = frozenset({408, 429, 502, 503, 504})
MAX_HTTP_RETRIES = 3


def build_cinema_beat_prompt(
    spoken: str,
    style_bible: str,
    *,
    title: str = "",
    include_presenter: bool = False,
    is_cta: bool = False,
    beat_offset: int = 0,
    talking_closeup: bool = False,
) -> str:
    """Build a crisp, Style-Bible-consistent, anti-haze Wan2.2 positive prompt with shot variety."""
    clean_bible = re.sub(r"\s+", " ", str(style_bible or "")).strip()[:650]
    if not clean_bible:
        clean_bible = (
            "Documentary realism: crisp motivated lighting, deep clean blacks, high-clarity cinematic color grade, "
            "grounded human detail, coherent environment continuity."
        )
    subject_title = re.sub(r"\s+", " ", str(title or "")).strip()[:120] or "the story world"
    if is_cta:
        presenter = (
            "The consistent documentary presenter stands calmly in the story environment in a crisp medium shot, offering a warm, "
            "understated closing gesture toward the lens while natural ambient motion continues."
            if include_presenter
            else f"A crisp, radiant closing medium-to-wide cinematic tableau anchored to {subject_title}, with clear "
            "architectural and human-scale detail, gentle natural environmental movement, and no studio host speaking to camera."
        )
        return (
            "Camera move: a smooth, graceful slow pull-back dolly shot (35mm lens) with rock-steady horizon and crisp optical depth of field. "
            f"Subject & action: {presenter} "
            f"Setting: a clean, uncluttered, sharply defined closing environment directly continuing the visual world of {subject_title}, with crystal-clear air and zero fog or smoke. "
            "Lighting: crisp warm golden-hour key and rim light balanced with clean motivated fill, deep clean blacks, high micro-contrast, and consistent color grade. "
            f"Style: {clean_bible} Ultra-sharp 24fps cinema look, crisp optical focus, fluid realistic motion, clean frame with no legible text, buttons, watermarks, or signage."
        )[:2200]

    clean_spoken = re.sub(r"\[\s*TALK\s*\]", " ", str(spoken or ""), flags=re.IGNORECASE)
    clean_spoken = re.sub(r"https?://\S+", "", clean_spoken)
    clean_spoken = re.sub(r"\s+", " ", clean_spoken).strip()[:260] or subject_title
    if talking_closeup:
        return (
            "Camera move: steady locked-off medium close-up (65mm lens) with gentle breathing room and razor-sharp optical focus on the speaker's face. "
            f"Subject & action: a single front-facing speaker centered in chest-up portrait framing addressing the camera calmly while illustrating {clean_spoken}, with full frontal face unobstructed, clear eyes, natural subtle head poise, and steady posture suitable for crisp lip-sync. "
            f"Setting: a clean, uncluttered, credible environment consistent with {subject_title}, softly separated in depth behind the speaker, with crystal-clear air and zero fog or smoke. "
            "Lighting: clean directional key light illuminating the frontal face evenly, crisp catchlights in the eyes, deep clean blacks, and cohesive color palette. "
            f"Style: {clean_bible} Ultra-sharp 24fps cinematic documentary portrait, razor-sharp facial clarity, coherent anatomy, clean frame with no legible text, overlays, or signage."
        )[:2200]
    # Literal visual fidelity: stay inside microscopic/cellular worlds when narrating biology.
    if re.search(r"\b(?:bloodstream|neutrophil|white blood cell|red blood cell|bacteria|dna|nucleus|netosis|enzyme|macrophage|platelet|cell|virus|pathogen)\b", clean_spoken + " " + subject_title, re.I):
        return (
            "Camera move: smooth slow macro 100mm 3D cinema dolly gliding steadily through the microscopic environment with shallow depth of field. "
            f"Subject & action: photorealistic 3D medical visualization literally depicting {clean_spoken}, with crisp translucent cellular membranes, sharp red blood cells, finely resolved fibrous strands, and physically grounded fluid motion (no human lab coats or microscopes). "
            f"Setting: deep dark crimson anatomical interior matching {subject_title}, with volumetric depth and zero murky haze. "
            "Lighting: dramatic volumetric rim lighting, luminous translucent cellular glow, deep obsidian shadows, and crisp micro-contrast. "
            f"Style: {clean_bible} Photorealistic 24fps medical cinema, razor-sharp optical focus, clean fine textures, smooth natural motion, no legible text, watermarks, or stock lab clichés."
        )[:2200]
    presenter_cue = "A composed presenter may appear naturally in frame; " if include_presenter else ""
    move, framing_cue = _SHOT_PROFILES[abs(int(beat_offset)) % len(_SHOT_PROFILES)]
    return (
        f"Camera move: {move}. "
        f"Subject & action: {presenter_cue}literally depict {clean_spoken} using {framing_cue}, with lifelike natural physical motion, realistic skin texture and eyes when people belong in the scene, and no stock lab clichés. "
        f"Setting: a credible, richly detailed, uncluttered environment matching the exact spoken beat in {subject_title}, with crystal-clear air and zero fog, smoke, or haze. "
        "Lighting: crisp motivated practical and volumetric key lighting, deep clean blacks, high 35mm cinema contrast, and cohesive color palette. "
        f"Style: {clean_bible} Ultra-sharp 35mm 24fps cinema, razor-sharp optical focus, crisp surface textures, coherent anatomy, smooth continuous movement, clean frame with no legible text, overlays, or signage."
    )[:2200]


def build_modal_job(
    video_id: str,
    scene_number: int,
    item: dict[str, Any],
    quality: str,
    *,
    portrait: bool = False,
    r2_put_url: str,
) -> dict[str, Any]:
    """Construct one Modal /submit job matching modal_worker/wan_engine.py."""
    index = int(item["beat_index"])
    prompt = str(item.get("prompt") or "").strip()[:4000]
    if not prompt:
        raise ModalVideoError(f"AI beat {index} in scene {scene_number} is missing a prompt.")
    width, height = _dimensions(quality, portrait)
    frames = _frames_for(quality)
    mode = "i2v" if item.get("source") == "ai_i2v_chain" else "t2v"
    negative_prompt = str(item.get("negative_prompt") or ANTI_HAZE_NEGATIVE_PROMPT).strip()[:1200]
    return {
        "beat_id": f"{_safe_id(video_id)}-{int(scene_number)}-{index}",
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "mode": mode,
        "width": width,
        "height": height,
        "frames": frames,
        "fps": FPS,
        "r2_put_url": r2_put_url,
        "r2_put_headers": {"Content-Type": "video/mp4"},
        "seed": index,
    }


def build_modal_submit_payload(
    video_id: str,
    scene_number: int,
    chunk: list[dict[str, Any]],
    quality: str,
    *,
    portrait: bool = False,
    presign_put: Callable[[dict[str, Any]], str],
) -> dict[str, list[dict[str, Any]]]:
    """Construct the exact JSON payload sent to Modal POST /submit."""
    return {
        "jobs": [
            build_modal_job(
                video_id,
                scene_number,
                item,
                quality,
                portrait=portrait,
                r2_put_url=presign_put(item),
            )
            for item in chunk
        ]
    }


def validate_clip(path: Path, expected: tuple[int, int], *, ffprobe: Callable[..., Any] = subprocess.run) -> bool:
    """Validate a staging MP4 without trusting its name or object metadata."""
    try:
        result = ffprobe(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True)
        payload = json.loads(result.stdout)
        video = next(s for s in payload.get("streams", []) if s.get("codec_type") == "video")
        duration = float(payload.get("format", {}).get("duration") or video.get("duration") or 0)
        frames = int(video.get("nb_frames") or 0)
        return (int(video.get("width")) == expected[0] and int(video.get("height")) == expected[1]
                and duration > 0 and frames > 0)
    except (Exception,):
        return False


class ModalHttpClient:
    def __init__(self, endpoint: str | None = None, token: str | None = None, *, session: Any = requests, retry_backoff: float = 1.5):
        self.endpoint = _normalize_endpoint(endpoint or os.getenv("MODAL_ENDPOINT_URL", ""))
        self.token = (token or os.getenv("LENXIQ_MODAL_AUTH_TOKEN", "")).strip()
        self.session = session
        self.retry_backoff = max(0.0, float(retry_backoff))
        if not self.endpoint or not self.token:
            raise ModalVideoError("Modal HTTP configuration is missing")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}

    def _check_response(self, response: Any, route: str) -> None:
        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and status_code >= 400:
            detail = _extract_upstream_error(response)
            raise ModalVideoError(f"AI Cinema Modal /{route} returned HTTP {status_code}: {detail}")
        try:
            response.raise_for_status()
        except Exception as error:
            upstream = getattr(error, "response", None) or response
            code = getattr(upstream, "status_code", None)
            detail = _extract_upstream_error(upstream)
            if isinstance(code, int):
                raise ModalVideoError(f"AI Cinema Modal /{route} returned HTTP {code}: {detail}") from error
            raise ModalVideoError(f"AI Cinema Modal /{route} failed: {_sanitize_error_detail(str(error))}") from error

    def _request_with_retry(self, route: str, call: Callable[[], Any]) -> Any:
        for attempt in range(MAX_HTTP_RETRIES):
            try:
                response = call()
                status_code = getattr(response, "status_code", None)
                if isinstance(status_code, int) and status_code in _TRANSIENT_STATUS_CODES and attempt + 1 < MAX_HTTP_RETRIES:
                    if self.retry_backoff > 0:
                        time.sleep(self.retry_backoff * (2 ** attempt))
                    continue
                self._check_response(response, route)
                return response
            except ModalVideoError:
                raise
            except (requests.RequestException, TimeoutError, ConnectionError, OSError) as error:
                if attempt + 1 >= MAX_HTTP_RETRIES:
                    raise ModalVideoError(f"AI Cinema Modal /{route} failed after retries: {_sanitize_error_detail(str(error))}") from error
                if self.retry_backoff > 0:
                    time.sleep(self.retry_backoff * (2 ** attempt))
        raise ModalVideoError(f"AI Cinema Modal /{route} failed.")

    def submit(self, jobs: list[dict[str, Any]]) -> str:
        response = self._request_with_retry(
            "submit",
            lambda: self.session.post(self.endpoint + "/submit", headers=self._headers(), json={"jobs": jobs}, timeout=30),
        )
        call_id = response.json().get("call_id")
        if not isinstance(call_id, str) or not call_id.startswith("fc-"):
            raise ModalVideoError("Modal returned an invalid call id")
        return call_id

    def status(self, call_id: str) -> list[dict[str, Any]]:
        response = self._request_with_retry(
            "status",
            lambda: self.session.get(self.endpoint + "/status", headers=self._headers(), params={"call_id": call_id}, timeout=30),
        )
        body = response.json()
        state = body.get("status")
        if state == "running":
            raise TimeoutError("Modal render is still running")
        if state != "completed":
            stage = str(body.get("stage") or "").strip()
            detail = _sanitize_error_detail(str(body.get("error") or body.get("detail") or "Unknown Modal failure"))
            prefix = f"[{stage}] " if stage else ""
            raise ModalVideoError(f"Modal render failed: {prefix}{detail}")
        return body.get("results") if isinstance(body.get("results"), list) else []


def _r2_client():
    import boto3
    from botocore.config import Config

    account = os.getenv("CLOUDFLARE_R2_ACCOUNT_ID", "")
    access = os.getenv("CLOUDFLARE_R2_ACCESS_KEY_ID", "")
    secret = os.getenv("CLOUDFLARE_R2_SECRET_ACCESS_KEY", "")
    bucket = os.getenv("CLOUDFLARE_R2_BUCKET_NAME", "")
    if not all((account, access, secret, bucket)):
        raise ModalVideoError("R2 configuration is missing")
    try:
        config = Config(
            signature_version="s3v4",
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )
    except TypeError:
        config = Config(signature_version="s3v4")
    return boto3.client("s3", region_name="auto", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                        aws_access_key_id=access, aws_secret_access_key=secret, config=config), bucket


def staging_key(video_id: str, scene_number: int, beat_index: int) -> str:
    return f"renders/ai-tmp/{_safe_id(video_id)}/s{int(scene_number):03d}_b{int(beat_index):02d}.mp4"


def purge_staging(video_id: str, *, s3: Any = None, bucket: str | None = None) -> int:
    if s3 is None:
        s3, bucket = _r2_client()
    if not bucket:
        raise ModalVideoError("R2 bucket is missing")
    prefix = f"renders/ai-tmp/{_safe_id(video_id)}/"
    deleted = 0
    token = None
    while True:
        args = {"Bucket": bucket, "Prefix": prefix}
        if token:
            args["ContinuationToken"] = token
        page = s3.list_objects_v2(**args)
        keys = [{"Key": x["Key"]} for x in page.get("Contents", []) if x.get("Key")]
        if keys:
            s3.delete_objects(Bucket=bucket, Delete={"Objects": keys})
            deleted += len(keys)
        if not page.get("IsTruncated"):
            return deleted
        token = page.get("NextContinuationToken")


def download_staged(key: str, target: Path, *, s3: Any = None, bucket: str | None = None) -> Path:
    """Download one private AI staging object after validating its key."""
    if not key.startswith("renders/ai-tmp/") or ".." in key.split("/") or "//" in key:
        raise ValueError("Invalid AI staging key")
    if s3 is None:
        s3, bucket = _r2_client()
    if not bucket:
        raise ModalVideoError("R2 bucket is missing")
    target.parent.mkdir(parents=True, exist_ok=True)
    s3.download_file(bucket, key, str(target))
    return target


def _monthly_total(client: Any, month_key: str) -> float:
    rows = client.table("modal_usage_ledger").select("estimated_usd,actual_usd,status").eq("month_key", month_key).limit(5000).execute().data or []
    return sum(float(row.get("actual_usd") if row.get("actual_usd") is not None else row.get("estimated_usd") or 0) for row in rows)


def _reconcile(client: Any, reservation_id: str | None, gpu_seconds: float, actual_usd: float, status: str = "completed") -> None:
    if not reservation_id:
        return
    client.table("modal_usage_ledger").update({"gpu_seconds": round(gpu_seconds, 3), "actual_usd": round(actual_usd, 4), "status": status,
                                                 "updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", reservation_id).limit(1).execute()


def _reserve(client: Any, video_id: str, scene_number: int, beat_index: int, quality: str) -> str | None:
    if client is None:
        return None
    seconds = TIER_GPU_SECONDS[normalize_quality(quality)]
    request_id = f"stage3:{video_id}:{scene_number}:{beat_index}"
    result = client.rpc("reserve_modal_usage", {
        "p_month_key": datetime.now(timezone.utc).strftime("%Y-%m"), "p_request_id": request_id,
        "p_video_id": video_id, "p_gpu_type": "L40S", "p_gpu_seconds": seconds,
        "p_estimated_usd": seconds * GPU_RATE_USD_PER_SEC * SAFETY_MULTIPLIER, "p_hard_cap_usd": APP_CAP_USD,
    }).execute()
    row = (result.data or [{}])[0]
    if row.get("allowed") is not True:
        raise ModalBudgetCapReached("Modal AI budget cap reached")
    return row.get("reservation_id")


def render_ai_beats(video_id: str, beats: Iterable[Beat | dict[str, Any]], quality: str, *, scene_number: int = 1,
                    portrait: bool = False, modal: ModalHttpClient | None = None, db: Any = None,
                    s3: Any = None, bucket: str | None = None, ffprobe: Callable[..., Any] = subprocess.run,
                    poll_seconds: float = 2.0, max_poll_seconds: float = 900.0) -> dict[int, str]:
    """Render beats into R2 and return beat_index -> staging key.

    Existing validated objects are resumed without a billable dispatch. The
    function never deletes staging on failure; callers purge only after both
    final master and review uploads validate.
    """
    quality = normalize_quality(quality)
    if s3 is None:
        s3, bucket = _r2_client()
    if not bucket:
        raise ModalVideoError("R2 bucket is missing")
    modal = modal or ModalHttpClient()
    items = [b if isinstance(b, dict) else b.__dict__.copy() for b in beats]
    expected = _dimensions(quality, portrait)
    ready: dict[int, str] = {}
    pending: list[dict[str, Any]] = []
    for item in items:
        index = int(item["beat_index"])
        key = staging_key(video_id, scene_number, index)
        path = Path(os.getenv("STUDIO_OUTPUT_DIR", ".")) / ".modal-probe" / (key.replace("/", "_") )
        try:
            s3.head_object(Bucket=bucket, Key=key)
            # Download only for validation; this is deliberately outside the GPU path.
            path.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, key, str(path))
            if validate_clip(path, expected, ffprobe=ffprobe):
                ready[index] = key
                path.unlink(missing_ok=True)
                continue
        except Exception:
            pass
        path.unlink(missing_ok=True)
        pending.append({**item, "_key": key})
    if not pending:
        return ready
    chunks = chunk_beats(pending, quality)
    max_containers = min(max(1, len(chunks)), MAX_CONCURRENT_CHUNKS)

    def dispatch(chunk: list[dict[str, Any]]) -> list[dict[str, Any]]:
        payload = build_modal_submit_payload(
            video_id,
            scene_number,
            chunk,
            quality,
            portrait=portrait,
            presign_put=lambda item: s3.generate_presigned_url(
                "put_object",
                Params={"Bucket": bucket, "Key": item["_key"], "ContentType": "video/mp4"},
                ExpiresIn=900,
            ),
        )
        call_id = modal.submit(payload["jobs"])
        deadline = time.monotonic() + max_poll_seconds
        while True:
            try:
                return modal.status(call_id)
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise ModalVideoError("Modal render timed out")
                time.sleep(poll_seconds)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_containers) as pool:
        for start in range(0, len(chunks), max_containers):
            batch = chunks[start:start + max_containers]
            if db is not None and _monthly_total(db, datetime.now(timezone.utc).strftime("%Y-%m")) >= APP_CAP_USD:
                raise ModalBudgetCapReached("Modal AI budget cap reached")
            reservations: dict[int, str | None] = {}
            for chunk in batch:
                for item in chunk:
                    reservations[int(item["beat_index"])] = _reserve(db, video_id, scene_number, int(item["beat_index"]), quality)
            futures = [pool.submit(dispatch, chunk) for chunk in batch]
            for chunk, future in zip(batch, futures):
                results = future.result()
                by_id = {str(result.get("beat_id")): result for result in results}
                for item in chunk:
                    beat_id = f"{video_id}-{scene_number}-{int(item['beat_index'])}"
                    result = by_id.get(beat_id, {})
                    for _attempt in range(MAX_RETRIES):
                        if result.get("status") == "uploaded":
                            break
                        retry_results = dispatch([item])
                        result = next((entry for entry in retry_results if entry.get("beat_id") == beat_id), {})
                    if result.get("status") != "uploaded":
                        detail = _sanitize_error_detail(str(result.get("error") or result.get("status") or "unknown beat error"))
                        raise ModalVideoError(f"Modal beat {beat_id} failed: {detail}")
                    print(
                        f"[ai-cinema] beat={beat_id} tier={quality} mode={result.get('mode_used', item.get('source'))} "
                        f"dims={result.get('width', expected[0])}x{result.get('height', expected[1])} "
                        f"frames={result.get('frames', _frames_for(quality))} fps={result.get('fps', FPS)} "
                        f"shift={result.get('flow_shift', 5.0)} steps={result.get('num_inference_steps', 4)} "
                        f"cfg={result.get('guidance_scale', 1.0)} vae_tiling={result.get('vae_tiling', False)} "
                        f"gpu_s={float(result.get('gpu_seconds') or 0):.2f} vram={float(result.get('peak_vram_gb') or 0):.2f}GB "
                        f"ckpt={result.get('checkpoint_id', 'yetter-ai/Wan2.2-TI2V-5B-Turbo-Diffusers')}",
                        flush=True,
                    )
                    key = str(item["_key"])
                    ready[int(item["beat_index"])] = key
                    if db is not None:
                        try:
                            _reconcile(db, reservations.get(int(item["beat_index"])), float(result.get("gpu_seconds") or 0), float(result.get("gpu_seconds") or 0) * GPU_RATE_USD_PER_SEC)
                        except Exception:
                            pass
            if db is not None and _monthly_total(db, datetime.now(timezone.utc).strftime("%Y-%m")) >= APP_CAP_USD:
                raise ModalBudgetCapReached("Modal AI budget cap reached")
    return ready
