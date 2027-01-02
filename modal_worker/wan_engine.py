"""Optional Modal HTTP/GPU service for distilled Wan 2.2 TI2V beats.

This module is intentionally isolated from the existing Studio worker and all
Auto/Custom/Podcast render paths. The selected Diffusers-format Turbo model
supports text-to-video for a chunk's first beat and image-to-video for each
subsequent beat, using the previous generated clip's clean final frame in RAM.
"""

import hmac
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

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from modal_worker.ditto_engine import (  # noqa: E402
    DITTO_GPU_FALLBACK,
    DITTO_IMAGE,
    DITTO_MODELS_ROOT,
    DITTO_VOL,
    DittoRuntime,
    parse_ditto_submit_payload,
)
from modal_worker.musetalk_engine import (  # noqa: E402
    ALLOWED_MUSETALK_GPUS,
    DEFAULT_MUSETALK_GPU,
    MUSETALK_GPU_FALLBACK,
    MUSETALK_IMAGE,
    MUSETALK_MODELS_ROOT,
    MUSETALK_VOL,
    MuseTalkRuntime,
    _attach_local_package,
    parse_lipsync_submit_payload,
    parse_polish_submit_payload,
)

APP_NAME = "lenxiq-wan22-engine"
VOLUME_NAME = "lenxiq-wan22-weights"
MODEL_DIR = Path("/models/wan22-ti2v-5b-turbo")
HF_REPO_ID = "yetter-ai/Wan2.2-TI2V-5B-Turbo-Diffusers"
HF_REVISION = "15f1944bf867c08e18dcf0a79e41a6176e590edc"
KEYFRAME_MODEL_DIR = Path("/models/realvisxl-v5-lightning")
KEYFRAME_HF_REPO = "SG161222/RealVisXL_V5.0_Lightning"
KEYFRAME_NEGATIVE_PROMPT = (
    "blurry, hazy, melted, psychedelic, rainbow glitch, oil painting, distorted, "
    "wireframe, grid overlay, chain-link fence, metal cage, mesh bars, "
    "deformed face, deformed eyes, bad eyes, asymmetrical eyes, deformed teeth, "
    "extra limbs, fused fingers, bad anatomy, low quality, oversaturated, "
    "morphing blobs, cartoon, anime, drawing, text, watermark, compression artifacts"
)
DEFAULT_GPU = os.getenv("LENXIQ_WAN_GPU", "L40S").strip().upper() or "L40S"
ALLOWED_GPUS = {"L40S", "H100"}
FPS = 24
DEFAULT_FRAMES = 121
MAX_JOBS_PER_CHUNK = 12
MAX_PROMPT_CHARS = 4000
MAX_NEGATIVE_PROMPT_CHARS = 1200
DEFAULT_NEGATIVE_PROMPT = (
    "blurry, hazy, melted, psychedelic, rainbow glitch, oil painting, distorted, "
    "deformed face, extra limbs, low quality, oversaturated, morphing blobs, cartoon, "
    "text, watermark, compression artifacts, foggy, misty, muddy, washed out, "
    "black bar, horizontal stripe, overlay box, subtitle, legible text"
)


def _flow_shift_for(width: int, height: int) -> float:
    """Pin flow_shift=5.0 strictly per yetter-ai/Wan2.2-TI2V-5B-Turbo-Diffusers scheduler_config.json.

    Wan2.2-TI2V-5B-Turbo is Self-Forcing distilled at 720p (1280x704 / 704x1280) with flow_shift=5.0.
    Lowering flow_shift to 3.0 (a Wan2.1 480p setting) shifts the 4 distilled sigmas off-manifold
    and produces melted rainbow/oil-paint corruption.
    """
    _ = (width, height)
    return 5.0

app = modal.App(APP_NAME)
MODEL_VOL = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
AUTH_SECRET = modal.Secret.from_name("lenxiq-worker-auth", required_keys=["LENXIQ_MODAL_AUTH_TOKEN"])

# Python 3.12 is the pinned CUDA inference image; the owner's local Modal CLI
# can use the installed CPython 3.14.10 independently.
GPU_IMAGE = _attach_local_package(
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg")
    .pip_install(
        "torch==2.8.0",
        "torchvision==0.23.0",
        "diffusers==0.40.0",
        "transformers==5.24.1",
        "tokenizers==0.23.3",
        "accelerate==1.12.0",
        "huggingface_hub==1.33.0",
        "safetensors==0.8.0",
        "sentencepiece==0.2.1",
        "ftfy==6.3.1",
        "regex==2025.11.3",
        "numpy==2.3.5",
        "Pillow==12.3.0",
        "httpx==0.28.1",
    )
)
API_IMAGE = _attach_local_package(
    modal.Image.debian_slim(python_version="3.12").pip_install("fastapi==0.129.0")
)


