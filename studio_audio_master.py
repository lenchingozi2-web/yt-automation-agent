"""Canonical FFmpeg transparent 2-pass broadcast voice mastering & loudness verification.

Shared universally by ALL 5 LenxiQ Studio video modes:
  1. Podcast Studio (`studio_podcast_engine.py`, `studio_podcast.py`)
  2. Auto-Long (`worker.py`, `studio_audio.py`)
  3. Auto-Short (`worker.py`, `studio_audio.py`)
  4. AI Cinema (`worker.py`, `studio_audio.py`)
  5. Custom Videos (`worker.py`, `studio_audio.py`)

Uses high-precision 48 kHz soxr resampling, gentle warm EQ + subtle de-ess,
transparent compression (ratio=1.8, attack=20ms, release=160ms), optional
formant-preserving rubberband pitch refinement (NEVER naive asetrate), and
true 2-pass linear EBU R128 `loudnorm=I=-16:TP=-1.5:LRA=10` (zero dynamic pumping).
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import wave
from functools import lru_cache
from pathlib import Path

BROADCAST_AAC_BITRATE = "192k"
TARGET_LUFS = -16.0
TARGET_TRUE_PEAK = -1.5
TARGET_LRA = 10.0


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


@lru_cache(maxsize=1)
def ffmpeg_supports_rubberband() -> bool:
    """Return True only if runner FFmpeg includes formant-preserving rubberband filter."""
    try:
        probe_res = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-v", "error",
                "-f", "lavfi", "-i", "sine=f=220:r=48000:d=0.05",
                "-af", "rubberband=pitch=1.0:formant=preserved",
                "-f", "null", "-",
            ],
            capture_output=True,
            timeout=10,
        )
        return probe_res.returncode == 0
    except Exception:
        return False


def ffmpeg_pitch_filter(semitones: float = 0.0) -> str | None:
    """Return formant-preserving rubberband pitch filter for subtle warmth (-0.3..+0.3 st), or None.

    NEVER uses naive asetrate pitch shifting (which creates robotic chipmunk/darth formants).
    """
    if not math.isfinite(semitones) or abs(semitones) < 1e-3:
        return None
    clamped = max(-0.3, min(0.3, float(semitones)))
    if not ffmpeg_supports_rubberband():
        return None
    ratio = 2.0 ** (clamped / 12.0)
    return f"rubberband=pitch={ratio:.6f}:formant=preserved"


def broadcast_voice_polish_filters(
    *,
    include_resample: bool = True,
    include_compressor: bool = True,
    include_limiter: bool = True,
    include_loudnorm: bool = True,
    pitch_semitones: float = 0.0,
) -> list[str]:
    """Canonical transparent FFmpeg studio voice chain shared across ALL 5 LenxiQ modes."""
    chain: list[str] = []
    if include_resample:
        chain.append(ffmpeg_resample_48k_filter())
    pitch = ffmpeg_pitch_filter(pitch_semitones)
    if pitch:
        chain.append(pitch)
    chain.extend([
        "highpass=f=70",
        "equalizer=f=160:t=q:w=1.2:g=1.0",
        "equalizer=f=6500:t=q:w=2.0:g=-1.5",
    ])
    if include_compressor:
        chain.append("acompressor=threshold=-20dB:ratio=1.8:attack=20:release=160:makeup=1.5")
    if include_limiter:
        chain.append("alimiter=limit=-1.5dB:attack=5:release=50:level=0")
    if include_loudnorm:
        chain.append(f"loudnorm=I={TARGET_LUFS:g}:TP={TARGET_TRUE_PEAK:g}:LRA={TARGET_LRA:g}")
        chain.append(ffmpeg_resample_48k_filter())
    return chain


def _measure_loudnorm_pass1(
    input_path: Path,
    pre_filters: list[str],
    *,
    target_lufs: float = TARGET_LUFS,
    true_peak: float = TARGET_TRUE_PEAK,
    lra: float = TARGET_LRA,
    timeout: int = 240,
) -> dict[str, float] | None:
    """Run Pass 1 of EBU R128 loudnorm measurement and parse the exact JSON stats."""
    af = ",".join([
        *pre_filters,
        f"loudnorm=I={target_lufs:g}:TP={true_peak:g}:LRA={lra:g}:print_format=json",
    ])
    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-v", "info", "-xerror",
            "-i", str(input_path), "-map", "0:a:0",
            "-af", af, "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    )
    matches = re.findall(r'\{\s*"input_i".*?\}', proc.stderr or "", re.S)
    if not matches:
        return None
    raw = json.loads(matches[-1])
    parsed: dict[str, float] = {}
    for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset"):
        val = float(raw[key])
        if not math.isfinite(val):
            return None
        parsed[key] = val
    return parsed


def master_audio_two_pass(
    input_wav: Path,
    output_wav: Path,
    *,
    apply_voice_polish: bool = True,
    apply_compressor: bool = True,
    pitch_semitones: float = 0.0,
    target_lufs: float = TARGET_LUFS,
    true_peak: float = TARGET_TRUE_PEAK,
    lra: float = TARGET_LRA,
    channels: int = 2,
    sample_rate: int = 48000,
    exact_samples: int | None = None,
    timeout: int = 360,
) -> Path:
    """Apply transparent studio polish + TRUE 2-pass linear loudnorm (zero pumping/grain).

    When `exact_samples` is provided (e.g. stitched Auto-Long/Auto-Short/AI Cinema/Custom
    Video master bus), pads/trims strictly to `exact_samples` at 48 kHz so per-scene A/V
    alignment remains frame-exact.
    """
    resample_48k = ffmpeg_resample_48k_filter()
    pre_filters: list[str] = []
    if apply_voice_polish:
        pre_filters = broadcast_voice_polish_filters(
            include_resample=True,
            include_compressor=apply_compressor,
            include_limiter=False,
            include_loudnorm=False,
            pitch_semitones=pitch_semitones,
        )
    else:
        pre_filters = [resample_48k]
        if apply_compressor:
            pre_filters.append("acompressor=threshold=-20dB:ratio=1.8:attack=20:release=160:makeup=1.5")

    stats = _measure_loudnorm_pass1(
        input_wav,
        pre_filters,
        target_lufs=target_lufs,
        true_peak=true_peak,
        lra=lra,
        timeout=timeout,
    )

    if stats is not None:
        loudnorm_pass2 = (
            f"loudnorm=I={target_lufs:g}:TP={true_peak:g}:LRA={lra:g}:"
            f"measured_I={stats['input_i']:.2f}:"
            f"measured_TP={stats['input_tp']:.2f}:"
            f"measured_LRA={stats['input_lra']:.2f}:"
            f"measured_thresh={stats['input_thresh']:.2f}:"
            f"offset={stats['target_offset']:.2f}:"
            "linear=true:print_format=summary"
        )
    else:
        # Degenerate silent/ultra-short clip fallback
        loudnorm_pass2 = f"loudnorm=I={target_lufs:g}:TP={true_peak:g}:LRA={lra:g}"

    post_filters = [
        *pre_filters,
        loudnorm_pass2,
        resample_48k,
        "alimiter=limit=-1.5dB:attack=5:release=50:level=0",
        f"aformat=channel_layouts={'stereo' if channels == 2 else 'mono'}",
    ]
    if exact_samples is not None and exact_samples > 0:
        post_filters.extend([
            f"apad=whole_len={int(exact_samples)}",
            f"atrim=end_sample={int(exact_samples)}",
            "asetpts=N/SR/TB",
        ])

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_wav.with_suffix(".master2p.tmp.wav")
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-xerror",
                "-i", str(input_wav), "-map", "0:a:0",
                "-af", ",".join(post_filters),
                "-ar", str(sample_rate), "-ac", str(channels), "-c:a", "pcm_s16le",
                str(tmp_out),
            ],
            check=True,
            timeout=timeout,
        )
        tmp_out.replace(output_wav)
    finally:
        tmp_out.unlink(missing_ok=True)
    return output_wav


def master_audio_with_bed_two_pass(
    voice_wav: Path,
    bed_audio: Path,
    output_wav: Path,
    *,
    duration_sec: float | None = None,
    apply_voice_polish: bool = True,
    apply_compressor: bool = True,
    pitch_semitones: float = 0.0,
    bed_volume: str = "-24dB",
    duck_ratio: float = 10.0,
    exact_samples: int | None = None,
    timeout: int = 360,
) -> Path:
    """Duck background bed under polished voice, mix cleanly, and run true 2-pass -16 LUFS mastering."""
    resample_48k = ffmpeg_resample_48k_filter()
    vox_filters = (
        broadcast_voice_polish_filters(
            include_resample=True,
            include_compressor=apply_compressor,
            include_limiter=False,
            include_loudnorm=False,
            pitch_semitones=pitch_semitones,
        )
        if apply_voice_polish
        else ([resample_48k, "acompressor=threshold=-20dB:ratio=1.8:attack=20:release=160:makeup=1.5"] if apply_compressor else [resample_48k])
    )
    vox_chain = ",".join(vox_filters)
    premix_wav = output_wav.with_suffix(".premix.tmp.wav")
    fc = (
        f"[0:a]{vox_chain},aformat=channel_layouts=stereo,asplit=2[vox_mix][vox_sc];"
        f"[1:a]{resample_48k},aformat=channel_layouts=stereo,volume={bed_volume}[bed];"
        f"[bed][vox_sc]sidechaincompress=threshold=0.02:ratio={float(duck_ratio):.1f}:attack=25:release=650[bed_duck];"
        "[vox_mix][bed_duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=-1.5dB:attack=5:release=50:level=0[aout]"
    )
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-xerror",
        "-i", str(voice_wav),
        "-stream_loop", "-1", "-i", str(bed_audio),
        "-filter_complex", fc,
        "-map", "[aout]",
    ]
    if duration_sec is not None and duration_sec > 0:
        cmd.extend(["-t", f"{duration_sec:.4f}"])
    cmd.extend(["-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(premix_wav)])
    try:
        subprocess.run(cmd, check=True, timeout=timeout)
        return master_audio_two_pass(
            premix_wav,
            output_wav,
            apply_voice_polish=False,
            apply_compressor=False,
            exact_samples=exact_samples,
            timeout=timeout,
        )
    finally:
        premix_wav.unlink(missing_ok=True)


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
        "peak_safe": true_peak_dbfs <= -1.5 and clipped_samples == 0,
    }
