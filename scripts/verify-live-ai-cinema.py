#!/usr/bin/env python3
"""Phase 4 Live 30-second AI Cinema Verification Render (Eco tier, 9:16, verbatim NETosis script).

Runs the exact end-to-end production pipeline:
  1. Builds verbatim draft + Film Director visual prompts via Node TS modules
     (buildVerbatimAiCinemaDraft + directAiCinema + ensureFullCinemaBeats + scriptPayload).
  2. Inserts the pending Studio job in Supabase `videos` so it appears in Queue -> Review.
  3. Renders it via `worker.process(video, supabase)` (FP32 Kokoro + 2-pass -16 LUFS mastering +
     Modal 2-stage RealVisXL V5.0 Lightning keyframe -> 720p Wan2.2 I2V on `eco_480p`).
  4. Downloads BOTH the saved Final Master MP4 and the Review Proxy MP4, extracts 6 frames from
     each into high-res contact sheets, measures audio LUFS/clipping + video CFR/sharpness/color,
     and verifies 100% verbatim narration + 0 Pixabay fallback.
Leaves the completed job in Queue -> Review (`publish_status: awaiting_review`, never published).
Prints NO secrets or presigned URLs.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw
from supabase import create_client

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from studio_audio_master import measure_audio_mastering_metrics
from studio_maintenance import metadata as stored_metadata
from studio_modal_video import _r2_client
import worker

TITLE = "The Cell That Shoots Its Own DNA to Trap Invaders"
VERBATIM_SCRIPT = (
    "Right now, deep inside your bloodstream, there is a white blood cell willing to pull the ultimate move. "
    "When bacteria get too big to swallow, a neutrophil stops chasing. "
    "Its nucleus swells, ruptures from the inside, and blasts its own sticky DNA straight out into the bloodstream "
    "like a glowing microscopic spiderweb. "
    "Trapped bacteria cannot move, and toxic enzymes woven into the web dissolve them on contact. "
    "Your immune system does not just fight. It turns its own genetics into a weapon."
)

STYLE_BIBLE = (
    "Photorealistic 3D medical cinema inside a dark crimson human bloodstream: "
    "100mm macro cinema lens, shallow depth of field, luminous translucent white blood cell membranes, "
    "sharp biconcave red blood cells, glowing electric-blue DNA web filaments trapping rod-shaped bacteria, "
    "dramatic volumetric rim lighting, deep obsidian shadows, cohesive dark crimson and electric-blue palette."
)


def _resolve_owner_user_id(db: Any, owner_email: str = "lenchingozi2@gmail.com") -> str:
    try:
        res = db.auth.admin.list_users(page=1, per_page=100)
        users = getattr(res, "users", None) or (res if isinstance(res, list) else [])
        for user in users:
            email = str(getattr(user, "email", "") or (user.get("email") if isinstance(user, dict) else "")).strip().lower()
            uid = str(getattr(user, "id", "") or (user.get("id") if isinstance(user, dict) else "")).strip()
            if email == owner_email.lower() and uid:
                return uid
    except Exception:
        pass
    rows = db.table("videos").select("user_id").order("created_at", desc=True).limit(20).execute().data or []
    for row in rows:
        uid = str(row.get("user_id") or "").strip()
        if uid:
            return uid
    raise RuntimeError("Could not resolve owner user_id in Supabase")


def _build_directed_draft() -> dict[str, Any]:
    node_code = r"""
import { buildVerbatimAiCinemaDraft } from "./src/lib/studio-import.ts";
import { directAiCinema, ensureFullCinemaBeats } from "./src/lib/studio-ai-director.ts";
import { scriptPayload } from "./src/lib/studio-server.ts";

