"""Zero-dependency canonical FFmpeg broadcast voice mastering & loudness verification.

Shared by BOTH Podcast Studio (`studio_podcast_engine.py`, `studio_podcast.py`) AND
Auto-Videos (`studio_audio.py`, `worker.py`) so every spoken output uses identical
posh, crackle-free, YouTube -16 LUFS broadcast mastering.
"""
from __future__ import annotations

import re
import subprocess
import wave
from functools import lru_cache
from pathlib import Path

BROADCAST_AAC_BITRATE = "192k"


@lru_cache(maxsize=1)
def ffmpeg_resample_48k_filter() -> str:
    """Return high-precision 48 kHz resampler filter (soxr when supported & stable, else Kaiser swr)."""
    try:
        probe_res = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-v", "error",
                "-f", "lavfi", "-i", "sine=f=220:r=24000:d=0.05",
                "-af", "aresample=48000:resampler=soxr",
                "-f", "null", "-",
            ],
            capture_output=True,
            timeout=10,
        )
        if probe_res.returncode == 0:
            return "aresample=48000:resampler=soxr"
    except Exception:
        pass
    return "aresample=48000:filter_size=64:phase_shift=10:cutoff=0.98"


def broadcast_voice_polish_filters(
    *,
    include_resample: bool = True,
    include_compressor: bool = True,
    include_limiter: bool = True,
    include_loudnorm: bool = True,
) -> list[str]:
    """Canonical FFmpeg broadcast voice mastering chain shared by Podcasts AND Auto-Videos.

    Eliminates Kokoro 24 kHz metallic sibilance/crackiness and turn-overlap clipping while
    producing smooth, warm, posh broadcast vocal presence targeting YouTube -16 LUFS.
    """
    chain: list[str] = []
    if include_resample:
        chain.append(ffmpeg_resample_48k_filter())
    chain.extend([
        "highpass=f=75",
        "equalizer=f=180:t=q:w=1.2:g=1.5",
        "equalizer=f=3200:t=q:w=1.5:g=-1.5",
        "equalizer=f=6800:t=q:w=2.0:g=-2.0",
    ])
    if include_compressor:
        chain.append("acompressor=threshold=-18dB:ratio=2.4:attack=15:release=120:makeup=2")
    if include_limiter:
        chain.append("alimiter=limit=-1.5dB:attack=5:release=50:level=0")
    if include_loudnorm:
        chain.append("loudnorm=I=-16:TP=-1.5:LRA=9")
        chain.append("aresample=48000")
    return chain


def measure_audio_mastering_metrics(path: Path) -> dict[str, float | int | bool]:
    """Measure integrated LUFS, true peak dBFS, and clipped sample count via FFmpeg ebur128 + astats."""
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-v", "info",
            "-i", str(path), "-map", "0:a:0",
            "-af", "ebur128=peak=true,astats=metadata=1:reset=0",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    stderr = result.stderr or ""
    lufs_matches = re.findall(r"^\s*I:\s*([-\d.]+)\s*LUFS", stderr, re.MULTILINE)
    tp_matches = re.findall(r"^\s*Peak:\s*([-\d.]+)\s*dBFS", stderr, re.MULTILINE)
    peak_matches = re.findall(r"Peak level dB:\s*([-\d.]+)", stderr)
    max_matches = re.findall(r"Max level:\s*([\d.]+)", stderr)
    integrated_lufs = float(lufs_matches[-1]) if lufs_matches else -99.0
    true_peak_dbfs = float(tp_matches[-1]) if tp_matches else (float(peak_matches[-1]) if peak_matches else 0.0)
    sample_peak_dbfs = float(peak_matches[-1]) if peak_matches else true_peak_dbfs
    max_linear = max((float(v) for v in max_matches), default=0.0)
    clipped_samples = 0
    if path.suffix.lower() == ".wav" and path.is_file():
        try:
            import numpy as np
            with wave.open(str(path), "rb") as wf:
                if wf.getsampwidth() == 2:
                    pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2")
                    clipped_samples = int(np.count_nonzero(np.abs(pcm.astype(np.int32)) >= 32767))
        except Exception:
            pass
    elif max_linear >= 0.9999:
        clipped_samples = 1
    return {
        "integrated_lufs": round(integrated_lufs, 2),
        "true_peak_dbfs": round(true_peak_dbfs, 2),
        "sample_peak_dbfs": round(sample_peak_dbfs, 2),
        "clipped_samples": clipped_samples,
        "peak_safe": true_peak_dbfs <= -1.0 and clipped_samples == 0,
    }
