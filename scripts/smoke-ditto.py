#!/usr/bin/env python3
"""Live 1-clip (4.0s) Modal Ditto TalkingHead smoke test (Gate 2: Live Close-Up & Motion Proof).

Uses Host A's crisp full-resolution studio portrait composited onto the unified 1920x1080 dark
room + a 4.0s FP32 blended Kokoro WAV (read-only call to existing studio_kokoro), submits 1 clip
to live Modal `/ditto/submit`, extracts 3 frames across the clip (start ~0.3s, mid-speech ~1.8s,
head nod/blink ~3.1s), saves a 3-frame + 3x face close-up sheet, and verifies programmatically:
  - rendered == 1, gpu_s > 0, cost > 0, valid BT.709 H.264 MP4
  - ZERO dark smudge/shadow over mouth or mustache (luma continuity + warm skin saturation)
  - Clear natural mouth articulation + crisp eyes/skin
  - Measurable, smooth, natural head/face/upper-shoulder motion (NOT frozen static, NOT erratic)
Prints NO secrets or presigned URLs.
"""
from __future__ import annotations

import argparse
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
    f = arr.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin
    sat = np.where(cmax > 1e-3, (delta / np.maximum(cmax, 1e-3)) * 255.0, 0.0)
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if luma.shape[0] >= 4 and luma.shape[1] >= 4:
        lap = (
            luma[:-2, 1:-1] + luma[2:, 1:-1] + luma[1:-1, :-2] + luma[1:-1, 2:]
            - 4.0 * luma[1:-1, 1:-1]
        )
        sharpness = float(np.var(lap))
    else:
        sharpness = 0.0
    return {
        "rgb_mean": [round(float(r.mean()), 1), round(float(g.mean()), 1), round(float(b.mean()), 1)],
        "luma_mean": round(float(luma.mean()), 1),
        "sat_mean": round(float(sat.mean()), 1),
        "laplacian_var": round(sharpness, 2),
    }


