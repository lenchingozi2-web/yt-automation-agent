#!/usr/bin/env python3
"""ONE-TIME generation of permanent reusable seated-host studio loops (Modal Wan2.2).

Generates 4 seamless 5s 16:9 dark-studio loops (Host A/B x listening/speaking_base),
grounded on the existing seated host avatars via image-to-video conditioning, then
stores them PERMANENTLY in R2 under podcast-assets/host-loops/ (never renders/, which
has a 7-day lifecycle rule) with a manifest.json. Idempotent: exits early if the
manifest already exists unless --force is passed. Prints no secrets or signed URLs.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PREFIX = "podcast-assets/host-loops"
# 832x480 is the Wan engine's proven AI-cinema size; 1280x704 OOMs on L40S with both
# pipelines resident (observed live). We condition Wan2.2 on a tight head-and-shoulders
# crop (988x570 -> 832x480) so eyes, pupils, and eyelids get ~2.0x linear (~4x area)
# pixel density, then composite seamlessly back onto the full 1920x1080 seated studio plate.
WIDTH, HEIGHT, FPS, FRAMES = 832, 480, 24, 121
FULL_W, FULL_H = 1920, 1080
CROP_W, CROP_H = 988, 570  # exact 832:480 aspect ratio
HOST_CROP_CENTERS: dict[str, tuple[float, float]] = {
    "host_a": (0.455, 0.300),
    "host_b": (0.515, 0.300),
}
WAN_GPU_RATE_USD_PER_SEC = 0.000553  # L40S, matches studio_modal_video.GPU_RATE_USD_PER_SEC
MAX_AUTHORIZED_USD = 0.25

LOOP_SPECS = [
    {
        "name": "host_a_listening", "host": "host_a", "seed": 111,
        "prompt": (
            "Tight head-and-shoulders broadcast studio portrait on seamless pitch-charcoal (#0D0F13) dark background. "
            "Photorealistic, razor-sharp focus, natural human eyes with clear stable pupils and realistic eyelids. "
            "Calm, grounded human stillness: relaxed steady posture, warm attentive gaze toward the right co-host, "
            "very gentle subtle breathing and one slow natural micro-nod only. Minimal head motion, completely steady "
            "shoulders, relaxed closed mouth. Locked-off tripod camera, zero camera movement, zero haze, zero sway."
        ),
        "negative": (
            "camera movement, pan, zoom, shake, haze, fog, blurry, warped eyes, asymmetric eyes, cross-eyed, "
            "eye darting, rapid blinking, body swaying, torso rocking, shoulder fidgeting, restless motion, "
            "morphing, open mouth, talking, bright background, text, watermark"
        ),
    },
    {
        "name": "host_a_speaking_base", "host": "host_a", "seed": 112,
        "prompt": (
            "Tight head-and-shoulders broadcast studio portrait on seamless pitch-charcoal (#0D0F13) dark background. "
            "Photorealistic, razor-sharp focus, natural human eyes with clear stable pupils and realistic eyelids. "
            "Natural composed studio presenter presence: calm engaged gaze slightly right toward co-host, subtle "
            "natural head cadence and slight expressive eyebrow/shoulder poise while explaining a point, mouth closed "
            "and relaxed (silent base plate for clean lip-sync tracking), face clearly lit and unobstructed. "
            "Locked-off tripod camera, zero camera movement, zero haze."
        ),
        "negative": (
            "camera movement, pan, zoom, shake, haze, fog, blurry, warped eyes, asymmetric eyes, cross-eyed, "
            "exaggerated head bobbing, rapid blinking, obscured face, open mouth talking, morphing, bright background, text, watermark"
        ),
    },
    {
        "name": "host_b_listening", "host": "host_b", "seed": 121,
        "prompt": (
            "Tight head-and-shoulders broadcast studio portrait on seamless pitch-charcoal (#0D0F13) dark background. "
            "Photorealistic, razor-sharp focus, natural human eyes with clear stable pupils and realistic eyelids. "
            "Calm, grounded human stillness: relaxed steady posture, warm attentive gaze toward the left co-host, "
            "very gentle subtle breathing and one slow natural micro-nod only. Minimal head motion, completely steady "
            "shoulders, relaxed closed mouth. Locked-off tripod camera, zero camera movement, zero haze, zero sway."
        ),
        "negative": (
            "camera movement, pan, zoom, shake, haze, fog, blurry, warped eyes, asymmetric eyes, cross-eyed, "
            "eye darting, rapid blinking, body swaying, torso rocking, shoulder fidgeting, restless motion, "
            "morphing, open mouth, talking, bright background, text, watermark"
        ),
    },
    {
        "name": "host_b_speaking_base", "host": "host_b", "seed": 122,
        "prompt": (
            "Tight head-and-shoulders broadcast studio portrait on seamless pitch-charcoal (#0D0F13) dark background. "
            "Photorealistic, razor-sharp focus, natural human eyes with clear stable pupils and realistic eyelids. "
            "Natural composed studio presenter presence: calm engaged gaze slightly left toward co-host, subtle "
            "natural head cadence and slight expressive eyebrow/shoulder poise while explaining a point, mouth closed "
            "and relaxed (silent base plate for clean lip-sync tracking), face clearly lit and unobstructed. "
            "Locked-off tripod camera, zero camera movement, zero haze."
        ),
        "negative": (
            "camera movement, pan, zoom, shake, haze, fog, blurry, warped eyes, asymmetric eyes, cross-eyed, "
            "exaggerated head bobbing, rapid blinking, obscured face, open mouth talking, morphing, bright background, text, watermark"
        ),
    },
]


def _sanitize(raw: object, limit: int = 240) -> str:
    text = str(raw or "")
    text = re.sub(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]+", r"\1?<redacted>", text)
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer <redacted>", text)
    for env_name in ("LENXIQ_MODAL_AUTH_TOKEN", "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "CLOUDFLARE_R2_ACCESS_KEY_ID"):
        value = os.getenv(env_name, "").strip()
        if value:
            text = text.replace(value, "<redacted>")
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _full_seated_canvas(source: Path, out_path: Path) -> Path:
    """Build the full 1920x1080 seated host portrait on pitch-charcoal (#0D0F13) studio canvas."""
    from PIL import Image, ImageEnhance

    with Image.open(source) as opened:
        img = opened.convert("RGBA")
        canvas = Image.new("RGBA", (FULL_W, FULL_H), (13, 15, 19, 255))
        scale = min((FULL_W * 0.86) / img.width, (FULL_H * 0.96) / img.height)
        fitted = img.resize((max(2, round(img.width * scale)), max(2, round(img.height * scale))), Image.Resampling.LANCZOS)
        rgb = fitted.convert("RGB")
        rgb = ImageEnhance.Brightness(rgb).enhance(0.90)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
        rgb = ImageEnhance.Color(rgb).enhance(0.95)
        graded = rgb.convert("RGBA")
        graded.putalpha(fitted.getchannel("A"))
        px = (FULL_W - graded.width) // 2
        py = max(0, FULL_H - graded.height)
        canvas.alpha_composite(graded, (px, py))
        canvas.convert("RGB").save(out_path, format="PNG", optimize=True)
    return out_path


def _head_crop_rect(host: str) -> tuple[int, int, int, int]:
    """Return even-aligned (x, y, w, h) tight head-and-shoulders crop on the 1920x1080 seated canvas."""
    cx_frac, cy_frac = HOST_CROP_CENTERS.get(host, (0.50, 0.30))
    x = max(0, min(FULL_W - CROP_W, round(FULL_W * cx_frac - CROP_W / 2))) // 2 * 2
    y = max(0, min(FULL_H - CROP_H, round(FULL_H * cy_frac - CROP_H / 2))) // 2 * 2
    return (int(x), int(y), CROP_W, CROP_H)


def _reference_still(source: Path, host: str, full_out: Path, crop_out: Path) -> tuple[Path, Path, tuple[int, int, int, int]]:
    """Build BOTH the 1920x1080 seated base plate AND the tight 832x480 head-and-shoulders Wan2.2 ref."""
    from PIL import Image

    _full_seated_canvas(source, full_out)
    x, y, w, h = _head_crop_rect(host)
    with Image.open(full_out) as full_im:
        crop = full_im.crop((x, y, x + w, y + h)).resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
        crop.save(crop_out, format="PNG", optimize=True)
    return full_out, crop_out, (x, y, w, h)


def _head_composite_mask(w: int, h: int, out_path: Path) -> Path:
    """Feathered shoulder-blend matte so the high-res head/shoulders loop melts invisibly onto the seated torso."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)
    pad_x = max(24, int(round(w * 0.08)))
    pad_top = max(12, int(round(h * 0.04)))
    pad_bot = max(44, int(round(h * 0.14)))
    md.rounded_rectangle((pad_x, pad_top, w - pad_x, h - pad_bot), radius=min(w, h) // 4, fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=max(18.0, min(w, h) * 0.065)))
    arr = np.asarray(mask, dtype=np.uint8).copy()
    arr[:4, :] = 0
    arr[-6:, :] = 0
    arr[:, :4] = 0
    arr[:, -4:] = 0
    Image.fromarray(arr, mode="L").save(out_path, format="PNG")
    return out_path


def _find_neutral_eyes_open_turnaround(source: Path, *, min_frame: int = 58, max_frame: int = 104) -> int:
    """Select the calmest eyes-open neutral turnaround frame so blinks NEVER play awkwardly in reverse."""
    import numpy as np

    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(source), "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-vf", "scale=208:120", "-frames:v", str(max_frame + 4), "-"],
        timeout=60,
    )
    frame_bytes = 208 * 120 * 3
    n_frames = len(raw) // frame_bytes
    if n_frames < min_frame + 4:
        return max(24, n_frames - 2)
    frames = np.frombuffer(raw[: n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, 120, 208, 3).astype(np.float32)
    f0 = frames[0]
    # Eye band inside tight head-and-shoulders crop (approx y: 28%..56%, x: 28%..72%)
    eye_slice = (slice(34, 68), slice(58, 150))
    eye_f0 = f0[eye_slice]
    eye_f0_std = float(eye_f0.std())

    best_idx = min(max_frame, n_frames - 3)
    best_score = float("inf")
    hi = min(max_frame, n_frames - 2)
    for idx in range(min_frame, hi + 1):
        # 1. Visual proximity to calm eyes-open Frame 0 (whole frame + eye band)
        eye_diff = float(np.abs(frames[idx][eye_slice] - eye_f0).mean())
        full_diff = float(np.abs(frames[idx] - f0).mean())
        # 2. Penalize closed-eye blink frames (where eye-band contrast/sclera drops sharply vs Frame 0)
        eye_std = float(frames[idx][eye_slice].std())
        blink_penalty = max(0.0, (eye_f0_std - eye_std) * 4.0)
        # 3. Prefer low-velocity turnaround frames so forward->reverse has zero jerk
        vel = float(np.abs(frames[idx + 1] - frames[idx - 1]).mean())
        score = eye_diff * 1.8 + full_diff * 0.7 + blink_penalty + vel * 2.2
        if score < best_score:
            best_score = score
            best_idx = idx
    return int(best_idx)


def _seamless_loop(
    source: Path,
    full_seated_base: Path,
    crop_rect: tuple[int, int, int, int],
    target: Path,
    *,
    is_listening: bool = False,
) -> tuple[Path, int]:
    """Build a razor-sharp 1920x1080@24 loop compositing the high-res head/shoulders back onto the seated body.

    Trims strictly on a calm eyes-open neutral turnaround frame so blinks never reverse awkwardly,
    never uses translucent xfade crossfading, and keeps the seated torso/chair/arms 100% calm and crisp.
    """
    best_end = _find_neutral_eyes_open_turnaround(source, min_frame=54 if is_listening else 60, max_frame=98)
    x, y, cw, ch = crop_rect
    mask_path = target.with_name(f"{target.stem}_mask.png")
    _head_composite_mask(cw, ch, mask_path)
    # Slightly gentler cadence (1.12x slower) for listening loops reinforces calm, unhurried attentiveness.
    slow = 1.12 if is_listening else 1.0
    total_frames = max(2, best_end + max(1, best_end - 2))
    loop_dur = (total_frames / float(FPS)) * slow
    fc = (
        f"[0:v]trim=start_frame=0:end_frame={best_end},setpts=PTS-STARTPTS,split=2[fwd][rev_in];"
        f"[rev_in]trim=start_frame=1:end_frame={max(2, best_end - 1)},reverse,setpts=PTS-STARTPTS[rev];"
        f"[fwd][rev]concat=n=2:v=1:a=0,setpts={slow:.2f}*PTS,fps={FPS},"
        f"scale={cw}:{ch}:flags=lanczos,unsharp=5:5:0.40:5:5:0.0,format=rgba[head_rgb];"
        f"[2:v]format=gray[head_mask];"
        f"[head_rgb][head_mask]alphamerge[head_a];"
        f"[1:v]fps={FPS},format=rgba[body];"
        f"[body][head_a]overlay=x={x}:y={y}:eof_action=endall:format=auto,"
        f"scale=in_range=pc:out_color_matrix=bt709:out_range=tv,format=yuv420p[v]"
    )
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-i", str(source),
         "-loop", "1", "-framerate", str(FPS), "-i", str(full_seated_base),
         "-i", str(mask_path),
         "-filter_complex", fc,
         "-map", "[v]", "-t", f"{loop_dur:.3f}", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "17",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
         "-movflags", "+faststart", str(target)],
        check=True, timeout=180,
    )
    mask_path.unlink(missing_ok=True)
    return target, best_end


def main() -> int:
    parser = argparse.ArgumentParser(description="One-time Wan2.2 seated-host loop generation")
    parser.add_argument("--force", action="store_true", help="Regenerate even if manifest.json already exists in R2")
    parser.add_argument("--reuse-raw", action="store_true", help="Composite existing R2 _raw clips without re-spending Modal GPU")
    args = parser.parse_args()

    from studio_modal_video import ModalHttpClient, _r2_client

    s3, bucket = _r2_client()
    manifest_key = f"{PREFIX}/manifest.json"

    try:
        head = s3.head_object(Bucket=bucket, Key=manifest_key)
        if not args.force:
            print(f"[host-loops] manifest already exists (size={head.get('ContentLength')}); skipping generation (use --force to regenerate).")
            return 0
        print("[host-loops] manifest exists but --force given: regenerating (authorized one-time pass).")
    except Exception:
        pass

    ref_sources = {
        "host_a": ROOT / "public" / "assets" / "podcast-sets" / "host_a_seated.png",
        "host_b": ROOT / "public" / "assets" / "podcast-sets" / "host_b_seated.png",
    }
    for host, path in ref_sources.items():
        if not path.is_file():
            print(f"[host-loops] ERROR: reference avatar missing for {host}: {path.name}")
            return 1

    est_gpu_seconds = 4 * 26 + 35  # 4 tight 832x480 clips + cold start allowance (observed ~86s total)
    est_usd = est_gpu_seconds * WAN_GPU_RATE_USD_PER_SEC
    print(f"[host-loops] estimated Modal cost ${est_usd:.4f} (abort ceiling ${MAX_AUTHORIZED_USD:.2f})")
    if est_usd > MAX_AUTHORIZED_USD:
        print("[host-loops] ERROR: estimate exceeds authorized budget; aborting before spend.")
        return 1

    tmp_root = Path(tempfile.mkdtemp(prefix="host-loops-"))
    ref_urls: dict[str, str] = {}
    full_bases: dict[str, Path] = {}
    crop_rects: dict[str, tuple[int, int, int, int]] = {}
    uploaded_temps: list[str] = []
    for host, source in ref_sources.items():
        full_base, still, rect = _reference_still(
            source,
            host,
            tmp_root / f"{host}_full_1080p.png",
            tmp_root / f"{host}_head_ref.png",
        )
        full_bases[host] = full_base
        crop_rects[host] = rect
        key = f"{PREFIX}/_refs/{host}_head_ref.png"
        s3.upload_file(str(still), bucket, key, ExtraArgs={"ContentType": "image/png"})
        uploaded_temps.append(key)
        ref_urls[host] = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600)
        print(f"[host-loops] tight head-and-shoulders reference staged for {host} rect={rect} ({still.stat().st_size} bytes)")

    raw_keys: dict[str, str] = {spec["name"]: f"{PREFIX}/_raw/{spec['name']}_raw.mp4" for spec in LOOP_SPECS}
    by_beat: dict[str, dict] = {}
    reusing_raw = False
    if args.reuse_raw:
        all_present = True
        for spec in LOOP_SPECS:
            try:
                s3.head_object(Bucket=bucket, Key=raw_keys[spec["name"]])
            except Exception:
                all_present = False
                break
        if all_present:
            reusing_raw = True
            print("[host-loops] --reuse-raw: reusing all 4 existing R2 _raw clips ($0 additional Modal spend)")
            for spec in LOOP_SPECS:
                by_beat[f"hostloop-{spec['name']}"] = {"beat_id": f"hostloop-{spec['name']}", "status": "uploaded", "gpu_seconds": 0.0, "estimated_cost_usd": 0.0}

    if not reusing_raw:
        jobs = []
        for spec in LOOP_SPECS:
            raw_key = raw_keys[spec["name"]]
            put_url = s3.generate_presigned_url(
                "put_object", Params={"Bucket": bucket, "Key": raw_key, "ContentType": "video/mp4"}, ExpiresIn=3600,
            )
            jobs.append({
                "beat_id": f"hostloop-{spec['name']}",
                "prompt": spec["prompt"],
                "negative_prompt": spec["negative"],
                "mode": "i2v",
                "image_url": ref_urls[spec["host"]],
                "width": WIDTH, "height": HEIGHT, "frames": FRAMES, "fps": FPS,
                "seed": int(spec["seed"]),
                "r2_put_url": put_url,
                "r2_put_headers": {"Content-Type": "video/mp4"},
            })

        client = ModalHttpClient()
        call_id = client.submit(jobs)
        print(f"[host-loops] submitted 4 Wan2.2 jobs (call_id prefix={call_id[:8]})")
        deadline = time.monotonic() + 1500
        results: list[dict] = []
        while True:
            try:
                results = client.status(call_id)
                break
            except TimeoutError:
                if time.monotonic() >= deadline:
                    print("[host-loops] ERROR: Modal generation timed out after 1500s.")
                    return 1
                time.sleep(10)

        by_beat = {str(r.get("beat_id") or ""): r for r in results if isinstance(r, dict)}
    total_gpu = 0.0
    total_cost = 0.0
    manifest_loops: dict[str, Any] = {}
    for spec in LOOP_SPECS:
        beat_id = f"hostloop-{spec['name']}"
        result = by_beat.get(beat_id, {})
        status = str(result.get("status") or "missing")
        gpu_seconds = float(result.get("gpu_seconds") or 0.0)
        cost = float(result["estimated_cost_usd"]) if result.get("estimated_cost_usd") is not None else gpu_seconds * WAN_GPU_RATE_USD_PER_SEC
        total_gpu += gpu_seconds
        total_cost += cost
        print(f"[host-loops] {spec['name']}: status={status} gpu_s={gpu_seconds:.1f} cost=${cost:.4f}")
        if status != "uploaded":
            print(f"[host-loops] ERROR: {spec['name']} did not upload: {_sanitize(result.get('error') or status)}")
            return 1
        raw_local = tmp_root / f"{spec['name']}_raw.mp4"
        s3.download_file(bucket, raw_keys[spec["name"]], str(raw_local))
        final_local = tmp_root / f"{spec['name']}.mp4"
        is_listening = spec["name"].endswith("listening")
        _, turnaround_frame = _seamless_loop(
            raw_local,
            full_bases[spec["host"]],
            crop_rects[spec["host"]],
            final_local,
            is_listening=is_listening,
        )
        final_key = f"{PREFIX}/{spec['name']}.mp4"
        s3.upload_file(str(final_local), bucket, final_key, ExtraArgs={"ContentType": "video/mp4"})
        manifest_loops[spec["name"]] = {
            "r2_key": final_key,
            "resolution": "1920x1080",
            "fps": FPS,
            "duration_sec": round((turnaround_frame * 2 - 2) / float(FPS) * (1.12 if is_listening else 1.0), 2),
            "host": spec["host"],
            "kind": "speaking_base" if spec["name"].endswith("speaking_base") else "listening",
            "seed": int(spec["seed"]),
            "source_resolution": f"{WIDTH}x{HEIGHT}",
            "head_crop_rect": list(crop_rects[spec["host"]]),
            "turnaround_frame": int(turnaround_frame),
        }
        print(f"[host-loops] stored {final_key} turnaround_frame={turnaround_frame} ({final_local.stat().st_size} bytes)")

    manifest = {
        "version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": "wan2.2-ti2v-5b-turbo",
        "modal_gpu_seconds_total": round(total_gpu, 3),
        "modal_cost_usd_total": round(total_cost, 4),
        "note": "One-time authorized generation. Permanent prefix: NEVER move under renders/ (7-day lifecycle).",
        "loops": manifest_loops,
        "wide_slot_fractions": {
            "host_a": {"x": 0.115, "y": 0.24, "w": 0.37, "h": 0.64},
            "host_b": {"x": 0.515, "y": 0.24, "w": 0.37, "h": 0.64},
        },
        "med_slot_fractions": {
            "host_a": {"x": 0.16, "y": 0.22, "w": 0.68, "h": 0.64},
            "host_b": {"x": 0.16, "y": 0.22, "w": 0.68, "h": 0.64},
        },
        "desk_top_fraction_landscape": 0.76,
    }
    manifest_local = tmp_root / "manifest.json"
    manifest_local.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    s3.upload_file(str(manifest_local), bucket, manifest_key, ExtraArgs={"ContentType": "application/json"})

    # Cleanup ephemeral raw + reference objects (final loops + manifest stay permanently).
    for key in [*uploaded_temps, *raw_keys.values()]:
        try:
            s3.delete_object(Bucket=bucket, Key=key)
        except Exception:
            pass

    print("[host-loops] verifying R2 objects (HeadObject):")
    for item in manifest_loops.values():
        head = s3.head_object(Bucket=bucket, Key=item["r2_key"])
        print(f"  {item['r2_key']} size={head.get('ContentLength')} type={head.get('ContentType')}")
    head = s3.head_object(Bucket=bucket, Key=manifest_key)
    print(f"  {manifest_key} size={head.get('ContentLength')} type={head.get('ContentType')}")
    print(f"[host-loops] TOTAL_MODAL_COST_USD={total_cost:.4f} TOTAL_GPU_SECONDS={total_gpu:.1f}")
    print("[host-loops] DONE")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # never leak signed URLs or credentials into logs
        print(f"[host-loops] ERROR: {_sanitize(exc)}")
        raise SystemExit(1)
