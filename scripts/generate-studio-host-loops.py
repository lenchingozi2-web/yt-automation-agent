#!/usr/bin/env python3
"""ONE-TIME generation of permanent 720p waist-up seated-host body-gesture loops (Modal Wan2.2 + GFPGAN v1.4).

Generates 4 seamless ~5s 25fps 720p (1280x704) dark-studio loops:
  - host_a_speaking_body.mp4   (natural conversational hand gestures + breathing)
  - host_b_speaking_body.mp4   (natural conversational hand gestures + breathing)
  - host_a_listening_body.mp4  (calm grounded attentive stillness + minimal breathing)
  - host_b_listening_body.mp4  (calm grounded attentive stillness + minimal breathing)

Runs one-time GFPGAN v1.4 full-face/eye polish (weight=0.45, randomize_noise=False) on Modal,
trims on calm velocity-zero eyes-open neutral frames with pure ping-pong (ZERO translucent xfade),
stores permanently in R2 under ``podcast-assets/host-loops-v2/`` (NEVER ``renders/``),
verifies every object with HeadObject, and renders a 4-frame + face/hand zoom contact sheet for Gate 1.
Prints NO secrets or signed URLs.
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
from typing import Any

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageEnhance

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PREFIX = "podcast-assets/host-loops-v2"
WIDTH, HEIGHT = 1280, 704
FPS_RAW = 24
FPS_OUT = 25
FRAMES = 121  # 5.04s @ 24 fps
WAN_GPU_RATE_USD_PER_SEC = 0.000553  # L40S
GFPGAN_WEIGHT = 0.45
MAX_AUTHORIZED_USD = 0.40

SPEAKING_NEGATIVE = (
    "deformed hands, extra fingers, fused fingers, missing fingers, mutated hands, "
    "erratic fidgeting, exaggerated waving, frantic gestures, distorted eyes, asymmetric eyes, "
    "cross-eyed, camera movement, pan, zoom, shake, flickering, blurry face, haze, fog, "
    "open mouth talking, bright background, text, watermark"
)
LISTENING_NEGATIVE = (
    "deformed hands, extra fingers, erratic fidgeting, hand waving, body swaying, torso rocking, "
    "shoulder fidgeting, distorted eyes, asymmetric eyes, cross-eyed, eye darting, rapid blinking, "
    "camera movement, pan, zoom, shake, flickering, blurry face, haze, fog, open mouth talking, "
    "bright background, text, watermark"
)

LOOP_SPECS: list[dict[str, Any]] = [
    {
        "name": "host_a_speaking_body",
        "host": "host_a",
        "kind": "speaking",
        "seed": 2101,
        "prompt": (
            "Crisp 720p studio medium waist-up portrait of a composed male medical podcast host seated "
            "on a seamless dark pitch-charcoal (#0D0F13) studio background, facing slightly right toward "
            "his co-host. Photorealistic broadcast lighting, razor-sharp focus, natural clear human eyes "
            "with steady pupils, relaxed closed mouth (silent lip-sync base). Smooth, natural, composed "
            "broadcast podcast body rhythm: gentle realistic conversational hand gestures emphasizing "
            "a clear point with anatomically natural five-finger hands moving smoothly near desk height, "
            "relaxed upright seated posture with subtle natural chest and shoulder breathing, calm poised "
            "head alignment. Locked-off tripod camera, zero camera zoom or pan, zero haze, zero flicker."
        ),
        "negative": SPEAKING_NEGATIVE,
    },
    {
        "name": "host_b_speaking_body",
        "host": "host_b",
        "kind": "speaking",
        "seed": 2201,
        "prompt": (
            "Crisp 720p studio medium waist-up portrait of a composed female medical podcast co-host seated "
            "on a seamless dark pitch-charcoal (#0D0F13) studio background, facing slightly left toward "
            "her co-host. Photorealistic broadcast lighting, razor-sharp focus, natural clear human eyes "
            "with steady pupils, relaxed closed mouth (silent lip-sync base). Smooth, natural, composed "
            "broadcast podcast body rhythm: gentle realistic conversational hand gestures emphasizing "
            "a clear point with anatomically natural five-finger hands moving smoothly near desk height, "
            "relaxed upright seated posture with subtle natural chest and shoulder breathing, calm poised "
            "head alignment. Locked-off tripod camera, zero camera zoom or pan, zero haze, zero flicker."
        ),
        "negative": SPEAKING_NEGATIVE,
    },
    {
        "name": "host_a_listening_body",
        "host": "host_a",
        "kind": "listening",
        "seed": 2111,
        "prompt": (
            "Crisp 720p studio medium waist-up portrait of a composed male medical podcast host seated "
            "on a seamless dark pitch-charcoal (#0D0F13) studio background, facing slightly right toward "
            "his co-host. Photorealistic broadcast lighting, razor-sharp focus, natural clear human eyes "
            "with steady pupils, warm attentive closed-mouth expression. Calm, grounded listening presence: "
            "minimal relaxed breathing, subtle settled hand and shoulder poise resting naturally near desk "
            "level, poised attentive stillness, zero restless swaying, zero hand waving, zero erratic eye "
            "movement. Locked-off tripod camera, zero camera zoom or pan, zero haze, zero flicker."
        ),
        "negative": LISTENING_NEGATIVE,
    },
    {
        "name": "host_b_listening_body",
        "host": "host_b",
        "kind": "listening",
        "seed": 2211,
        "prompt": (
            "Crisp 720p studio medium waist-up portrait of a composed female medical podcast co-host seated "
            "on a seamless dark pitch-charcoal (#0D0F13) studio background, facing slightly left toward "
            "her co-host. Photorealistic broadcast lighting, razor-sharp focus, natural clear human eyes "
            "with steady pupils, warm attentive closed-mouth expression. Calm, grounded listening presence: "
            "minimal relaxed breathing, subtle settled hand and shoulder poise resting naturally near desk "
            "level, poised attentive stillness, zero restless swaying, zero hand waving, zero erratic eye "
            "movement. Locked-off tripod camera, zero camera zoom or pan, zero haze, zero flicker."
        ),
        "negative": LISTENING_NEGATIVE,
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


def _waist_up_720p_reference(source: Path, out_path: Path) -> Path:
    """Build a crisp 1280x704 waist-up dark-studio reference still directly from full-res seated portrait.

    Keeps head, eyes, shoulders, arms, AND both hands cleanly framed inside 1280x704 on pitch-charcoal
    (#0D0F13) with matching studio color grade so Wan2.2 720p I2V spends maximum pixels on face + hands.
    """
    with Image.open(source) as opened:
        img = opened.convert("RGBA")
        # Trim empty horizontal margins only (preserve bottom waist/hands & head headroom cleanly).
        bbox = img.getbbox()
        if bbox:
            pad_x = max(16, int((bbox[2] - bbox[0]) * 0.04))
            pad_top = max(12, int((bbox[3] - bbox[1]) * 0.02))
            crop_box = (
                max(0, bbox[0] - pad_x),
                max(0, bbox[1] - pad_top),
                min(img.width, bbox[2] + pad_x),
                img.height,
            )
            img = img.crop(crop_box)

        canvas = Image.new("RGBA", (WIDTH, HEIGHT), (13, 15, 19, 255))
        scale = min((WIDTH * 0.90) / max(1, img.width), (HEIGHT * 0.97) / max(1, img.height))
        fw = max(2, round(img.width * scale))
        fh = max(2, round(img.height * scale))
        fitted = img.resize((fw, fh), Image.Resampling.LANCZOS)
        rgb = fitted.convert("RGB")
        rgb = ImageEnhance.Brightness(rgb).enhance(0.91)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
        rgb = ImageEnhance.Color(rgb).enhance(0.95)
        graded = rgb.convert("RGBA")
        graded.putalpha(fitted.getchannel("A"))
        px = (WIDTH - graded.width) // 2
        py = max(0, HEIGHT - graded.height)
        canvas.alpha_composite(graded, (px, py))
        canvas.convert("RGB").save(out_path, format="PNG", optimize=True)
    return out_path


def _find_neutral_turnaround(source: Path, *, min_frame: int = 48, max_frame: int = 92) -> tuple[int, dict[str, float]]:
    """Select the calmest velocity-zero, eyes-open, hands-settled turnaround frame for pure ping-pong."""
    raw = subprocess.check_output(
        [
            "ffmpeg", "-v", "error", "-i", str(source),
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-vf", "scale=320:176", "-frames:v", str(max_frame + 6), "-",
        ],
        timeout=60,
    )
    frame_bytes = 320 * 176 * 3
    n_frames = len(raw) // frame_bytes
    if n_frames < min_frame + 4:
        return max(24, n_frames - 2), {"hand_body_mad": 0.0, "eye_diff": 0.0}
    frames = np.frombuffer(raw[: n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, 176, 320, 3).astype(np.float32)
    f0 = frames[0]

    # Eye/face band (upper-middle of waist-up 1280x704 portrait)
    eye_slice = (slice(18, 66), slice(96, 224))
    # Lower body + hands band (bottom 40% where hands gesture near desk height)
    hand_slice = (slice(104, 172), slice(48, 272))
    eye_f0 = f0[eye_slice]
    eye_f0_std = float(eye_f0.std())

    best_idx = min(max_frame, n_frames - 3)
    best_score = float("inf")
    hi = min(max_frame, n_frames - 2)
    for idx in range(min_frame, hi + 1):
        eye_diff = float(np.abs(frames[idx][eye_slice] - eye_f0).mean())
        hand_diff = float(np.abs(frames[idx][hand_slice] - f0[hand_slice]).mean())
        eye_std = float(frames[idx][eye_slice].std())
        blink_penalty = max(0.0, (eye_f0_std - eye_std) * 4.0)
        # Velocity-zero criterion across both hands and face
        vel = float(np.abs(frames[idx + 1] - frames[idx - 1]).mean())
        vel_hands = float(np.abs(frames[idx + 1][hand_slice] - frames[idx - 1][hand_slice]).mean())
        score = eye_diff * 1.4 + hand_diff * 0.5 + blink_penalty + vel * 2.5 + vel_hands * 1.8
        if score < best_score:
            best_score = score
            best_idx = idx

    # Measure real hand/body motion amplitude across the selected forward range
    sub = frames[: best_idx + 1, 104:172, 48:272, :]
    step_diffs = [float(np.abs(sub[i] - sub[0]).mean()) for i in range(0, len(sub), max(1, len(sub) // 6))]
    metrics = {
        "hand_body_peak_mad": round(max(step_diffs) if step_diffs else 0.0, 2),
        "turnaround_eye_diff": round(float(np.abs(frames[best_idx][eye_slice] - eye_f0).mean()), 2),
    }
    return int(best_idx), metrics


def _build_pure_pingpong_25fps(source: Path, target: Path, *, is_listening: bool = False) -> tuple[Path, int, float, dict[str, float]]:
    """Build a crisp 1280x704@25fps pure ping-pong loop (ZERO translucent crossfade ghosting)."""
    best_end, metrics = _find_neutral_turnaround(
        source,
        min_frame=50 if is_listening else 54,
        max_frame=78 if is_listening else 82,
    )
    slow = 1.08 if is_listening else 1.0
    total_src_frames = max(2, best_end + max(1, best_end - 2))
    loop_dur = (total_src_frames / float(FPS_RAW)) * slow
    fc = (
        f"[0:v]trim=start_frame=0:end_frame={best_end},setpts=PTS-STARTPTS,split=2[fwd][rev_in];"
        f"[rev_in]trim=start_frame=1:end_frame={max(2, best_end - 1)},reverse,setpts=PTS-STARTPTS[rev];"
        f"[fwd][rev]concat=n=2:v=1:a=0,setpts={slow:.3f}*PTS,fps={FPS_OUT},"
        f"scale={WIDTH}:{HEIGHT}:flags=lanczos:in_range=pc:out_color_matrix=bt709:out_range=tv,"
        f"setsar=1,format=yuv420p[v]"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(source),
            "-filter_complex", fc,
            "-map", "[v]", "-t", f"{loop_dur:.3f}", "-an",
            "-c:v", "libx264", "-preset", "medium", "-crf", "17",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-movflags", "+faststart", str(target),
        ],
        check=True,
        timeout=180,
    )
    return target, best_end, round(loop_dur, 2), metrics


def _run_modal_gfpgan_polish(
    polish_jobs: list[dict[str, Any]],
    *,
    endpoint: str,
    token: str,
) -> list[dict[str, Any]]:
    """Submit raw 720p host loops to Modal POST /lipsync/polish (GFPGANv1.4.pth, weight=0.45, randomize_noise=False)."""
    base = endpoint.strip().rstrip("/")
    for suffix in ("/submit", "/status", "/lipsync/submit", "/lipsync/status", "/lipsync/polish", "/ditto/submit", "/ditto/status"):
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = requests.post(f"{base}/lipsync/polish", headers=headers, json={"jobs": polish_jobs}, timeout=60)
    if resp.status_code >= 400:
        raise RuntimeError(f"Modal /lipsync/polish HTTP {resp.status_code}: {_sanitize(resp.text)}")
    call_id = resp.json().get("call_id")
    if not isinstance(call_id, str) or not call_id.startswith("fc-"):
        raise RuntimeError("Modal /lipsync/polish returned an invalid call_id.")
    print(f"[host-loops-v2] submitted {len(polish_jobs)} clip(s) to GFPGAN v1.4 polish (call={call_id[:12]})", flush=True)
    deadline = time.monotonic() + 900
    while True:
        st = requests.get(f"{base}/lipsync/status", headers=headers, params={"call_id": call_id}, timeout=60)
        if st.status_code >= 400:
            raise RuntimeError(f"Modal /lipsync/status HTTP {st.status_code}: {_sanitize(st.text)}")
        body = st.json()
        state = body.get("status")
        if state == "running":
            if time.monotonic() >= deadline:
                raise RuntimeError("GFPGAN polish timed out after 900s.")
            time.sleep(5)
            continue
        if state != "completed":
            raise RuntimeError(f"GFPGAN polish failed: {_sanitize(body.get('error') or body.get('detail') or state)}")
        return list(body.get("results") or [])


def _render_contact_sheet(loop_files: dict[str, Path], out_path: Path) -> Path:
    """Render a high-res Gate 1 contact sheet: 4 frames + 2x Face zoom + 2x Hands zoom per loop."""
    tile_w, tile_h = 360, 198
    cols = 6  # 4 evenly-spaced frames + Face 2x + Hands 2x
    names = [spec["name"] for spec in LOOP_SPECS if spec["name"] in loop_files and loop_files[spec["name"]].is_file()]
    if not names:
        return out_path
    label_h = 28
    row_h = tile_h + label_h
    sheet = Image.new("RGB", (cols * tile_w, len(names) * row_h), (10, 12, 16))
    draw = ImageDraw.Draw(sheet)

    with tempfile.TemporaryDirectory(prefix="loops-contact-") as tmp:
        tdir = Path(tmp)
        for r_idx, name in enumerate(names):
            mp4 = loop_files[name]
            y0 = r_idx * row_h
            draw.rectangle((0, y0, cols * tile_w, y0 + label_h), fill=(22, 26, 36))
            draw.text((12, y0 + 7), f"{name}  |  F1 (start)  |  F2 (25%)  |  F3 (50%)  |  F4 (75%)  |  FACE 2.5x  |  HANDS 2x", fill=(235, 240, 248))
            dur = float(
                subprocess.check_output(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(mp4)],
                    text=True,
                ).strip()
                or 5.0
            )
            stamps = [0.08, dur * 0.24, dur * 0.44, dur * 0.68]
            extracted: list[Image.Image] = []
            for c_idx, ts in enumerate(stamps):
                fp = tdir / f"{name}_{c_idx}.png"
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(mp4), "-frames:v", "1", str(fp)],
                    check=True,
                    timeout=30,
                )
                with Image.open(fp) as im:
                    rgb = im.convert("RGB")
                    extracted.append(rgb.copy())
                    sheet.paste(rgb.resize((tile_w, tile_h), Image.Resampling.LANCZOS), (c_idx * tile_w, y0 + label_h))
            # Col 4: Face 2.5x zoom from mid-gesture frame (index 1 or 2)
            mid = extracted[min(1, len(extracted) - 1)]
            mw, mh = mid.size
            face_box = (int(mw * 0.30), int(mh * 0.02), int(mw * 0.70), int(mh * 0.46))
            sheet.paste(mid.crop(face_box).resize((tile_w, tile_h), Image.Resampling.LANCZOS), (4 * tile_w, y0 + label_h))
            # Col 5: Hands 2x zoom from peak gesture frame (index 2)
            peak = extracted[min(2, len(extracted) - 1)]
            hand_box = (int(mw * 0.14), int(mh * 0.50), int(mw * 0.86), mh)
            sheet.paste(peak.crop(hand_box).resize((tile_w, tile_h), Image.Resampling.LANCZOS), (5 * tile_w, y0 + label_h))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    print(f"[host-loops-v2] saved Gate 1 contact sheet: {out_path.name} ({sheet.size[0]}x{sheet.size[1]})", flush=True)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="One-time 720p waist-up seated-host loop generation (Wan2.2 + GFPGAN v1.4)")
    parser.add_argument("--force", action="store_true", help="Regenerate even if manifest.json already exists in R2")
    parser.add_argument("--reuse-raw", action="store_true", help="Reuse existing R2 _raw clips without re-running Wan2.2")
    parser.add_argument("--only", type=str, default="", help="Comma-separated subset of loop names to regenerate")
    parser.add_argument("--seed-offset", type=int, default=0, help="Add offset to default seeds when regenerating a clip")
    parser.add_argument("--skip-polish", action="store_true", help="Skip Modal GFPGAN v1.4 polish (not recommended)")
    parser.add_argument("--contact-sheet", type=Path, default=None, help="Optional output PNG for Gate 1 multi-frame audit")
    args = parser.parse_args()

    from studio_modal_video import ModalHttpClient, _r2_client

    s3, bucket = _r2_client()
    manifest_key = f"{PREFIX}/manifest.json"
    existing_manifest: dict[str, Any] = {}
    try:
        obj = s3.get_object(Bucket=bucket, Key=manifest_key)
        existing_manifest = json.loads(obj["Body"].read().decode("utf-8"))
        if not args.force and not args.only.strip():
            print(f"[host-loops-v2] manifest already exists at {manifest_key}; skipping (use --force or --only).")
            return 0
    except Exception:
        existing_manifest = {}

    only_names = {s.strip() for s in args.only.split(",") if s.strip()}
    active_specs = [spec for spec in LOOP_SPECS if not only_names or spec["name"] in only_names]
    if not active_specs:
        print(f"[host-loops-v2] ERROR: --only matched no valid loop names. Valid: {[s['name'] for s in LOOP_SPECS]}")
        return 1

    ref_sources = {
        "host_a": ROOT / "public" / "assets" / "podcast-sets" / "host_a_seated.png",
        "host_b": ROOT / "public" / "assets" / "podcast-sets" / "host_b_seated.png",
    }
    for host, path in ref_sources.items():
        if not path.is_file():
            print(f"[host-loops-v2] ERROR: reference avatar missing for {host}: {path.name}")
            return 1

    est_gpu_seconds = len(active_specs) * 65 + 35
    est_usd = est_gpu_seconds * WAN_GPU_RATE_USD_PER_SEC + len(active_specs) * 0.002
    print(f"[host-loops-v2] target={len(active_specs)} x {WIDTH}x{HEIGHT} est_cost=${est_usd:.4f} (ceiling ${MAX_AUTHORIZED_USD:.2f})", flush=True)
    if est_usd > MAX_AUTHORIZED_USD:
        print("[host-loops-v2] ERROR: estimate exceeds authorized $0.40 ceiling; aborting before spend.")
        return 1

    tmp_root = Path(tempfile.mkdtemp(prefix="host-loops-v2-"))
    ref_urls: dict[str, str] = {}
    uploaded_temps: list[str] = []
    needed_hosts = sorted({spec["host"] for spec in active_specs})
    for host in needed_hosts:
        still = _waist_up_720p_reference(ref_sources[host], tmp_root / f"{host}_waistup_720p.png")
        key = f"{PREFIX}/_refs/{host}_waistup_720p.png"
        s3.upload_file(str(still), bucket, key, ExtraArgs={"ContentType": "image/png"})
        uploaded_temps.append(key)
        ref_urls[host] = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600)
        print(f"[host-loops-v2] staged {WIDTH}x{HEIGHT} waist-up ref for {host} ({still.stat().st_size} bytes)", flush=True)

    raw_keys = {spec["name"]: f"{PREFIX}/_raw/{spec['name']}_raw.mp4" for spec in active_specs}
    polished_keys = {spec["name"]: f"{PREFIX}/_polished/{spec['name']}_gfpgan.mp4" for spec in active_specs}
    by_beat: dict[str, dict[str, Any]] = {}
    reusing_raw = False
    if args.reuse_raw:
        all_present = True
        for spec in active_specs:
            try:
                s3.head_object(Bucket=bucket, Key=raw_keys[spec["name"]])
            except Exception:
                all_present = False
                break
        if all_present:
            reusing_raw = True
            print("[host-loops-v2] --reuse-raw: reusing existing R2 _raw clips ($0 Wan2.2 spend)", flush=True)
            for spec in active_specs:
                by_beat[f"loopv2-{spec['name']}"] = {"beat_id": f"loopv2-{spec['name']}", "status": "uploaded", "gpu_seconds": 0.0}

    if not reusing_raw:
        jobs = []
        for spec in active_specs:
            raw_key = raw_keys[spec["name"]]
            put_url = s3.generate_presigned_url(
                "put_object", Params={"Bucket": bucket, "Key": raw_key, "ContentType": "video/mp4"}, ExpiresIn=3600,
            )
            jobs.append({
                "beat_id": f"loopv2-{spec['name']}",
                "prompt": spec["prompt"],
                "negative_prompt": spec["negative"],
                "mode": "i2v",
                "image_url": ref_urls[spec["host"]],
                "width": WIDTH,
                "height": HEIGHT,
                "frames": FRAMES,
                "fps": FPS_RAW,
                "seed": int(spec["seed"]) + int(args.seed_offset),
                "r2_put_url": put_url,
                "r2_put_headers": {"Content-Type": "video/mp4"},
            })

        client = ModalHttpClient()
        call_id = client.submit(jobs)
        print(f"[host-loops-v2] submitted {len(jobs)} 720p Wan2.2 I2V jobs (call={call_id[:12]})", flush=True)
        deadline = time.monotonic() + 1800
        while True:
            try:
                results = client.status(call_id)
                break
            except TimeoutError:
                if time.monotonic() >= deadline:
                    print("[host-loops-v2] ERROR: Modal Wan2.2 generation timed out after 1800s.")
                    return 1
                time.sleep(10)
        by_beat = {str(r.get("beat_id") or ""): r for r in results if isinstance(r, dict)}

    total_wan_gpu = 0.0
    total_wan_cost = 0.0
    for spec in active_specs:
        beat_id = f"loopv2-{spec['name']}"
        result = by_beat.get(beat_id, {})
        status = str(result.get("status") or "missing")
        gpu_s = float(result.get("gpu_seconds") or 0.0)
        cost = gpu_s * WAN_GPU_RATE_USD_PER_SEC
        vram = float(result.get("peak_vram_gb") or 0.0)
        total_wan_gpu += gpu_s
        total_wan_cost += cost
        print(f"[host-loops-v2] wan22 {spec['name']}: status={status} gpu_s={gpu_s:.1f} vram={vram:.1f}GB cost=${cost:.4f}", flush=True)
        if status != "uploaded":
            print(f"[host-loops-v2] ERROR: {spec['name']} failed: {_sanitize(result.get('error') or status)}")
            return 1

    # One-time GFPGAN v1.4 full-face/eye polish (weight=0.45, randomize_noise=False) on Modal
    total_polish_gpu = 0.0
    total_polish_cost = 0.0
    source_keys_for_loop: dict[str, str] = dict(raw_keys)
    if not args.skip_polish:
        endpoint = os.getenv("MODAL_LIPSYNC_ENDPOINT_URL") or os.getenv("MODAL_ENDPOINT_URL", "")
        token = os.getenv("LENXIQ_MODAL_AUTH_TOKEN", "").strip()
        polish_jobs = []
        for spec in active_specs:
            src_url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": raw_keys[spec["name"]]}, ExpiresIn=3600)
            put_url = s3.generate_presigned_url(
                "put_object", Params={"Bucket": bucket, "Key": polished_keys[spec["name"]], "ContentType": "video/mp4"}, ExpiresIn=3600,
            )
            polish_jobs.append({
                "clip_id": spec["name"],
                "source_url": src_url,
                "r2_put_url": put_url,
                "r2_put_headers": {"Content-Type": "video/mp4"},
                "weight": GFPGAN_WEIGHT,
                "batch_size": 8,
            })
        polish_results = _run_modal_gfpgan_polish(polish_jobs, endpoint=endpoint, token=token)
        by_clip = {str(r.get("clip_id") or ""): r for r in polish_results if isinstance(r, dict)}
        for spec in active_specs:
            pr = by_clip.get(spec["name"], {})
            st = str(pr.get("status") or "missing")
            pgpu = float(pr.get("gpu_seconds") or 0.0)
            pcost = float(pr.get("estimated_cost_usd") or 0.0)
            total_polish_gpu += pgpu
            total_polish_cost += pcost
            print(f"[host-loops-v2] gfpgan {spec['name']}: status={st} gpu_s={pgpu:.2f} cost=${pcost:.5f}", flush=True)
            if st != "uploaded":
                print(f"[host-loops-v2] ERROR: GFPGAN polish failed for {spec['name']}: {_sanitize(pr.get('error') or st)}")
                return 1
            source_keys_for_loop[spec["name"]] = polished_keys[spec["name"]]

    manifest_loops: dict[str, Any] = dict(existing_manifest.get("loops") or {})
    local_finals: dict[str, Path] = {}
    for spec in active_specs:
        src_local = tmp_root / f"{spec['name']}_src.mp4"
        s3.download_file(bucket, source_keys_for_loop[spec["name"]], str(src_local))
        final_local = tmp_root / f"{spec['name']}.mp4"
        is_listening = spec["kind"] == "listening"
        _, turnaround_frame, loop_dur, metrics = _build_pure_pingpong_25fps(src_local, final_local, is_listening=is_listening)
        final_key = f"{PREFIX}/{spec['name']}.mp4"
        s3.upload_file(str(final_local), bucket, final_key, ExtraArgs={"ContentType": "video/mp4"})
        local_finals[spec["name"]] = final_local
        manifest_loops[spec["name"]] = {
            "r2_key": final_key,
            "resolution": f"{WIDTH}x{HEIGHT}",
            "fps": FPS_OUT,
            "duration_sec": loop_dur,
            "host": spec["host"],
            "kind": spec["kind"],
            "seed": int(spec["seed"]) + int(args.seed_offset),
            "gfpgan_polished": not args.skip_polish,
            "gfpgan_weight": GFPGAN_WEIGHT if not args.skip_polish else 0.0,
            "turnaround_frame": int(turnaround_frame),
            "metrics": metrics,
        }
        print(
            f"[host-loops-v2] stored {final_key} dur={loop_dur:.2f}s turnaround={turnaround_frame} "
            f"metrics={metrics} size={final_local.stat().st_size}B",
            flush=True,
        )

    # Download any untouched loops for a complete 4-row Gate 1 contact sheet.
    if args.contact_sheet is not None:
        for spec in LOOP_SPECS:
            name = spec["name"]
            if name not in local_finals and name in manifest_loops:
                dl = tmp_root / f"{name}_existing.mp4"
                try:
                    s3.download_file(bucket, manifest_loops[name]["r2_key"], str(dl))
                    local_finals[name] = dl
                except Exception:
                    pass
        _render_contact_sheet(local_finals, args.contact_sheet)

    total_cost = round(total_wan_cost + total_polish_cost, 4)
    total_gpu = round(total_wan_gpu + total_polish_gpu, 3)
    manifest = {
        "version": 2,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": "wan2.2-ti2v-5b-turbo+gfpgan-v1.4",
        "resolution": f"{WIDTH}x{HEIGHT}",
        "fps": FPS_OUT,
        "wan_gpu_seconds": round(total_wan_gpu, 3),
        "wan_cost_usd": round(total_wan_cost, 4),
        "gfpgan_gpu_seconds": round(total_polish_gpu, 3),
        "gfpgan_cost_usd": round(total_polish_cost, 5),
        "modal_gpu_seconds_total": total_gpu,
        "modal_cost_usd_total": total_cost,
        "note": "Permanent 720p waist-up body-gesture loops. NEVER store under renders/ (7-day lifecycle).",
        "loops": manifest_loops,
    }
    manifest_local = tmp_root / "manifest.json"
    manifest_local.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    s3.upload_file(str(manifest_local), bucket, manifest_key, ExtraArgs={"ContentType": "application/json"})

    # Clean up ephemeral staging objects (keep permanent loops + manifest).
    for key in [*uploaded_temps, *raw_keys.values(), *polished_keys.values()]:
        try:
            s3.delete_object(Bucket=bucket, Key=key)
        except Exception:
            pass

    print("[host-loops-v2] verifying permanent R2 objects (HeadObject):", flush=True)
    for item in manifest_loops.values():
        head = s3.head_object(Bucket=bucket, Key=item["r2_key"])
        print(f"  {item['r2_key']} size={head.get('ContentLength')} type={head.get('ContentType')}", flush=True)
    head = s3.head_object(Bucket=bucket, Key=manifest_key)
    print(f"  {manifest_key} size={head.get('ContentLength')} type={head.get('ContentType')}", flush=True)
    print(
        f"[host-loops-v2] TOTAL_MODAL_COST_USD={total_cost:.4f} (wan=${total_wan_cost:.4f} + gfpgan=${total_polish_cost:.5f}) "
        f"TOTAL_GPU_SECONDS={total_gpu:.1f}",
        flush=True,
    )
    print("[host-loops-v2] DONE", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[host-loops-v2] ERROR: {_sanitize(exc)}", flush=True)
        raise SystemExit(1)