_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


def _safe_error_message(error: BaseException | str, limit: int = 400) -> str:
    """Return a concise, secret-free error summary safe for HTTP responses."""
    raw = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    cleaned = _URL_QUERY_RE.sub(r"\1?<redacted>", raw)
    cleaned = _BEARER_RE.sub("Bearer <redacted>", cleaned)
    token = os.environ.get("LENXIQ_MODAL_AUTH_TOKEN", "").strip()
    if token:
        cleaned = cleaned.replace(token, "<redacted>")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return "Unexpected error."
    return cleaned[:limit]


def _validate_job(job: object) -> dict[str, Any]:
    if not isinstance(job, dict):
        raise ValueError("Every render job must be a JSON object.")
    beat_id = job.get("beat_id")
    prompt = job.get("prompt")
    if not isinstance(beat_id, str) or not beat_id.strip() or len(beat_id) > 160:
        raise ValueError("Each render job needs a beat_id of at most 160 characters.")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"Each prompt must contain 1–{MAX_PROMPT_CHARS} characters.")

    width, height = job.get("width", 1280), job.get("height", 704)
    frames, fps = job.get("frames", DEFAULT_FRAMES), job.get("fps", FPS)
    if type(width) is not int or type(height) is not int or min(width, height) < 32:
        raise ValueError("Video dimensions must be positive integers of at least 32 pixels.")
    # TI2V-5B has a 16x spatial VAE and 2x patchification: both sides must
    # be multiples of 32. Reject instead of silently resizing a billable job.
    if width % 32 or height % 32:
        raise ValueError("Wan2.2-TI2V-5B width and height must be multiples of 32.")
    if width * height > 1280 * 704:
        raise ValueError("This worker is capped at the model's 1280×704 trained area.")
    if type(frames) is not int or not 5 <= frames <= 121 or (frames - 1) % 4:
        raise ValueError("Frame count must be 4k+1 and between 5 and 121 frames.")
    if type(fps) is not int or fps != FPS:
        raise ValueError("Wan2.2-TI2V-5B output is fixed at 24 fps.")
    seed = job.get("seed", 0)
    if seed is None:
        seed = 0
    if type(seed) is not int:
        raise ValueError("seed must be an integer.")
    dry_run = job.get("dry_run", False)
    if type(dry_run) is not bool:
        raise ValueError("dry_run must be a boolean.")
    put_url = job.get("r2_put_url")
    if not dry_run and not isinstance(put_url, str):
        raise ValueError("A non-dry-run render needs an R2 presigned r2_put_url.")
    if isinstance(put_url, str):
        parsed = urlsplit(put_url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("r2_put_url must be an HTTPS presigned URL.")
    headers = job.get("r2_put_headers", {})
    if not isinstance(headers, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
        raise ValueError("r2_put_headers must be a string-to-string object.")
    mode = job.get("mode")
    if mode is not None and mode not in ("t2v", "i2v"):
        raise ValueError("mode must be t2v or i2v when provided.")
    image_url = job.get("image_url")
    if image_url is not None:
        if not isinstance(image_url, str) or len(image_url) > 2048:
            raise ValueError("image_url must be a string of at most 2048 characters.")
        parsed_image = urlsplit(image_url)
        if parsed_image.scheme != "https" or not parsed_image.netloc or parsed_image.username or parsed_image.password:
            raise ValueError("image_url must be an HTTPS URL.")
    negative_prompt = job.get("negative_prompt")
    if negative_prompt is not None and (not isinstance(negative_prompt, str) or len(negative_prompt) > MAX_NEGATIVE_PROMPT_CHARS):
        raise ValueError(f"negative_prompt must be a string of at most {MAX_NEGATIVE_PROMPT_CHARS} characters.")
    num_inference_steps = job.get("num_inference_steps", 4)
    if type(num_inference_steps) is not int or not 1 <= num_inference_steps <= 50:
        raise ValueError("num_inference_steps must be an integer between 1 and 50.")
    guidance_scale = job.get("guidance_scale", 1.0)
    if isinstance(guidance_scale, bool) or not isinstance(guidance_scale, (int, float)) or not 0.0 <= float(guidance_scale) <= 12.0:
        raise ValueError("guidance_scale must be a number between 0.0 and 12.0.")
    use_keyframe = job.get("use_keyframe", True)
    if type(use_keyframe) is not bool:
        raise ValueError("use_keyframe must be a boolean.")

    return {
        **job,
        "beat_id": beat_id.strip(),
        "prompt": prompt.strip(),
        "negative_prompt": (negative_prompt.strip() if isinstance(negative_prompt, str) and negative_prompt.strip() else DEFAULT_NEGATIVE_PROMPT),
        "width": width,
        "height": height,
        "frames": frames,
        "fps": fps,
        "seed": seed,
        "dry_run": dry_run,
        "num_inference_steps": num_inference_steps,
        "guidance_scale": float(guidance_scale),
        "use_keyframe": use_keyframe,
        "r2_put_headers": headers,
        **({"mode": mode} if mode is not None else {}),
    }


def _condense_for_keyframe(prompt: str) -> str:
    """Distill a Cinema motion prompt into a subject-first still prompt fitting SDXL's 77-token CLIP window."""
    text = re.sub(r"\s+", " ", str(prompt or "")).strip()
    if not text:
        return "photorealistic 35mm cinema still, razor-sharp focus, volumetric lighting"
    section_re = re.compile(r"\b(Camera move|Subject & action|Setting|Lighting|Style)\s*:", re.I)
    matches = list(section_re.finditer(text))
    if matches:
        sections: dict[str, str] = {}
        for idx, m in enumerate(matches):
            key = m.group(1).lower()
            start = m.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
            sections[key] = text[start:end].strip(" .;,")
        ordered = [
            sections.get("subject & action", ""),
            sections.get("setting", ""),
            sections.get("lighting", ""),
        ]
        core = ", ".join(part for part in ordered if part)
    else:
        core = text
    # Remove camera-motion verbs that belong to Stage B I2V, not a still photograph.
    core = re.sub(
        r"\b(?:gliding slowly|smooth steady dolly[- ]?(?:in|out|back)|slow dolly[- ]?(?:in|out|back)|"
        r"lateral tracking glide|gentle controlled arc|slow pull[- ]?back)\b",
        "",
        core,
        flags=re.I,
    )
    core = re.sub(r"\s+", " ", core).strip(" ,;.")
    words = core.split()
    if len(words) > 56:
        core = " ".join(words[:56]).rstrip(",;:")
    return f"{core}, photorealistic 35mm film still, razor-sharp focus, crisp detail, natural lighting"


def parse_submit_payload(body: object) -> list[dict[str, Any]]:
    """Validate and normalize the JSON payload sent to POST /submit."""
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object.")
    jobs = body.get("jobs")
    if not isinstance(jobs, list) or not jobs or len(jobs) > MAX_JOBS_PER_CHUNK:
        raise ValueError(f"jobs must contain 1–{MAX_JOBS_PER_CHUNK} beats.")
    return [_validate_job(job) for job in jobs]


def _uint8_frame(frame: Any) -> Any:
    import numpy as np

    array = np.asarray(frame)
    if array.ndim != 3 or array.shape[2] != 3:
        raise ValueError("Wan returned a frame that is not RGB.")
    if array.dtype != np.uint8:
        if array.size and float(array.max()) <= 1.0:
            array = np.rint(np.clip(array, 0.0, 1.0) * 255.0)
        else:
            array = np.rint(np.clip(array, 0.0, 255.0))
        array = array.astype(np.uint8)
    return np.ascontiguousarray(array)


def _encode_h264(frames: list[Any], path: Path, width: int, height: int, fps: int) -> None:
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s:v", f"{width}x{height}", "-r", str(fps),
        "-i", "pipe:0", "-an",
        "-vf", "scale=in_range=pc:out_color_matrix=bt709:out_range=tv",
        "-r", str(fps), "-fps_mode", "cfr",
        "-c:v", "libx264", "-preset", "fast", "-crf", "17", "-bf", "0",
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
        raise RuntimeError("H.264 encoding failed: " + stderr.decode("utf-8", errors="replace")[-800:])


def _upload_r2(job: dict[str, Any], path: Path) -> None:
    import httpx

    headers = {"Content-Type": "video/mp4", **job["r2_put_headers"]}
    timeout = httpx.Timeout(180.0, connect=15.0)
    # Read bytes so httpx sends an exact Content-Length header rather than
    # Transfer-Encoding: chunked, which Cloudflare R2 presigned PUT rejects.
    # A presigned URL is a bearer capability: never log it or follow redirects.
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


@app.cls(
    image=GPU_IMAGE,
    gpu=DEFAULT_GPU,
    volumes={"/models": MODEL_VOL},
    cpu=4,
    memory=49152,
    scaledown_window=25,
    max_containers=4,
    timeout=900,
    startup_timeout=600,
    retries=0,
    enable_memory_snapshot=True,
)
class Wan22Engine:
    """One warm Wan model; sequentially render a scene's short beat list."""

    @modal.enter(snap=True)
    def prepare_cpu_snapshot(self) -> None:
        # Import-only CPU snapshot. Modal GPU memory snapshots remain disabled:
        # the official feature is Alpha and was not verified stable for Wan.
        import torch  # noqa: F401
        import diffusers  # noqa: F401

    @modal.enter(snap=False)
    def load_model(self) -> None:
        import torch
        from diffusers import AutoencoderKLWan, UniPCMultistepScheduler, WanImageToVideoPipeline, WanPipeline

        if DEFAULT_GPU not in ALLOWED_GPUS:
            raise RuntimeError("LENXIQ_WAN_GPU must be L40S or H100.")
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        MODEL_VOL.reload()
        marker = MODEL_DIR / ".lenxiq-weights.json"
        if not marker.is_file():
            raise RuntimeError("Wan model Volume is empty. Run modal_worker/download_weights.py first.")
        if not (MODEL_DIR / "transformer/diffusion_pytorch_model-00001-of-00002.safetensors").is_file():
            raise RuntimeError("Wan transformer shards are missing. Re-run the weight downloader.")

        self.device = "cuda"
        # Load the 3D video VAE in float32 per Diffusers Wan guidance to prevent
        # bfloat16 VAE decode haze, shadow banding, and soft detail, while keeping
        # the 5B transformer in bfloat16 for fast L40S throughput.
        # IMPORTANT: Do NOT call vae.enable_tiling() or vae.enable_slicing() on
        # AutoencoderKLWan — tiled 3D causal VAE decoding causes tile-boundary
        # color/normalization corruption and mosaic seams. Single-pipeline CPU offload
        # gives >35 GB L40S VRAM headroom for clean full-frame FP32 VAE decode.
        vae = AutoencoderKLWan.from_pretrained(
            str(MODEL_DIR),
            subfolder="vae",
            torch_dtype=torch.float32,
            local_files_only=True,
        )
        self.t2v = WanPipeline.from_pretrained(
            str(MODEL_DIR),
            vae=vae,
            torch_dtype=torch.bfloat16,
            local_files_only=True,
        )
        scheduler = UniPCMultistepScheduler.from_config(self.t2v.scheduler.config, flow_shift=5.0)
        self.schedulers = {5.0: scheduler}
        self.t2v.scheduler = scheduler
        # Share the loaded 5B transformer, float32 VAE, tokenizer and text encoder
        # rather than keeping duplicate T2V/I2V weights resident on the GPU.
        self.i2v = WanImageToVideoPipeline(
            tokenizer=self.t2v.tokenizer,
            text_encoder=self.t2v.text_encoder,
            vae=self.t2v.vae,
            scheduler=scheduler,
            image_processor=None,
            image_encoder=None,
            transformer=self.t2v.transformer,
            transformer_2=None,
            boundary_ratio=None,
            expand_timesteps=True,
        )
        self._placement_mode = "gpu_resident"
        self.t2v.to(self.device)
        self.i2v.to(self.device)
        self.keyframe_pipe = None
        self.torch = torch

    def _load_keyframe_pipe(self) -> Any:
        if getattr(self, "keyframe_pipe", None) is not None:
            return self.keyframe_pipe
        marker = KEYFRAME_MODEL_DIR / ".lenxiq-keyframe.json"
        if not marker.is_file():
            return None
        from diffusers import AutoencoderKL, DPMSolverSinglestepScheduler, StableDiffusionXLPipeline

        kf_vae = AutoencoderKL.from_pretrained(
            str(KEYFRAME_MODEL_DIR),
            subfolder="vae",
            torch_dtype=self.torch.float32,
            local_files_only=True,
        )
        pipe = StableDiffusionXLPipeline.from_pretrained(
            str(KEYFRAME_MODEL_DIR),
            vae=kf_vae,
            torch_dtype=self.torch.float16,
            variant="fp16",
            use_safetensors=True,
            add_watermarker=False,
            local_files_only=True,
        )
        pipe.scheduler = DPMSolverSinglestepScheduler.from_config(
            pipe.scheduler.config,
            use_karras_sigmas=True,
        )
        pipe.set_progress_bar_config(disable=True)
        self.keyframe_pipe = pipe
        print(f"[wan22] loaded Stage A keyframe model {KEYFRAME_HF_REPO}", flush=True)
        return pipe

    def _generate_keyframe(
        self,
        prompt: str,
        negative_prompt: str,
        width: int,
        height: int,
        seed: int,
    ) -> tuple[Any | None, float]:
        pipe = self._load_keyframe_pipe()
        if pipe is None:
            return None, 0.0
        # Move Wan2.2 off GPU before Stage A keyframe generation so L40S stays well under VRAM limits.
        self._clear_pipeline_hooks()
        self.t2v.to("cpu")
        self._placement_mode = "cpu"
        self.torch.cuda.empty_cache()

        start_ev = self.torch.cuda.Event(enable_timing=True)
        end_ev = self.torch.cuda.Event(enable_timing=True)
        kf_prompt = _condense_for_keyframe(prompt)
        kf_neg = f"{KEYFRAME_NEGATIVE_PROMPT}, {negative_prompt}"[:900]
        try:
            pipe.to(self.device)
            # Keep SDXL VAE in float32 to guarantee zero NaN/black-box decode glitches
            pipe.vae.to(dtype=self.torch.float32)
            generator = self.torch.Generator(device=self.device).manual_seed(int(seed))
            start_ev.record()
            with self.torch.inference_mode():
                image = pipe(
                    prompt=kf_prompt,
                    negative_prompt=kf_neg,
                    width=width,
                    height=height,
                    num_inference_steps=6,
                    guidance_scale=2.0,
                    generator=generator,
                ).images[0].convert("RGB")
            self.torch.cuda.synchronize()
            end_ev.record()
            self.torch.cuda.synchronize()
            kf_gpu_s = float(start_ev.elapsed_time(end_ev)) / 1000.0
            print(f"[wan22] Stage A keyframe rendered {width}x{height} in {kf_gpu_s:.2f}s prompt={kf_prompt[:110]}", flush=True)
            return image, kf_gpu_s
        finally:
            pipe.to("cpu")
            self.torch.cuda.empty_cache()

    def _clear_pipeline_hooks(self) -> None:
        for pipe in (self.t2v, self.i2v):
            remove_hooks = getattr(pipe, "remove_all_hooks", None)
            if callable(remove_hooks):
                try:
                    remove_hooks()
                except Exception:
                    pass

    def _select_pipeline_placement(self, *, use_i2v: bool, high_res: bool) -> Any:
        """Select fast GPU-resident mode for 480p or single-pipeline CPU offload for crisp 720p on L40S."""
        target = ("offload_i2v" if use_i2v else "offload_t2v") if high_res else "gpu_resident"
        active_pipe = self.i2v if use_i2v else self.t2v
        if getattr(self, "_placement_mode", None) != target:
            self._clear_pipeline_hooks()
            if high_res:
                # Move shared UMT5 text_encoder (~11 GB), 5B transformer (~10 GB), and FP32 VAE to CPU,
                # then hook ONLY the active single pipeline so L40S has >35 GB headroom for 1280x704!
                self.t2v.to("cpu")
                self.torch.cuda.empty_cache()
                active_pipe.enable_model_cpu_offload(device=self.device)
                print(f"[wan22] switched to single-pipeline CPU-offload mode ({target}) for 720p headroom", flush=True)
            else:
                self.t2v.to(self.device)
                self.i2v.to(self.device)
            self._placement_mode = target
        return active_pipe

    @modal.method()
    def render_chunk(self, jobs: list[dict]) -> list[dict]:
        import contextlib
        import numpy as np
        from PIL import Image

        if not isinstance(jobs, list) or not jobs or len(jobs) > MAX_JOBS_PER_CHUNK:
            raise ValueError(f"jobs must contain between 1 and {MAX_JOBS_PER_CHUNK} beats.")
        validated = [_validate_job(job) for job in jobs]
        results: list[dict] = []
        previous_last_frame = None

        for index, job in enumerate(validated):
            started = time.perf_counter()
            gpu_seconds = 0.0
            peak_vram_gb = 0.0
            width, height = job["width"], job["height"]
            frame_count = job["frames"]
            local_mp4: Path | None = None
            frames: list[Any] = []
            try:
                self.torch.cuda.reset_peak_memory_stats()
                start_event = self.torch.cuda.Event(enable_timing=True)
                end_event = self.torch.cuda.Event(enable_timing=True)
                start_event.record()
                generator = self.torch.Generator(device=self.device).manual_seed(
                    int(job.get("seed", 0))
                )
                shift = _flow_shift_for(width, height)
                schedulers = getattr(self, "schedulers", None)
                if isinstance(schedulers, dict) and shift in schedulers:
                    self.t2v.scheduler = schedulers[shift]
                    self.i2v.scheduler = schedulers[shift]
                guidance_scale = float(job.get("guidance_scale", 1.0))
                num_inference_steps = int(job.get("num_inference_steps", 4))
                parameters = {
                    "prompt": job["prompt"],
                    "height": height,
                    "width": width,
                    "num_frames": frame_count,
                    "num_inference_steps": num_inference_steps,
                    "guidance_scale": guidance_scale,
                    "generator": generator,
                    "output_type": "np",
                }
                if guidance_scale > 1.0 and job.get("negative_prompt"):
                    parameters["negative_prompt"] = job["negative_prompt"]
                # Explicit per-job image_url (host-loop generation) takes precedence over
                # Stage A keyframe generation and chain conditioning.
                init_image = None
                kf_gpu_seconds = 0.0
                mode_used = "t2v"
                explicit_url = job.get("image_url")
                if isinstance(explicit_url, str) and explicit_url.startswith("https://"):
                    import io as _io
                    import urllib.request as _urlrequest

                    with _urlrequest.urlopen(explicit_url, timeout=60) as response:
                        raw_image = response.read()
                    with Image.open(_io.BytesIO(raw_image)) as opened:
                        init_image = opened.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
                    mode_used = "i2v_explicit"
                elif previous_last_frame is not None and job.get("mode", "i2v") == "i2v":
                    mode_used = "i2v_chain"
                elif job.get("use_keyframe", True):
                    # 2-Stage Keyframe-Anchored AI Cinema: Stage A (RealVisXL V5.0 Lightning,
                    # 6 steps, CFG=2.0 with full negative prompt) generates a razor-sharp
                    # photorealistic 720p keyframe; Stage B (Wan2.2-TI2V-5B-Turbo I2V) animates
                    # it with smooth physically grounded camera motion.
                    kf_img, kf_gpu_seconds = self._generate_keyframe(
                        job["prompt"],
                        job["negative_prompt"],
                        width,
                        height,
                        int(job.get("seed", 0)),
                    )
                    if kf_img is not None:
                        init_image = kf_img
                        mode_used = "keyframe_i2v"

                use_i2v = init_image is not None or (previous_last_frame is not None and job.get("mode", "i2v") == "i2v")
                high_res = (width * height) > (864 * 512)
                active_pipe = self._select_pipeline_placement(use_i2v=use_i2v, high_res=high_res)
                # Restart CUDA timing around Stage B Wan2.2 so total gpu_seconds = Stage A + Stage B.
                start_event.record()
                infer_ctx = self.torch.inference_mode() if hasattr(self.torch, "inference_mode") else contextlib.nullcontext()
                with infer_ctx:
                    if not use_i2v:
                        output = active_pipe(**parameters)
                    else:
                        output = active_pipe(image=init_image if init_image is not None else previous_last_frame, **parameters)
                self.torch.cuda.synchronize()
                end_event.record()
                self.torch.cuda.synchronize()
                wan_gpu_seconds = float(start_event.elapsed_time(end_event)) / 1000.0
                gpu_seconds = kf_gpu_seconds + wan_gpu_seconds
                peak_vram_gb = float(self.torch.cuda.max_memory_reserved()) / (1024**3)

                raw_frames = output.frames[0]
                frames = [_uint8_frame(frame) for frame in raw_frames]
                if not frames:
                    raise RuntimeError("Wan returned no frames.")
                actual_height, actual_width = frames[-1].shape[:2]
                if (actual_width, actual_height) != (width, height):
                    raise RuntimeError(
                        f"Wan returned {actual_width}x{actual_height}; requested {width}x{height}."
                    )
                frame_count = len(frames)
                # Preserve the last decoded, clean RGB frame in process RAM for
                # the next I2V beat; the temporary MP4 is never a conditioning input.
                previous_last_frame = Image.fromarray(np.array(frames[-1], copy=True), mode="RGB")

                handle = tempfile.NamedTemporaryFile(prefix="lenxiq-wan-", suffix=".mp4", delete=False)
                local_mp4 = Path(handle.name)
                handle.close()
                _encode_h264(frames, local_mp4, width, height, job["fps"])
                status = "dry_run" if job["dry_run"] else "uploaded"
                if not job["dry_run"]:
                    _upload_r2(job, local_mp4)

                results.append({
                    "beat_id": job["beat_id"],
                    "status": status,
                    "gpu_seconds": round(gpu_seconds, 3),
                    "keyframe_gpu_seconds": round(kf_gpu_seconds, 3),
                    "width": width,
                    "height": height,
                    "frames": frame_count,
                    "fps": job["fps"],
                    "checkpoint_id": HF_REPO_ID,
                    "keyframe_checkpoint_id": KEYFRAME_HF_REPO if mode_used == "keyframe_i2v" else None,
                    "mode_used": mode_used,
                    "flow_shift": shift,
                    "num_inference_steps": num_inference_steps,
                    "guidance_scale": guidance_scale,
                    "vae_tiling": False,
                    "vae_dtype": "float32",
                    "transformer_dtype": "bfloat16",
                    "cpu_offload": high_res,
                    "error": None,
                    "peak_vram_gb": round(peak_vram_gb, 3),
                })
            except Exception as error:
                with self.torch.cuda.device(self.device):
                    self.torch.cuda.empty_cache()
                results.append({
                    "beat_id": job["beat_id"],
                    "status": "failed",
                    "gpu_seconds": round(gpu_seconds, 3),
                    "width": width,
                    "height": height,
                    "frames": frame_count,
                    "error": _safe_error_message(error, limit=1000),
                    "peak_vram_gb": round(peak_vram_gb, 3),
                })
            finally:
                if local_mp4 is not None:
                    local_mp4.unlink(missing_ok=True)
                del frames
                if index + 1 < len(validated):
                    # Retain only the PIL conditioning frame between beats.
                    self.torch.cuda.empty_cache()

        return results


@app.cls(
    image=MUSETALK_IMAGE,
    # Ordered GPU fallback pool: schedules immediately on L4, A10G, T4, or L40S instead of
    # sitting in a 25-minute queue when a single GPU SKU is temporarily out of capacity.
    gpu=MUSETALK_GPU_FALLBACK,
    volumes={str(MUSETALK_MODELS_ROOT): MUSETALK_VOL},
    cpu=4,
    memory=16384,
    scaledown_window=30,
    max_containers=2,
    timeout=1200,
    startup_timeout=600,
    retries=0,
    enable_memory_snapshot=True,
)
class MuseTalkEngine:
    """One warm L4/T4 MuseTalk v1.5 worker processing selective speaking turns."""

    @modal.enter(snap=True)
    def prepare_cpu_snapshot(self) -> None:
        self._runtime = MuseTalkRuntime()
        self._runtime.prepare_cpu_snapshot()

    @modal.enter(snap=False)
    def load_models(self) -> None:
        if getattr(self, "_runtime", None) is None:
            self._runtime = MuseTalkRuntime()
        self._runtime.load_models()

    @modal.method()
    def render_batch(self, jobs: list[dict]) -> list[dict]:
        return self._runtime.render_batch(jobs)

    @modal.method()
    def polish_face_loops(self, jobs: list[dict]) -> list[dict]:
        return self._runtime.polish_face_loops(jobs)


@app.cls(
    image=DITTO_IMAGE,
    gpu=DITTO_GPU_FALLBACK,
    volumes={str(DITTO_MODELS_ROOT): DITTO_VOL},
    cpu=4,
    memory=16384,
    scaledown_window=30,
    max_containers=2,
    timeout=1200,
    startup_timeout=600,
    retries=0,
    enable_memory_snapshot=True,
)
class DittoEngine:
    """One warm Ditto TalkingHead (PyTorch / LivePortrait) worker for natural head/eye/body speech animation."""

    @modal.enter(snap=True)
    def prepare_cpu_snapshot(self) -> None:
        self._runtime = DittoRuntime()
        self._runtime.prepare_cpu_snapshot()

    @modal.enter(snap=False)
    def load_models(self) -> None:
        if getattr(self, "_runtime", None) is None:
            self._runtime = DittoRuntime()
        self._runtime.load_models()

    @modal.method()
    def render_batch(self, jobs: list[dict]) -> list[dict]:
        return self._runtime.render_batch(jobs)

    @modal.method()
    def polish_face_loops(self, jobs: list[dict]) -> list[dict]:
        return self._runtime.polish_face_loops(jobs)


def _create_fastapi_app(
    spawn_render: Any = None,
    get_function_call: Any = None,
    spawn_lipsync: Any = None,
    spawn_ditto: Any = None,
    spawn_polish: Any = None,
):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    web = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def error_response(status_code: int, stage: str, message: str) -> JSONResponse:
        safe = _safe_error_message(message)
        return JSONResponse(
            status_code=status_code,
            content={"ok": False, "stage": stage, "error": safe, "detail": safe},
        )

    @web.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict):
            stage = str(exc.detail.get("stage") or "http")
            message = str(exc.detail.get("error") or exc.detail.get("detail") or "Request failed.")
        else:
            stage = "auth" if exc.status_code == 401 else "request"
            message = str(exc.detail or "Request failed.")
        return error_response(exc.status_code, stage, message)

    @web.exception_handler(Exception)
    async def handle_unexpected_exception(_request: Request, exc: Exception) -> JSONResponse:
        return error_response(500, "unhandled", _safe_error_message(exc))

    def authorize(request: Request) -> None:
        expected = os.environ.get("LENXIQ_MODAL_AUTH_TOKEN", "").strip()
        supplied = request.headers.get("authorization", "")
        bearer = supplied[7:].strip() if supplied.lower().startswith("bearer ") else ""
        if not expected:
            raise HTTPException(
                status_code=500,
                detail={"stage": "auth", "error": "LENXIQ_MODAL_AUTH_TOKEN is not configured on the Modal worker."},
            )
        if not bearer or not hmac.compare_digest(bearer, expected):
            raise HTTPException(status_code=401, detail={"stage": "auth", "error": "Unauthorized"})

    async def poll_call_status(call_id: str) -> dict[str, Any] | JSONResponse:
        if not re.fullmatch(r"fc-[A-Za-z0-9]+", call_id):
            return error_response(400, "validate_call_id", "call_id is invalid.")
        try:
            lookup = get_function_call if get_function_call is not None else modal.FunctionCall.from_id
            call = lookup(call_id)
            get_aio = getattr(getattr(call, "get", None), "aio", None)
            if callable(get_aio):
                results = await get_aio(timeout=0)
            else:
                results = call.get(timeout=0)
            return {"status": "completed", "results": results}
        except TimeoutError:
            return {"status": "running"}
        except Exception as error:
            return {"status": "failed", "stage": "poll_status", "error": _safe_error_message(error, limit=1000)}

    @web.post("/submit")
    async def submit(request: Request):
        authorize(request)
        try:
            body = await request.json()
        except Exception:
            return error_response(400, "parse_json", "Expected a JSON body.")
        try:
            validated_jobs = parse_submit_payload(body)
        except ValueError as error:
            return error_response(400, "validate_payload", str(error))
        try:
            spawner = spawn_render if spawn_render is not None else Wan22Engine().render_chunk.spawn
            spawn_aio = getattr(spawner, "aio", None)
            call = await spawn_aio(validated_jobs) if callable(spawn_aio) else spawner(validated_jobs)
        except Exception as error:
            return error_response(500, "spawn_render", _safe_error_message(error))
        return {"call_id": call.object_id}

    @web.get("/status")
    async def status(request: Request, call_id: str = ""):
        authorize(request)
        return await poll_call_status(call_id)

    @web.post("/lipsync/submit")
    async def lipsync_submit(request: Request):
        authorize(request)
        try:
            body = await request.json()
        except Exception:
            return error_response(400, "parse_json", "Expected a JSON body.")
        try:
            validated_jobs = parse_lipsync_submit_payload(body)
        except ValueError as error:
            return error_response(400, "validate_payload", str(error))
        try:
            spawner = spawn_lipsync if spawn_lipsync is not None else MuseTalkEngine().render_batch.spawn
            spawn_aio = getattr(spawner, "aio", None)
            call = await spawn_aio(validated_jobs) if callable(spawn_aio) else spawner(validated_jobs)
        except Exception as error:
            return error_response(500, "spawn_lipsync", _safe_error_message(error))
        return {"call_id": call.object_id}

    @web.get("/lipsync/status")
    async def lipsync_status(request: Request, call_id: str = ""):
        authorize(request)
        return await poll_call_status(call_id)

    @web.post("/lipsync/polish")
    async def lipsync_polish(request: Request):
        authorize(request)
        try:
            body = await request.json()
        except Exception:
            return error_response(400, "parse_json", "Expected a JSON body.")
        try:
            validated_jobs = parse_polish_submit_payload(body)
        except ValueError as error:
            return error_response(400, "validate_payload", str(error))
        try:
            spawner = spawn_polish if spawn_polish is not None else MuseTalkEngine().polish_face_loops.spawn
            spawn_aio = getattr(spawner, "aio", None)
            call = await spawn_aio(validated_jobs) if callable(spawn_aio) else spawner(validated_jobs)
        except Exception as error:
            return error_response(500, "spawn_polish", _safe_error_message(error))
        return {"call_id": call.object_id}

    @web.post("/ditto/submit")
    async def ditto_submit(request: Request):
        authorize(request)
        try:
            body = await request.json()
        except Exception:
            return error_response(400, "parse_json", "Expected a JSON body.")
        try:
            validated_jobs = parse_ditto_submit_payload(body)
        except ValueError as error:
            return error_response(400, "validate_payload", str(error))
        try:
            spawner = spawn_ditto if spawn_ditto is not None else DittoEngine().render_batch.spawn
            spawn_aio = getattr(spawner, "aio", None)
            call = await spawn_aio(validated_jobs) if callable(spawn_aio) else spawner(validated_jobs)
        except Exception as error:
            return error_response(500, "spawn_ditto", _safe_error_message(error))
        return {"call_id": call.object_id}

    @web.get("/ditto/status")
    async def ditto_status(request: Request, call_id: str = ""):
        authorize(request)
        return await poll_call_status(call_id)

    return web


@app.function(
    image=API_IMAGE,
    secrets=[AUTH_SECRET],
    cpu=0.25,
    memory=256,
    scaledown_window=15,
    timeout=30,
)
@modal.asgi_app()
def modal_http_app():
    return _create_fastapi_app()
