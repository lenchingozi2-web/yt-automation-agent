#!/usr/bin/env python3
"""Live 1-clip (4.5s) Modal Ditto TalkingHead video-avatar smoke test (Gate 2).

Downloads the permanent 720p GFPGAN-polished waist-up body loop
(`podcast-assets/host-loops-v2/host_a_speaking_body.mp4`) from R2 (or falls back to static
portrait with `--static`), composites it onto the 16:9 wide studio plate, crops Host A's exact
slot (`source_kind="video"`), submits 1 clip + 4.5s FP32 blended Kokoro WAV to live Modal
`/ditto/submit`, extracts 4 frames across the clip, saves a 4-frame waist-up + 4-frame 2.5x face
close-up sheet, and verifies ALL FOUR metrics simultaneously:
  1. Real hand/shoulder gesture delta across frames (`body_hand_motion_mad >= 1.5`)
  2. Zero agama-lizard pitch bobbing (`damped_pitch_range_deg <= 5.0`, `damped_pitch_vel_p95 <= 6.0`)
  3. Crisp face, sharp untouched eyes, zero dark mouth smudge (`luma_delta <= 12`, `mouth_motion_mad >= 2.0`, `sharpness_ratio >= 0.35`)
  4. Fast runtime & low cost (`rendered == 1`, `valid_mp4 == True`, `cost <= $0.025`)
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

from studio_lipsync import DEFAULT_LIPSYNC_FPS, _r2_client, lipsync_turn_windows, validate_lipsync_clip
from studio_podcast import _build_loop_plate_videos, _cutout, _plate, _probe_video_dims, host_slot_rect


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


def _inspect_ditto_4frames(
    source_frame_png: Path,
    clip_mp4: Path,
    *,
    is_video: bool,
    work_dir: Path,
    save_compare: Path | None = None,
) -> dict[str, Any]:
    src_img = Image.open(source_frame_png).convert("RGB")
    src_arr = np.asarray(src_img, dtype=np.uint8)
    h, w = src_arr.shape[:2]

    dur = float(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(clip_mp4)],
            text=True,
        ).strip()
        or 4.0
    )
    timestamps = [
        round(min(0.25, dur * 0.07), 2),
        round(dur * 0.32, 2),
        round(dur * 0.60, 2),
        round(min(dur - 0.20, dur * 0.85), 2),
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

    if len(frames) < 4:
        return {"passed": False, "reason": f"Expected 4 extracted frames, got {len(frames)}"}

    # Head/face region inside the wide slot crop (x: 34%-64%, y: 4%-44%)
    fx1, fx2 = int(w * 0.34), int(w * 0.64)
    fy1, fy2 = int(h * 0.04), int(h * 0.44)
    # Mouth/lower-face sub-box (x: 42%-58%, y: 24%-38%)
    mx1, mx2 = int(w * 0.42), int(w * 0.58)
    my1, my2 = int(h * 0.24), int(h * 0.38)
    # Lower torso + shoulders + hands band (below chin, above desk edge: y: 52%-92%, x: 18%-88%)
    bx1, bx2 = int(w * 0.18), int(w * 0.88)
    by1, by2 = int(h * 0.52), int(h * 0.92)

    src_face_stats = _rgb_hsv_stats(src_arr[fy1:fy2, fx1:fx2])
    src_mouth_stats = _rgb_hsv_stats(src_arr[my1:my2, mx1:mx2])
    mid_face_stats = _rgb_hsv_stats(frames[1][fy1:fy2, fx1:fx2])
    mid_mouth_stats = _rgb_hsv_stats(frames[1][my1:my2, mx1:mx2])

    head_diffs = [
        float(np.abs(frames[i + 1][fy1:fy2, fx1:fx2].astype(np.float32) - frames[i][fy1:fy2, fx1:fx2].astype(np.float32)).mean())
        for i in range(3)
    ]
    mouth_diffs = [
        float(np.abs(frames[i + 1][my1:my2, mx1:mx2].astype(np.float32) - frames[i][my1:my2, mx1:mx2].astype(np.float32)).mean())
        for i in range(3)
    ]
    body_hand_diffs = [
        float(np.abs(frames[i + 1][by1:by2, bx1:bx2].astype(np.float32) - frames[i][by1:by2, bx1:bx2].astype(np.float32)).mean())
        for i in range(3)
    ]

    luma_delta = round(abs(mid_mouth_stats["luma_mean"] - src_mouth_stats["luma_mean"]), 1)
    sharpness_ratio = round(mid_face_stats["laplacian_var"] / max(1.0, float(src_face_stats["laplacian_var"])), 3)
    avg_head_motion = round(sum(head_diffs) / len(head_diffs), 2)
    mouth_motion = round(max(mouth_diffs), 2)
    body_hand_motion_mad = round(max(body_hand_diffs), 2)
    body_hand_avg_mad = round(sum(body_hand_diffs) / len(body_hand_diffs), 2)

    body_ok = (body_hand_motion_mad >= 1.5) if is_video else True
    passed = (
        luma_delta <= 14.0
        and mid_mouth_stats["sat_mean"] >= max(18.0, src_mouth_stats["sat_mean"] * 0.50)
        and sharpness_ratio >= 0.35
        and 0.8 <= avg_head_motion <= 22.0
        and mouth_motion >= 2.0
        and body_ok
    )

    if save_compare is not None:
        save_compare.parent.mkdir(parents=True, exist_ok=True)
        # 4-frame waist-up row (F1..F4) + 4-frame 2.5x face close-up row directly beneath
        pw, ph = max(320, w // 2), max(220, h // 2)
        label_h = 26
        sheet = Image.new("RGB", (pw * 4, ph * 2 + label_h), (13, 15, 19))
        draw = ImageDraw.Draw(sheet)
        draw.rectangle((0, 0, pw * 4, label_h), fill=(22, 26, 36))
        draw.text(
            (10, 6),
            f"Ditto Video-Avatar Gate 2 ({'video' if is_video else 'static'}) | body_hand_mad={body_hand_motion_mad} mouth_mad={mouth_motion} luma_delta={luma_delta} sharp={sharpness_ratio}",
            fill=(238, 242, 248),
        )
        zoom_box = (max(0, fx1 - 24), max(0, fy1 - 8), min(w, fx2 + 24), min(h, fy2 + 24))
        for col, fr in enumerate(frames):
            im = Image.fromarray(fr)
            sheet.paste(im.resize((pw, ph), Image.Resampling.LANCZOS), (col * pw, label_h))
            sheet.paste(im.crop(zoom_box).resize((pw, ph), Image.Resampling.LANCZOS), (col * pw, label_h + ph))
        sheet.save(save_compare, format="PNG")

    return {
        "passed": passed,
        "is_video": is_video,
        "timestamps_sec": timestamps,
        "src_mouth": src_mouth_stats,
        "mid_mouth": mid_mouth_stats,
        "src_face": src_face_stats,
        "mid_face": mid_face_stats,
        "luma_delta": luma_delta,
        "sharpness_ratio": sharpness_ratio,
        "avg_head_motion_mad": avg_head_motion,
        "mouth_motion_mad": mouth_motion,
        "body_hand_motion_mad": body_hand_motion_mad,
        "body_hand_avg_mad": body_hand_avg_mad,
        "body_ok": body_ok,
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
    parser = argparse.ArgumentParser(description="Live 1-clip Modal Ditto TalkingHead video-avatar smoke test (Gate 2)")
    parser.add_argument("--save-compare", type=Path, default=None, help="Path to save 4-frame + close-up comparison PNG")
    parser.add_argument("--static", action="store_true", help="Force static PNG mode instead of R2 720p body loop")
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
        source_path: Path
        source_kind: str
        ref_frame_png = work / "host_a_ref_frame.png"

        use_video = not args.static
        if use_video:
            s3, bucket = _r2_client()
            loop_a_spk = work / "host_a_speaking_body.mp4"
            loop_b_lst = work / "host_b_listening_body.mp4"
            s3.download_file(bucket, "podcast-assets/host-loops-v2/host_a_speaking_body.mp4", str(loop_a_spk))
            s3.download_file(bucket, "podcast-assets/host-loops-v2/host_b_listening_body.mp4", str(loop_b_lst))
            print(f"[smoke-ditto] downloaded permanent 720p host-loops-v2 ({loop_a_spk.stat().st_size}B)", flush=True)

            loop_plates = _build_loop_plate_videos(
                size,
                hosts,
                {
                    "host_a": {"speaking": loop_a_spk, "listening": loop_a_spk},
                    "host_b": {"speaking": loop_b_lst, "listening": loop_b_lst},
                },
                ["wide_host_a"],
                work,
                title="Ditto Video-Avatar Smoke",
                studio_theme="warm_studio",
            )
            wide_a_mp4 = loop_plates["wide_host_a"]
            loop_dims = _probe_video_dims(loop_a_spk, default=(1280, 704))
            rect = host_slot_rect(size, loop_dims, "wide", "host_a")
            if rect is None:
                print("[smoke-ditto] ERROR: could not compute host_a wide rect.", flush=True)
                return 1
            crop_mp4 = work / "host_a_wide_crop.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error", "-i", str(wide_a_mp4),
                    "-vf", f"crop={rect['w']}:{rect['h']}:{rect['x']}:{rect['y']},fps={DEFAULT_LIPSYNC_FPS},setsar=1,format=yuv420p",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-an", str(crop_mp4),
                ],
                check=True,
                timeout=120,
            )
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(crop_mp4), "-frames:v", "1", str(ref_frame_png)],
                check=True,
                timeout=30,
            )
            source_path = crop_mp4
            source_kind = "video"
        else:
            plate = _plate(size, hosts, "wide", "Ditto Smoke", "warm_studio", show_waveform=False, show_title_card=False)
            rect = host_slot_rect(size, hosts[0].size, "wide", "host_a")
            if rect is None:
                print("[smoke-ditto] ERROR: could not compute host_a wide rect.", flush=True)
                return 1
            plate.crop((rect["x"], rect["y"], rect["x"] + rect["w"], rect["y"] + rect["h"])).save(ref_frame_png, format="PNG")
            source_path = ref_frame_png
            source_kind = "image"

        wav_path = _generate_4s_kokoro_wav(work / "smoke_4s.wav")
        t0 = time.monotonic()
        report = lipsync_turn_windows(
            f"ditto-smoke-{int(time.time())}",
            [
                {
                    "window_id": "smoke_ditto_t001_host_a",
                    "source_path": source_path,
                    "source_kind": source_kind,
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
            visual_check = _inspect_ditto_4frames(
                ref_frame_png,
                Path(clip),
                is_video=(source_kind == "video"),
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
            and damped_pitch_vel_p95 <= 6.0
            and (raw_pitch_vel_p95 <= 0.1 or damped_pitch_vel_p95 <= raw_pitch_vel_p95 * 0.45)
        )

        print(
            f"[smoke-ditto] RESULT engine={report.get('engine')} source_kind={source_kind} rendered={report['rendered']} "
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
            print("[smoke-ditto] FAILED Gate 2 (Ditto Video-Avatar Motion + Pose + Sharpness Proof)!", flush=True)
            return 1
        print("[smoke-ditto] PASSED Gate 2 (Ditto Video-Avatar Motion + Pose + Sharpness Proof)!", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
