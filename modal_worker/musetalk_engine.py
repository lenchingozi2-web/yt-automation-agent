"""Budget-safe MuseTalk v1.5 lip-sync Modal GPU worker for LenxiQ Studio.

Shared by Podcast Studio (selective active-speaker turns) and AI Cinema
(opt-in talking close-up beats). Deployed inside the existing
``lenxiq-wan22-engine`` Modal app via ``modal_worker/wan_engine.py`` so both
services reuse the same ``lenxiq-worker-auth`` secret and HTTPS endpoint
without touching ``.github/workflows/modal_deploy.yml``.

Design guardrails:
- Runs on L4 by default (T4 fallback) with ``scaledown_window=20`` so idle GPU cost is $0.
- Caches all MuseTalk v1.5, SD-VAE, Whisper-tiny, and face-parsing weights lazily on a
  persistent Modal Volume (``lenxiq-musetalk-weights``); container image stays lean.
- Preserves upper-face stability via feathered elliptical/face-parsing lower-face blending.
- Outputs BT.709 limited-range (tv) H.264 MP4s to prevent washed-out haze.
- Returns explicit ``status="no_face"`` when no clear frontal face is detected so callers
  can skip gracefully without retrying or failing the episode.
"""

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import modal

MUSETALK_VOLUME_NAME = "lenxiq-musetalk-weights"
MUSETALK_MODELS_ROOT = Path("/musetalk-models")
MUSETALK_MARKER = MUSETALK_MODELS_ROOT / ".lenxiq-musetalk-v15.json"

DEFAULT_MUSETALK_GPU = os.getenv("LENXIQ_MUSETALK_GPU", "L4").strip().upper() or "L4"
ALLOWED_MUSETALK_GPUS = {"L4", "T4", "A10G", "L40S"}
# Ordered GPU fallback pool: Modal schedules immediately on the first available GPU SKU
# instead of waiting 25+ minutes for a congested single GPU type.
MUSETALK_GPU_FALLBACK: list[str] = ["L4", "A10G", "T4", "L40S"]
MUSETALK_GPU_RATES_USD_PER_SEC = {
    "L4": 0.000222,
    "T4": 0.000164,
    "A10G": 0.000306,
    "L40S": 0.000553,
}


def detect_gpu_sku(device_name: str, fallback: str = DEFAULT_MUSETALK_GPU) -> str:
    upper = str(device_name or "").upper()
    if "L40S" in upper or "L40" in upper:
        return "L40S"
    if "A10G" in upper or "A10" in upper:
        return "A10G"
    if "T4" in upper:
        return "T4"
    if "L4" in upper:
        return "L4"
    return fallback if fallback in ALLOWED_MUSETALK_GPUS else "L4"

DEFAULT_LIPSYNC_FPS = 25
MIN_LIPSYNC_FPS = 15
MAX_LIPSYNC_FPS = 30
DEFAULT_BBOX_SHIFT = 0
MIN_BBOX_SHIFT = -40
MAX_BBOX_SHIFT = 40
DEFAULT_BATCH_SIZE = 8
MAX_BATCH_SIZE = 32
MAX_LIPSYNC_JOBS_PER_BATCH = 24
MIN_FACE_SIZE_PX = 48
MAX_SOURCE_BYTES = 120 * 1024 * 1024
MAX_AUDIO_BYTES = 32 * 1024 * 1024

MUSETALK_HF_REPO = "TMElyralab/MuseTalk"
MUSETALK_VAE_REPO = "stabilityai/sd-vae-ft-mse"
MUSETALK_WHISPER_REPO = "openai/whisper-tiny"
MUSETALK_CODE_ARCHIVE_URL = "https://github.com/TMElyralab/MuseTalk/archive/refs/heads/main.tar.gz"
GFPGAN_V14_URL = "https://github.com/TencentARC/GFPGAN/releases/download/v1.3.4/GFPGANv1.4.pth"
GFPGAN_V14_MIN_BYTES = 300_000_000
GFPGAN_FIDELITY_WEIGHT = 0.55

MUSETALK_VOL = modal.Volume.from_name(MUSETALK_VOLUME_NAME, create_if_missing=True)


def _attach_local_package(image: Any) -> Any:
    """Attach local modal_worker package when running under real Modal SDK (no-op in mocked CI tests)."""
    add_source = getattr(image, "add_local_python_source", None)
    if callable(add_source):
        return add_source("modal_worker")
    return image


MUSETALK_IMAGE = _attach_local_package(
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg", "libgl1", "libglib2.0-0")
    .pip_install(
        "torch==2.6.0",
        "torchvision==0.21.0",
        "diffusers==0.32.2",
        "transformers==4.49.0",
        "accelerate==1.4.0",
        "huggingface_hub==0.29.3",
        "safetensors==0.5.3",
        "einops==0.8.1",
        "omegaconf==2.3.0",
        "opencv-python-headless==4.10.0.84",
        "mediapipe==0.10.21",
        "librosa==0.10.2.post1",
        "soundfile==0.13.1",
        "scipy==1.14.1",
        "numpy==1.26.4",
        "Pillow==11.1.0",
        "httpx==0.28.1",
    )
)

_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


def _safe_error_message(error: BaseException | str, limit: int = 400) -> str:
    raw = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    cleaned = _URL_QUERY_RE.sub(r"\1?<redacted>", raw)
    cleaned = _BEARER_RE.sub("Bearer <redacted>", cleaned)
    token = os.environ.get("LENXIQ_MODAL_AUTH_TOKEN", "").strip()
    if token:
        cleaned = cleaned.replace(token, "<redacted>")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return (cleaned or "Unexpected lip-sync error.")[:limit]


def estimate_gpu_cost_usd(gpu_seconds: float, gpu_type: str = DEFAULT_MUSETALK_GPU) -> float:
    rate = MUSETALK_GPU_RATES_USD_PER_SEC.get(str(gpu_type or "L4").upper(), MUSETALK_GPU_RATES_USD_PER_SEC["L4"])
    return round(max(0.0, float(gpu_seconds)) * rate, 6)


