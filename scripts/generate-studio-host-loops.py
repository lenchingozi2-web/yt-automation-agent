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
# pipelines resident (observed live). Loops are upscaled to 1920x1080 during smoothing.
WIDTH, HEIGHT, FPS, FRAMES = 832, 480, 24, 121
WAN_GPU_RATE_USD_PER_SEC = 0.000553  # L40S, matches studio_modal_video.GPU_RATE_USD_PER_SEC
MAX_AUTHORIZED_USD = 0.60

LOOP_SPECS = [
    {
        "name": "host_a_listening", "host": "host_a", "seed": 11,
        "prompt": (
            "Dark matte charcoal podcast studio (#0D0F13 seamless dark background), a man seated in a black studio chair "
            "with soft warm key light from the left and subtle cool rim light, photorealistic, razor sharp focus. "
            "He breathes naturally, blinks slowly, gives a gentle attentive head nod, relaxed closed mouth, looking "
            "slightly right toward an off-screen co-host. Locked-off tripod camera, completely static framing, "
            "zero camera movement, zero haze, zero fog, crisp high-contrast studio portrait on uniform dark matte wall."
        ),
        "negative": "camera movement, pan, zoom, shake, haze, fog, mist, blurry, soft focus, morphing, deformed hands, extra fingers, text, watermark, bright background, stripes, split screen, open mouth, talking",
    },
    {
        "name": "host_a_speaking_base", "host": "host_a", "seed": 12,
        "prompt": (
            "Dark matte charcoal podcast studio (#0D0F13 seamless dark background), a man seated in a black studio chair "
            "with soft warm key light from the left and subtle cool rim light, photorealistic, razor sharp focus. "
            "He makes subtle natural hand and shoulder gestures and gentle head movement as if explaining a point, "
            "mouth closed and relaxed (silent base plate), face clearly lit, stable and unobstructed, looking slightly "
            "right toward an off-screen co-host. Locked-off tripod camera, completely static framing, zero camera movement, "
            "zero haze, crisp high-contrast studio portrait on uniform dark matte wall."
        ),
        "negative": "camera movement, pan, zoom, shake, haze, fog, mist, blurry, soft focus, morphing, deformed hands, extra fingers, text, watermark, bright background, stripes, split screen, obscured face, open mouth talking",
    },
    {
        "name": "host_b_listening", "host": "host_b", "seed": 21,
        "prompt": (
            "Dark matte charcoal podcast studio (#0D0F13 seamless dark background), a woman seated in a black studio chair "
            "with soft cool rim light from the right and gentle warm key light, photorealistic, razor sharp focus. "
            "She breathes naturally, blinks slowly, gives a gentle attentive head nod, relaxed closed mouth, looking "
            "slightly left toward an off-screen co-host. Locked-off tripod camera, completely static framing, "
            "zero camera movement, zero haze, zero fog, crisp high-contrast studio portrait on uniform dark matte wall."
        ),
        "negative": "camera movement, pan, zoom, shake, haze, fog, mist, blurry, soft focus, morphing, deformed hands, extra fingers, text, watermark, bright background, stripes, split screen, open mouth, talking",
    },
    {
        "name": "host_b_speaking_base", "host": "host_b", "seed": 22,
        "prompt": (
            "Dark matte charcoal podcast studio (#0D0F13 seamless dark background), a woman seated in a black studio chair "
            "with soft cool rim light from the right and gentle warm key light, photorealistic, razor sharp focus. "
            "She makes subtle natural hand and shoulder gestures and gentle head movement as if explaining a point, "
            "mouth closed and relaxed (silent base plate), face clearly lit, stable and unobstructed, looking slightly "
            "left toward an off-screen co-host. Locked-off tripod camera, completely static framing, zero camera movement, "
            "zero haze, crisp high-contrast studio portrait on uniform dark matte wall."
        ),
        "negative": "camera movement, pan, zoom, shake, haze, fog, mist, blurry, soft focus, morphing, deformed hands, extra fingers, text, watermark, bright background, stripes, split screen, obscured face, open mouth talking",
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


def _reference_still(source: Path, host: str, out_path: Path) -> Path:
    """Composite the seated host cutout centered onto pitch-charcoal (#0D0F13) studio canvas.

    Matches the exact room luminance of `studio_podcast.py` so the loop perimeter feathers
    invisibly into the shared dark broadcast room with ZERO split-screen borders.
    """
    from PIL import Image, ImageEnhance

    with Image.open(source) as opened:
        img = opened.convert("RGBA")
        canvas = Image.new("RGBA", (WIDTH, HEIGHT), (13, 15, 19, 255))
        scale = min((WIDTH * 0.86) / img.width, (HEIGHT * 0.96) / img.height)
        fitted = img.resize((max(2, round(img.width * scale)), max(2, round(img.height * scale))), Image.Resampling.LANCZOS)
        rgb = fitted.convert("RGB")
        rgb = ImageEnhance.Brightness(rgb).enhance(0.90)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
        rgb = ImageEnhance.Color(rgb).enhance(0.95)
        graded = rgb.convert("RGBA")
        graded.putalpha(fitted.getchannel("A"))
        px = (WIDTH - graded.width) // 2
        py = max(0, HEIGHT - graded.height)
        canvas.alpha_composite(graded, (px, py))
        canvas.convert("RGB").save(out_path, format="PNG", optimize=True)
    return out_path


def _seamless_loop(source: Path, target: Path) -> Path:
    """Build a razor-sharp zero-ghosting forward-reverse ping-pong loop at 1920x1080@24.

    Never uses translucent xfade crossfading (which creates double-exposure hazy waves).
    Reversing at the natural end turnaround produces velocity-zero seam continuity with
    100% crisp single-exposure frames.
    """
    fc = (
        "[0:v]trim=start_frame=0:end_frame=96,setpts=PTS-STARTPTS,split=2[fwd][rev_in];"
        "[rev_in]trim=start_frame=1:end_frame=95,reverse,setpts=PTS-STARTPTS[rev];"
        "[fwd][rev]concat=n=2:v=1:a=0,"
        "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,"
        "crop=1920:1080,unsharp=5:5:0.45:5:5:0.0,fps=24,"
        "scale=in_range=pc:out_color_matrix=bt709:out_range=tv,format=yuv420p[v]"
    )
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(source), "-filter_complex", fc,
         "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "17",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
         "-movflags", "+faststart", str(target)],
        check=True, timeout=600,
    )
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="One-time Wan2.2 seated-host loop generation")
    parser.add_argument("--force", action="store_true", help="Regenerate even if manifest.json already exists in R2")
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

    est_gpu_seconds = 4 * 75 + 60  # 4 clips + cold start allowance
    est_usd = est_gpu_seconds * WAN_GPU_RATE_USD_PER_SEC
    print(f"[host-loops] estimated Modal cost ${est_usd:.4f} (abort ceiling ${MAX_AUTHORIZED_USD:.2f})")
    if est_usd > MAX_AUTHORIZED_USD:
        print("[host-loops] ERROR: estimate exceeds authorized budget; aborting before spend.")
        return 1

    tmp_root = Path(tempfile.mkdtemp(prefix="host-loops-"))
    ref_urls: dict[str, str] = {}
    uploaded_temps: list[str] = []
    for host, source in ref_sources.items():
        still = _reference_still(source, host, tmp_root / f"{host}_ref.png")
        key = f"{PREFIX}/_refs/{host}_ref.png"
        s3.upload_file(str(still), bucket, key, ExtraArgs={"ContentType": "image/png"})
        uploaded_temps.append(key)
        ref_urls[host] = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600)
        print(f"[host-loops] reference still staged for {host} ({still.stat().st_size} bytes)")

    jobs = []
    raw_keys: dict[str, str] = {}
    for spec in LOOP_SPECS:
        raw_key = f"{PREFIX}/_raw/{spec['name']}_raw.mp4"
        raw_keys[spec["name"]] = raw_key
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
        _seamless_loop(raw_local, final_local)
        final_key = f"{PREFIX}/{spec['name']}.mp4"
        s3.upload_file(str(final_local), bucket, final_key, ExtraArgs={"ContentType": "video/mp4"})
        manifest_loops[spec["name"]] = {
            "r2_key": final_key,
            "resolution": "1920x1080",
            "fps": FPS,
            "duration_sec": 5.0,
            "host": spec["host"],
            "kind": "speaking_base" if spec["name"].endswith("speaking_base") else "listening",
            "seed": int(spec["seed"]),
            "source_resolution": f"{WIDTH}x{HEIGHT}",
        }
        print(f"[host-loops] stored {final_key} ({final_local.stat().st_size} bytes)")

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
