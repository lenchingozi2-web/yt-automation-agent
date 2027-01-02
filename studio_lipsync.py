"""Budget-safe HTTP client, content-hash cache, selective turn router, and fallback
orchestrator for LenxiQ Studio's MuseTalk v1.5 Modal lip-sync worker.

Shared by Podcast Studio (selective active-speaker turns) and AI Cinema
(opt-in talking close-up beats). Contains zero ML dependencies.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

import requests

APP_CAP_USD = 26.50
SAFETY_MULTIPLIER = 1.25
MUSETALK_GPU_TYPE = "L4"
MUSETALK_GPU_RATES_USD_PER_SEC: dict[str, float] = {
    "L4": 0.000222,
    "T4": 0.000164,
    "A10G": 0.000306,
    "L40S": 0.000553,
}
MUSETALK_GPU_RATE_USD_PER_SEC = MUSETALK_GPU_RATES_USD_PER_SEC["L4"]
MUSETALK_GPU_SEC_PER_AUDIO_SEC = 0.75
MUSETALK_COLD_START_SECONDS = 18.0
DEFAULT_LIPSYNC_FPS = 25
MIN_LIPSYNC_WINDOW_SEC = 0.25
MIN_SPEECH_RMS = 0.002
# Small batches: one timed-out mega-batch previously discarded every turn (21/21 fallback, $0).
# 4 clips/call: moving-video MuseTalk sources (per-frame VAE encodes) are far
# heavier than the old static-image turns, so an 8-clip call could exceed the
# Modal execution timeout and lose every clip in it. Two calls run concurrently.
MAX_BATCH_SIZE = 4
MAX_HTTP_RETRIES = 3
MAX_TURN_RETRIES = 2
TRANSIENT_STATUS_CODES = frozenset({408, 429, 502, 503, 504})

_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


class LipsyncError(RuntimeError):
    pass


class LipsyncBudgetCapReached(LipsyncError):
    pass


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


def _normalize_lipsync_endpoint(endpoint: str) -> str:
    normalized = str(endpoint or "").strip().rstrip("/")
    for suffix in ("/lipsync/submit", "/lipsync/status", "/ditto/submit", "/ditto/status", "/submit", "/status"):
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)].rstrip("/")
    return normalized


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip()).strip("_")
    if not cleaned:
        raise ValueError("Invalid lip-sync identifier")
    return cleaned[:120]


def estimate_lipsync_cost(
    speaking_seconds: float,
    *,
    gpu_type: str = MUSETALK_GPU_TYPE,
    include_cold_start: bool = True,
) -> dict[str, Any]:
    """Estimate MuseTalk v1.5 GPU seconds and USD spend for active speaking time."""
    secs = max(0.0, float(speaking_seconds))
    gpu = str(gpu_type or MUSETALK_GPU_TYPE).upper()
    rate = MUSETALK_GPU_RATES_USD_PER_SEC.get(gpu, MUSETALK_GPU_RATE_USD_PER_SEC)
    if secs <= 0:
        return {
            "speaking_seconds": 0.0,
            "gpu_type": gpu,
            "gpu_seconds": 0.0,
            "estimated_usd": 0.0,
            "reserved_usd": 0.0,
            "per_speaking_minute_usd": round(60.0 * MUSETALK_GPU_SEC_PER_AUDIO_SEC * rate, 4),
        }
    cold = MUSETALK_COLD_START_SECONDS if include_cold_start else 0.0
    gpu_seconds = round(secs * MUSETALK_GPU_SEC_PER_AUDIO_SEC + cold, 3)
    estimated_usd = round(gpu_seconds * rate, 4)
    reserved_usd = round(estimated_usd * SAFETY_MULTIPLIER, 4)
    return {
        "speaking_seconds": round(secs, 3),
        "gpu_type": gpu,
        "gpu_seconds": gpu_seconds,
        "estimated_usd": estimated_usd,
        "reserved_usd": reserved_usd,
        "per_speaking_minute_usd": round(60.0 * MUSETALK_GPU_SEC_PER_AUDIO_SEC * rate, 4),
    }


def compute_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(131072), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_lipsync_cache_key(
    visual_path: Path,
    audio_path: Path,
    *,
    fps: int = DEFAULT_LIPSYNC_FPS,
    bbox_shift: int = 0,
    engine: str = "musetalk",
    motion_preset: str = "speaking",
) -> str:
    """Deterministic cache key from (host_visual_hash, audio_turn_hash, fps, bbox_shift, engine, preset)."""
    v_hash = compute_file_sha256(visual_path)[:16]
    a_hash = compute_file_sha256(audio_path)[:16]
    base = f"{v_hash}_{a_hash}_fps{int(fps)}_b{int(bbox_shift)}"
    eng = str(engine or "musetalk").strip().lower()
    preset = str(motion_preset or "speaking").strip().lower()
    if eng == "musetalk" and preset == "speaking":
        return base
    return f"{base}_{eng}_{preset}"


def generate_ambient_idle_wav(output_wav: Path, *, duration_sec: float = 6.0, rate: int = 16000) -> Path:
    """Generate a deterministic near-silent ambient room-tone WAV for calm Ditto idle listener clips."""
    import wave as _wave
    import numpy as np

    n = max(1600, int(round(float(duration_sec) * int(rate))))
    rng = np.random.default_rng(20270102)
    # Ultra-low -68 dBFS floor so HuBERT produces calm resting posture + natural blinks (no speech mouthing)
    noise = rng.normal(0.0, 0.00035, size=n).astype(np.float32)
    pcm = (np.clip(noise, -0.01, 0.01) * 32767.0).astype("<i2")
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with _wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(rate))
        wf.writeframes(pcm.tobytes())
    return output_wav


def validate_lipsync_clip(
    path: Path,
    *,
    min_duration_sec: float = 0.1,
    ffprobe: Callable[..., Any] = subprocess.run,
) -> bool:
    """Verify a cached or downloaded lip-synced MP4 is readable and has frames."""
    if not path.is_file() or path.stat().st_size < 256:
        return False
    try:
        result = ffprobe(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(result.stdout)
        video = next(s for s in payload.get("streams", []) if s.get("codec_type") == "video")
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        duration = float(payload.get("format", {}).get("duration") or video.get("duration") or 0.0)
        frames = int(video.get("nb_frames") or 0)
        return width >= 32 and height >= 32 and duration >= min_duration_sec and (frames > 0 or duration > 0)
    except Exception:
        return False


def _speaker_visible_on_camera(camera: str, speaker: str) -> bool:
    cam = str(camera or "wide").strip().lower()
    spk = "host_b" if speaker == "host_b" else "host_a"
    if cam == "cutaway":
        return False
    if cam == "wide":
        return True
    if spk == "host_a":
        return cam.startswith("host_a")
    return cam.startswith("host_b")


def select_podcast_lipsync_windows(
    turns_timeline: dict[str, Any] | None,
    director_segments: Sequence[dict[str, Any]] | None,
    cutaways: Sequence[dict[str, Any]] | None = None,
    *,
    min_window_sec: float = MIN_LIPSYNC_WINDOW_SEC,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Select ONLY active speaking sub-windows where the speaking host's face is visible.

    Explicitly skips:
    - Silence gaps between turns (never present in turns_timeline['turns'])
    - Turns with missing audio, zero/near-zero RMS, or duration < min_window_sec
    - Pure non-host 'cutaway' camera segments without a host PiP
    - Listening/reaction idle segments showing only the opposite host
    """
    selected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    if not turns_timeline or not isinstance(turns_timeline.get("turns"), list):
        return selected, skipped

    segments = list(director_segments or [])
    cut_list = list(cutaways or [])

    for turn in turns_timeline["turns"]:
        if not isinstance(turn, dict):
            continue
        turn_index = int(turn.get("index") or 0)
        speaker = "host_b" if turn.get("speaker") == "host_b" else "host_a"
        t_start = float(turn.get("start_ms", 0)) / 1000.0
        t_end = float(turn.get("end_ms", 0)) / 1000.0
        t_dur = t_end - t_start
        audio_raw = turn.get("audio_file")
        rms_mean = float(turn.get("rms_mean", 1.0))

        if not audio_raw or not Path(str(audio_raw)).is_file():
            skipped.append({"turn_index": turn_index, "speaker": speaker, "start": t_start, "end": t_end, "reason": "missing_audio"})
            continue
        if t_dur < min_window_sec or rms_mean < MIN_SPEECH_RMS:
            skipped.append({"turn_index": turn_index, "speaker": speaker, "start": t_start, "end": t_end, "reason": "silence_or_short"})
            continue

        # Check if a detail_pip cutaway covers this turn (speaking host is visible inside PiP bubble).
        pip_cut = next(
            (
                c
                for c in cut_list
                if str(c.get("display_mode") or "") == "detail_pip"
                and float(c.get("start", 0.0)) < t_end
                and float(c.get("end", 0.0)) > t_start
            ),
            None,
        )

        # Intersect speaking turn with directed camera segments so listener-reaction
        # cutaways and off-camera segments never burn lip-sync GPU credits.
        overlaps: list[dict[str, Any]] = []
        for seg in segments:
            s_start = max(t_start, float(seg.get("start", 0.0)))
            s_end = min(t_end, float(seg.get("end", 0.0)))
            if s_end - s_start < min_window_sec:
                continue
            overlaps.append({"start": s_start, "end": s_end, "camera": str(seg.get("camera") or "wide")})

        if not overlaps:
            overlaps = [{"start": t_start, "end": t_end, "camera": f"{speaker}_med"}]

        for sub_idx, seg in enumerate(overlaps, start=1):
            s_start = seg["start"]
            s_end = seg["end"]
            cam = seg["camera"]
            in_pip = (
                pip_cut is not None
                and s_start >= float(pip_cut.get("start", 0.0)) - 0.05
                and s_end <= float(pip_cut.get("end", 0.0)) + 0.05
            )
            if in_pip:
                selected.append({
                    "window_id": f"t{turn_index:03d}_s{sub_idx:02d}_{speaker}_pip",
                    "turn_index": turn_index,
                    "speaker": speaker,
                    "placement": "detail_pip",
                    "camera": cam,
                    "start": round(s_start, 6),
                    "end": round(s_end, 6),
                    "duration_sec": round(s_end - s_start, 6),
                    "audio_file": str(audio_raw),
                    "audio_offset_sec": round(max(0.0, s_start - t_start), 6),
                    "cutaway_index": cut_list.index(pip_cut),
                })
                continue

            if not _speaker_visible_on_camera(cam, speaker):
                reason = "off_camera_cutaway" if cam == "cutaway" else "listener_reaction"
                skipped.append({
                    "turn_index": turn_index,
                    "speaker": speaker,
                    "camera": cam,
                    "start": round(s_start, 6),
                    "end": round(s_end, 6),
                    "reason": reason,
                })
                continue

            selected.append({
                "window_id": f"t{turn_index:03d}_s{sub_idx:02d}_{speaker}_{cam}",
                "turn_index": turn_index,
                "speaker": speaker,
                "placement": "plate",
                "camera": cam,
                "start": round(s_start, 6),
                "end": round(s_end, 6),
                "duration_sec": round(s_end - s_start, 6),
                "audio_file": str(audio_raw),
                "audio_offset_sec": round(max(0.0, s_start - t_start), 6),
            })

    return selected, skipped