def _validate_https_url(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be an HTTPS URL.")
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError(f"{field_name} must be an HTTPS URL without embedded credentials.")
    return value.strip()


def validate_lipsync_job(job: object) -> dict[str, Any]:
    """Validate and normalize one lip-sync turn payload."""
    if not isinstance(job, dict):
        raise ValueError("Every lip-sync job must be a JSON object.")

    turn_id = job.get("turn_id")
    if not isinstance(turn_id, str) or not turn_id.strip() or len(turn_id.strip()) > 160:
        raise ValueError("Each lip-sync job needs a turn_id of 1–160 characters.")

    source_url = _validate_https_url(job.get("source_url"), "source_url")
    audio_url = _validate_https_url(job.get("audio_url"), "audio_url")

    dry_run = job.get("dry_run", False)
    if type(dry_run) is not bool:
        raise ValueError("dry_run must be a boolean.")

    r2_put_url = job.get("r2_put_url")
    if not dry_run:
        r2_put_url = _validate_https_url(r2_put_url, "r2_put_url")
    elif r2_put_url is not None:
        r2_put_url = _validate_https_url(r2_put_url, "r2_put_url")

    headers = job.get("r2_put_headers", {})
    if not isinstance(headers, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
        raise ValueError("r2_put_headers must be a string-to-string object.")

    source_kind = job.get("source_kind")
    if source_kind is not None and source_kind not in ("image", "video"):
        raise ValueError("source_kind must be 'image' or 'video' when provided.")

    fps = job.get("fps", DEFAULT_LIPSYNC_FPS)
    if type(fps) is not int or not (MIN_LIPSYNC_FPS <= fps <= MAX_LIPSYNC_FPS):
        raise ValueError(f"fps must be an integer between {MIN_LIPSYNC_FPS} and {MAX_LIPSYNC_FPS}.")

    bbox_shift = job.get("bbox_shift", DEFAULT_BBOX_SHIFT)
    if type(bbox_shift) is not int or not (MIN_BBOX_SHIFT <= bbox_shift <= MAX_BBOX_SHIFT):
        raise ValueError(f"bbox_shift must be an integer between {MIN_BBOX_SHIFT} and {MAX_BBOX_SHIFT}.")

    batch_size = job.get("batch_size", DEFAULT_BATCH_SIZE)
    if type(batch_size) is not int or not (1 <= batch_size <= MAX_BATCH_SIZE):
        raise ValueError(f"batch_size must be an integer between 1 and {MAX_BATCH_SIZE}.")

    return {
        "turn_id": turn_id.strip(),
        "source_url": source_url,
        "source_kind": source_kind,
        "audio_url": audio_url,
        "r2_put_url": r2_put_url,
        "r2_put_headers": headers,
        "fps": fps,
        "bbox_shift": bbox_shift,
        "batch_size": batch_size,
        "dry_run": dry_run,
    }


def parse_lipsync_submit_payload(body: object) -> list[dict[str, Any]]:
    """Validate and normalize the JSON payload sent to POST /lipsync/submit."""
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object.")
    jobs = body.get("jobs")
    if not isinstance(jobs, list) or not jobs or len(jobs) > MAX_LIPSYNC_JOBS_PER_BATCH:
        raise ValueError(f"jobs must contain 1–{MAX_LIPSYNC_JOBS_PER_BATCH} lip-sync turns.")
    return [validate_lipsync_job(job) for job in jobs]


def validate_polish_job(job: object) -> dict[str, Any]:
    """Validate one GFPGAN v1.4 full-face loop polish job (one-time host-loop enhancement)."""
    if not isinstance(job, dict):
        raise ValueError("Every polish job must be a JSON object.")
    clip_id = job.get("clip_id")
    if not isinstance(clip_id, str) or not clip_id.strip() or len(clip_id.strip()) > 160:
        raise ValueError("Each polish job needs a clip_id of 1–160 characters.")
    source_url = _validate_https_url(job.get("source_url"), "source_url")
    r2_put_url = _validate_https_url(job.get("r2_put_url"), "r2_put_url")
    headers = job.get("r2_put_headers", {})
    if not isinstance(headers, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
        raise ValueError("r2_put_headers must be a string-to-string object.")
    weight = float(job.get("weight", 0.45))
    if not (0.05 <= weight <= 1.0):
        raise ValueError("weight must be between 0.05 and 1.0.")
    batch_size = int(job.get("batch_size", DEFAULT_BATCH_SIZE))
    if not (1 <= batch_size <= MAX_BATCH_SIZE):
        raise ValueError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}.")
    return {
        "clip_id": clip_id.strip(),
        "source_url": source_url,
        "r2_put_url": r2_put_url,
        "r2_put_headers": headers,
        "weight": round(weight, 3),
        "batch_size": batch_size,
    }


def parse_polish_submit_payload(body: object) -> list[dict[str, Any]]:
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object.")
    jobs = body.get("jobs")
    if not isinstance(jobs, list) or not jobs or len(jobs) > 8:
        raise ValueError("jobs must contain 1–8 polish clips.")
    return [validate_polish_job(job) for job in jobs]


def blend_polished_face_full(
    base_rgb: Any,
    restored_face_rgb: Any,
    bbox: tuple[int, int, int, int],
) -> Any:
    """Blend a GFPGAN v1.4 restored full-face crop (eyes, skin, lips) with a silky feathered oval mask."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    base = np.asarray(base_rgb, dtype=np.uint8)
    h_img, w_img = base.shape[:2]
    x1, y1, x2, y2 = [int(v) for v in bbox]
    x1 = max(0, min(w_img - 2, x1))
    y1 = max(0, min(h_img - 2, y1))
    x2 = max(x1 + 2, min(w_img, x2))
    y2 = max(y1 + 2, min(h_img, y2))
    bw, bh = x2 - x1, y2 - y1

    restored_img = Image.fromarray(np.asarray(restored_face_rgb, dtype=np.uint8), mode="RGB")
    if restored_img.size != (bw, bh):
        restored_img = restored_img.resize((bw, bh), Image.Resampling.LANCZOS)
    restored_arr = np.asarray(restored_img, dtype=np.float32)

    mask_key = (bw, bh, -1.0, -1.0)
    alpha = _BLEND_MASK_CACHE.get(mask_key)
    if alpha is None:
        mask = Image.new("L", (bw, bh), 0)
        draw = ImageDraw.Draw(mask)
        mx = max(4, int(round(bw * 0.10)))
        my = max(4, int(round(bh * 0.08)))
        draw.ellipse((mx, my, max(mx + 2, bw - mx), max(my + 2, bh - my)), fill=255)
        blur_r = max(4.0, min(bw, bh) * 0.085)
        mask = mask.filter(ImageFilter.GaussianBlur(radius=blur_r))
        arr_m = np.asarray(mask, dtype=np.float32) / 255.0
        arr_m[:3, :] = 0.0
        arr_m[-3:, :] = 0.0
        arr_m[:, :3] = 0.0
        arr_m[:, -3:] = 0.0
        alpha = arr_m[:, :, None]
        _BLEND_MASK_CACHE[mask_key] = alpha

    out = base.copy()
    region = out[y1:y2, x1:x2].astype(np.float32)
    # Match outer skin boundary mean gently so skin tone stays 100% consistent with neck/studio lighting.
    ring = (alpha[:, :, 0] > 0.12) & (alpha[:, :, 0] < 0.72)
    if int(ring.sum()) >= 32:
        for c in range(3):
            delta = float(region[:, :, c][ring].mean() - restored_arr[:, :, c][ring].mean())
            restored_arr[:, :, c] = np.clip(restored_arr[:, :, c] + max(-12.0, min(12.0, delta * 0.75)), 0.0, 255.0)
    blended = np.clip(restored_arr * alpha + region * (1.0 - alpha), 0.0, 255.0).astype(np.uint8)
    out[y1:y2, x1:x2] = blended
    return out


_BLEND_MASK_CACHE: dict[tuple[int, int, float, float], Any] = {}


def blend_lipsync_face(
    base_rgb: Any,
    synth_face_rgb: Any,
    bbox: tuple[int, int, int, int],
    *,
    feather_ratio: float = 0.065,
    lower_face_start: float = 0.54,
) -> Any:
    """Blend a GFPGAN-restored lip-sync face crop strictly onto mouth, chin & lower jaw.

    Restricts the blend mask strictly below the nose bridge (hard-locking the upper 48%
    of the face bbox to alpha=0.0) so the speaker's crisp original 1080p eyes, eyelashes,
    eyebrows, and forehead are NEVER softened or touched. Color harmonization samples ONLY
    the outer feathered skin boundary ring so open-mouth interior, teeth, and lip contrast
    remain razor-sharp and natural.
    """
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    base = np.asarray(base_rgb, dtype=np.uint8)
    h_img, w_img = base.shape[:2]
    x1, y1, x2, y2 = [int(v) for v in bbox]
    x1 = max(0, min(w_img - 2, x1))
    y1 = max(0, min(h_img - 2, y1))
    x2 = max(x1 + 2, min(w_img, x2))
    y2 = max(y1 + 2, min(h_img, y2))
    bw, bh = x2 - x1, y2 - y1

    synth_img = Image.fromarray(np.asarray(synth_face_rgb, dtype=np.uint8), mode="RGB")
    if synth_img.size != (bw, bh):
        synth_img = synth_img.resize((bw, bh), Image.Resampling.LANCZOS)
    synth_arr = np.asarray(synth_img, dtype=np.float32)

    # The feathered lower-face mask depends only on crop dimensions: build it
    # once per (bw, bh) instead of re-blurring a fresh mask for every frame.
    cache_key = (bw, bh, float(feather_ratio), float(lower_face_start))
    mask_arr = _BLEND_MASK_CACHE.get(cache_key)
    if mask_arr is None:
        mask_img = Image.new("L", (bw, bh), 0)
        draw = ImageDraw.Draw(mask_img)
        pad_x = max(2, int(round(bw * 0.16)))
        top_y = max(1, int(round(bh * lower_face_start)))
        bot_y = max(top_y + 2, int(round(bh * 0.94)))
        draw.ellipse((pad_x, top_y, max(pad_x + 2, bw - pad_x), bot_y), fill=255)
        blur_radius = max(2.0, min(bw, bh) * float(feather_ratio))
        mask_img = mask_img.filter(ImageFilter.GaussianBlur(radius=blur_radius))
        # Hard-lock upper 48% of face bbox (eyes, eyelids, nose bridge, forehead) strictly to 0.0
        # so original crisp 1080p eyes are NEVER touched or softened.
        mask_arr = np.asarray(mask_img, dtype=np.float32) / 255.0
        upper_lock_y = int(round(bh * 0.48))
        if upper_lock_y > 0:
            mask_arr[:upper_lock_y, :] = 0.0
        # Smooth ramp across 6px below upper_lock_y so transition below nose tip stays invisible.
        ramp_h = min(max(4, int(round(bh * 0.04))), max(1, bh - upper_lock_y))
        if upper_lock_y > 0 and ramp_h > 1:
            t_r = np.linspace(0.0, 1.0, ramp_h, dtype=np.float32)[:, None]
            mask_arr[upper_lock_y : upper_lock_y + ramp_h, :] *= (0.5 - 0.5 * np.cos(np.pi * t_r))
        if bw > 6 and bh > 6:
            mask_arr[:2, :] = 0.0
            mask_arr[-2:, :] = 0.0
            mask_arr[:, :2] = 0.0
            mask_arr[:, -2:] = 0.0
        if len(_BLEND_MASK_CACHE) < 32:
            _BLEND_MASK_CACHE[cache_key] = mask_arr
    alpha = mask_arr[:, :, None]

    out = base.copy()
    roi = out[y1:y2, x1:x2].astype(np.float32)
    # Harmonize subtle VAE skin gamma strictly on the outer feathered cheek/jaw ring
    # (never across the mouth interior) so lips/teeth keep full natural contrast.
    skin_ring = (mask_arr > 0.08) & (mask_arr < 0.55)
    if np.count_nonzero(skin_ring) >= 24:
        for ch in range(3):
            ref_vals = roi[:, :, ch][skin_ring]
            syn_vals = synth_arr[:, :, ch][skin_ring]
            ref_mean, ref_std = float(ref_vals.mean()), float(ref_vals.std())
            syn_mean, syn_std = float(syn_vals.mean()), float(syn_vals.std())
            if syn_std > 4.0 and ref_std > 4.0:
                gain = max(0.92, min(1.08, ref_std / syn_std))
                bias = max(-10.0, min(10.0, ref_mean - syn_mean * gain))
                synth_arr[:, :, ch] = np.clip(synth_arr[:, :, ch] * gain + bias, 0.0, 255.0)
    blended = roi * (1.0 - alpha) + synth_arr * alpha
    out[y1:y2, x1:x2] = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
    return out


def encode_lipsync_h264(frames: list[Any], path: Path, width: int, height: int, fps: int) -> None:
    """Encode RGB24 frames into a crisp BT.709 limited-range H.264 MP4 (no color-range haze)."""
    even_w = width if width % 2 == 0 else width - 1
    even_h = height if height % 2 == 0 else height - 1
    scale_filter = (
        f"scale={even_w}:{even_h}:flags=lanczos:in_range=pc:out_color_matrix=bt709:out_range=tv"
        if (even_w != width or even_h != height)
        else "scale=in_range=pc:out_color_matrix=bt709:out_range=tv"
    )
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s:v", f"{width}x{height}", "-r", str(fps),
        "-i", "pipe:0", "-an",
        "-vf", scale_filter,
        "-c:v", "libx264", "-preset", "fast", "-crf", "17",
        "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-movflags", "+faststart", "-frames:v", str(len(frames)), str(path),
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert process.stdin is not None
    try:
        for frame in frames:
            process.stdin.write(frame.tobytes())
        process.stdin.close()
        stderr = process.stderr.read() if process.stderr else b""
        code = process.wait(timeout=120)
    except Exception:
        process.kill()
        process.wait()
        raise
    if code != 0:
        raise RuntimeError("Lip-sync H.264 encoding failed: " + stderr.decode("utf-8", errors="replace")[-800:])


def _download_input(url: str, target: Path, max_bytes: int) -> Path:
    import httpx

    timeout = httpx.Timeout(120.0, connect=15.0)
    with httpx.stream("GET", url, timeout=timeout, follow_redirects=False) as response:
        if response.status_code >= 400:
            raise RuntimeError(f"Input download returned HTTP {response.status_code}")
        written = 0
        with target.open("wb") as handle:
            for chunk in response.iter_bytes(chunk_size=131072):
                written += len(chunk)
                if written > max_bytes:
                    raise ValueError(f"Input exceeded max allowed size ({max_bytes} bytes).")
                handle.write(chunk)
    return target


def _upload_r2(job: dict[str, Any], path: Path) -> None:
    import httpx

    headers = {"Content-Type": "video/mp4", **job["r2_put_headers"]}
    timeout = httpx.Timeout(180.0, connect=15.0)
    payload = path.read_bytes()
    response = httpx.put(
        job["r2_put_url"],
        content=payload,
        headers=headers,
        timeout=timeout,
        follow_redirects=False,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"R2 upload returned HTTP {response.status_code}")


def _probe_audio_duration(audio_path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(audio_path)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    return max(0.05, float(result.stdout.strip() or 0.05))


def _ensure_musetalk_weights(models_root: Path = MUSETALK_MODELS_ROOT) -> dict[str, Path]:
    """Lazily populate MuseTalk v1.5 weights & inference code onto the persistent Modal Volume."""
    import tarfile
    import httpx
    from huggingface_hub import snapshot_download

    models_root.mkdir(parents=True, exist_ok=True)
    musetalk_dir = models_root / "musetalk"
    vae_dir = models_root / "sd-vae-ft-mse"
    whisper_dir = models_root / "whisper-tiny"
    gfpgan_dir = models_root / "gfpgan"
    gfpgan_file = gfpgan_dir / "GFPGANv1.4.pth"
    repo_dir = models_root / "repo"

    marker = models_root / ".lenxiq-musetalk-v15.json"
    unet_file = musetalk_dir / "musetalkV15" / "unet.pth"
    cfg_file = musetalk_dir / "musetalkV15" / "musetalk.json"
    needs_commit = False

    if not (marker.is_file() and unet_file.is_file() and cfg_file.is_file() and vae_dir.is_dir() and whisper_dir.is_dir()):
        token = os.environ.get("HF_TOKEN") or None
        snapshot_download(
            repo_id=MUSETALK_HF_REPO,
            local_dir=str(musetalk_dir),
            allow_patterns=["musetalkV15/*", "musetalk/*"],
            token=token,
        )
        snapshot_download(
            repo_id=MUSETALK_VAE_REPO,
            local_dir=str(vae_dir),
            allow_patterns=["config.json", "diffusion_pytorch_model.safetensors", "diffusion_pytorch_model.bin"],
            token=token,
        )
        snapshot_download(
            repo_id=MUSETALK_WHISPER_REPO,
            local_dir=str(whisper_dir),
            allow_patterns=["config.json", "model.safetensors", "pytorch_model.bin", "preprocessor_config.json"],
            token=token,
        )
        if not (repo_dir / "musetalk").is_dir():
            archive_path = models_root / "musetalk-repo.tar.gz"
            with httpx.stream("GET", MUSETALK_CODE_ARCHIVE_URL, timeout=120.0, follow_redirects=True) as resp:
                resp.raise_for_status()
                with archive_path.open("wb") as fh:
                    for chunk in resp.iter_bytes(65536):
                        fh.write(chunk)
            with tarfile.open(archive_path, "r:gz") as tar:
                members = tar.getmembers()
                top_prefix = members[0].name.split("/")[0] if members else "MuseTalk-main"
                extract_dir = models_root / "_extract"
                extract_dir.mkdir(parents=True, exist_ok=True)
                tar.extractall(path=extract_dir, filter="data")
                extracted_root = extract_dir / top_prefix
                if (extracted_root / "musetalk").is_dir():
                    if repo_dir.exists():
                        import shutil
                        shutil.rmtree(repo_dir, ignore_errors=True)
                    extracted_root.rename(repo_dir)
                import shutil
                shutil.rmtree(extract_dir, ignore_errors=True)
            archive_path.unlink(missing_ok=True)

        marker.write_text(
            json.dumps({
                "version": "1.5+gfpgan1.4",
                "musetalk_repo": MUSETALK_HF_REPO,
                "vae_repo": MUSETALK_VAE_REPO,
                "whisper_repo": MUSETALK_WHISPER_REPO,
            }) + "\n",
            encoding="utf-8",
        )
        needs_commit = True

    if not (gfpgan_file.is_file() and gfpgan_file.stat().st_size >= GFPGAN_V14_MIN_BYTES):
        gfpgan_dir.mkdir(parents=True, exist_ok=True)
        tmp_gfp = gfpgan_file.with_suffix(".pth.download")
        with httpx.stream("GET", GFPGAN_V14_URL, timeout=300.0, follow_redirects=True) as resp:
            resp.raise_for_status()
            with tmp_gfp.open("wb") as fh:
                for chunk in resp.iter_bytes(131072):
                    fh.write(chunk)
        if tmp_gfp.stat().st_size < GFPGAN_V14_MIN_BYTES:
            tmp_gfp.unlink(missing_ok=True)
            raise RuntimeError("GFPGANv1.4.pth download incomplete.")
        tmp_gfp.replace(gfpgan_file)
        needs_commit = True

    if needs_commit:
        MUSETALK_VOL.commit()

    return {
        "musetalk_dir": musetalk_dir,
        "vae_dir": vae_dir,
        "whisper_dir": whisper_dir,
        "gfpgan_path": gfpgan_file,
        "repo_dir": repo_dir,
        "unet_path": unet_file,
        "config_path": cfg_file,
    }


def detect_frontal_face_bbox(frame_rgb: Any, *, bbox_shift: int = 0) -> tuple[int, int, int, int] | None:
    """Detect the primary frontal human face bounding box in RGB frame; returns None if absent/tiny."""
    import mediapipe as mp
    import numpy as np

    arr = np.asarray(frame_rgb, dtype=np.uint8)
    h, w = arr.shape[:2]
    with mp.solutions.face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.55) as detector:
        result = detector.process(arr)
    detections = getattr(result, "detections", None) or []
    if not detections:
        return None
    best = max(
        detections,
        key=lambda d: (
            d.location_data.relative_bounding_box.width * d.location_data.relative_bounding_box.height
            * float(d.score[0] if d.score else 0.5)
        ),
    )
    box = best.location_data.relative_bounding_box
    bw = int(round(box.width * w))
    bh = int(round(box.height * h))
    if min(bw, bh) < MIN_FACE_SIZE_PX:
        return None

    # Align square crop cleanly with MuseTalk v1.5 training geometry:
    # vertical midpoint (y=128 in 256x256) sits on the nose bridge so the masked lower half
    # covers nose-tip -> lips -> chin (with extra_margin below chin), keeping face at full scale.
    cx = int(round((box.xmin + box.width * 0.5) * w))
    chin_y = int(round((box.ymin + box.height) * h))
    kps = list(getattr(best.location_data, "relative_keypoints", None) or [])
    if len(kps) >= 3:
        eye_y = int(round(min(kps[0].y, kps[1].y) * h))
        nose_y = int(round(kps[2].y * h))
        mid_y = int(round(eye_y * 0.35 + nose_y * 0.65)) + int(bbox_shift)
        half_h = max(int(round((chin_y - mid_y) * 1.12)), int(round(bh * 0.54)))
        side = max(int(round(bw * 1.08)), half_h * 2)
        cy = mid_y
    else:
        cy = int(round((box.ymin + box.height * 0.48) * h)) + int(bbox_shift)
        side = int(round(max(bw, bh) * 1.14))
    half = side // 2
    x1 = max(0, cx - half)
    y1 = max(0, cy - half)
    x2 = min(w, x1 + side)
    y2 = min(h, y1 + side)
    if (x2 - x1) < MIN_FACE_SIZE_PX or (y2 - y1) < MIN_FACE_SIZE_PX:
        return None
    return (x1, y1, x2, y2)


def _read_source_frames(source_path: Path, source_kind: str | None, *, target_frames: int, fps: int) -> tuple[list[Any], int, int]:
    """Load RGB frames from an image (repeated) or video (resampled/ping-ponged cleanly to target_frames)."""
    import cv2
    import numpy as np
    from PIL import Image

    ext = source_path.suffix.lower()
    is_image = source_kind == "image" or ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    if is_image:
        with Image.open(source_path) as img:
            rgb = np.ascontiguousarray(np.asarray(img.convert("RGB"), dtype=np.uint8))
        h, w = rgb.shape[:2]
        return [rgb] * max(1, target_frames), w, h

    # Decode video at exact target fps via ffmpeg into raw frames for exact A/V sync.
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(source_path)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    info = json.loads(probe.stdout)["streams"][0]
    w, h = int(info["width"]), int(info["height"])
    cap = cv2.VideoCapture(str(source_path))
    decoded: list[Any] = []
    try:
        src_fps = float(cap.get(cv2.CAP_PROP_FPS) or fps) or float(fps)
        step = max(0.01, src_fps / float(fps))
        raw_frames: list[Any] = []
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            raw_frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        if not raw_frames:
            raise RuntimeError("Source video contained zero readable frames.")
        for idx in range(max(1, target_frames)):
            src_idx = int(round(idx * step))
            # Smooth ping-pong loop if source clip is shorter than audio turn.
            if src_idx >= len(raw_frames):
                cycle = max(1, len(raw_frames) * 2 - 2)
                pos = src_idx % cycle
                src_idx = pos if pos < len(raw_frames) else (cycle - pos)
            decoded.append(raw_frames[max(0, min(len(raw_frames) - 1, src_idx))])
    finally:
        cap.release()
    return decoded, w, h


def _prepare_audio_16k_wav(audio_path: Path, out_wav: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(out_wav)],
        check=True, timeout=60,
    )
    return out_wav


class MuseTalkRuntime:
    """Runtime implementation for one warm L4/T4 MuseTalk v1.5 worker container."""

    def prepare_cpu_snapshot(self) -> None:
        import torch  # noqa: F401
        import diffusers  # noqa: F401
        import transformers  # noqa: F401
        import cv2  # noqa: F401

    def load_models(self) -> None:
        import math as _math
        import torch
        import torch.nn as nn
        from diffusers import AutoencoderKL, UNet2DConditionModel
        from transformers import WhisperFeatureExtractor, WhisperModel

        t0 = time.perf_counter()
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        if self.device.type == "cuda":
            dev_name = torch.cuda.get_device_name(0)
            self.gpu_type = detect_gpu_sku(dev_name, DEFAULT_MUSETALK_GPU)
        else:
            dev_name = "cpu"
            self.gpu_type = DEFAULT_MUSETALK_GPU
        self.dtype = torch.float16 if self.device.type == "cuda" else torch.float32
        self.torch = torch
        print(f"[musetalk] booting on device={self.device} gpu={self.gpu_type} ({dev_name}) dtype={self.dtype}", flush=True)

        MUSETALK_VOL.reload()
        paths = _ensure_musetalk_weights(MUSETALK_MODELS_ROOT)
        self.model_paths = paths

        repo_str = str(paths["repo_dir"])
        if repo_str not in sys.path:
            sys.path.insert(0, repo_str)

        # Keep SD-VAE in FP32 to prevent FP16 decode overflow / grey desaturation artifacts
        # while running UNet & Whisper in FP16 for high GPU throughput.
        self.vae_dtype = torch.float32
        self.vae = AutoencoderKL.from_pretrained(
            str(paths["vae_dir"]),
            local_files_only=True,
        ).to(device=self.device, dtype=self.vae_dtype)
        self.vae.eval()

        self.whisper = WhisperModel.from_pretrained(
            str(paths["whisper_dir"]),
            local_files_only=True,
        ).to(device=self.device, dtype=self.dtype)
        self.whisper.eval()

        # Load MuseTalk v1.5 UNet directly from pre-cached volume in FP16 (strict key check).
        unet_config = json.loads(paths["config_path"].read_text(encoding="utf-8"))
        self.unet = UNet2DConditionModel(**unet_config)
        state = torch.load(str(paths["unet_path"]), map_location="cpu", weights_only=True)
        self.unet.load_state_dict(state, strict=True)
        self.unet = self.unet.to(device=self.device, dtype=self.dtype)
        self.unet.eval()

        try:
            from musetalk.models.unet import PositionalEncoding
            self.pe = PositionalEncoding(d_model=384).to(device=self.device, dtype=self.dtype)
        except Exception:
            class _SinusoidalPE(nn.Module):
                def __init__(self, d_model: int = 384, max_len: int = 5000):
                    super().__init__()
                    pe = torch.zeros(max_len, d_model)
                    pos = torch.arange(0, max_len, dtype=torch.float32).unsqueeze(1)
                    div = torch.exp(torch.arange(0, d_model, 2).float() * (-_math.log(10000.0) / d_model))
                    pe[:, 0::2] = torch.sin(pos * div)
                    pe[:, 1::2] = torch.cos(pos * div)
                    self.register_buffer("pe", pe.unsqueeze(0))

                def forward(self, x):
                    b, seq_len, _ = x.size()
                    return x + self.pe[:, :seq_len, :].to(device=x.device, dtype=x.dtype)

            self.pe = _SinusoidalPE(d_model=384).to(device=self.device, dtype=self.dtype)
        self.timesteps = torch.tensor([0], device=self.device)

        try:
            from musetalk.utils.audio_processor import AudioProcessor
            self.audio_processor = AudioProcessor(feature_extractor_path=str(paths["whisper_dir"]))
        except Exception as ap_err:
            print(f"[musetalk] AudioProcessor import fallback ({ap_err}); using built-in WhisperFeatureExtractor", flush=True)
            self.audio_processor = None
        self.feature_extractor = WhisperFeatureExtractor.from_pretrained(str(paths["whisper_dir"]), local_files_only=True)

        # Load pure-PyTorch GFPGAN v1.4 face restorer in FP32 to sharpen MuseTalk's 256x256
        # mouth/lips/teeth to crisp 512x512 studio quality matching the 1080p portrait.
        from modal_worker.gfpgan_clean import GFPGANv1Clean

        self.gfpgan = GFPGANv1Clean(
            out_size=512,
            num_style_feat=512,
            channel_multiplier=2,
            decoder_load_path=None,
            fix_decoder=False,
            num_mlp=8,
            input_is_latent=True,
            different_w=True,
            narrow=1,
            sft_half=True,
        )
        gfp_ckpt = torch.load(str(paths["gfpgan_path"]), map_location="cpu", weights_only=True)
        gfp_state = gfp_ckpt.get("params_ema") or gfp_ckpt.get("params") or gfp_ckpt
        self.gfpgan.load_state_dict(gfp_state, strict=True)
        self.gfpgan = self.gfpgan.to(device=self.device, dtype=torch.float32)
        self.gfpgan.eval()
        print(f"[musetalk] MuseTalk v1.5 + GFPGAN v1.4 loaded cleanly from persistent volume in {time.perf_counter() - t0:.1f}s", flush=True)

    def _extract_whisper_chunks(self, audio_wav_16k: Path, *, fps: int) -> Any:
        import librosa
        import numpy as np

        torch = self.torch
        if self.audio_processor is not None:
            whisper_input_features, librosa_length = self.audio_processor.get_audio_feature(str(audio_wav_16k))
            return self.audio_processor.get_whisper_chunk(
                whisper_input_features,
                self.device,
                self.dtype,
                self.whisper,
                librosa_length,
                fps=fps,
                audio_padding_length_left=2,
                audio_padding_length_right=2,
            )

        # Built-in Whisper-tiny encoder feature extractor (identical 50x384 chunk shape per frame)
        audio, sr = librosa.load(str(audio_wav_16k), sr=16000)
        segment_len = 30 * sr
        chunks_hidden = []
        for start in range(0, max(1, len(audio)), segment_len):
            seg = audio[start : start + segment_len]
            feats = self.feature_extractor(seg, sampling_rate=16000, return_tensors="pt").input_features.to(self.device, dtype=self.dtype)
            with torch.inference_mode():
                enc = self.whisper.encoder(feats, output_hidden_states=True)
                hidden = torch.stack(enc.hidden_states, dim=2)  # (1, T, layers, 384)
            valid_t = max(1, int(math.ceil((len(seg) / float(sr)) * 50.0)))
            chunks_hidden.append(hidden[0, :valid_t])
        full_feat = torch.cat(chunks_hidden, dim=0)  # (T_50hz, layers, 384)
        total_frames = max(1, int(round((len(audio) / float(sr)) * fps)))
        # MuseTalk v1.5 expects (50, 384) per frame (5 layers x 10 time steps -> 50 x 384)
        window_t = 10
        pad_l = 4
        out = []
        for f_idx in range(total_frames):
            center = int(round(f_idx * (50.0 / float(fps))))
            t0 = center - pad_l
            idxs = [max(0, min(full_feat.shape[0] - 1, t0 + k)) for k in range(window_t)]
            slice_t = full_feat[idxs]  # (10, layers, 384)
            flat = slice_t.reshape(-1, slice_t.shape[-1])
            if flat.shape[0] < 50:
                pad = flat[-1:].repeat(50 - flat.shape[0], 1)
                flat = torch.cat([flat, pad], dim=0)
            out.append(flat[:50])
        return out

    def _synthesize_face_crops(
        self,
        source_frames: list[Any],
        bboxes: list[tuple[int, int, int, int]],
        audio_wav_16k: Path,
        *,
        fps: int,
        batch_size: int,
    ) -> list[Any]:
        """Run MuseTalk v1.5 latent UNet inference and blend lower-face crops cleanly."""
        import cv2
        import numpy as np

        torch = self.torch
        whisper_chunks = self._extract_whisper_chunks(audio_wav_16k, fps=fps)

        num_frames = min(len(source_frames), len(whisper_chunks))
        if num_frames <= 0:
            return source_frames

        # Pre-encode source face latents (deduplicated for static host image plates).
        vae_dtype = getattr(self, "vae_dtype", self.vae.dtype)
        latent_cache: dict[bytes, Any] = {}
        latents_seq: list[Any] = []
        for idx in range(num_frames):
            frame = source_frames[idx]
            x1, y1, x2, y2 = bboxes[idx]
            crop = cv2.resize(frame[y1:y2, x1:x2], (256, 256), interpolation=cv2.INTER_LANCZOS4)
            cache_key = hashlib.blake2b(crop.tobytes(), digest_size=12).digest()
            cached_latent = latent_cache.get(cache_key)
            if cached_latent is None:
                # Official MuseTalk v1.5 preprocess_img(half_mask=True):
                # zero the lower half in [0, 1] BEFORE Normalize(0.5, 0.5), so the masked lower
                # region is -1.0 (pure black), NEVER 0.0 (mid-grey #808080 which caused the grey mask!).
                crop_01 = torch.from_numpy(crop).permute(2, 0, 1).unsqueeze(0).to(self.device, dtype=vae_dtype) / 255.0
                crop_t = crop_01 * 2.0 - 1.0
                masked_01 = crop_01.clone()
                masked_01[:, :, 128:, :] = 0.0
                masked_t = masked_01 * 2.0 - 1.0
                with torch.inference_mode():
                    ref_lat = self.vae.encode(crop_t).latent_dist.mode() * self.vae.config.scaling_factor
                    mask_lat = self.vae.encode(masked_t).latent_dist.mode() * self.vae.config.scaling_factor
                cached_latent = torch.cat([mask_lat, ref_lat], dim=1).to(dtype=self.dtype)
                latent_cache[cache_key] = cached_latent
            latents_seq.append(cached_latent)

        diag_idx = num_frames // 2
        out_frames: list[Any] = []
        with torch.inference_mode():
            for start in range(0, num_frames, batch_size):
                end = min(num_frames, start + batch_size)
                latent_batch = torch.cat(latents_seq[start:end], dim=0).to(device=self.device, dtype=self.dtype)
                whisper_batch = torch.stack(list(whisper_chunks[start:end]), dim=0).to(self.device, dtype=self.dtype)
                audio_feat = self.pe(whisper_batch)
                pred_latents = self.unet(latent_batch, self.timesteps, encoder_hidden_states=audio_feat).sample
                if not torch.isfinite(pred_latents).all():
                    raise RuntimeError("MuseTalk UNet produced non-finite latents.")
                decoded_t = self.vae.decode((pred_latents.to(dtype=vae_dtype) / self.vae.config.scaling_factor)).sample
                decoded_t = decoded_t.clamp(-1.0, 1.0)
                gfpgan = getattr(self, "gfpgan", None)
                if gfpgan is not None:
                    # Restore crisp lips, teeth, and natural skin texture at 512x512 via GFPGAN v1.4
                    # (weight=0.55 natural fidelity blend, randomize_noise=False for zero flicker).
                    up_t = torch.nn.functional.interpolate(
                        decoded_t.to(dtype=torch.float32),
                        size=(512, 512),
                        mode="bicubic",
                        align_corners=False,
                    ).clamp(-1.0, 1.0)
                    restored_t, _ = gfpgan(up_t, return_rgb=False, randomize_noise=False)
                    restored_t = restored_t.clamp(-1.0, 1.0)
                    w_gfp = float(GFPGAN_FIDELITY_WEIGHT)
                    final_t = (restored_t * w_gfp + up_t * (1.0 - w_gfp)).clamp(-1.0, 1.0)
                else:
                    final_t = decoded_t
                decoded = ((final_t / 2.0 + 0.5).clamp(0.0, 1.0) * 255.0).permute(0, 2, 3, 1).round().to(torch.uint8).cpu().numpy()
                for offset, pred_rgb in enumerate(decoded):
                    idx = start + offset
                    blended = blend_lipsync_face(source_frames[idx], pred_rgb, bboxes[idx])
                    if idx == diag_idx:
                        ph, pw = pred_rgb.shape[:2]
                        upper_rgb = pred_rgb[int(ph * 0.25):int(ph * 0.47), int(pw * 0.25):int(pw * 0.75)].astype(np.float32)
                        lower_rgb = pred_rgb[int(ph * 0.55):int(ph * 0.86), int(pw * 0.25):int(pw * 0.75)].astype(np.float32)
                        w_std = float(whisper_batch[offset].float().std().item())
                        print(
                            f"[musetalk:diag] frame={idx}/{num_frames} gfpgan={gfpgan is not None} "
                            f"out_res={pw}x{ph} whisper_std={w_std:.4f} "
                            f"pred_upper_rgb={[round(float(v), 1) for v in upper_rgb.mean(axis=(0, 1))]} "
                            f"pred_lower_rgb={[round(float(v), 1) for v in lower_rgb.mean(axis=(0, 1))]} "
                            f"pred_lower_std={float(lower_rgb.std()):.1f}",
                            flush=True,
                        )
                    out_frames.append(blended)

        # Pad tail cleanly if source had 1 extra frame due to rounding.
        while len(out_frames) < len(source_frames):
            out_frames.append(out_frames[-1] if out_frames else source_frames[len(out_frames)])
        return out_frames

    def render_batch(self, jobs: list[dict]) -> list[dict]:
        if not isinstance(jobs, list) or not jobs or len(jobs) > MAX_LIPSYNC_JOBS_PER_BATCH:
            raise ValueError(f"jobs must contain between 1 and {MAX_LIPSYNC_JOBS_PER_BATCH} lip-sync turns.")
        validated = [validate_lipsync_job(job) for job in jobs]
        results: list[dict[str, Any]] = []
        gpu_type = getattr(self, "gpu_type", DEFAULT_MUSETALK_GPU)

        for job in validated:
            gpu_seconds = 0.0
            width = 0
            height = 0
            frame_count = 0
            duration_sec = 0.0
            with tempfile.TemporaryDirectory(prefix="lenxiq-musetalk-") as tmp:
                work = Path(tmp)
                try:
                    src_ext = Path(urlsplit(job["source_url"]).path).suffix.lower() or (".png" if job.get("source_kind") == "image" else ".mp4")
                    aud_ext = Path(urlsplit(job["audio_url"]).path).suffix.lower() or ".wav"
                    src_path = _download_input(job["source_url"], work / f"source{src_ext}", MAX_SOURCE_BYTES)
                    aud_path = _download_input(job["audio_url"], work / f"audio{aud_ext}", MAX_AUDIO_BYTES)
                    wav_16k = _prepare_audio_16k_wav(aud_path, work / "audio_16k.wav")
                    duration_sec = _probe_audio_duration(wav_16k)
                    fps = int(job["fps"])
                    target_frames = max(1, int(round(duration_sec * fps)))
                    frames, width, height = _read_source_frames(
                        src_path, job.get("source_kind"), target_frames=target_frames, fps=fps,
                    )

                    # Detect frontal face cleanly; skip GPU diffusion immediately if absent.
                    first_bbox = detect_frontal_face_bbox(frames[0], bbox_shift=int(job["bbox_shift"]))
                    if first_bbox is None:
                        results.append({
                            "turn_id": job["turn_id"],
                            "status": "no_face",
                            "gpu_type": gpu_type,
                            "gpu_seconds": 0.0,
                            "estimated_cost_usd": 0.0,
                            "width": width,
                            "height": height,
                            "frames": 0,
                            "fps": fps,
                            "duration_sec": round(duration_sec, 3),
                            "face_detected": False,
                            "error": "No clear frontal human face detected in source clip.",
                        })
                        continue

                    if job.get("source_kind") == "image" or src_ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                        bboxes = [first_bbox] * len(frames)
                    else:
                        bboxes = []
                        last_box = first_bbox
                        for idx, fr in enumerate(frames):
                            # Track every 12th frame (0.5s): seated loop plates move
                            # slowly, and mediapipe detection per 3rd frame dominated
                            # CPU time on moving-video sources. Last box carries between.
                            if idx % 12 == 0:
                                detected = detect_frontal_face_bbox(fr, bbox_shift=int(job["bbox_shift"]))
                                if detected is not None:
                                    last_box = detected
                            bboxes.append(last_box)

                    started = time.perf_counter()
                    if self.device.type == "cuda":
                        start_ev = self.torch.cuda.Event(enable_timing=True)
                        end_ev = self.torch.cuda.Event(enable_timing=True)
                        start_ev.record()
                        synced = self._synthesize_face_crops(
                            frames, bboxes, wav_16k, fps=fps, batch_size=int(job["batch_size"]),
                        )
                        self.torch.cuda.synchronize()
                        end_ev.record()
                        self.torch.cuda.synchronize()
                        gpu_seconds = float(start_ev.elapsed_time(end_ev)) / 1000.0
                    else:
                        synced = self._synthesize_face_crops(
                            frames, bboxes, wav_16k, fps=fps, batch_size=int(job["batch_size"]),
                        )
                        gpu_seconds = time.perf_counter() - started

                    frame_count = len(synced)
                    out_mp4 = work / "lipsync.mp4"
                    encode_lipsync_h264(synced, out_mp4, width, height, fps)
                    status = "dry_run" if job["dry_run"] else "uploaded"
                    if not job["dry_run"]:
                        _upload_r2(job, out_mp4)

                    results.append({
                        "turn_id": job["turn_id"],
                        "status": status,
                        "gpu_type": gpu_type,
                        "gpu_seconds": round(gpu_seconds, 3),
                        "estimated_cost_usd": estimate_gpu_cost_usd(gpu_seconds, gpu_type),
                        "width": width,
                        "height": height,
                        "frames": frame_count,
                        "fps": fps,
                        "duration_sec": round(duration_sec, 3),
                        "face_detected": True,
                        "error": None,
                    })
                except Exception as error:
                    if getattr(self, "device", None) is not None and getattr(self.device, "type", "") == "cuda":
                        self.torch.cuda.empty_cache()
                    results.append({
                        "turn_id": job["turn_id"],
                        "status": "failed",
                        "gpu_type": gpu_type,
                        "gpu_seconds": round(gpu_seconds, 3),
                        "estimated_cost_usd": estimate_gpu_cost_usd(gpu_seconds, gpu_type),
                        "width": width,
                        "height": height,
                        "frames": frame_count,
                        "fps": int(job.get("fps", DEFAULT_LIPSYNC_FPS)),
                        "duration_sec": round(duration_sec, 3),
                        "face_detected": False,
                        "error": _safe_error_message(error, limit=1000),
                    })
        return results

    def polish_face_loops(self, jobs: list[dict]) -> list[dict]:
        """Run one-time GFPGAN v1.4 full-face/eye restoration (randomize_noise=False) on 720p host loops."""
        import cv2
        import numpy as np

        validated = [validate_polish_job(job) for job in jobs]
        results: list[dict[str, Any]] = []
        gpu_type = getattr(self, "gpu_type", DEFAULT_MUSETALK_GPU)
        torch = self.torch
        gfpgan = getattr(self, "gfpgan", None)
        if gfpgan is None:
            raise RuntimeError("GFPGAN v1.4 is not loaded on MuseTalkRuntime.")

        for job in validated:
            gpu_seconds = 0.0
            width = 0
            height = 0
            frame_count = 0
            with tempfile.TemporaryDirectory(prefix="lenxiq-gfpgan-polish-") as tmp:
                work = Path(tmp)
                try:
                    src_path = _download_input(job["source_url"], work / "source.mp4", MAX_SOURCE_BYTES)
                    cap = cv2.VideoCapture(str(src_path))
                    src_fps = int(round(float(cap.get(cv2.CAP_PROP_FPS) or 24.0))) or 24
                    frames: list[Any] = []
                    try:
                        while True:
                            ok, bgr = cap.read()
                            if not ok:
                                break
                            frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
                    finally:
                        cap.release()
                    if not frames:
                        raise RuntimeError("Source loop contained zero frames.")
                    height, width = frames[0].shape[:2]
                    frame_count = len(frames)

                    # Detect face every 3rd frame and smooth bbox temporally so there is zero crop jitter.
                    raw_boxes: list[tuple[int, int, int, int] | None] = []
                    last_box: tuple[int, int, int, int] | None = None
                    for idx, fr in enumerate(frames):
                        if idx % 3 == 0 or last_box is None:
                            det = detect_frontal_face_bbox(fr, bbox_shift=0)
                            if det is not None:
                                # Expand gently (1.26x) around face center so forehead, eyes, hair edge & chin are included.
                                x1, y1, x2, y2 = det
                                cx = 0.5 * (x1 + x2)
                                cy = 0.5 * (y1 + y2) - (y2 - y1) * 0.06
                                side = max(x2 - x1, y2 - y1) * 1.26
                                half = side * 0.5
                                nx1 = max(0, int(round(cx - half)))
                                ny1 = max(0, int(round(cy - half)))
                                nx2 = min(width, int(round(nx1 + side)))
                                ny2 = min(height, int(round(ny1 + side)))
                                last_box = (nx1, ny1, nx2, ny2)
                        raw_boxes.append(last_box)

                    first_valid = next((b for b in raw_boxes if b is not None), None)
                    if first_valid is None:
                        results.append({
                            "clip_id": job["clip_id"],
                            "status": "no_face",
                            "gpu_type": gpu_type,
                            "gpu_seconds": 0.0,
                            "estimated_cost_usd": 0.0,
                            "width": width,
                            "height": height,
                            "frames": frame_count,
                            "error": "No face detected in loop.",
                        })
                        continue

                    filled = np.array([b if b is not None else first_valid for b in raw_boxes], dtype=np.float32)
                    k = min(9, frame_count if frame_count % 2 == 1 else max(1, frame_count - 1))
                    if k >= 3:
                        pad = k // 2
                        kernel = np.ones(k, dtype=np.float32) / float(k)
                        for col in range(4):
                            filled[:, col] = np.convolve(np.pad(filled[:, col], (pad, pad), mode="edge"), kernel, mode="valid")
                    smooth_boxes = [
                        (
                            max(0, int(round(row[0]))),
                            max(0, int(round(row[1]))),
                            min(width, max(int(round(row[0])) + 32, int(round(row[2])))),
                            min(height, max(int(round(row[1])) + 32, int(round(row[3])))),
                        )
                        for row in filled
                    ]

                    weight = float(job["weight"])
                    batch_size = int(job["batch_size"])
                    started = time.perf_counter()
                    if self.device.type == "cuda":
                        start_ev = torch.cuda.Event(enable_timing=True)
                        end_ev = torch.cuda.Event(enable_timing=True)
                        start_ev.record()

                    polished: list[Any] = []
                    with torch.inference_mode():
                        for start in range(0, frame_count, batch_size):
                            end = min(frame_count, start + batch_size)
                            crops = []
                            for idx in range(start, end):
                                x1, y1, x2, y2 = smooth_boxes[idx]
                                crop = cv2.resize(frames[idx][y1:y2, x1:x2], (512, 512), interpolation=cv2.INTER_CUBIC)
                                crops.append(crop)
                            batch_np = np.stack(crops, axis=0).astype(np.float32) / 127.5 - 1.0
                            in_t = torch.from_numpy(batch_np).permute(0, 3, 1, 2).contiguous().to(device=self.device, dtype=torch.float32)
                            restored_t, _ = gfpgan(in_t, return_rgb=False, randomize_noise=False)
                            restored_t = restored_t.clamp(-1.0, 1.0)
                            blended_t = (restored_t * weight + in_t * (1.0 - weight)).clamp(-1.0, 1.0)
                            out_np = ((blended_t / 2.0 + 0.5).clamp(0.0, 1.0) * 255.0).permute(0, 2, 3, 1).round().to(torch.uint8).cpu().numpy()
                            for offset, face_rgb in enumerate(out_np):
                                idx = start + offset
                                polished.append(blend_polished_face_full(frames[idx], face_rgb, smooth_boxes[idx]))

                    if self.device.type == "cuda":
                        torch.cuda.synchronize()
                        end_ev.record()
                        torch.cuda.synchronize()
                        gpu_seconds = float(start_ev.elapsed_time(end_ev)) / 1000.0
                    else:
                        gpu_seconds = time.perf_counter() - started

                    out_mp4 = work / "polished.mp4"
                    encode_lipsync_h264(polished, out_mp4, width, height, src_fps)
                    _upload_r2(job, out_mp4)
                    print(
                        f"[gfpgan:polish] clip={job['clip_id']} frames={frame_count} weight={weight} "
                        f"gpu_s={gpu_seconds:.2f} cost=${estimate_gpu_cost_usd(gpu_seconds, gpu_type):.5f}",
                        flush=True,
                    )
                    results.append({
                        "clip_id": job["clip_id"],
                        "status": "uploaded",
                        "gpu_type": gpu_type,
                        "gpu_seconds": round(gpu_seconds, 3),
                        "estimated_cost_usd": estimate_gpu_cost_usd(gpu_seconds, gpu_type),
                        "width": width,
                        "height": height,
                        "frames": frame_count,
                        "fps": src_fps,
                        "error": None,
                    })
                except Exception as error:
                    if getattr(self, "device", None) is not None and getattr(self.device, "type", "") == "cuda":
                        torch.cuda.empty_cache()
                    results.append({
                        "clip_id": job["clip_id"],
                        "status": "failed",
                        "gpu_type": gpu_type,
                        "gpu_seconds": round(gpu_seconds, 3),
                        "estimated_cost_usd": estimate_gpu_cost_usd(gpu_seconds, gpu_type),
                        "width": width,
                        "height": height,
                        "frames": frame_count,
                        "error": _safe_error_message(error, limit=1000),
                    })
        return results
