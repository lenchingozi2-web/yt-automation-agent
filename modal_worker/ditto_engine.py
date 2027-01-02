"""Budget-safe Ditto TalkingHead (PyTorch / LivePortrait) Modal GPU worker for LenxiQ Studio.

Replaces static lower-face patch inpainting with natural, audio-driven head, eye,
face, neck, and subtle upper-body rhythm synchronized to Kokoro speech prosody, with
seamless LivePortrait stitching (zero dark mouth smudge, zero square face seam).

Design guardrails:
- Runs on L4/A10G/L40S/T4 ordered fallback pool with ``scaledown_window=30`` ($0 idle cost).
- Strictly requires pre-cached ``antgroup/ditto-talkinghead`` code & PyTorch checkpoints on
  persistent Modal Volume ``lenxiq-ditto-weights`` (never lazy-downloads on cold start).
- Provides two calibrated broadcast presets:
    - ``"speaking"``: calm, grounded broadcast head/eye/mouth rhythm synced to speech.
    - ``"idle"``: calm, natural listener presence (subtle breathing + 1-2 relaxed blinks,
      smooth fade_in/fade_out back to exact neutral portrait for seamless looping).
- Outputs exact-dimension BT.709 limited-range (tv) H.264 MP4s (25 fps, crf 17).
"""
from __future__ import annotations

import ctypes
import glob
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import modal

DITTO_VOLUME_NAME = "lenxiq-ditto-weights"
DITTO_MODELS_ROOT = Path("/ditto-models")
DITTO_MARKER = DITTO_MODELS_ROOT / ".lenxiq-ditto-pytorch.json"

DEFAULT_DITTO_GPU = os.getenv("LENXIQ_DITTO_GPU", "L4").strip().upper() or "L4"
ALLOWED_DITTO_GPUS = {"L4", "A10G", "L40S", "T4"}
DITTO_GPU_FALLBACK: list[str] = ["L4", "A10G", "L40S", "T4"]
DITTO_GPU_RATES_USD_PER_SEC = {
    "L4": 0.000222,
    "T4": 0.000164,
    "A10G": 0.000306,
    "L40S": 0.000553,
}

DEFAULT_DITTO_FPS = 25
MAX_DITTO_JOBS_PER_BATCH = 16
MAX_SOURCE_BYTES = 120 * 1024 * 1024
MAX_AUDIO_BYTES = 32 * 1024 * 1024
VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"})
MAX_TEMPLATE_VIDEO_FRAMES = 160
SOURCE_INFO_CACHE_MAX = 6

# Calm additive prosody pose damping for video-avatar mode (where the 720p body loop
# ALREADY carries natural seated torso, shoulder, and hand motion): keeps head locked
# naturally to neck/shoulders (t_scale=0.0) while adding only gentle slow audio cadence
# and preserving 100% untouched GFPGAN-polished eyes (drive_eye=False) + full-fidelity lips (exp=1.0).
DITTO_VIDEO_POSE_DAMPING: dict[str, dict[str, Any]] = {
    "speaking": {
        "pitch_scale": 0.18,
        "pitch_clamp_deg": 1.8,
        "yaw_scale": 0.28,
        "yaw_clamp_deg": 2.8,
        "roll_scale": 0.20,
        "roll_clamp_deg": 1.8,
        "t_scale": 0.0,
        "smooth_window_frames": 21,
    },
    "idle": {
        "pitch_scale": 0.08,
        "pitch_clamp_deg": 0.8,
        "yaw_scale": 0.12,
        "yaw_clamp_deg": 1.2,
        "roll_scale": 0.12,
        "roll_clamp_deg": 1.0,
        "t_scale": 0.0,
        "smooth_window_frames": 25,
    },
}