const input = JSON.parse(process.argv[1]);
const base = buildVerbatimAiCinemaDraft(input.script, {
  format: "9:16",
  durationSeconds: 30,
  title: input.title,
});
const directed = await directAiCinema(
  {
    ...base,
    ai_cinema_mode: true,
    ai_video_tier: "eco_480p",
    ai_strategy: "full_cinema",
    ai_style_bible: input.style_bible,
    ai_fallback_on_cap: false,
    ai_include_presenter: false,
    ai_lipsync_enabled: false,
    verbatim_script: true,
    thumbnail_mode: "video_frame",
  },
  { tier: "eco_480p", strategy: "full_cinema", includePresenter: false },
);
const finalized = ensureFullCinemaBeats(directed);
const packed = scriptPayload(finalized);
console.log(JSON.stringify({ draft: finalized, packed }));
"""
    arg = json.dumps({"title": TITLE, "script": VERBATIM_SCRIPT, "style_bible": STYLE_BIBLE})
    result = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", node_code, arg],
        cwd=str(ROOT),
        check=True,
        capture_output=True,
        text=True,
        timeout=90,
    )
    return json.loads(result.stdout)


def _probe_and_sheet(mp4_path: Path, label: str, sheet_path: Path) -> dict[str, Any]:
    info = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(mp4_path)],
            text=True,
        )
    )
    v = next(s for s in info.get("streams", []) if s.get("codec_type") == "video")
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
    dur = float(info.get("format", {}).get("duration") or 0.0)
    avg_rate = str(v.get("avg_frame_rate") or "")
    r_rate = str(v.get("r_frame_rate") or "")

    timestamps = [round(max(0.2, min(dur - 0.2, dur * frac)), 2) for frac in (0.04, 0.22, 0.40, 0.58, 0.76, 0.94)]
    frames: list[np.ndarray] = []
    lap_vals: list[float] = []
    oversat_vals: list[float] = []
    with tempfile.TemporaryDirectory(prefix="live-proof-frames-") as tmp:
        tmp_dir = Path(tmp)
        for idx, ts in enumerate(timestamps):
            fp = tmp_dir / f"f{idx}.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(mp4_path), "-frames:v", "1", str(fp)],
                check=True,
                timeout=30,
            )
            arr = np.asarray(Image.open(fp).convert("RGB"), dtype=np.uint8)
            frames.append(arr)
            f = arr.astype(np.float32)
            r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
            luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
            lap = luma[:-2, 1:-1] + luma[2:, 1:-1] + luma[1:-1, :-2] + luma[1:-1, 2:] - 4.0 * luma[1:-1, 1:-1]
            lap_vals.append(round(float(np.var(lap)), 2))
            cmax = np.maximum(np.maximum(r, g), b)
            cmin = np.minimum(np.minimum(r, g), b)
            sat = np.where(cmax > 1e-3, (cmax - cmin) / np.maximum(cmax, 1e-3), 0.0)
            oversat_vals.append(round(float(np.mean((sat > 0.88) & (cmax > 180.0)) * 100.0), 2))

    # 3x2 grid sheet for portrait 9:16 video
    h, w = frames[0].shape[:2]
    scale = min(1.0, 560.0 / max(w, h))
    pw, ph = max(220, int(round(w * scale))), max(220, int(round(h * scale)))
    header_h = 34
    sheet = Image.new("RGB", (pw * 3, ph * 2 + header_h), (12, 14, 18))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle((0, 0, pw * 3, header_h), fill=(20, 24, 32))
    avg_lap = round(sum(lap_vals) / len(lap_vals), 2)
    max_oversat = max(oversat_vals)
    draw.text(
        (10, 9),
        f"{label} | {v.get('width')}x{v.get('height')} {v.get('pix_fmt')} cfr={avg_rate == r_rate} "
        f"dur={dur:.2f}s lap={avg_lap} oversat={max_oversat}%",
        fill=(235, 240, 248),
    )
    for idx, arr in enumerate(frames):
        col, row_i = idx % 3, idx // 3
        thumb = Image.fromarray(arr, mode="RGB").resize((pw, ph), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (col * pw, header_h + row_i * ph))
        draw.text((col * pw + 8, header_h + row_i * ph + 6), f"t={timestamps[idx]:.2f}s lap={lap_vals[idx]}", fill=(255, 235, 130))
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(sheet_path)

    audio_metrics = measure_audio_mastering_metrics(mp4_path)
    return {
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
        "codec": str(v.get("codec_name") or ""),
        "pix_fmt": str(v.get("pix_fmt") or ""),
        "color_space": str(v.get("color_space") or ""),
        "has_b_frames": int(v.get("has_b_frames") or 0),
        "avg_frame_rate": avg_rate,
        "r_frame_rate": r_rate,
        "cfr": bool(avg_rate and avg_rate == r_rate),
        "duration_seconds": round(dur, 3),
        "size_bytes": mp4_path.stat().st_size,
        "bitrate_kbps": round(float(info.get("format", {}).get("bit_rate") or 0) / 1000.0, 1),
        "audio_codec": str(a.get("codec_name") or ""),
        "audio_sample_rate": int(a.get("sample_rate") or 0),
        "audio_metrics": audio_metrics,
        "avg_laplacian_var": avg_lap,
        "per_frame_laplacian": lap_vals,
        "max_oversat_pct": max_oversat,
        "sheet_path": str(sheet_path),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, default=Path("live_cinema_proof"))
    args = parser.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    supabase_url = os.getenv("SUPABASE_URL") or os.environ["NEXT_PUBLIC_SUPABASE_URL"]
    supabase_key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    db = create_client(supabase_url, supabase_key)
    owner_uid = _resolve_owner_user_id(db)

    built = _build_directed_draft()
    draft = built["draft"]
    packed = built["packed"]
    spoken_joined = " ".join(s["narration"].strip() for s in draft["scenes"])
    if spoken_joined != VERBATIM_SCRIPT:
        raise RuntimeError(f"Verbatim narration drift detected before insert!\nGot: {spoken_joined}")

    job_id = str(uuid.uuid4())
    scenes = [dict(s) for s in draft["scenes"]]
    scenes[0]["_studio"] = {
        **packed["metadata"],
        "title": draft["title"],
        "thumbnail_title": draft["thumbnail_title"],
        "format": "9:16",
        "duration_seconds": 30,
        "ai_cinema_mode": True,
        "ai_video_tier": "eco_480p",
        "ai_strategy": "full_cinema",
        "ai_fallback_on_cap": False,
        "verbatim_script": True,
        "thumbnail_mode": "video_frame",
        "progress_note": "Queued for Phase 4 live AI Cinema verification",
    }

    row_payload = {
        "id": job_id,
        "user_id": owner_uid,
        "title": draft["title"],
        "status": "rendering",
        "scenes": scenes,
    }
    inserted = db.table("videos").insert(row_payload).execute().data
    if not inserted:
        raise RuntimeError("Failed to insert live AI Cinema verification job into Supabase")
    video = inserted[0]
    worker.save_fields(db, video, render_started_at=datetime.now(timezone.utc).isoformat(), progress_note="Starting AI Cinema verification render")
    print(f"[live:proof] inserted job_id={job_id} scenes={len(scenes)} tier=eco_480p format=9:16", flush=True)

    t0 = time.monotonic()
    ok = worker.render_job(video, db)
    elapsed = round(time.monotonic() - t0, 1)
    if not ok:
        raise RuntimeError(f"Live AI Cinema job {job_id} failed to render")

    refreshed = db.table("videos").select("*").eq("id", job_id).limit(1).execute().data[0]
    details = stored_metadata(refreshed)
    stored_scenes = refreshed.get("scenes")
    if isinstance(stored_scenes, str):
        stored_scenes = json.loads(stored_scenes)
    stored_narration = " ".join(str(s.get("narration") or "").strip() for s in (stored_scenes or []))

    # Query actual Modal spend for this job_id from modal_usage_ledger
    ledger_rows = db.table("modal_usage_ledger").select("gpu_seconds,estimated_usd,actual_usd,status").eq("video_id", job_id).execute().data or []
    modal_gpu_s = round(sum(float(r.get("gpu_seconds") or 0) for r in ledger_rows), 2)
    modal_usd = round(sum(float(r.get("actual_usd") if r.get("actual_usd") is not None else r.get("estimated_usd") or 0) for r in ledger_rows), 5)

    with tempfile.TemporaryDirectory(prefix="live-proof-dl-") as tmp:
        tmp_dir = Path(tmp)
        master_mp4 = tmp_dir / "master.mp4"
        review_mp4 = tmp_dir / "review.mp4"

        # Download final master from R2 renders/<job_id>.mp4
        s3, bucket = _r2_client()
        s3.download_file(bucket, f"renders/{job_id}.mp4", str(master_mp4))

        # Download review proxy from public Supabase video_url
        review_url = str(details.get("video_url") or "")
        if not review_url.startswith("https://"):
            raise RuntimeError("Completed job is missing public review video_url")
        urllib.request.urlretrieve(review_url, str(review_mp4))

        master_report = _probe_and_sheet(master_mp4, f"Master {job_id[:8]}", args.out_dir / "live_netosis_master_frames.png")
        review_report = _probe_and_sheet(review_mp4, f"Review {job_id[:8]}", args.out_dir / "live_netosis_review_frames.png")

    telemetry = details.get("ai_cinema_telemetry") or {}
    report = {
        "job_id": job_id,
        "title": refreshed.get("title"),
        "status": refreshed.get("status"),
        "publish_status": details.get("publish_status"),
        "render_elapsed_seconds": elapsed,
        "verbatim_exact_match": stored_narration == VERBATIM_SCRIPT,
        "stored_narration": stored_narration,
        "narration_engine": details.get("narration_engine"),
        "narration_voice": details.get("narration_voice"),
        "fallback_used": bool(details.get("fallback_used")),
        "fallback_clip_count": int(details.get("fallback_clip_count") or 0),
        "ai_cinema_telemetry": telemetry,
        "modal_ledger_rows": len(ledger_rows),
        "modal_gpu_seconds": modal_gpu_s,
        "modal_actual_usd": modal_usd,
        "scene_prompts": [
            {
                "scene": s.get("scene_number"),
                "narration": s.get("narration"),
                "beats": [b.get("prompt") for b in (s.get("ai_beats") or [])],
            }
            for s in (stored_scenes or [])
        ],
        "master": master_report,
        "review_proxy": review_report,
    }
    (args.out_dir / "live_netosis_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "scene_prompts"}, indent=2), flush=True)

    assert report["status"] == "completed", "Job did not complete"
    assert report["verbatim_exact_match"], "Narration drifted from verbatim script!"
    assert report["fallback_used"] is False, "Pixabay fallback was used!"
    assert int(telemetry.get("stock_clip_count") or 0) == 0, "Stock clips used in Full Cinema!"
    assert report["narration_engine"] == "kokoro", f"Expected kokoro, got {report['narration_engine']}"
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
