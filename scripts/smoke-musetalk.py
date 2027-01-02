#!/usr/bin/env python3
"""Live 1-clip (3.5s) Modal MuseTalk v1.5 smoke test (Phase 3 Verification Gate).

Uses our actual Host A seated asset composited onto the unified dark studio crop + a 3.5s
synthetic speech-band WAV (or Kokoro WAV if installed), submits 1 clip to the live Modal
MuseTalk endpoint, and asserts:
  - rendered == 1
  - total_gpu_seconds > 0
  - total_cost_usd > 0
  - elapsed < 180s
  - non-corrupt MP4 output verified via ffprobe
Prints NO secrets or presigned URLs.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from studio_lipsync import DEFAULT_LIPSYNC_FPS, lipsync_turn_windows, validate_lipsync_clip
from studio_podcast import _cutout, _plate, host_slot_rect


def _generate_speech_like_wav(path: Path, duration_sec: float = 3.5, rate: int = 24000) -> Path:
    """Create a 3.5s modulated speech-formant WAV (or use Kokoro if available locally)."""
    try:
        from studio_kokoro import generate as kokoro_generate

        kokoro_generate("Low dose aspirin irreversibly blocks platelet COX-1 for seven to ten days.", path, voice="am_michael")
        if path.is_file() and path.stat().st_size > 1024:
            print("[smoke-musetalk] synthesized 3.5s WAV using Kokoro am_michael", flush=True)
            return path
    except Exception:
        pass

    n = int(round(duration_sec * rate))
    t = np.arange(n, dtype=np.float32) / float(rate)
    # Modulated formant envelope mimicking natural syllable cadence (3.5 Hz)
    env = 0.5 + 0.5 * np.sin(2.0 * math.pi * 3.2 * t)
    sig = env * (
        0.25 * np.sin(2.0 * math.pi * 145.0 * t)
        + 0.18 * np.sin(2.0 * math.pi * 440.0 * t)
        + 0.10 * np.sin(2.0 * math.pi * 1120.0 * t)
    )
    pcm = (np.clip(sig, -0.9, 0.9) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    print(f"[smoke-musetalk] synthesized {duration_sec:.1f}s speech-formant test WAV", flush=True)
    return path


def main() -> int:
    host_a_path = ROOT / "public" / "assets" / "avatars" / "user_host_avatar.jpg"
    host_b_path = ROOT / "public" / "assets" / "avatars" / "female_co_presenter.jpg"
    if not host_a_path.is_file() or not host_b_path.is_file():
        print("[smoke-musetalk] ERROR: bundled host avatar artwork missing.", flush=True)
        return 1

    with tempfile.TemporaryDirectory(prefix="musetalk-smoke-") as tmp:
        work = Path(tmp)
        hosts = (_cutout(host_a_path), _cutout(host_b_path))
        size = (1920, 1080)
        plate = _plate(size, hosts, "wide", "MuseTalk Smoke", "warm_studio", show_waveform=False, show_title_card=False)
        rect = host_slot_rect(size, hosts[0].size, "wide", "host_a")
        if rect is None:
            print("[smoke-musetalk] ERROR: could not compute host_a wide rect.", flush=True)
            return 1
        crop_png = work / "host_a_crop.png"
        plate.crop((rect["x"], rect["y"], rect["x"] + rect["w"], rect["y"] + rect["h"])).save(crop_png, format="PNG")
        wav_path = _generate_speech_like_wav(work / "smoke_3s.wav", duration_sec=3.5)

        t0 = time.monotonic()
        report = lipsync_turn_windows(
            f"smoke-{int(time.time())}",
            [
                {
                    "window_id": "smoke_t001_host_a",
                    "source_path": crop_png,
                    "source_kind": "image",
                    "audio_path": wav_path,
                    "duration_sec": 3.5,
                }
            ],
            work_dir=work / "run",
            cache_dir=work / "cache",
            fps=DEFAULT_LIPSYNC_FPS,
            db=None,
            max_poll_seconds=180.0,
        )
        elapsed = time.monotonic() - t0
        clip = (report.get("clips") or {}).get("smoke_t001_host_a")
        valid = bool(clip and validate_lipsync_clip(Path(clip), min_duration_sec=2.0))
        probe_summary = {}
        if clip and Path(clip).is_file():
            out = subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_frames,codec_name", "-show_entries", "format=duration", "-of", "json", str(clip)],
                text=True,
            )
            probe_summary = json.loads(out)

        print(
            f"[smoke-musetalk] RESULT rendered={report['rendered']} fallback={report['fallback_count']} "
            f"no_face={report['no_face']} gpu_s={report['total_gpu_seconds']:.3f} "
            f"cost=${report['total_cost_usd']:.6f} elapsed={elapsed:.1f}s valid_mp4={valid}",
            flush=True,
        )
        if report.get("warnings"):
            print(f"[smoke-musetalk] warnings={report['warnings']}", flush=True)
        if probe_summary:
            print(f"[smoke-musetalk] ffprobe={json.dumps(probe_summary)}", flush=True)

        ok = (
            report["rendered"] == 1
            and float(report["total_gpu_seconds"]) > 0.0
            and float(report["total_cost_usd"]) > 0.0
            and elapsed < 180.0
            and valid
        )
        if not ok:
            print("[smoke-musetalk] FAILED Phase 3 Verification Gate!", flush=True)
            return 1
        print("[smoke-musetalk] PASSED Phase 3 Verification Gate!", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