DITTO_PRESETS: dict[str, dict[str, Any]] = {
    # Grounded broadcast podcast speaker: 100% crisp audio-driven lip/jaw/eye articulation
    # (exp=1.0 untouched) with heavily damped & temporally low-pass smoothed head pose
    # (zero repetitive vertical "agama lizard" pitch nodding).
    "speaking": {
        "use_d_keys": {"exp": 1.0, "t": 1.0},
        "emo": 4,  # Neutral/engaged broadcast demeanor
        "drive_eye": True,
        "flag_stitching": True,
        "fade_in": 8,
        "fade_out": 8,
        "fade_type": "s",
        "fade_out_keys": ("exp", "t"),
        "sampling_timesteps": 25,
        "overlap_v2": 10,
        "smo_k_d": 5,
        "max_size": 1920,
        "crop_scale": 2.3,
        "crop_vx_ratio": 0.0,
        "crop_vy_ratio": -0.125,
        "pose_damping": {
            "pitch_scale": 0.24,
            "pitch_clamp_deg": 2.5,
            "yaw_scale": 0.40,
            "yaw_clamp_deg": 4.0,
            "roll_scale": 0.30,
            "roll_clamp_deg": 2.5,
            "t_scale": 0.20,
            "smooth_window_frames": 19,
        },
    },
    # Ultra-calm attentive non-speaking co-host listener: subtle breathing & 1-2 natural
    # eye blinks with ultra-gentle damped pose (zero repetitive nodding while listening).
    "idle": {
        "use_d_keys": {"exp": 0.16, "t": 1.0},
        "emo": 4,
        "drive_eye": True,
        "flag_stitching": True,
        "fade_in": 15,
        "fade_out": 15,
        "fade_type": "s",
        "fade_out_keys": ("exp", "t"),
        "sampling_timesteps": 20,
        "overlap_v2": 10,
        "smo_k_d": 7,
        "max_size": 1920,
        "crop_scale": 2.3,
        "crop_vx_ratio": 0.0,
        "crop_vy_ratio": -0.125,
        "pose_damping": {
            "pitch_scale": 0.10,
            "pitch_clamp_deg": 1.0,
            "yaw_scale": 0.15,
            "yaw_clamp_deg": 1.8,
            "roll_scale": 0.15,
            "roll_clamp_deg": 1.2,
            "t_scale": 0.10,
            "smooth_window_frames": 25,
        },
    },
}

DITTO_VOL = modal.Volume.from_name(DITTO_VOLUME_NAME, create_if_missing=True)


def _attach_local_package(image: Any) -> Any:
    add_source = getattr(image, "add_local_python_source", None)
    if callable(add_source):
        return add_source("modal_worker")
    return image


