#!/usr/bin/env python3
"""Live 1-clip (3.5s) Modal MuseTalk v1.5 smoke test (Phase 3 + Zero-Grey-Mask Visual Gate).

Uses our actual Host A seated asset composited onto the unified dark studio crop + a 3.5s
speech-band WAV (or Kokoro WAV if installed), submits 1 clip to the live Modal MuseTalk
endpoint, and asserts:
  - rendered == 1
  - total_gpu_seconds > 0
  - total_cost_usd > 0
  - elapsed < 180s
  - non-corrupt MP4 output verified via ffprobe
  - ZERO grey "surgical mask" patch over the mouth: verifies natural warm skin-tone
    saturation/luminance continuity between cheeks and mouth region + genuine lip motion.
Prints NO secrets or presigned URLs.
"""
from __future__ import annotations

import argparse
import colorsys
import json
import math
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from studio_lipsync import DEFAULT_LIPSYNC_FPS, lipsync_turn_windows, validate_lipsync_clip
from studio_podcast import _cutout, _plate, host_slot_rect


def _rgb_hsv_stats(arr: np.ndarray) -> dict[str, Any]:
    """Compute RGB mean, luminance mean, and HSV saturation mean (0..255) for an RGB uint8 patch."""
    f = arr.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin
    sat = np.where(cmax > 1e-3, (delta / np.maximum(cmax, 1e-3)) * 255.0, 0.0)
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return {
        "rgb_mean": [round(float(r.mean()), 1), round(float(g.mean()), 1), round(float(b.mean()), 1)],
        "luma_mean": round(float(luma.mean()), 1),
        "sat_mean": round(float(sat.mean()), 1),
        "rgb_std": round(float(f.std()), 1),
    }