def _inspect_ditto_3frames(
    source_png: Path,
    clip_mp4: Path,
    *,
    work_dir: Path,
    save_compare: Path | None = None,
) -> dict[str, Any]:
    src_img = Image.open(source_png).convert("RGB")
    src_arr = np.asarray(src_img, dtype=np.uint8)
    h, w = src_arr.shape[:2]

    dur = float(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(clip_mp4)],
            text=True,
        ).strip()
        or 3.5
    )
    timestamps = [
        round(min(0.35, dur * 0.10), 2),
        round(dur * 0.45, 2),
        round(min(dur - 0.25, dur * 0.78), 2),
    ]
    frames: list[np.ndarray] = []
    for idx, ts in enumerate(timestamps):
        fp = work_dir / f"ditto_frame_{idx}.png"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, ts):.2f}", "-i", str(clip_mp4), "-frames:v", "1", str(fp)],
            check=True,
            timeout=30,
        )
        if fp.is_file():
            im = Image.open(fp).convert("RGB")
            if im.size != (w, h):
                im = im.resize((w, h), Image.Resampling.LANCZOS)
            frames.append(np.asarray(im, dtype=np.uint8))

    if len(frames) < 3:
        return {"passed": False, "reason": f"Expected 3 extracted frames, got {len(frames)}"}

    # Host A head/face region inside the wide slot crop (x: 34%-64%, y: 4%-44%)
    fx1, fx2 = int(w * 0.34), int(w * 0.64)
    fy1, fy2 = int(h * 0.04), int(h * 0.44)
    # Mouth/lower-face sub-box (x: 42%-58%, y: 24%-38%)
    mx1, mx2 = int(w * 0.42), int(w * 0.58)
    my1, my2 = int(h * 0.24), int(h * 0.38)

    src_face_stats = _rgb_hsv_stats(src_arr[fy1:fy2, fx1:fx2])
    src_mouth_stats = _rgb_hsv_stats(src_arr[my1:my2, mx1:mx2])
    mid_face_stats = _rgb_hsv_stats(frames[1][fy1:fy2, fx1:fx2])
    mid_mouth_stats = _rgb_hsv_stats(frames[1][my1:my2, mx1:mx2])

    # Inter-frame natural head/face/mouth motion across the 3 sampled frames
    motion_0_1 = float(np.abs(frames[1][fy1:fy2, fx1:fx2].astype(np.float32) - frames[0][fy1:fy2, fx1:fx2].astype(np.float32)).mean())
    motion_1_2 = float(np.abs(frames[2][fy1:fy2, fx1:fx2].astype(np.float32) - frames[1][fy1:fy2, fx1:fx2].astype(np.float32)).mean())
    motion_vs_src = max(
        float(np.abs(fr[fy1:fy2, fx1:fx2].astype(np.float32) - src_arr[fy1:fy2, fx1:fx2].astype(np.float32)).mean())
        for fr in frames
    )
    mouth_motion = max(
        float(np.abs(frames[1][my1:my2, mx1:mx2].astype(np.float32) - frames[0][my1:my2, mx1:mx2].astype(np.float32)).mean()),
        float(np.abs(frames[2][my1:my2, mx1:mx2].astype(np.float32) - frames[1][my1:my2, mx1:mx2].astype(np.float32)).mean()),
    )

    luma_delta = round(abs(mid_mouth_stats["luma_mean"] - src_mouth_stats["luma_mean"]), 1)
    sharpness_ratio = round(mid_face_stats["laplacian_var"] / max(1.0, float(src_face_stats["laplacian_var"])), 3)
    avg_head_motion = round((motion_0_1 + motion_1_2) / 2.0, 2)

    passed = (
        luma_delta <= 28.0
        and mid_mouth_stats["sat_mean"] >= max(18.0, src_mouth_stats["sat_mean"] * 0.50)
        and sharpness_ratio >= 0.35
        and 0.8 <= avg_head_motion <= 18.0
        and mouth_motion >= 2.0
    )

    if save_compare is not None:
        save_compare.parent.mkdir(parents=True, exist_ok=True)
        # Top row: Source | Start | Mid-Speech | Nod/Blink (4 panels)
        # Bottom row: 2.5x Face Close-Up of each of the 4 panels so eyes/mouth/mustache are crystal clear!
        pw, ph = w // 2, h // 2
        sheet = Image.new("RGB", (pw * 4, ph * 2), (13, 15, 19))
        zoom_box = (max(0, fx1 - 30), max(0, fy1 - 10), min(w, fx2 + 30), min(h, fy2 + 30))
        panels = [src_img, *[Image.fromarray(fr) for fr in frames]]
        for col, im in enumerate(panels):
            sheet.paste(im.resize((pw, ph), Image.Resampling.LANCZOS), (col * pw, 0))
            sheet.paste(im.crop(zoom_box).resize((pw, ph), Image.Resampling.LANCZOS), (col * pw, ph))
        sheet.save(save_compare, format="PNG")

    return {
        "passed": passed,
        "timestamps_sec": timestamps,
        "src_mouth": src_mouth_stats,
        "mid_mouth": mid_mouth_stats,
        "src_face": src_face_stats,
        "mid_face": mid_face_stats,
        "luma_delta": luma_delta,
        "sharpness_ratio": sharpness_ratio,
        "head_motion_0_1_mad": round(motion_0_1, 2),
        "head_motion_1_2_mad": round(motion_1_2, 2),
        "avg_head_motion_mad": avg_head_motion,
        "peak_vs_src_mad": round(motion_vs_src, 2),
        "mouth_motion_mad": round(mouth_motion, 2),
    }