DITTO_IMAGE = _attach_local_package(
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "libgl1", "libglib2.0-0", "build-essential")
    .pip_install(
        "torch==2.5.1",
        "torchvision==0.20.1",
        "onnxruntime-gpu==1.20.2",
        "mediapipe==0.10.21",
        "cython==3.0.11",
        "librosa==0.10.2.post1",
        "soundfile==0.13.1",
        "scipy==1.14.1",
        "scikit-image==0.24.0",
        "opencv-python-headless==4.10.0.84",
        "imageio==2.36.0",
        "imageio-ffmpeg==0.5.1",
        "numpy==1.26.4",
        "Pillow==11.1.0",
        "httpx==0.28.1",
        "tqdm==4.67.1",
        "huggingface_hub==0.29.3",
        "pyyaml==6.0.2",
    )
    .pip_install(
        "filetype==1.2.0",
        "einops==0.8.0",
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
    return (cleaned or "Unexpected Ditto TalkingHead error.")[:limit]


def detect_ditto_gpu_sku(device_name: str, fallback: str = DEFAULT_DITTO_GPU) -> str:
    upper = str(device_name or "").upper()
    if "L40S" in upper or "L40" in upper:
        return "L40S"
    if "A10G" in upper or "A10" in upper:
        return "A10G"
    if "T4" in upper:
        return "T4"
    if "L4" in upper:
        return "L4"
    return fallback if fallback in ALLOWED_DITTO_GPUS else "L4"


def estimate_ditto_cost_usd(gpu_seconds: float, gpu_type: str = DEFAULT_DITTO_GPU) -> float:
    rate = DITTO_GPU_RATES_USD_PER_SEC.get(str(gpu_type or "L4").upper(), DITTO_GPU_RATES_USD_PER_SEC["L4"])
    return round(max(0.0, float(gpu_seconds)) * rate, 6)


def _validate_https_url(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be an HTTPS URL.")
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError(f"{field_name} must be an HTTPS URL without embedded credentials.")
    return value.strip()


def validate_ditto_job(job: object) -> dict[str, Any]:
    """Validate and normalize one Ditto TalkingHead turn payload."""
    if not isinstance(job, dict):
        raise ValueError("Every Ditto job must be a JSON object.")

    turn_id = job.get("turn_id")
    if not isinstance(turn_id, str) or not turn_id.strip() or len(turn_id.strip()) > 160:
        raise ValueError("Each Ditto job needs a turn_id of 1-160 characters.")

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

    preset = str(job.get("motion_preset") or "speaking").strip().lower()
    if preset not in DITTO_PRESETS:
        raise ValueError(f"motion_preset must be one of {sorted(DITTO_PRESETS)}.")

    fps = job.get("fps", DEFAULT_DITTO_FPS)
    if type(fps) is not int or not (15 <= fps <= 30):
        raise ValueError("fps must be an integer between 15 and 30.")

    raw_kind = str(job.get("source_kind") or "").strip().lower()
    if raw_kind not in {"image", "video"}:
        ext = Path(urlsplit(source_url).path).suffix.lower()
        raw_kind = "video" if ext in VIDEO_EXTENSIONS else "image"

    return {
        "turn_id": turn_id.strip(),
        "source_url": source_url,
        "source_kind": raw_kind,
        "audio_url": audio_url,
        "r2_put_url": r2_put_url,
        "r2_put_headers": headers,
        "motion_preset": preset,
        "fps": fps,
        "dry_run": dry_run,
    }


def parse_ditto_submit_payload(body: object) -> list[dict[str, Any]]:
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object.")
    jobs = body.get("jobs")
    if not isinstance(jobs, list) or not jobs or len(jobs) > MAX_DITTO_JOBS_PER_BATCH:
        raise ValueError(f"jobs must contain 1-{MAX_DITTO_JOBS_PER_BATCH} Ditto turns.")
    return [validate_ditto_job(job) for job in jobs]


def _bin66_to_deg(pred: Any) -> float:
    """Convert Ditto's (1, 66) head-pose bin logits (or scalar degree array) to exact degrees."""
    import numpy as np

    arr = np.asarray(pred, dtype=np.float32)
    if arr.ndim >= 2 and arr.shape[-1] == 66:
        logits = arr.reshape(-1, 66)[0]
        shifted = logits - float(np.max(logits))
        probs = np.exp(shifted)
        probs /= max(1e-8, float(np.sum(probs)))
        idx = np.arange(66, dtype=np.float32)
        return float(np.sum(probs * idx) * 3.0 - 97.5)
    return float(arr.reshape(-1)[0])


def _zero_phase_gaussian_smooth(values: Any, window_frames: int) -> Any:
    """Apply zero-phase reflective 1D Gaussian low-pass smoothing to a pose trajectory."""
    import numpy as np

    arr = np.asarray(values, dtype=np.float32)
    n = arr.shape[0]
    win = max(3, int(window_frames))
    if win % 2 == 0:
        win += 1
    if n <= 2 or win <= 1:
        return arr.copy()
    radius = win // 2
    sigma = max(1.0, (win - 1) / 4.2)
    x = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= float(np.sum(kernel))
    pad_mode = "edge" if n <= radius else "reflect"
    padded = np.pad(arr, (radius, radius), mode=pad_mode)
    return np.convolve(padded, kernel, mode="valid").astype(np.float32)


def damp_and_smooth_pose_trajectory(
    x_d_info_list: list[dict[str, Any]],
    pose_cfg: dict[str, Any],
    *,
    fade_in: int = 0,
    fade_out: int = 0,
    fps: int = DEFAULT_DITTO_FPS,
) -> tuple[dict[int, dict[str, float]], dict[str, Any]]:
    """Damp, low-pass smooth, and clamp Ditto pose (pitch/yaw/roll/t) ONLY; NEVER touches `exp`.

    Returns ``(pose_ctrl_by_frame, pose_telemetry)`` and updates ``x_d_info['t']`` in place
    so head translation stays gently seated on the neck/collar while ``x_d_info['exp']``
    (lips, jaw, teeth, eyes, eyebrows) remains 100% full-fidelity.
    """
    import numpy as np

    n = len(x_d_info_list)
    if n == 0:
        return {}, {
            "frames": 0,
            "raw_pitch_range_deg": 0.0,
            "damped_pitch_range_deg": 0.0,
            "damped_pitch_min_deg": 0.0,
            "damped_pitch_max_deg": 0.0,
            "raw_pitch_vel_p95": 0.0,
            "damped_pitch_vel_p95": 0.0,
            "raw_yaw_range_deg": 0.0,
            "damped_yaw_range_deg": 0.0,
            "raw_roll_range_deg": 0.0,
            "damped_roll_range_deg": 0.0,
        }

    raw_pitch = np.array([_bin66_to_deg(item["pitch"]) for item in x_d_info_list], dtype=np.float32)
    raw_yaw = np.array([_bin66_to_deg(item["yaw"]) for item in x_d_info_list], dtype=np.float32)
    raw_roll = np.array([_bin66_to_deg(item["roll"]) for item in x_d_info_list], dtype=np.float32)
    raw_t = np.stack([np.asarray(item["t"], dtype=np.float32).reshape(3) for item in x_d_info_list], axis=0)

    win = int(pose_cfg.get("smooth_window_frames", 19))
    pitch_scale = float(pose_cfg.get("pitch_scale", 0.24))
    yaw_scale = float(pose_cfg.get("yaw_scale", 0.40))
    roll_scale = float(pose_cfg.get("roll_scale", 0.30))
    t_scale = float(pose_cfg.get("t_scale", 0.20))
    pitch_clamp = abs(float(pose_cfg.get("pitch_clamp_deg", 2.5)))
    yaw_clamp = abs(float(pose_cfg.get("yaw_clamp_deg", 4.0)))
    roll_clamp = abs(float(pose_cfg.get("roll_clamp_deg", 2.5)))

    # Center relative to median driving pose so there is zero static lean bias.
    d_pitch = _zero_phase_gaussian_smooth((raw_pitch - float(np.median(raw_pitch))) * pitch_scale, win)
    d_yaw = _zero_phase_gaussian_smooth((raw_yaw - float(np.median(raw_yaw))) * yaw_scale, win)
    d_roll = _zero_phase_gaussian_smooth((raw_roll - float(np.median(raw_roll))) * roll_scale, win)

    d_pitch = np.clip(d_pitch, -pitch_clamp, pitch_clamp)
    d_yaw = np.clip(d_yaw, -yaw_clamp, yaw_clamp)
    d_roll = np.clip(d_roll, -roll_clamp, roll_clamp)

    t_med = np.median(raw_t, axis=0)
    d_t = np.stack(
        [_zero_phase_gaussian_smooth((raw_t[:, c] - float(t_med[c])) * t_scale, win) for c in range(3)],
        axis=1,
    )

    # Smooth boundary fade-in / fade-out envelope so frame 0 and frame N-1 land at 0.0 deg
    # (matching the neutral studio portrait with zero entry/exit snap).
    env = np.ones(n, dtype=np.float32)
    fi = min(max(0, int(fade_in)), max(0, n // 2))
    fo = min(max(0, int(fade_out)), max(0, n // 2))
    if fi > 0:
        env[:fi] = np.minimum(env[:fi], np.linspace(0.0, 1.0, fi, endpoint=False, dtype=np.float32))
    if fo > 0:
        env[n - fo:] = np.minimum(env[n - fo:], np.linspace(1.0, 0.0, fo, dtype=np.float32))

    d_pitch = d_pitch * env
    d_yaw = d_yaw * env
    d_roll = d_roll * env
    d_t = d_t * env[:, None]

    # Update `t` in place anchored at frame-0 reference `t0` (MotionStitch relative_d subtracts d0['t']).
    t0 = raw_t[0].copy()
    for i, item in enumerate(x_d_info_list):
        t_orig_shape = np.asarray(item["t"]).shape
        item["t"] = (t0 + d_t[i]).astype(np.float32).reshape(t_orig_shape)

    pose_ctrl: dict[int, dict[str, float]] = {
        i: {
            "delta_pitch": float(d_pitch[i]),
            "delta_yaw": float(d_yaw[i]),
            "delta_roll": float(d_roll[i]),
        }
        for i in range(n)
    }

    def _vel_p95(series: Any) -> float:
        if len(series) < 2:
            return 0.0
        return float(np.percentile(np.abs(np.diff(series)) * float(fps), 95))

    telemetry = {
        "frames": n,
        "smooth_window_frames": win,
        "pitch_scale": pitch_scale,
        "yaw_scale": yaw_scale,
        "roll_scale": roll_scale,
        "t_scale": t_scale,
        "raw_pitch_range_deg": round(float(np.ptp(raw_pitch)), 3),
        "damped_pitch_range_deg": round(float(np.ptp(d_pitch)), 3),
        "damped_pitch_min_deg": round(float(np.min(d_pitch)), 3),
        "damped_pitch_max_deg": round(float(np.max(d_pitch)), 3),
        "raw_pitch_vel_p95": round(_vel_p95(raw_pitch), 3),
        "damped_pitch_vel_p95": round(_vel_p95(d_pitch), 3),
        "raw_yaw_range_deg": round(float(np.ptp(raw_yaw)), 3),
        "damped_yaw_range_deg": round(float(np.ptp(d_yaw)), 3),
        "raw_roll_range_deg": round(float(np.ptp(raw_roll)), 3),
        "damped_roll_range_deg": round(float(np.ptp(d_roll)), 3),
    }
    return pose_ctrl, telemetry


def _preload_nvidia_shared_libs() -> None:
    """Expose torch's bundled CUDA 12 / cuDNN 9 shared libraries to onnxruntime-gpu."""
    lib_dirs: list[str] = []
    for base in sys.path:
        if not base:
            continue
        nvidia_root = Path(base) / "nvidia"
        if nvidia_root.is_dir():
            for sub in sorted(nvidia_root.glob("*/lib")):
                if sub.is_dir():
                    lib_dirs.append(str(sub))
    if lib_dirs:
        cur = os.environ.get("LD_LIBRARY_PATH", "")
        os.environ["LD_LIBRARY_PATH"] = ":".join(lib_dirs + ([cur] if cur else []))
    for pattern in ("libcudart.so*", "libcublasLt.so*", "libcublas.so*", "libcufft.so*", "libcudnn.so*"):
        for d in lib_dirs:
            for match in sorted(glob.glob(os.path.join(d, pattern))):
                try:
                    ctypes.CDLL(match, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    continue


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


def _prepare_audio_16k_wav(audio_path: Path, out_wav: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(audio_path), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(out_wav),
        ],
        check=True,
        timeout=60,
    )
    return out_wav


def _normalize_bt709_mp4(raw_mp4: Path, out_mp4: Path, width: int, height: int, fps: int) -> None:
    """Normalize Ditto's raw output MP4 into exact-dimension BT.709 tv-range H.264."""
    even_w = width if width % 2 == 0 else width - 1
    even_h = height if height % 2 == 0 else height - 1
    # Gentle temporally-stable luma-only unsharp restores fine skin/eye/lip crispness
    # after LivePortrait's 512x512 warp + paste-back without adding halos or chroma noise.
    vf = (
        f"fps={int(fps)},"
        f"scale={even_w}:{even_h}:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
        f"unsharp=5:5:0.65:3:3:0.0,"
        f"setsar=1,format=yuv420p"
    )
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(raw_mp4), "-an",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "17",
            "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-movflags", "+faststart",
            str(out_mp4),
        ],
        check=True,
        timeout=180,
    )


def _prepare_source_video_25fps(src_video: Path, out_video: Path, *, max_frames: int = MAX_TEMPLATE_VIDEO_FRAMES) -> tuple[Path, int, int]:
    """Normalize a moving-body MP4 source cleanly to 25 fps yuv420p for Ditto AvatarRegistrar."""
    w, h, _frames, _dur = _probe_video_stats(src_video)
    if w < 64 or h < 64:
        raise RuntimeError(f"Invalid Ditto source video dimensions: {w}x{h}")
    even_w = w if w % 2 == 0 else w - 1
    even_h = h if h % 2 == 0 else h - 1
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src_video), "-an",
            "-vf", f"fps={DEFAULT_DITTO_FPS},scale={even_w}:{even_h}:flags=lanczos,setsar=1,format=yuv420p",
            "-frames:v", str(int(max_frames)),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
            "-pix_fmt", "yuv420p",
            str(out_video),
        ],
        check=True,
        timeout=120,
    )
    return out_video, even_w, even_h


def _file_sha256_short(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()[:24]


def _build_effective_ditto_preset(preset_name: str, *, is_video: bool) -> tuple[dict[str, Any], dict[str, Any], int, int]:
    """Build StreamSDK setup kwargs + pose_damping config for static image or moving-body video avatar."""
    preset = dict(DITTO_PRESETS[preset_name])
    fade_in = int(preset.pop("fade_in"))
    fade_out = int(preset.pop("fade_out"))
    pose_cfg = dict(preset.pop("pose_damping", {}))
    if is_video:
        # Native Ditto video-avatar mode: preserve moving body/shoulders/hands & crisp GFPGAN eyes
        # from the 720p source loop, drive 100% crisp audio-synced lips/jaw (exp), and add only
        # gentle zero-lizard damped prosody cadence (t_scale=0.0 keeps head anchored on moving neck).
        preset["use_d_keys"] = {"exp": 1.0 if preset_name == "speaking" else 0.10}
        preset["drive_eye"] = False
        preset["fade_out_keys"] = ("exp",)
        preset["smo_k_s"] = 13
        preset["template_n_frames"] = MAX_TEMPLATE_VIDEO_FRAMES
        pose_cfg = dict(DITTO_VIDEO_POSE_DAMPING.get(preset_name, DITTO_VIDEO_POSE_DAMPING["speaking"]))
    return preset, pose_cfg, fade_in, fade_out


def _probe_video_stats(path: Path) -> tuple[int, int, int, float]:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,nb_frames",
            "-show_entries", "format=duration",
            "-of", "json", str(path),
        ],
        text=True,
        timeout=30,
    )
    info = json.loads(out)
    stream = info["streams"][0]
    w = int(stream.get("width") or 0)
    h = int(stream.get("height") or 0)
    frames = int(stream.get("nb_frames") or 0)
    dur = float(info.get("format", {}).get("duration") or 0.0)
    return w, h, frames, dur


