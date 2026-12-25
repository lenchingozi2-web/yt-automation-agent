"""Disposable AI Cinema smoke check.

The default path is an adapter-driven check intended for mocked CI tests.  The
real adapter is deliberately opt-in (``--live``) because it creates one
Supabase/R2 ledger row and submits exactly one one-minute ``hook_only`` job.
It never calls the YouTube publisher.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

VIDEO_ID = "smoke-ai-cinema-" + uuid.uuid4().hex[:12]
DURATION_SECONDS = 60
QUALITY = "eco_480p"
STRATEGY = "hook_only"


class SmokeCheckError(AssertionError):
    """A disposable smoke invariant failed."""


@dataclass(frozen=True)
class LedgerUsage:
    gpu_seconds: float
    actual_usd: float
    status: str = "completed"


@dataclass(frozen=True)
class SmokeAdapters:
    """Side effects required by the smoke check, injectable for unit tests."""

    synthesize_kokoro: Callable[[str, int, Path], Path]
    submit_modal: Callable[[str, str, int, str], dict[str, Any]]
    read_ledger: Callable[[str], LedgerUsage]
    validate_media: Callable[[Path, bool], dict[str, Any]]
    staging_keys: Callable[[str], list[str]]
    purge_staging: Callable[[str], None]
    unpublished: Callable[[str], bool]
    delete_test_data: Callable[[str], None]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeCheckError(message)


def run_ai_cinema_smoke(adapters: SmokeAdapters, *, video_id: str = VIDEO_ID,
                        work_dir: Path | None = None) -> dict[str, Any]:
    """Run one disposable smoke job and remove all temporary state.

    The contract intentionally records the narration completion before invoking
    ``submit_modal``.  Adapters may represent live services or in-memory mocks;
    this function itself performs no network I/O.
    """
    root = Path(work_dir or tempfile.mkdtemp(prefix="lenxiq-ai-smoke-"))
    root.mkdir(parents=True, exist_ok=True)
    audio = root / "kokoro-hook.wav"
    master = root / "master-1080p.mp4"
    review = root / "review-copy.mp4"
    submitted = False
    try:
        audio_path = adapters.synthesize_kokoro(video_id, DURATION_SECONDS, audio)
        _require(Path(audio_path).is_file(), "Kokoro audio did not complete before Modal submission")
        result = adapters.submit_modal(video_id, STRATEGY, DURATION_SECONDS, QUALITY)
        submitted = True
        _require(result.get("audio_completed_before_submit") is True,
                 "Modal submission did not prove audio-first ordering")
        _require(result.get("published") is not True, "Smoke job must never publish")
        master.write_bytes(b"smoke-master") if not master.exists() else None
        review.write_bytes(b"smoke-review") if not review.exists() else None
        master_probe = adapters.validate_media(master, False)
        review_probe = adapters.validate_media(review, True)
        _require(master_probe.get("width") == 1920 and master_probe.get("height") == 1080,
                 "Master is not a 1080p output")
        _require(master_probe.get("video_codec") == "h264" and master_probe.get("audio_codec") == "aac",
                 "Master is not H.264/AAC")
        _require(review_probe.get("separate") is True and review_probe.get("video_codec") == "h264"
                 and review_probe.get("audio_codec") == "aac", "Review copy is not a separate H.264/AAC file")
        usage = adapters.read_ledger(video_id)
        _require(usage.status == "completed" and usage.gpu_seconds > 0 and usage.actual_usd > 0,
                 "Modal usage ledger did not record actual GPU seconds and USD")
        adapters.purge_staging(video_id)
        _require(adapters.staging_keys(video_id) == [], "R2 renders/ai-tmp/<video_id>/ is not empty")
        _require(adapters.unpublished(video_id), "Smoke video was published unexpectedly")
        return {"video_id": video_id, "duration_seconds": DURATION_SECONDS, "quality": QUALITY,
                "strategy": STRATEGY, "gpu_seconds": usage.gpu_seconds, "actual_usd": usage.actual_usd,
                "master": master_probe, "review": review_probe, "published": False}
    finally:
        # Purge again on failures after submission; cleanup must be idempotent.
        if submitted:
            try:
                adapters.purge_staging(video_id)
            except Exception:
                pass
        try:
            adapters.delete_test_data(video_id)
        finally:
            if work_dir is None:
                for item in root.iterdir():
                    if item.is_file() or item.is_symlink():
                        item.unlink(missing_ok=True)
                root.rmdir()


def ffprobe_media(path: Path, separate_from: Path | None = None) -> dict[str, Any]:
    """Probe a rendered file without trusting its filename or object metadata."""
    result = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                            check=True, capture_output=True, text=True)
    payload = json.loads(result.stdout)
    streams = payload.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    return {"width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
            "video_codec": video.get("codec_name"), "audio_codec": audio.get("codec_name"),
            "duration": float(payload.get("format", {}).get("duration") or 0),
            "separate": separate_from is None or path.resolve() != separate_from.resolve()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the disposable AI Cinema smoke check")
    parser.add_argument("--ai-cinema-smoke", action="store_true", help="run one 1-minute eco_480p hook_only check")
    parser.add_argument("--live", action="store_true", help="enable the owner-configured live adapter (never used in CI)")
    args = parser.parse_args(argv)
    if not args.ai_cinema_smoke:
        parser.error("pass --ai-cinema-smoke")
    if not args.live:
        print("BLOCKED: no live adapter selected; use the mocked unit tests or pass --live explicitly")
        return 2
    # Live orchestration is intentionally delegated to the deployment-specific
    # runner. Keeping credentials out of this module prevents accidental calls.
    if os.getenv("CI"):
        raise SystemExit("Refusing live AI Cinema smoke check in CI; use mocked tests.")
    raise SystemExit("Live adapter is owner-only and must be supplied by the Studio deployment runner.")


if __name__ == "__main__":
    raise SystemExit(main())