def slice_audio_window(source_audio: Path, output_wav: Path, *, offset_sec: float, duration_sec: float) -> Path:
    """Slice an exact audio window at 16 kHz mono PCM for MuseTalk."""
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{max(0.0, float(offset_sec)):.6f}",
            "-t", f"{max(0.05, float(duration_sec)):.6f}",
            "-i", str(source_audio),
            "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
            str(output_wav),
        ],
        check=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    return output_wav


class ModalLipsyncClient:
    """Authenticated HTTP client for Modal Ditto TalkingHead (/ditto/*) & MuseTalk v1.5 (/lipsync/*)."""

    def __init__(
        self,
        endpoint: str | None = None,
        token: str | None = None,
        *,
        session: Any = requests,
        retry_backoff: float = 1.5,
        route_prefix: str = "lipsync",
    ) -> None:
        raw_endpoint = endpoint or os.getenv("MODAL_LIPSYNC_ENDPOINT_URL") or os.getenv("MODAL_ENDPOINT_URL", "")
        self.endpoint = _normalize_lipsync_endpoint(raw_endpoint)
        self.token = (token or os.getenv("LENXIQ_MODAL_AUTH_TOKEN", "")).strip()
        self.session = session
        self.retry_backoff = max(0.0, float(retry_backoff))
        self.route_prefix = str(route_prefix or "lipsync").strip().strip("/")
        self.engine_label = "Ditto" if self.route_prefix == "ditto" else "MuseTalk"
        if not self.endpoint or not self.token:
            raise LipsyncError("Modal lip-sync HTTP configuration is missing (MODAL_ENDPOINT_URL / LENXIQ_MODAL_AUTH_TOKEN).")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}

    def _check_response(self, response: Any, route: str) -> None:
        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and status_code >= 400:
            detail = _extract_upstream_error(response)
            raise LipsyncError(f"{self.engine_label} Modal /{route} returned HTTP {status_code}: {detail}")
        try:
            response.raise_for_status()
        except Exception as error:
            upstream = getattr(error, "response", None) or response
            code = getattr(upstream, "status_code", None)
            detail = _extract_upstream_error(upstream)
            if isinstance(code, int):
                raise LipsyncError(f"{self.engine_label} Modal /{route} returned HTTP {code}: {detail}") from error
            raise LipsyncError(f"{self.engine_label} Modal /{route} failed: {_sanitize_error_detail(str(error))}") from error

    def _request_with_retry(self, route: str, call: Callable[[], Any]) -> Any:
        for attempt in range(MAX_HTTP_RETRIES):
            try:
                response = call()
                status_code = getattr(response, "status_code", None)
                if isinstance(status_code, int) and status_code in TRANSIENT_STATUS_CODES and attempt + 1 < MAX_HTTP_RETRIES:
                    if self.retry_backoff > 0:
                        time.sleep(self.retry_backoff * (2 ** attempt))
                    continue
                self._check_response(response, route)
                return response
            except LipsyncError:
                raise
            except (requests.RequestException, TimeoutError, ConnectionError, OSError) as error:
                if attempt + 1 >= MAX_HTTP_RETRIES:
                    raise LipsyncError(f"{self.engine_label} Modal /{route} failed after retries: {_sanitize_error_detail(str(error))}") from error
                if self.retry_backoff > 0:
                    time.sleep(self.retry_backoff * (2 ** attempt))
        raise LipsyncError(f"{self.engine_label} Modal /{route} failed.")

    def submit(self, jobs: list[dict[str, Any]]) -> str:
        route = f"{self.route_prefix}/submit"
        response = self._request_with_retry(
            route,
            lambda: self.session.post(
                f"{self.endpoint}/{route}",
                headers=self._headers(),
                json={"jobs": jobs},
                timeout=30,
            ),
        )
        call_id = response.json().get("call_id")
        if not isinstance(call_id, str) or not call_id.startswith("fc-"):
            raise LipsyncError(f"{self.engine_label} Modal returned an invalid call_id.")
        return call_id

    def status(self, call_id: str) -> list[dict[str, Any]]:
        route = f"{self.route_prefix}/status"
        response = self._request_with_retry(
            route,
            lambda: self.session.get(
                f"{self.endpoint}/{route}",
                headers=self._headers(),
                params={"call_id": call_id},
                timeout=30,
            ),
        )
        body = response.json()
        state = body.get("status")
        if state == "running":
            raise TimeoutError(f"{self.engine_label} Modal render is still running")
        if state != "completed":
            stage = str(body.get("stage") or "").strip()
            detail = _sanitize_error_detail(str(body.get("error") or body.get("detail") or "Unknown lip-sync failure"))
            prefix = f"[{stage}] " if stage else ""
            raise LipsyncError(f"{self.engine_label} Modal render failed: {prefix}{detail}")
        return body.get("results") if isinstance(body.get("results"), list) else []