class DittoRuntime:
    """Warm GPU container runtime for antgroup/ditto-talkinghead (PyTorch backend)."""

    def prepare_cpu_snapshot(self) -> None:
        import torch  # noqa: F401
        import cv2  # noqa: F401
        import librosa  # noqa: F401
        import mediapipe  # noqa: F401

    def load_models(self) -> None:
        import torch

        t0 = time.perf_counter()
        _preload_nvidia_shared_libs()
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        if self.device.type == "cuda":
            dev_name = torch.cuda.get_device_name(0)
            self.gpu_type = detect_ditto_gpu_sku(dev_name, DEFAULT_DITTO_GPU)
        else:
            dev_name = "cpu"
            self.gpu_type = DEFAULT_DITTO_GPU
        self.torch = torch
        print(f"[ditto] booting on device={self.device} gpu={self.gpu_type} ({dev_name})", flush=True)

        DITTO_VOL.reload()
        if not DITTO_MARKER.is_file():
            raise RuntimeError(
                "Ditto TalkingHead Modal Volume is empty. Run modal_deploy action=download_ditto_weights first."
            )

        repo_dir = DITTO_MODELS_ROOT / "repo"
        cfg_pkl = DITTO_MODELS_ROOT / "checkpoints" / "ditto_cfg" / "v0.4_hubert_cfg_pytorch.pkl"
        data_root = DITTO_MODELS_ROOT / "checkpoints" / "ditto_pytorch"
        for req in (repo_dir / "stream_pipeline_offline.py", cfg_pkl, data_root / "models"):
            if not req.exists():
                raise RuntimeError(f"Pre-cached Ditto asset missing: {req}")

        repo_str = str(repo_dir)
        if repo_str not in sys.path:
            sys.path.insert(0, repo_str)

        # Ensure blend_images_cy works seamlessly (fall back cleanly to PutBackNumpy if pyximport fails).
        try:
            from core.atomic_components import putback as _putback_mod  # noqa: F401
        except Exception as cy_err:
            print(f"[ditto] Cython blend fallback to PutBackNumpy ({cy_err})", flush=True)
            import types
            import numpy as np

            blend_stub = types.ModuleType("core.utils.blend")

            def _blend_py(mask, fg, bg, out):
                m = mask[:, :, None] if mask.ndim == 2 else mask
                np.clip(m * fg.astype(np.float32) + (1.0 - m) * bg.astype(np.float32), 0, 255, out=None)
                out[:] = np.clip(m * fg.astype(np.float32) + (1.0 - m) * bg.astype(np.float32), 0, 255).astype(np.uint8)

            blend_stub.blend_images_cy = _blend_py
            sys.modules["core.utils.blend"] = blend_stub

        from stream_pipeline_offline import StreamSDK

        self.sdk = StreamSDK(str(cfg_pkl), str(data_root))
        self._source_info_cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        print(f"[ditto] StreamSDK (PyTorch + HuBERT + LivePortrait) loaded cleanly in {time.perf_counter() - t0:.1f}s", flush=True)

    def render_batch(self, jobs: list[dict]) -> list[dict]:
        import librosa
        from PIL import Image

        if not isinstance(jobs, list) or not jobs or len(jobs) > MAX_DITTO_JOBS_PER_BATCH:
            raise ValueError(f"jobs must contain between 1 and {MAX_DITTO_JOBS_PER_BATCH} Ditto turns.")
        validated = [validate_ditto_job(job) for job in jobs]
        results: list[dict[str, Any]] = []
        gpu_type = getattr(self, "gpu_type", DEFAULT_DITTO_GPU)
        if not hasattr(self, "_source_info_cache"):
            self._source_info_cache = OrderedDict()

        for job in validated:
            gpu_seconds = 0.0
            width = 0
            height = 0
            frame_count = 0
            duration_sec = 0.0
            preset_name = str(job.get("motion_preset") or "speaking")
            src_kind = str(job.get("source_kind") or "image")

            with tempfile.TemporaryDirectory(prefix="lenxiq-ditto-") as tmp:
                work = Path(tmp)
                try:
                    url_ext = Path(urlsplit(job["source_url"]).path).suffix.lower()
                    is_video = src_kind == "video" or url_ext in VIDEO_EXTENSIONS
                    src_ext = url_ext or (".mp4" if is_video else ".png")
                    aud_ext = Path(urlsplit(job["audio_url"]).path).suffix.lower() or ".wav"
                    src_path = _download_input(job["source_url"], work / f"source{src_ext}", MAX_SOURCE_BYTES)
                    aud_path = _download_input(job["audio_url"], work / f"audio{aud_ext}", MAX_AUDIO_BYTES)

                    if is_video:
                        clean_src, width, height = _prepare_source_video_25fps(
                            src_path, work / "source_25fps.mp4", max_frames=MAX_TEMPLATE_VIDEO_FRAMES,
                        )
                    else:
                        # Read original studio crop dimensions so output matches slot geometry 100%.
                        with Image.open(src_path) as im:
                            rgb_im = im.convert("RGB")
                            width, height = rgb_im.size
                            clean_src = work / "source_clean.png"
                            rgb_im.save(clean_src, format="PNG")

                    wav_16k = _prepare_audio_16k_wav(aud_path, work / "audio_16k.wav")
                    audio_np, _sr = librosa.core.load(str(wav_16k), sr=16000)
                    duration_sec = max(0.2, float(len(audio_np)) / 16000.0)
                    num_f = max(5, int(math.ceil(duration_sec * 25.0)))

                    preset, pose_cfg, raw_fi, raw_fo = _build_effective_ditto_preset(preset_name, is_video=is_video)
                    fade_in = min(raw_fi, max(1, num_f // 3))
                    fade_out = min(raw_fo, max(1, num_f // 3))
                    raw_out = work / "ditto_raw.mp4"
                    pose_telemetry: dict[str, Any] = {}
                    src_hash = _file_sha256_short(src_path)
                    cache_key = (
                        src_hash,
                        is_video,
                        preset.get("crop_scale"),
                        preset.get("crop_vx_ratio"),
                        preset.get("crop_vy_ratio"),
                        preset.get("max_size"),
                        preset.get("template_n_frames", -1),
                    )
                    cache_hit = cache_key in self._source_info_cache

                    started = time.perf_counter()
                    if self.device.type == "cuda":
                        start_ev = self.torch.cuda.Event(enable_timing=True)
                        end_ev = self.torch.cuda.Event(enable_timing=True)
                        start_ev.record()

                    orig_registrar = self.sdk.avatar_registrar
                    if cache_hit:
                        cached_info = self._source_info_cache[cache_key]
                        self._source_info_cache.move_to_end(cache_key)
                        # StreamSDK applies smooth_x_s_info_lst right after avatar_registrar;
                        # disable duplicate smoothing on cache hits since cached_info is already smoothed.
                        setup_preset = {**preset, "smo_k_s": 0}

                        def _cached_registrar(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
                            return dict(cached_info)

                        self.sdk.avatar_registrar = _cached_registrar
                    else:
                        setup_preset = preset

                    try:
                        self.sdk.setup(str(clean_src), str(raw_out), **setup_preset)
                    finally:
                        self.sdk.avatar_registrar = orig_registrar

                    if not cache_hit and getattr(self.sdk, "source_info", None):
                        self._source_info_cache[cache_key] = dict(self.sdk.source_info)
                        while len(self._source_info_cache) > SOURCE_INFO_CACHE_MAX:
                            self._source_info_cache.popitem(last=False)

                    self.sdk.setup_Nd(N_d=num_f, fade_in=fade_in, fade_out=fade_out, ctrl_info={})

                    orig_cvt_fmt = self.sdk.audio2motion.cvt_fmt

                    def _damped_cvt_fmt(res_kp_seq: Any) -> list[dict[str, Any]]:
                        x_d_list = orig_cvt_fmt(res_kp_seq)
                        if pose_cfg and x_d_list:
                            pose_ctrl, tel = damp_and_smooth_pose_trajectory(
                                x_d_list,
                                pose_cfg,
                                fade_in=fade_in,
                                fade_out=fade_out,
                                fps=DEFAULT_DITTO_FPS,
                            )
                            pose_telemetry.update(tel)
                            for fid, p_kw in pose_ctrl.items():
                                cur = self.sdk.ctrl_info.get(fid, {})
                                cur.update(p_kw)
                                self.sdk.ctrl_info[fid] = cur
                        return x_d_list

                    self.sdk.audio2motion.cvt_fmt = _damped_cvt_fmt
                    try:
                        aud_feat = self.sdk.wav2feat.wav2feat(audio_np)
                        self.sdk.audio2motion_queue.put(aud_feat)
                        self.sdk.close()
                    finally:
                        self.sdk.audio2motion.cvt_fmt = orig_cvt_fmt

                    if self.device.type == "cuda":
                        self.torch.cuda.synchronize()
                        end_ev.record()
                        self.torch.cuda.synchronize()
                        gpu_seconds = float(start_ev.elapsed_time(end_ev)) / 1000.0
                    else:
                        gpu_seconds = time.perf_counter() - started

                    tmp_video = Path(str(self.sdk.tmp_output_path))
                    if not tmp_video.is_file() or tmp_video.stat().st_size < 256:
                        raise RuntimeError("Ditto TalkingHead produced no output video frames.")

                    final_mp4 = work / "ditto_bt709.mp4"
                    _normalize_bt709_mp4(tmp_video, final_mp4, width, height, int(job["fps"]))
                    out_w, out_h, frame_count, out_dur = _probe_video_stats(final_mp4)

                    status = "dry_run" if job["dry_run"] else "uploaded"
                    if not job["dry_run"]:
                        _upload_r2(job, final_mp4)

                    print(
                        f"[ditto:turn] id={job['turn_id']} src={'video' if is_video else 'image'} "
                        f"avatar_cache={'hit' if cache_hit else 'miss'} preset={preset_name} frames={frame_count} "
                        f"dur={out_dur:.2f}s gpu_s={gpu_seconds:.2f} cost=${estimate_ditto_cost_usd(gpu_seconds, gpu_type):.5f} "
                        f"pitch_deg={pose_telemetry.get('raw_pitch_range_deg', 0):.2f}->{pose_telemetry.get('damped_pitch_range_deg', 0):.2f} "
                        f"pitch_vel_p95={pose_telemetry.get('raw_pitch_vel_p95', 0):.2f}->{pose_telemetry.get('damped_pitch_vel_p95', 0):.2f}",
                        flush=True,
                    )
                    results.append({
                        "turn_id": job["turn_id"],
                        "status": status,
                        "engine": "ditto",
                        "source_kind": "video" if is_video else "image",
                        "avatar_cache_hit": cache_hit,
                        "motion_preset": preset_name,
                        "gpu_type": gpu_type,
                        "gpu_seconds": round(gpu_seconds, 3),
                        "estimated_cost_usd": estimate_ditto_cost_usd(gpu_seconds, gpu_type),
                        "width": out_w,
                        "height": out_h,
                        "frames": frame_count,
                        "fps": int(job["fps"]),
                        "duration_sec": round(out_dur or duration_sec, 3),
                        "face_detected": True,
                        "pose_telemetry": pose_telemetry,
                        "error": None,
                    })
                except Exception as error:
                    if getattr(self, "device", None) is not None and getattr(self.device, "type", "") == "cuda":
                        self.torch.cuda.empty_cache()
                    results.append({
                        "turn_id": job["turn_id"],
                        "status": "failed",
                        "engine": "ditto",
                        "motion_preset": preset_name,
                        "gpu_type": gpu_type,
                        "gpu_seconds": round(gpu_seconds, 3),
                        "estimated_cost_usd": estimate_ditto_cost_usd(gpu_seconds, gpu_type),
                        "width": width,
                        "height": height,
                        "frames": frame_count,
                        "fps": int(job.get("fps", DEFAULT_DITTO_FPS)),
                        "duration_sec": round(duration_sec, 3),
                        "face_detected": False,
                        "error": _safe_error_message(error, limit=1000),
                    })
        return results