def _inspect_lipsync_visual_quality(
    source_png: Path,
    clip_mp4: Path,
    *,
    work_dir: Path,
    save_compare: Path | None = None,
) -> dict[str, Any]:
    """Extract mid-speech frames from the lip-synced MP4 and verify zero grey-mask artifacts."""
    src_img = Image.open(source_png).convert("RGB")
    src_arr = np.asarray(src_img, dtype=np.uint8)
    h, w = src_arr.shape[:2]

    # Sample 4 frames across the speech window to catch peak open-mouth motion & verify skin continuity.
    sampled_arrays: list[np.ndarray] = []
    for idx, ts in enumerate((0.6, 1.3, 2.0, 2.7)):
        frame_path = work_dir / f"smoke_frame_{idx}.png"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(clip_mp4), "-frames:v", "1", str(frame_path)],
            check=True,
            timeout=30,
        )
        if frame_path.is_file():
            im = Image.open(frame_path).convert("RGB")
            if im.size != (w, h):
                im = im.resize((w, h), Image.Resampling.LANCZOS)
            sampled_arrays.append(np.asarray(im, dtype=np.uint8))

    if not sampled_arrays:
        return {"passed": False, "reason": "No frames extracted from lip-sync MP4."}

    # Locate the active mouth/lower-face patch automatically by maximum delta against source,
    # falling back to Host A's known face region inside the wide slot crop.
    diffs = [np.abs(fr.astype(np.float32) - src_arr.astype(np.float32)).mean(axis=2) for fr in sampled_arrays]
    peak_idx = int(np.argmax([float(d.mean()) for d in diffs]))
    best_arr = sampled_arrays[peak_idx]
    diff_map = diffs[peak_idx]

    ys, xs = np.where(diff_map > max(4.0, float(np.percentile(diff_map, 97))))
    if xs.size >= 40:
        mx1, mx2 = int(np.percentile(xs, 10)), int(np.percentile(xs, 90))
        my1, my2 = int(np.percentile(ys, 10)), int(np.percentile(ys, 90))
    else:
        mx1, mx2 = int(w * 0.38), int(w * 0.60)
        my1, my2 = int(h * 0.22), int(h * 0.34)
    mx2 = max(mx1 + 16, min(w, mx2))
    my2 = max(my1 + 12, min(h, my2))

    # Reference cheek/upper-face patch immediately above the active lower-face zone.
    mh = my2 - my1
    cy1 = max(0, my1 - mh)
    cy2 = max(cy1 + 12, my1 - max(2, mh // 6))

    src_mouth = _rgb_hsv_stats(src_arr[my1:my2, mx1:mx2])
    sync_mouth = _rgb_hsv_stats(best_arr[my1:my2, mx1:mx2])
    sync_cheek = _rgb_hsv_stats(best_arr[cy1:cy2, mx1:mx2])
    mouth_motion = round(float(diff_map[my1:my2, mx1:mx2].mean()), 2)

    # Zero-grey-mask assertions:
    # 1. Lower-face skin saturation must stay close to source/cheek saturation (grey #808080 mask collapses sat -> <18).
    sat_floor = max(18.0, min(src_mouth["sat_mean"], sync_cheek["sat_mean"]) * 0.50)
    luma_delta = round(abs(sync_mouth["luma_mean"] - src_mouth["luma_mean"]), 1)
    # 2. Warm skin tones maintain R > B (grey patch collapses R-B -> ~0).
    src_rb = src_mouth["rgb_mean"][0] - src_mouth["rgb_mean"][2]
    sync_rb = sync_mouth["rgb_mean"][0] - sync_mouth["rgb_mean"][2]

    passed = (
        sync_mouth["sat_mean"] >= sat_floor
        and luma_delta <= 35.0
        and (src_rb < 15.0 or sync_rb >= src_rb * 0.45)
        and mouth_motion >= 1.5
    )

    if save_compare is not None:
        save_compare.parent.mkdir(parents=True, exist_ok=True)
        # Side-by-side comparison: Source | Synced Peak | 3x Zoom on Mouth Region
        zoom_box = (max(0, mx1 - 60), max(0, cy1 - 40), min(w, mx2 + 60), min(h, my2 + 50))
        z_src = src_img.crop(zoom_box).resize((w // 2, h // 2), Image.Resampling.LANCZOS)
        z_syn = Image.fromarray(best_arr).crop(zoom_box).resize((w // 2, h // 2), Image.Resampling.LANCZOS)
        comp = Image.new("RGB", (w * 2 + w // 2, h), (13, 15, 19))
        comp.paste(src_img, (0, 0))
        comp.paste(Image.fromarray(best_arr), (w, 0))
        comp.paste(z_src, (w * 2, 0))
        comp.paste(z_syn, (w * 2, h // 2))
        comp.save(save_compare, format="PNG")

    return {
        "passed": passed,
        "mouth_box": [mx1, my1, mx2, my2],
        "src_mouth": src_mouth,
        "sync_mouth": sync_mouth,
        "sync_cheek": sync_cheek,
        "luma_delta": luma_delta,
        "src_rb_warmth": round(src_rb, 1),
        "sync_rb_warmth": round(sync_rb, 1),
        "mouth_motion_mad": mouth_motion,
    }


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
    parser = argparse.ArgumentParser(description="Live 1-clip Modal MuseTalk v1.5 smoke test")
    parser.add_argument("--save-compare", type=Path, default=None, help="Optional path to save side-by-side source vs lip-synced PNG")
    args = parser.parse_args()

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
        visual_check: dict[str, Any] = {"passed": False, "reason": "clip_missing"}
        if clip and Path(clip).is_file():
            out = subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_frames,codec_name", "-show_entries", "format=duration", "-of", "json", str(clip)],
                text=True,
            )
            probe_summary = json.loads(out)
            visual_check = _inspect_lipsync_visual_quality(
                crop_png,
                Path(clip),
                work_dir=work,
                save_compare=args.save_compare,
            )

        print(
            f"[smoke-musetalk] RESULT rendered={report['rendered']} fallback={report['fallback_count']} "
            f"no_face={report['no_face']} gpu_s={report['total_gpu_seconds']:.3f} "
            f"cost=${report['total_cost_usd']:.6f} elapsed={elapsed:.1f}s valid_mp4={valid}",
            flush=True,
        )
        print(f"[smoke-musetalk] VISUAL_CHECK={json.dumps(visual_check)}", flush=True)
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
            and bool(visual_check.get("passed"))
        )
        if not ok:
            print("[smoke-musetalk] FAILED Phase 3 / Zero-Grey-Mask Verification Gate!", flush=True)
            return 1
        print("[smoke-musetalk] PASSED Phase 3 / Zero-Grey-Mask Verification Gate!", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