def _generate_4s_kokoro_wav(path: Path) -> Path:
    try:
        from studio_kokoro import DEFAULT_VOICE, generate as kokoro_generate

        kokoro_generate(
            "Because platelets have no nucleus, low-dose aspirin irreversibly blocks COX-1 for seven to ten days.",
            path,
            voice=DEFAULT_VOICE,
        )
        if path.is_file() and path.stat().st_size > 1024:
            print("[smoke-ditto] synthesized 4s WAV using existing FP32 blended Kokoro", flush=True)
            return path
    except Exception as err:
        print(f"[smoke-ditto] Kokoro unavailable ({err}); using formant fallback WAV", flush=True)

    rate = 24000
    n = int(round(4.0 * rate))
    t = np.arange(n, dtype=np.float32) / float(rate)
    env = 0.5 + 0.5 * np.sin(2.0 * math.pi * 3.2 * t)
    sig = env * (0.25 * np.sin(2.0 * math.pi * 145.0 * t) + 0.16 * np.sin(2.0 * math.pi * 440.0 * t))
    pcm = (np.clip(sig, -0.9, 0.9) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Live 1-clip Modal Ditto TalkingHead smoke test (Gate 2)")
    parser.add_argument("--save-compare", type=Path, default=None, help="Path to save 3-frame + close-up comparison PNG")
    args = parser.parse_args()

    host_a_path = ROOT / "public" / "assets" / "avatars" / "user_host_avatar.jpg"
    host_b_path = ROOT / "public" / "assets" / "avatars" / "female_co_presenter.jpg"
    if not host_a_path.is_file() or not host_b_path.is_file():
        print("[smoke-ditto] ERROR: bundled host avatar artwork missing.", flush=True)
        return 1

    with tempfile.TemporaryDirectory(prefix="ditto-smoke-") as tmp:
        work = Path(tmp)
        hosts = (_cutout(host_a_path), _cutout(host_b_path))
        size = (1920, 1080)
        plate = _plate(size, hosts, "wide", "Ditto Smoke", "warm_studio", show_waveform=False, show_title_card=False)
        rect = host_slot_rect(size, hosts[0].size, "wide", "host_a")
        if rect is None:
            print("[smoke-ditto] ERROR: could not compute host_a wide rect.", flush=True)
            return 1
        crop_png = work / "host_a_crop.png"
        plate.crop((rect["x"], rect["y"], rect["x"] + rect["w"], rect["y"] + rect["h"])).save(crop_png, format="PNG")
        wav_path = _generate_4s_kokoro_wav(work / "smoke_4s.wav")

        t0 = time.monotonic()
        report = lipsync_turn_windows(
            f"ditto-smoke-{int(time.time())}",
            [
                {
                    "window_id": "smoke_ditto_t001_host_a",
                    "source_path": crop_png,
                    "source_kind": "image",
                    "audio_path": wav_path,
                    "duration_sec": 4.5,
                    "motion_preset": "speaking",
                }
            ],
            work_dir=work / "run",
            cache_dir=work / "cache",
            fps=DEFAULT_LIPSYNC_FPS,
            engine="ditto",
            fallback_engine=None,
            db=None,
            max_poll_seconds=240.0,
        )
        elapsed = time.monotonic() - t0
        clip = (report.get("clips") or {}).get("smoke_ditto_t001_host_a")
        valid = bool(clip and validate_lipsync_clip(Path(clip), min_duration_sec=2.0))
        probe_summary = {}
        visual_check: dict[str, Any] = {"passed": False, "reason": "clip_missing"}
        if clip and Path(clip).is_file():
            out = subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_frames,codec_name", "-show_entries", "format=duration", "-of", "json", str(clip)],
                text=True,
            )
            probe_summary = json.loads(out)
            visual_check = _inspect_ditto_3frames(
                crop_png,
                Path(clip),
                work_dir=work,
                save_compare=args.save_compare,
            )

        pose_tel = (report.get("pose_telemetry") or {}).get("smoke_ditto_t001_host_a") or {}
        damped_pitch_range = float(pose_tel.get("damped_pitch_range_deg", 99.0))
        damped_pitch_min = float(pose_tel.get("damped_pitch_min_deg", -99.0))
        damped_pitch_max = float(pose_tel.get("damped_pitch_max_deg", 99.0))
        raw_pitch_vel_p95 = float(pose_tel.get("raw_pitch_vel_p95", 0.0))
        damped_pitch_vel_p95 = float(pose_tel.get("damped_pitch_vel_p95", 999.0))
        pose_ok = (
            bool(pose_tel)
            and damped_pitch_range <= 5.0
            and abs(damped_pitch_min) <= 2.51
            and abs(damped_pitch_max) <= 2.51
            and (raw_pitch_vel_p95 <= 0.1 or damped_pitch_vel_p95 <= raw_pitch_vel_p95 * 0.45)
        )

        print(
            f"[smoke-ditto] RESULT engine={report.get('engine')} rendered={report['rendered']} "
            f"fallback={report['fallback_count']} gpu_s={report['total_gpu_seconds']:.3f} "
            f"cost=${report['total_cost_usd']:.6f} elapsed={elapsed:.1f}s valid_mp4={valid}",
            flush=True,
        )
        print(f"[smoke-ditto] POSE_TELEMETRY={json.dumps(pose_tel)} pose_ok={pose_ok}", flush=True)
        print(f"[smoke-ditto] VISUAL_CHECK={json.dumps(visual_check)}", flush=True)
        if report.get("warnings"):
            print(f"[smoke-ditto] warnings={report['warnings']}", flush=True)
        if probe_summary:
            print(f"[smoke-ditto] ffprobe={json.dumps(probe_summary)}", flush=True)

        ok = (
            report["rendered"] == 1
            and float(report["total_gpu_seconds"]) > 0.0
            and float(report["total_cost_usd"]) > 0.0
            and valid
            and pose_ok
            and bool(visual_check.get("passed"))
        )
        if not ok:
            print("[smoke-ditto] FAILED Gate 1 (Ditto Pose Damping + Live Close-Up Proof)!", flush=True)
            return 1
        print("[smoke-ditto] PASSED Gate 1 (Ditto Pose Damping + Live Close-Up Proof)!", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
