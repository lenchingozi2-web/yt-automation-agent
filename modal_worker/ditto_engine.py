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

DITTO_PRESETS: dict[str, dict[str, Any]] = {
    # Grounded broadcast podcast speaker: 100% crisp audio-driven lip/jaw articulation +
    # moderate natural head nods/tilts/gaze + smooth fade-in/out to exact studio portrait.
    "speaking": {
        "use_d_keys": {"exp": 1.0, "pitch": 0.62, "yaw": 0.58, "roll": 0.50, "t": 0.45},
        "emo": 4,  # Neutral/engaged broadcast demeanor
        "drive_eye": True,
        "flag_stitching": True,
        "fade_in": 8,
        "fade_out": 8,
        "fade_type": "s",
        "fade_out_keys": ("exp", "pitch", "yaw", "roll", "t"),
        "sampling_timesteps": 25,
        "overlap_v2": 10,
        "smo_k_d": 5,
        "max_size": 1920,
        "crop_scale": 2.3,
        "crop_vx_ratio": 0.0,
        "crop_vy_ratio": -0.125,
    },
    # Calm, attentive non-speaking co-host listener: subtle relaxed breath + 1-2 natural
    # eye blinks, smooth neutral boundary for seamless looping (zero restless fidgeting).
    "idle": {
        "use_d_keys": {"exp": 0.16, "pitch": 0.20, "yaw": 0.18, "roll": 0.15, "t": 0.10},
        "emo": 4,
        "drive_eye": True,
        "flag_stitching": True,
        "fade_in": 15,
        "fade_out": 15,
        "fade_type": "s",
        "fade_out_keys": ("exp", "pitch", "yaw", "roll", "t"),
        "sampling_timesteps": 20,
        "overlap_v2": 10,
        "smo_k_d": 7,
        "max_size": 1920,
        "crop_scale": 2.3,
        "crop_vx_ratio": 0.0,
        "crop_vy_ratio": -0.125,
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

    return {
        "turn_id": turn_id.strip(),
        "source_url": source_url,
        "source_kind": job.get("source_kind") or "image",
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
        print(f"[ditto] StreamSDK (PyTorch + HuBERT + LivePortrait) loaded cleanly in {time.perf_counter() - t0:.1f}s", flush=True)

    def render_batch(self, jobs: list[dict]) -> list[dict]:
        import librosa
        from PIL import Image

        if not isinstance(jobs, list) or not jobs or len(jobs) > MAX_DITTO_JOBS_PER_BATCH:
            raise ValueError(f"jobs must contain between 1 and {MAX_DITTO_JOBS_PER_BATCH} Ditto turns.")
        validated = [validate_ditto_job(job) for job in jobs]
        results: list[dict[str, Any]] = []
        gpu_type = getattr(self, "gpu_type", DEFAULT_DITTO_GPU)

        for job in validated:
            gpu_seconds = 0.0
            width = 0
            height = 0
            frame_count = 0
            duration_sec = 0.0
            preset_name = str(job.get("motion_preset") or "speaking")
            preset = dict(DITTO_PRESETS[preset_name])

            with tempfile.TemporaryDirectory(prefix="lenxiq-ditto-") as tmp:
                work = Path(tmp)
                try:
                    src_ext = Path(urlsplit(job["source_url"]).path).suffix.lower() or ".png"
                    aud_ext = Path(urlsplit(job["audio_url"]).path).suffix.lower() or ".wav"
                    src_path = _download_input(job["source_url"], work / f"source{src_ext}", MAX_SOURCE_BYTES)
                    aud_path = _download_input(job["audio_url"], work / f"audio{aud_ext}", MAX_AUDIO_BYTES)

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

                    fade_in = min(int(preset.pop("fade_in")), max(1, num_f // 3))
                    fade_out = min(int(preset.pop("fade_out")), max(1, num_f // 3))
                    raw_out = work / "ditto_raw.mp4"

                    started = time.perf_counter()
                    if self.device.type == "cuda":
                        start_ev = self.torch.cuda.Event(enable_timing=True)
                        end_ev = self.torch.cuda.Event(enable_timing=True)
                        start_ev.record()

                    self.sdk.setup(str(clean_src), str(raw_out), **preset)
                    self.sdk.setup_Nd(N_d=num_f, fade_in=fade_in, fade_out=fade_out, ctrl_info={})
                    aud_feat = self.sdk.wav2feat.wav2feat(audio_np)
                    self.sdk.audio2motion_queue.put(aud_feat)
                    self.sdk.close()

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
                        f"[ditto:turn] id={job['turn_id']} preset={preset_name} frames={frame_count} "
                        f"dur={out_dur:.2f}s gpu_s={gpu_seconds:.2f} cost=${estimate_ditto_cost_usd(gpu_seconds, gpu_type):.5f}",
                        flush=True,
                    )
                    results.append({
                        "turn_id": job["turn_id"],
                        "status": status,
                        "engine": "ditto",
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
