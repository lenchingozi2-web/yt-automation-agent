"""AI Cinema's HTTP-only Modal Wan client.

This module deliberately contains no ML dependencies.  It is imported only by
AI Cinema code; Auto Video, Custom Video, and Podcast Studio never call it.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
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
MAX_CLIPS = {"eco_480p": 10, "hd_720p": 5}
DIMENSIONS = {"eco_480p": (832, 480), "hd_720p": (1280, 704)}
FPS = 24
FRAMES = 121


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


def chunk_beats(beats: Iterable[Beat | dict[str, Any]], quality: str) -> list[list[dict[str, Any]]]:
    """Split beats while keeping each t2v seed and following i2v chain together."""
    if quality not in MAX_CLIPS:
        raise ValueError("quality must be eco_480p or hd_720p")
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
    width, height = DIMENSIONS[quality]
    return (height, width) if portrait else (width, height)


def _safe_id(value: str) -> str:
    if not value or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in value):
        raise ValueError("Invalid Modal beat id")
    return value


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
    def __init__(self, endpoint: str | None = None, token: str | None = None, *, session: Any = requests):
        self.endpoint = (endpoint or os.getenv("MODAL_ENDPOINT_URL", "")).rstrip("/")
        self.token = token or os.getenv("LENXIQ_MODAL_AUTH_TOKEN", "")
        self.session = session
        if not self.endpoint or not self.token:
            raise ModalVideoError("Modal HTTP configuration is missing")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}

    def submit(self, jobs: list[dict[str, Any]]) -> str:
        response = self.session.post(self.endpoint + "/submit", headers=self._headers(), json={"jobs": jobs}, timeout=30)
        response.raise_for_status()
        call_id = response.json().get("call_id")
        if not isinstance(call_id, str) or not call_id.startswith("fc-"):
            raise ModalVideoError("Modal returned an invalid call id")
        return call_id

    def status(self, call_id: str) -> list[dict[str, Any]]:
        response = self.session.get(self.endpoint + "/status", headers=self._headers(), params={"call_id": call_id}, timeout=30)
        response.raise_for_status()
        body = response.json()
        state = body.get("status")
        if state == "running":
            raise TimeoutError("Modal render is still running")
        if state != "completed":
            raise ModalVideoError("Modal render failed")
        return body.get("results") if isinstance(body.get("results"), list) else []


def _r2_client():
    import boto3
    account = os.getenv("CLOUDFLARE_R2_ACCOUNT_ID", "")
    access = os.getenv("CLOUDFLARE_R2_ACCESS_KEY_ID", "")
    secret = os.getenv("CLOUDFLARE_R2_SECRET_ACCESS_KEY", "")
    bucket = os.getenv("CLOUDFLARE_R2_BUCKET_NAME", "")
    if not all((account, access, secret, bucket)):
        raise ModalVideoError("R2 configuration is missing")
    return boto3.client("s3", region_name="auto", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                        aws_access_key_id=access, aws_secret_access_key=secret), bucket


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
    seconds = 16.6 if quality == "eco_480p" else 37.7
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
    if quality not in MAX_CLIPS:
        raise ValueError("quality must be eco_480p or hd_720p")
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
        jobs = []
        for item in chunk:
            index = int(item["beat_index"])
            jobs.append({"beat_id": f"{video_id}-{scene_number}-{index}", "prompt": str(item["prompt"])[:4000],
                         "width": expected[0], "height": expected[1], "frames": FRAMES, "fps": FPS,
                         "r2_put_url": s3.generate_presigned_url("put_object", Params={"Bucket": bucket, "Key": item["_key"], "ContentType": "video/mp4"}, ExpiresIn=900),
                         "r2_put_headers": {"Content-Type": "video/mp4"}, "seed": index})
        call_id = modal.submit(jobs)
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
                        raise ModalVideoError("Modal beat failed")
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