def _r2_client():
    import boto3
    from botocore.config import Config

    account = os.getenv("CLOUDFLARE_R2_ACCOUNT_ID", "")
    access = os.getenv("CLOUDFLARE_R2_ACCESS_KEY_ID", "")
    secret = os.getenv("CLOUDFLARE_R2_SECRET_ACCESS_KEY", "")
    bucket = os.getenv("CLOUDFLARE_R2_BUCKET_NAME", "")
    if not all((account, access, secret, bucket)):
        raise LipsyncError("R2 configuration is missing for lip-sync staging.")
    try:
        config = Config(
            signature_version="s3v4",
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )
    except TypeError:
        config = Config(signature_version="s3v4")
    return (
        boto3.client(
            "s3",
            region_name="auto",
            endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
            aws_access_key_id=access,
            aws_secret_access_key=secret,
            config=config,
        ),
        bucket,
    )


def _monthly_total(db: Any, month_key: str) -> float:
    rows = (
        db.table("modal_usage_ledger")
        .select("estimated_usd,actual_usd,status")
        .eq("month_key", month_key)
        .limit(5000)
        .execute()
        .data
        or []
    )
    return sum(
        float(row.get("actual_usd") if row.get("actual_usd") is not None else row.get("estimated_usd") or 0)
        for row in rows
    )


