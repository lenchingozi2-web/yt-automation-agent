#!/usr/bin/env python3
"""Phase 3 Ruthless Self-Rejection Visual Gate for AI Cinema (Clip A 9:16 Macro + Clip B 16:9 Human).

Submits TWO live 4-second (97-frame @ 24fps) native 720p clips to Modal Wan2.2:
  - Clip A (9:16 Portrait, 704x1280): Medical 3D Macro NETosis in dark crimson bloodstream
  - Clip B (16:9 Landscape, 1280x704): Real Human Cinema doctor close-up in modern hospital corridor

Downloads both MP4s from temporary R2 staging (and cleans them up immediately after),
extracts 3 frames (start, middle, end) from each clip, computes automated quality metrics
(Laplacian sharpness, oversaturated/rainbow glitch fraction, CFR + yuv420p + BT.709 check,
temporal coherence MAD), and writes high-resolution contact sheets + JSON report for
mandatory visual inspection. Prints NO secrets or presigned URLs.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from studio_modal_video import (
    ANTI_HAZE_NEGATIVE_PROMPT,
    FPS,
    GPU_RATE_USD_PER_SEC,
    ModalHttpClient,
    _r2_client,
)

CLIP_A_PROMPT = (
    "Cinematic macro 3D shot gliding slowly through a dark crimson human bloodstream; "
    "luminous translucent white blood cell surrounded by sharp red blood cells, "
    "glowing electric-blue DNA web filaments unraveling cleanly to trap rod-shaped bacteria, "
    "dramatic volumetric rim lighting, shallow depth of field, photorealistic medical cinema."
)

CLIP_B_PROMPT = (
    "Close-up 35mm cinematic film shot of a focused young doctor walking down a softly lit "
    "modern hospital corridor at dusk, natural realistic skin texture, crisp eyes, "
    "warm practical ceiling lights, shallow depth of field, smooth steady dolly-back."
)


def _frame_metrics(arr: np.ndarray) -> dict[str, float]:
    f = arr.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    lap = (
        luma[:-2, 1:-1] + luma[2:, 1:-1] + luma[1:-1, :-2] + luma[1:-1, 2:]
        - 4.0 * luma[1:-1, 1:-1]
    )
    lap_var = float(np.var(lap))
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin
    sat = np.where(cmax > 1e-3, delta / np.maximum(cmax, 1e-3), 0.0)
    # Rainbow/deep-fried distortion produces large blocks of extreme saturation + bright spikes
    oversat_pct = float(np.mean((sat > 0.88) & (cmax > 180.0)) * 100.0)
    # Hue variance across highly saturated pixels (rainbow smear detector)
    high_sat = sat > 0.55
    if int(np.sum(high_sat)) > 200:
        rr, gg, bb = r[high_sat], g[high_sat], b[high_sat]
        d = np.maximum(delta[high_sat], 1e-3)
        mx = cmax[high_sat]
        hue = np.zeros_like(rr)
        m_r = mx == rr
        m_g = (mx == gg) & (~m_r)
        m_b = (~m_r) & (~m_g)
        hue[m_r] = ((gg[m_r] - bb[m_r]) / d[m_r]) % 6.0
        hue[m_g] = ((bb[m_g] - rr[m_g]) / d[m_g]) + 2.0
        hue[m_b] = ((rr[m_b] - gg[m_b]) / d[m_b]) + 4.0
        hist, _ = np.histogram(hue, bins=12, range=(0.0, 6.0))
        probs = hist / max(1, int(hist.sum()))
        hue_entropy = float(-np.sum(probs[probs > 0] * np.log2(probs[probs > 0])))
    else:
        hue_entropy = 0.0
    return {
        "laplacian_var": round(lap_var, 2),
        "luma_mean": round(float(luma.mean()), 1),
        "sat_mean": round(float(sat.mean() * 255.0), 1),
        "oversat_pct": round(oversat_pct, 2),
        "high_sat_hue_entropy": round(hue_entropy, 2),
    }


def _probe_clip(path: Path) -> dict[str, Any]:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        text=True,
    )
    data = json.loads(out)
    video = next(s for s in data.get("streams", []) if s.get("codec_type") == "video")
    avg_rate = str(video.get("avg_frame_rate") or "")
    r_rate = str(video.get("r_frame_rate") or "")
    return {
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "codec": str(video.get("codec_name") or ""),
        "pix_fmt": str(video.get("pix_fmt") or ""),
        "color_space": str(video.get("color_space") or ""),
        "has_b_frames": int(video.get("has_b_frames") or 0),
        "nb_frames": int(video.get("nb_frames") or 0),
        "avg_frame_rate": avg_rate,
        "r_frame_rate": r_rate,
        "cfr": bool(avg_rate and avg_rate == r_rate),
        "duration": round(float(data.get("format", {}).get("duration") or 0.0), 3),
        "size_bytes": path.stat().st_size,
    }


def _inspect_clip(
    clip_mp4: Path,
    label: str,
    sheet_path: Path,
    *,
    add_center_zoom: bool = False,
) -> dict[str, Any]:
    probe = _probe_clip(clip_mp4)
    dur = max(0.5, float(probe["duration"]))
    timestamps = [0.20, round(dur * 0.50, 2), round(max(0.4, dur - 0.20), 2)]
    frames: list[np.ndarray] = []
    with tempfile.TemporaryDirectory(prefix="cinema-gate-frames-") as tmp:
        tmp_dir = Path(tmp)
        for idx, ts in enumerate(timestamps):
            fp = tmp_dir / f"f{idx}.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(clip_mp4), "-frames:v", "1", str(fp)],
                check=True,
                timeout=30,
            )
            frames.append(np.asarray(Image.open(fp).convert("RGB"), dtype=np.uint8))

    per_frame = [_frame_metrics(f) for f in frames]
    mad_01 = float(np.abs(frames[1].astype(np.float32) - frames[0].astype(np.float32)).mean())
    mad_12 = float(np.abs(frames[2].astype(np.float32) - frames[1].astype(np.float32)).mean())
    avg_lap = round(sum(m["laplacian_var"] for m in per_frame) / len(per_frame), 2)
    max_oversat = round(max(m["oversat_pct"] for m in per_frame), 2)
    max_hue_entropy = round(max(m["high_sat_hue_entropy"] for m in per_frame), 2)

    # Save crisp high-res 3-frame contact sheet (plus optional 2x center face zoom row for Clip B)
    h, w = frames[0].shape[:2]
    scale = min(1.0, 540.0 / max(w, h))
    pw, ph = max(240, int(round(w * scale))), max(240, int(round(h * scale)))
    header_h = 34
    rows = 2 if add_center_zoom else 1
    sheet = Image.new("RGB", (pw * 3, ph * rows + header_h), (12, 14, 18))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle((0, 0, pw * 3, header_h), fill=(20, 24, 32))
    draw.text(
        (10, 9),
        f"{label} | {probe['width']}x{probe['height']} {probe['pix_fmt']} cfr={probe['cfr']} "
        f"lap={avg_lap} oversat={max_oversat}% mad={mad_01:.1f}/{mad_12:.1f}",
        fill=(235, 240, 248),
    )
    for idx, arr in enumerate(frames):
        im = Image.fromarray(arr, mode="RGB")
        thumb = im.resize((pw, ph), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (idx * pw, header_h))
        draw.text((idx * pw + 8, header_h + 6), f"t={timestamps[idx]:.2f}s lap={per_frame[idx]['laplacian_var']}", fill=(255, 235, 130))
        if add_center_zoom:
            cx1, cx2 = int(w * 0.25), int(w * 0.75)
            cy1, cy2 = int(h * 0.08), int(h * 0.68)
            crop = im.crop((cx1, cy1, cx2, cy2)).resize((pw, ph), Image.Resampling.LANCZOS)
            sheet.paste(crop, (idx * pw, header_h + ph))
            draw.text((idx * pw + 8, header_h + ph + 6), f"2x center crop t={timestamps[idx]:.2f}s", fill=(160, 235, 255))
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(sheet_path)

    passed_auto = (
        probe["cfr"]
        and probe["pix_fmt"] == "yuv420p"
        and avg_lap >= 20.0
        and max_oversat <= 25.0
        and 1.5 <= min(mad_01, mad_12)
        and max(mad_01, mad_12) <= 65.0
    )
    return {
        "label": label,
        "probe": probe,
        "timestamps": timestamps,
        "per_frame": per_frame,
        "avg_laplacian_var": avg_lap,
        "max_oversat_pct": max_oversat,
        "max_high_sat_hue_entropy": max_hue_entropy,
        "temporal_mad": [round(mad_01, 2), round(mad_12, 2)],
        "passed_automated": passed_auto,
        "sheet_path": str(sheet_path),
    }


def _run_modal_job(
    client: ModalHttpClient,
    s3: Any,
    bucket: str,
    *,
    beat_id: str,
    prompt: str,
    width: int,
    height: int,
    frames: int,
    seed: int,
    mode: str = "t2v",
    image_url: str | None = None,
    out_mp4: Path,
) -> dict[str, Any]:
    key = f"renders/ai-tmp/cinema-gate-{uuid.uuid4().hex[:8]}/{beat_id}.mp4"
    put_url = s3.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket, "Key": key, "ContentType": "video/mp4"},
        ExpiresIn=1800,
    )
    job: dict[str, Any] = {
        "beat_id": beat_id,
        "prompt": prompt,
        "negative_prompt": ANTI_HAZE_NEGATIVE_PROMPT,
        "mode": mode,
        "width": width,
        "height": height,
        "frames": frames,
        "fps": FPS,
        "seed": seed,
        "r2_put_url": put_url,
        "r2_put_headers": {"Content-Type": "video/mp4"},
    }
    if image_url:
        job["image_url"] = image_url

    t0 = time.monotonic()
    call_id = client.submit([job])
    deadline = t0 + 900.0
    results: list[dict[str, Any]] | None = None
    while True:
        try:
            results = client.status(call_id)
            break
        except TimeoutError:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Timed out waiting for Modal call {call_id}")
            time.sleep(3.0)
    elapsed = round(time.monotonic() - t0, 1)
    entry = next((r for r in (results or []) if r.get("beat_id") == beat_id), {})
    if entry.get("status") != "uploaded":
        raise RuntimeError(f"Modal beat {beat_id} failed: {entry.get('error') or entry.get('status')}")
    try:
        s3.download_file(bucket, key, str(out_mp4))
    finally:
        try:
            s3.delete_object(Bucket=bucket, Key=key)
        except Exception:
            pass
    gpu_s = float(entry.get("gpu_seconds") or 0.0)
    return {
        **entry,
        "wall_seconds": elapsed,
        "cost_usd": round(gpu_s * GPU_RATE_USD_PER_SEC, 6),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Phase 3 AI Cinema visual benchmark gate")
    parser.add_argument("--out-dir", type=Path, default=Path("cinema_gate_out"))
    parser.add_argument("--frames", type=int, default=97, help="4k+1 frames (97 = 4.04s @ 24fps)")
    args = parser.parse_args(argv)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    client = ModalHttpClient()
    s3, bucket = _r2_client()

    with tempfile.TemporaryDirectory(prefix="cinema-gate-") as tmp:
        tmp_dir = Path(tmp)
        clip_a_mp4 = tmp_dir / "clip_a_macro_9x16.mp4"
        clip_b_mp4 = tmp_dir / "clip_b_human_16x9.mp4"

        print("[cinema:gate] submitting Clip A (9:16 704x1280 Medical 3D Macro)...", flush=True)
        res_a = _run_modal_job(
            client, s3, bucket,
            beat_id="gate-clip-a-macro-9x16",
            prompt=CLIP_A_PROMPT,
            width=704,
            height=1280,
            frames=args.frames,
            seed=4201,
            out_mp4=clip_a_mp4,
        )
        print(
            f"[cinema:gate] Clip A done: wall={res_a['wall_seconds']}s gpu_s={res_a['gpu_seconds']} "
            f"vram={res_a.get('peak_vram_gb')}GB cost=${res_a['cost_usd']:.5f} "
            f"shift={res_a.get('flow_shift')} vae_tiling={res_a.get('vae_tiling')}",
            flush=True,
        )
        inspect_a = _inspect_clip(
            clip_a_mp4,
            "Clip A (9:16 Macro NETosis)",
            args.out_dir / "cinema_gate_clip_a.png",
            add_center_zoom=False,
        )

        print("[cinema:gate] submitting Clip B (16:9 1280x704 Real Human Cinema)...", flush=True)
        res_b = _run_modal_job(
            client, s3, bucket,
            beat_id="gate-clip-b-human-16x9",
            prompt=CLIP_B_PROMPT,
            width=1280,
            height=704,
            frames=args.frames,
            seed=4202,
            out_mp4=clip_b_mp4,
        )
        print(
            f"[cinema:gate] Clip B done: wall={res_b['wall_seconds']}s gpu_s={res_b['gpu_seconds']} "
            f"vram={res_b.get('peak_vram_gb')}GB cost=${res_b['cost_usd']:.5f} "
            f"shift={res_b.get('flow_shift')} vae_tiling={res_b.get('vae_tiling')}",
            flush=True,
        )
        inspect_b = _inspect_clip(
            clip_b_mp4,
            "Clip B (16:9 Human Doctor)",
            args.out_dir / "cinema_gate_clip_b.png",
            add_center_zoom=True,
        )

    total_cost = round(float(res_a["cost_usd"]) + float(res_b["cost_usd"]), 6)
    engine_name = (
        "realvisxl_v5_lightning_keyframe_plus_wan22_720p_i2v"
        if res_a.get("mode_used") == "keyframe_i2v" and res_b.get("mode_used") == "keyframe_i2v"
        else "wan22_ti2v_5b_turbo_native_720p_t2v"
    )
    report = {
        "engine": engine_name,
        "total_cost_usd": total_cost,
        "clip_a": {"modal": res_a, "inspect": inspect_a},
        "clip_b": {"modal": res_b, "inspect": inspect_b},
        "passed_automated": bool(inspect_a["passed_automated"] and inspect_b["passed_automated"]),
    }
    report_path = args.out_dir / "cinema_gate_report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report["passed_automated"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