def _reserve_lipsync(
    db: Any,
    video_id: str,
    window_id: str,
    duration_sec: float,
    *,
    gpu_type: str = MUSETALK_GPU_TYPE,
) -> str | None:
    if db is None:
        return None
    est = estimate_lipsync_cost(duration_sec, gpu_type=gpu_type, include_cold_start=False)
    month_key = datetime.now(timezone.utc).strftime("%Y-%m")
    request_id = f"lipsync:{_safe_id(video_id)}:{_safe_id(window_id)}"
    result = db.rpc(
        "reserve_modal_usage",
        {
            "p_month_key": month_key,
            "p_request_id": request_id,
            "p_video_id": str(video_id),
            "p_gpu_type": gpu_type,
            "p_gpu_seconds": est["gpu_seconds"],
            "p_estimated_usd": est["reserved_usd"],
            "p_hard_cap_usd": APP_CAP_USD,
        },
    ).execute()
    row = (result.data or [{}])[0]
    if row.get("allowed") is not True:
        raise LipsyncBudgetCapReached("Modal $26.50 monthly safe budget cap reached during lip-sync.")
    return row.get("reservation_id")


def _reconcile_lipsync(
    db: Any,
    reservation_id: str | None,
    gpu_seconds: float,
    actual_usd: float,
    *,
    status: str = "completed",
) -> None:
    if db is None or not reservation_id:
        return
    try:
        db.table("modal_usage_ledger").update(
            {
                "gpu_seconds": round(max(0.0, float(gpu_seconds)), 3),
                "actual_usd": round(max(0.0, float(actual_usd)), 4),
                "status": status,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ).eq("id", reservation_id).limit(1).execute()
    except Exception:
        pass


def lipsync_turn_windows(
    video_id: str,
    windows: Sequence[dict[str, Any]],
    *,
    work_dir: Path,
    cache_dir: Path | None = None,
    fps: int = DEFAULT_LIPSYNC_FPS,
    bbox_shift: int = 0,
    batch_size: int = 8,
    engine: str = "musetalk",
    fallback_engine: str | None = None,
    modal: ModalLipsyncClient | None = None,
    db: Any = None,
    s3: Any = None,
    bucket: str | None = None,
    ffprobe: Callable[..., Any] = subprocess.run,
    poll_seconds: float = 1.5,
    max_poll_seconds: float = 0.0,
) -> dict[str, Any]:
    """Lip-sync a sequence of prepared speaking windows with caching, budget enforcement, and graceful fallback.

    Each item in ``windows`` must include:
      - ``window_id``: unique str
      - ``source_path``: Path to host crop image or video clip
      - ``source_kind``: ``"image"`` or ``"video"``
      - ``audio_path``: Path to isolated turn audio slice
      - ``duration_sec``: float

    Returns:
      {
        "clips": {window_id: Path},
        "cache_hits": int,
        "rendered": int,
        "no_face": int,
        "fallback_count": int,
        "budget_cap_reached": bool,
        "total_gpu_seconds": float,
        "total_cost_usd": float,
        "warnings": list[str],
      }
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    effective_cache = cache_dir or (work_dir / "lipsync_cache")
    effective_cache.mkdir(parents=True, exist_ok=True)

    clips: dict[str, Path] = {}
    warnings: list[str] = []
    cache_hits = 0
    rendered = 0
    no_face = 0
    fallback_count = 0
    budget_cap_reached = False
    total_gpu_seconds = 0.0
    total_cost_usd = 0.0

    active_engine = "ditto" if str(engine or "musetalk").strip().lower() == "ditto" else "musetalk"
    route_prefix = "ditto" if active_engine == "ditto" else "lipsync"
    engine_label = "Ditto" if active_engine == "ditto" else "MuseTalk"

    pending: list[dict[str, Any]] = []
    for item in windows:
        wid = str(item["window_id"])
        src_path = Path(str(item["source_path"]))
        aud_path = Path(str(item["audio_path"]))
        preset = str(item.get("motion_preset") or "speaking").strip().lower()
        if not src_path.is_file() or not aud_path.is_file():
            fallback_count += 1
            warnings.append(f"Lip-sync skipped for {wid}: missing source or audio file.")
            continue
        cache_key = compute_lipsync_cache_key(
            src_path, aud_path, fps=fps, bbox_shift=bbox_shift, engine=active_engine, motion_preset=preset,
        )
        cached_mp4 = effective_cache / f"lipsync_{cache_key}.mp4"
        if validate_lipsync_clip(cached_mp4, ffprobe=ffprobe):
            clips[wid] = cached_mp4
            cache_hits += 1
            continue
        pending.append({**item, "_cache_key": cache_key, "_cache_path": cached_mp4, "_motion_preset": preset})

    if not pending:
        return {
            "clips": clips,
            "engine": active_engine,
            "cache_hits": cache_hits,
            "rendered": rendered,
            "no_face": no_face,
            "fallback_count": fallback_count,
            "budget_cap_reached": budget_cap_reached,
            "total_gpu_seconds": 0.0,
            "total_cost_usd": 0.0,
            "warnings": warnings,
        }

    try:
        client = modal or ModalLipsyncClient(route_prefix=route_prefix)
        if s3 is None:
            s3, bucket = _r2_client()
        if not bucket:
            raise LipsyncError("R2 bucket is missing for lip-sync staging.")
    except Exception as error:
        warnings.append(f"{engine_label} lip-sync unavailable ({_sanitize_error_detail(str(error))}); using Phase 2 fallback visuals.")
        return {
            "clips": clips,
            "engine": active_engine,
            "cache_hits": cache_hits,
            "rendered": 0,
            "no_face": 0,
            "fallback_count": fallback_count + len(pending),
            "budget_cap_reached": False,
            "total_gpu_seconds": 0.0,
            "total_cost_usd": 0.0,
            "warnings": warnings,
        }

    safe_vid = _safe_id(video_id)
    staged_keys: list[str] = []
    staged_lock = threading.Lock()

    def _stage_and_build_job(entry: dict[str, Any]) -> tuple[dict[str, Any], str]:
        wid = _safe_id(str(entry["window_id"]))
        src_path = Path(str(entry["source_path"]))
        aud_path = Path(str(entry["audio_path"]))
        src_key = f"renders/lipsync-tmp/{safe_vid}/{wid}_src{src_path.suffix.lower() or '.png'}"
        aud_key = f"renders/lipsync-tmp/{safe_vid}/{wid}_aud{aud_path.suffix.lower() or '.wav'}"
        out_key = f"renders/lipsync-tmp/{safe_vid}/{wid}_out.mp4"
        s3.upload_file(str(src_path), bucket, src_key)
        s3.upload_file(str(aud_path), bucket, aud_key)
        with staged_lock:
            staged_keys.extend([src_key, aud_key, out_key])

        # 3600s expiry: a batch may queue behind the Modal container cap before
        # executing; the old 900s URLs expired before the worker could upload.
        src_url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": src_key}, ExpiresIn=3600)
        aud_url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": aud_key}, ExpiresIn=3600)
        put_url = s3.generate_presigned_url(
            "put_object",
            Params={"Bucket": bucket, "Key": out_key, "ContentType": "video/mp4"},
            ExpiresIn=3600,
        )
        payload = {
            "turn_id": f"{safe_vid}-{wid}",
            "source_url": src_url,
            "source_kind": entry.get("source_kind") or ("image" if src_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} else "video"),
            "audio_url": aud_url,
            "r2_put_url": put_url,
            "r2_put_headers": {"Content-Type": "video/mp4"},
            "fps": int(fps),
        }
        if active_engine == "ditto":
            payload["motion_preset"] = str(entry.get("_motion_preset") or "speaking")
        else:
            payload["bbox_shift"] = int(bbox_shift)
            payload["batch_size"] = int(batch_size)
        return (payload, out_key)

    def _dispatch_batch(job_payloads: list[dict[str, Any]], budget_cap: float = 0.0) -> list[dict[str, Any]]:
        # Poll budget scales with batch size: cold start + per-clip render/download time.
        # Must stay ahead of the Modal function's own execution timeout (1200s),
        # and never exceed the runner's overall wall-clock cap (see below).
        budget = float(max_poll_seconds) if max_poll_seconds and max_poll_seconds > 0 else min(1500.0, 240.0 + 200.0 * len(job_payloads))
        if budget_cap and budget_cap > 0:
            budget = min(budget, float(budget_cap))
        call_id = client.submit(job_payloads)
        print(f"[podcast:lipsync] submitted {len(job_payloads)} clip(s) call={call_id} poll_budget={budget:.0f}s", flush=True)
        deadline = time.monotonic() + budget
        polls = 0
        while True:
            try:
                results = client.status(call_id)
                print(f"[podcast:lipsync] call={call_id} completed after {budget - (deadline - time.monotonic()):.0f}s with {len(results)} result(s)", flush=True)
                return results
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise LipsyncError(f"MuseTalk batch timed out after {budget:.0f}s ({len(job_payloads)} clip(s)).")
                polls += 1
                if polls % 20 == 0:
                    print(f"[podcast:lipsync] call={call_id} still running ({polls} polls, {budget - (deadline - time.monotonic()):.0f}s elapsed)", flush=True)
                time.sleep(poll_seconds)

    print(f"[podcast:lipsync] runner: {len(pending)} pending window(s), reserving budget", flush=True)
    # Reserve budget sequentially on the main thread (ledger RPCs stay single-threaded),
    # then run batches concurrently: Modal caps containers at 2, so 2 workers saturate
    # the GPU pool without queueing stale presigned URLs behind a sequential pipeline.
    reserved: list[tuple[dict[str, Any], str | None]] = []
    if db is not None and _monthly_total(db, datetime.now(timezone.utc).strftime("%Y-%m")) >= APP_CAP_USD:
        budget_cap_reached = True
        fallback_count += len(pending)
        warnings.append("Modal $26.50 budget cap reached; fell back to Phase 2 studio clips for all pending turn(s).")
    else:
        for entry in pending:
            try:
                res_id = _reserve_lipsync(db, video_id, str(entry["window_id"]), float(entry.get("duration_sec") or 4.0))
            except LipsyncBudgetCapReached:
                budget_cap_reached = True
                remaining = len(pending) - len(reserved)
                fallback_count += remaining
                warnings.append(f"Modal $26.50 budget cap reached at {entry['window_id']}; remaining turns use fallback visuals.")
                break
            reserved.append((entry, res_id))

    # Overall wall-clock cap for the whole lip-sync stage. Modal cold starts /
    # GPU queues can otherwise hold a render for tens of minutes per batch
    # (measured: 1500s+ poll timeouts, $0 rendered, on 2027-01-01). The render
    # must always finish: batches that cannot complete inside the cap fall
    # back to the moving loop-plate visuals with the exact error recorded.
    overall_budget_s = max(300.0, min(900.0, 180.0 + 20.0 * len(reserved))) if reserved else 0.0
    overall_deadline = time.monotonic() + overall_budget_s
    print(f"[podcast:lipsync] runner: {len(reserved)} reserved, budget_cap={budget_cap_reached}, overall_lipsync_budget={overall_budget_s:.0f}s", flush=True)
    batches: list[list[tuple[dict[str, Any], str | None]]] = [
        reserved[start:start + MAX_BATCH_SIZE] for start in range(0, len(reserved), MAX_BATCH_SIZE)
    ]

    def _run_batch(batch: list[tuple[dict[str, Any], str | None]], batch_no: int) -> dict[str, Any]:
        """Stage, dispatch, poll and download one batch; returns per-window outcomes for main-thread reconcile."""
        started = time.monotonic()
        outcomes: list[dict[str, Any]] = []
        batch_warnings: list[str] = []
        runnable: list[tuple[dict[str, Any], dict[str, Any], str, str | None]] = []
        for entry, res_id in batch:
            try:
                job_payload, out_key = _stage_and_build_job(entry)
                runnable.append((entry, job_payload, out_key, res_id))
            except Exception as stage_err:
                outcomes.append({"entry": entry, "res_id": res_id, "kind": "failed", "gpu_sec": 0.0, "cost_usd": 0.0, "clip_path": None,
                                 "warning": f"MuseTalk staging failed for {entry['window_id']} ({_sanitize_error_detail(str(stage_err))}); fell back cleanly."})
        results: list[dict[str, Any]] | None = None
        if runnable:
            payloads = [job for _, job, _, _ in runnable]
            remaining_s = overall_deadline - time.monotonic()
            if remaining_s < 30.0:
                batch_warnings.append(f"MuseTalk batch {batch_no} skipped: overall lip-sync budget exhausted ({len(payloads)} clip(s) use fallback visuals).")
                for entry, _, _, res_id in runnable:
                    outcomes.append({"entry": entry, "res_id": res_id, "kind": "failed", "gpu_sec": 0.0, "cost_usd": 0.0, "clip_path": None, "warning": None})
                return {"outcomes": outcomes, "warnings": batch_warnings, "elapsed": time.monotonic() - started}
            dispatch_started = time.monotonic()
            print(f"[podcast:lipsync] batch {batch_no}: dispatching {len(payloads)} clip(s)", flush=True)
            try:
                results = _dispatch_batch(payloads, budget_cap=remaining_s)
            except Exception as error:
                # Retry once ONLY on fast, non-timeout failures (cold-container spawn issues).
                # A timeout already burned the full poll budget; the old warm-retry re-ran the
                # same batch for another full budget and is what made renders take 70+ minutes.
                fast_fail = "timed out" not in str(error) and (time.monotonic() - dispatch_started) < 120.0
                if fast_fail:
                    batch_warnings.append(f"MuseTalk batch {batch_no} first attempt failed fast ({_sanitize_error_detail(str(error))}); retrying once.")
                    try:
                        results = _dispatch_batch(payloads, budget_cap=max(30.0, overall_deadline - time.monotonic()))
                    except Exception as retry_error:
                        batch_warnings.append(f"MuseTalk batch {batch_no} failed ({_sanitize_error_detail(str(retry_error))}); fell back to Phase 2 visuals.")
                        results = None
                else:
                    batch_warnings.append(f"MuseTalk batch {batch_no} failed ({_sanitize_error_detail(str(error))}); fell back to Phase 2 visuals.")
                if results is None:
                    for entry, _, _, res_id in runnable:
                        outcomes.append({"entry": entry, "res_id": res_id, "kind": "failed", "gpu_sec": 0.0, "cost_usd": 0.0, "clip_path": None, "warning": None})
        if results is not None:
            by_id = {str(r.get("turn_id")): r for r in results if isinstance(r, dict)}
            for entry, job_payload, out_key, res_id in runnable:
                wid = str(entry["window_id"])
                res = by_id.get(job_payload["turn_id"], {})
                gpu_sec = float(res.get("gpu_seconds") or 0.0)
                gpu_type = str(res.get("gpu_type") or MUSETALK_GPU_TYPE).upper()
                rate = MUSETALK_GPU_RATES_USD_PER_SEC.get(gpu_type, MUSETALK_GPU_RATE_USD_PER_SEC)
                cost_usd = float(res.get("estimated_cost_usd")) if res.get("estimated_cost_usd") is not None else round(gpu_sec * rate, 6)

                if res.get("status") == "no_face" or res.get("face_detected") is False and res.get("status") != "uploaded":
                    outcomes.append({"entry": entry, "res_id": res_id, "kind": "no_face", "gpu_sec": gpu_sec, "cost_usd": cost_usd, "clip_path": None,
                                     "warning": f"No clear frontal face detected for {wid}; kept original clip."})
                    continue
                if res.get("status") != "uploaded":
                    detail = _sanitize_error_detail(str(res.get("error") or res.get("status") or "unknown error"))
                    outcomes.append({"entry": entry, "res_id": res_id, "kind": "failed", "gpu_sec": gpu_sec, "cost_usd": cost_usd, "clip_path": None,
                                     "warning": f"MuseTalk turn {wid} failed ({detail}); fell back cleanly."})
                    continue
                # Download lip-synced clip into local content-hash cache and validate.
                tmp_download = work_dir / f"{_safe_id(wid)}_dl.mp4"
                try:
                    s3.download_file(bucket, out_key, str(tmp_download))
                    if not validate_lipsync_clip(tmp_download, ffprobe=ffprobe):
                        raise LipsyncError("Downloaded lip-sync MP4 failed ffprobe validation.")
                    cache_target = Path(entry["_cache_path"])
                    shutil.move(str(tmp_download), str(cache_target))
                    outcomes.append({
                        "entry": entry,
                        "res_id": res_id,
                        "kind": "rendered",
                        "gpu_sec": gpu_sec,
                        "cost_usd": cost_usd,
                        "clip_path": cache_target,
                        "pose_telemetry": res.get("pose_telemetry") if isinstance(res.get("pose_telemetry"), dict) else None,
                        "warning": None,
                    })
                except Exception as dl_err:
                    tmp_download.unlink(missing_ok=True)
                    outcomes.append({"entry": entry, "res_id": res_id, "kind": "failed", "gpu_sec": gpu_sec, "cost_usd": cost_usd, "clip_path": None,
                                     "warning": f"MuseTalk clip validation failed for {wid} ({_sanitize_error_detail(str(dl_err))}); fell back cleanly."})
        return {"outcomes": outcomes, "warnings": batch_warnings, "elapsed": time.monotonic() - started}

    pose_telemetry: dict[str, dict[str, Any]] = {}
    try:
        if batches:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="lipsync-batch") as pool:
                batch_results = list(pool.map(lambda pair: _run_batch(pair[1], pair[0]), enumerate(batches, start=1)))
            for batch_no, batch_result in enumerate(batch_results, start=1):
                warnings.extend(batch_result["warnings"])
                rendered_here = 0
                for outcome in batch_result["outcomes"]:
                    entry = outcome["entry"]
                    wid = str(entry["window_id"])
                    total_gpu_seconds += float(outcome["gpu_sec"])
                    total_cost_usd += float(outcome["cost_usd"])
                    if outcome["warning"]:
                        warnings.append(str(outcome["warning"]))
                    if outcome["kind"] == "rendered":
                        clips[wid] = Path(outcome["clip_path"])
                        if isinstance(outcome.get("pose_telemetry"), dict):
                            pose_telemetry[wid] = outcome["pose_telemetry"]
                        rendered += 1
                        rendered_here += 1
                        _reconcile_lipsync(db, outcome["res_id"], outcome["gpu_sec"], outcome["cost_usd"], status="completed")
                    elif outcome["kind"] == "no_face":
                        no_face += 1
                        fallback_count += 1
                        _reconcile_lipsync(db, outcome["res_id"], outcome["gpu_sec"], outcome["cost_usd"], status="no_face")
                    else:
                        fallback_count += 1
                        _reconcile_lipsync(db, outcome["res_id"], outcome["gpu_sec"], outcome["cost_usd"], status="failed")
                print(f"[podcast:lipsync] batch {batch_no}/{len(batches)} finished in {batch_result['elapsed']:.1f}s rendered={rendered_here}", flush=True)
    finally:
        # Clean up ephemeral staging objects in R2 best-effort.
        if staged_keys and s3 is not None and bucket:
            for start in range(0, len(staged_keys), 100):
                chunk = [{"Key": k} for k in staged_keys[start:start + 100]]
                try:
                    s3.delete_objects(Bucket=bucket, Delete={"Objects": chunk})
                except Exception:
                    pass

    # Automatic fallback: if Ditto TalkingHead failed completely (e.g. cold endpoint / unavailable),
    # fall back cleanly to MuseTalk v1.5 for speaking windows without failing the podcast render.
    if (
        active_engine == "ditto"
        and fallback_engine == "musetalk"
        and rendered == 0
        and cache_hits == 0
        and not budget_cap_reached
        and modal is None
    ):
        speaking_only = [w for w in windows if str(w.get("motion_preset") or "speaking") == "speaking"]
        if speaking_only:
            print("[podcast:lipsync] Ditto TalkingHead unavailable; automatically falling back to MuseTalk v1.5.", flush=True)
            fb = lipsync_turn_windows(
                video_id,
                speaking_only,
                work_dir=work_dir / "musetalk_fallback",
                cache_dir=effective_cache,
                fps=fps,
                bbox_shift=bbox_shift,
                batch_size=batch_size,
                engine="musetalk",
                fallback_engine=None,
                modal=None,
                db=db,
                s3=s3,
                bucket=bucket,
                ffprobe=ffprobe,
                poll_seconds=poll_seconds,
                max_poll_seconds=max_poll_seconds,
            )
            fb["warnings"] = [*warnings, "Ditto unavailable; fell back to MuseTalk v1.5.", *(fb.get("warnings") or [])]
            return fb

    return {
        "clips": clips,
        "engine": active_engine,
        "cache_hits": cache_hits,
        "rendered": rendered,
        "no_face": no_face,
        "fallback_count": fallback_count,
        "budget_cap_reached": budget_cap_reached,
        "total_gpu_seconds": round(total_gpu_seconds, 3),
        "total_cost_usd": round(total_cost_usd, 6),
        "pose_telemetry": pose_telemetry,
        "warnings": warnings,
    }


def lipsync_ai_cinema_beat(
    video_id: str,
    scene_number: int,
    beat_index: int,
    clip_path: Path,
    audio_window_path: Path,
    *,
    duration_sec: float,
    work_dir: Path,
    cache_dir: Path | None = None,
    fps: int = 24,
    modal: ModalLipsyncClient | None = None,
    db: Any = None,
    s3: Any = None,
    bucket: str | None = None,
    ffprobe: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Optional MuseTalk post-pass for an explicitly marked AI Cinema talking close-up beat.

    Always degrades gracefully back to ``clip_path`` if no clear frontal face is detected,
    the monthly budget cap is reached, or MuseTalk fails.
    """
    wid = f"cinema_s{int(scene_number):03d}_b{int(beat_index):02d}"
    report = lipsync_turn_windows(
        video_id,
        [
            {
                "window_id": wid,
                "source_path": clip_path,
                "source_kind": "video",
                "audio_path": audio_window_path,
                "duration_sec": max(0.25, float(duration_sec)),
            }
        ],
        work_dir=work_dir,
        cache_dir=cache_dir,
        fps=fps,
        modal=modal,
        db=db,
        s3=s3,
        bucket=bucket,
        ffprobe=ffprobe,
    )
    synced_path = report["clips"].get(wid)
    if synced_path and Path(synced_path).is_file():
        return {
            "applied": True,
            "output_path": Path(synced_path),
            "reason": "cached" if report["cache_hits"] else "lipsynced",
            "gpu_seconds": report["total_gpu_seconds"],
            "estimated_cost_usd": report["total_cost_usd"],
            "warnings": report["warnings"],
        }
    return {
        "applied": False,
        "output_path": clip_path,
        "reason": "no_face" if report["no_face"] else ("budget_cap" if report["budget_cap_reached"] else "fallback"),
        "gpu_seconds": report["total_gpu_seconds"],
        "estimated_cost_usd": report["total_cost_usd"],
        "warnings": report["warnings"],
    }
