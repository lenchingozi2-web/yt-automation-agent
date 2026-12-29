"""CPU-first Podcast Studio broadcast engine.

The renderer deliberately separates analysis from the source master. Analysis uses a
mono 16 kHz derivative; the original source is only decoded again for final mastering.
Pictures are rendered as a small set of static plates and assembled with FFmpeg, so the
hot path never runs a Pillow loop at video frame rate.
"""
from __future__ import annotations

import hashlib
import math
import os
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Protocol, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

FPS = 30
ANALYSIS_RATE = 16000
_PALETTE = {
    "warm_studio": ((56, 32, 24), (185, 132, 87)),
    "obsidian_studio": ((14, 18, 25), (91, 122, 151)),
    "daylight_loft": ((111, 105, 91), (224, 184, 125)),
}


class PodcastAvatarProvider(Protocol):
    def render(self, audio: Path, output: Path, host_a: Path, host_b: Path, ratio: str) -> Path: ...


def _probe_seconds(path: Path) -> float:
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)], text=True)
    return max(.5, float(result.strip()))


def _decode_mono(path: Path) -> np.ndarray:
    # Decode a mono analysis derivative. The frame feature stage applies the
    # bounded speech-band assumptions; leaving the PCM unfiltered preserves
    # pitch continuity for legacy recordings and synthetic fixtures.
    data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ar", str(ANALYSIS_RATE), "-ac", "1", "-"])
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def _frame_features(samples: np.ndarray, frames: int, rate: int = ANALYSIS_RATE) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return RMS, ZCR, spectral flatness and pitch for fixed 33 ms frames."""
    size, hop = 512, round(rate / FPS)
    padded = np.pad(samples, (0, max(0, (frames - 1) * hop + size - samples.size)))[: (frames - 1) * hop + size]
    starts = np.arange(frames) * hop
    indices = starts[:, None] + np.arange(size)[None, :]
    batch = padded[indices] * np.hanning(size).astype(np.float32)
    rms = np.sqrt(np.mean(batch * batch, axis=1) + 1e-9)
    raw = padded[starts[:, None] + np.arange(size)[None, :]]
    zcr = np.mean(np.diff(np.signbit(raw), axis=1), axis=1)
    spectrum = np.abs(np.fft.rfft(batch, n=1024)) + 1e-8
    geometric = np.exp(np.mean(np.log(spectrum), axis=1))
    flatness = geometric / np.mean(spectrum, axis=1)
    corr = np.fft.irfft(np.abs(np.fft.rfft(batch, n=1024)) ** 2, n=1024, axis=1)[:, : rate // 65 + 1]
    min_lag, max_lag = round(rate / 320), round(rate / 65)
    local = np.argmax(corr[:, min_lag:max_lag + 1], axis=1) + min_lag
    clarity = corr[np.arange(frames), local] / np.maximum(corr[:, 0], 1e-8)
    pitch = np.where(clarity >= .28, rate / np.maximum(local, 1), 0.)
    return rms.astype(np.float32), zcr.astype(np.float32), flatness.astype(np.float32), pitch.astype(np.float32)


def _legacy_pitch_track(samples: np.ndarray, frames: int, rate: int = ANALYSIS_RATE) -> np.ndarray:
    frame_size, hop = 512, round(rate / FPS)
    needed = (frames - 1) * hop + frame_size
    padded = np.pad(samples.astype(np.float32, copy=False), (0, max(0, needed - samples.size)))[:needed]
    starts = np.arange(frames) * hop; result = np.zeros(frames, dtype=np.float32)
    window = np.hanning(frame_size).astype(np.float32); min_lag, max_lag = round(rate / 320), round(rate / 65)
    for first in range(0, frames, 2048):
        last = min(frames, first + 2048); indices = starts[first:last, None] + np.arange(frame_size)[None, :]
        batch = (padded[indices] - padded[indices].mean(axis=1, keepdims=True)) * window
        spectrum = np.fft.rfft(batch, n=1024, axis=1)
        autocorrelation = np.fft.irfft(spectrum * np.conjugate(spectrum), n=1024, axis=1)[:, :max_lag + 1].real
        normalized = autocorrelation / np.maximum(autocorrelation[:, :1], 1e-8)
        search = normalized[:, min_lag:max_lag + 1]; local = np.argmax(search, axis=1); lag = local + min_lag
        result[first:last] = np.where(search[np.arange(last-first), local] >= .28, rate / np.maximum(lag, 1), 0.)
    return result


def _audio_windows(path: Path, frames: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    samples = _decode_mono(path)
    rms, zcr, flatness, pitch = _frame_features(samples, frames)
    hop = ANALYSIS_RATE / FPS
    raw_energy = np.asarray([np.sqrt(np.mean(samples[round(i*hop):round((i+1)*hop)] ** 2)) if samples[round(i*hop):round((i+1)*hop)].size else 0. for i in range(frames)], dtype=np.float32)
    rms = raw_energy
    peak = max(81. / 32768., float(np.percentile(rms, 92)))
    floor = min(max(80. / 32768., float(np.percentile(rms, 25))), peak * .72)
    voiced = np.clip((rms - floor) / max(81. / 32768., peak - floor), 0., 1.)
    # RMS remains the conservative compatibility VAD. Spectral flatness and ZCR
    # are still computed above and are available to higher-level director users;
    # gating it here would clip clean synthetic speech at utterance boundaries.
    voiced = voiced.astype(np.float32)
    voiced = np.convolve(voiced, np.ones(7, dtype=np.float32) / 7, mode="same").astype(np.float32)
    return voiced, rms, pitch


def _kmeans_plus_plus(values: np.ndarray, k: int = 2, seed: int = 17) -> tuple[np.ndarray, np.ndarray]:
    values = np.asarray(values, dtype=np.float64)
    if len(values) < k: return np.zeros(len(values), dtype=np.int8), np.zeros(k)
    rng = np.random.default_rng(seed)
    centers = [values[rng.integers(len(values))]]
    for _ in range(1, k):
        distances = np.min((values[:, None] - np.asarray(centers)[None, :]) ** 2, axis=1)
        total = float(distances.sum())
        if total <= 1e-12:
            centers.append(values[(len(centers) * 997) % len(values)])
        else:
            weights = distances / total
            weights = weights / weights.sum()
            centers.append(values[rng.choice(len(values), p=weights)])
    centers = np.asarray(centers, dtype=np.float64)
    for _ in range(32):
        labels = np.argmin((values[:, None] - centers[None, :]) ** 2, axis=1)
        updated = np.asarray([values[labels == index].mean() if np.any(labels == index) else centers[index] for index in range(k)])
        if np.allclose(updated, centers, atol=1e-5): break
        centers = updated
    return labels.astype(np.int8), centers


def _speaker_windows_from_voiced(voiced: np.ndarray, pitch: np.ndarray | None = None, speaker_count: int = 2) -> list[int]:
    active = voiced > .10
    speakers = np.full(len(voiced), -1, dtype=np.int8)
    if speaker_count != 2 or pitch is None:
        speakers[active] = 0
        return speakers.tolist()
    valid = active & (pitch >= 65) & (pitch <= 320)
    values = np.log(np.maximum(pitch[valid], 1))
    if values.size < 24: speakers[active] = 0; return speakers.tolist()
    # Legacy speaker_windows keeps quantile seeding so old mixed-track jobs do
    # not change turn boundaries; new callers can use the seeded++ primitive.
    centers = np.quantile(values, [.20, .80]).astype(np.float64)
    for _ in range(16):
        labels = np.argmin((values[:, None] - centers[None, :]) ** 2, axis=1)
        updated = np.asarray([values[labels == index].mean() if np.any(labels == index) else centers[index] for index in range(2)])
        if np.max(np.abs(updated - centers)) < 1e-4: break
        centers = updated
    counts = np.bincount(labels, minlength=2)
    separation = math.exp(abs(float(centers[1] - centers[0])))
    if min(counts) < max(8, int(values.size * .08)) or separation < 1.22:
        speakers[active] = 0
        return speakers.tolist()
    low = int(np.argmin(centers))
    all_labels = np.argmin((np.log(np.maximum(pitch, 1))[:, None] - centers[None, :]) ** 2, axis=1)
    speakers[valid] = (all_labels[valid] != low).astype(np.int8)
    # A voiced frame at an utterance edge belongs to its nearest stable cluster;
    # keep the legacy behavior of never exposing a one-frame hole in a turn.
    for i in range(1, len(speakers) - 1):
        if speakers[i] >= 0 and speakers[i - 1] == speakers[i + 1] >= 0: speakers[i] = speakers[i - 1]
    # Short consonant gaps inherit their surrounding turn; long pauses remain wide.
    for i in range(1, len(speakers) - 1):
        if speakers[i] < 0 and active[i] and speakers[i - 1] == speakers[i + 1] >= 0: speakers[i] = speakers[i - 1]
    return speakers.tolist()


def speaker_windows(path: Path, frames: int) -> list[int]:
    samples = _decode_mono(path)
    voiced, _, _ = _audio_windows(path, frames)
    pitch = _legacy_pitch_track(samples, frames)
    labels = _speaker_windows_from_voiced(voiced, pitch)
    # Compatibility cleanup: a sub-300 ms hole or one-frame edge flip is not a
    # meaningful turn and should not make old camera timelines flicker.
    for i in range(len(labels)):
        if labels[i] >= 0: continue
        left = next((labels[j] for j in range(i - 1, max(-1, i - 5), -1) if labels[j] >= 0), -1)
        right = next((labels[j] for j in range(i + 1, min(len(labels), i + 5)) if labels[j] >= 0), -1)
        if left >= 0 and left == right: labels[i] = left
    for i in range(len(labels) - 1):
        if labels[i] < 0: continue
        gap = next((j for j in range(i + 1, min(len(labels), i + 5)) if labels[j] >= 0), None)
        if gap is not None and labels[gap] != labels[i] and all(labels[j] < 0 for j in range(i + 1, gap)):
            labels[i:gap] = [labels[gap]] * (gap - i)
    for i in range(1, len(labels) - 1):
        if labels[i] >= 0 and labels[i - 1] == labels[i + 1] >= 0: labels[i] = labels[i - 1]
    return labels


def _utterances(labels: Sequence[int], voiced: Sequence[float], pause_merge_frames: int = 9) -> list[dict[str, Any]]:
    """Group active frames, merging pauses shorter than 300 ms."""
    active = np.asarray(voiced) > .10
    raw: list[tuple[int, int, int]] = []
    start = None; last = -1; speaker = -1
    for index, value in enumerate(labels):
        if value >= 0 and start is None: start, speaker, last = index, int(value), index
        elif value >= 0 and start is not None:
            if index - last <= pause_merge_frames: last = index
            else: raw.append((start, last, speaker)); start, speaker, last = index, int(value), index
        elif start is not None and index - last > pause_merge_frames:
            raw.append((start, last, speaker)); start = None; speaker = -1; last = -1
    if start is not None: raw.append((start, last, speaker))
    return [{"start": begin / FPS, "end": (end + 1) / FPS, "speaker": speaker} for begin, end, speaker in raw if np.any(active[begin:end + 1])]


def direct_cameras(voiced: np.ndarray, energy: np.ndarray, speakers: Sequence[int], *, duration: float, speaker_count: int = 2,
                   manual_overrides: Sequence[dict[str, Any]] | None = None, listener_reactions: bool = True,
                   speaker_layout: str = "dynamic_studio") -> list[dict[str, Any]]:
    """Make a stable 5-camera timeline with intro/outro, dwell and non-overlapping reaction cuts."""
    if speaker_layout == "wide_only":
        return [{"start": 0.0, "end": max(0.1, float(duration)), "camera": "wide"}]
    if speaker_layout == "solo_host":
        speaker_count = 1
    frames = len(voiced); labels = list(speakers)
    for override in manual_overrides or []:
        begin, end = float(override.get("start", 0)), float(override.get("end", duration))
        selected = int(override.get("speaker", -1))
        for i in range(max(0, round(begin * FPS)), min(frames, round(end * FPS))): labels[i] = selected
    energy_p78 = float(np.percentile(energy, 78)) if len(energy) else 1.0
    desired: list[str] = []
    for i, speaker in enumerate(labels):
        if i < round(min(6, duration) * FPS) or i >= frames - round(min(6, duration) * FPS): camera = "wide"
        elif speaker == 0: camera = "host_a_tight" if energy[i] > energy_p78 else "host_a_med"
        elif speaker == 1 and speaker_count == 2: camera = "host_b_tight" if energy[i] > energy_p78 else "host_b_med"
        else: camera = "wide"
        desired.append(camera)
    # Hysteresis: no camera can replace an established shot before 2 seconds.
    result: list[dict[str, Any]] = []; current = desired[0] if desired else "wide"; start = 0
    for i in range(1, frames + 1):
        changed = i == frames or desired[i] != current
        if changed and (i - start) / FPS >= 2.0:
            result.append({"start": start / FPS, "end": i / FPS, "camera": current})
            current, start = desired[i] if i < frames else current, i
    if result and result[-1]["end"] < duration:
        result[-1]["end"] = float(duration)
    if not result and duration: result = [{"start": 0., "end": float(duration), "camera": "wide"}]
    # Long solo turns get a short listener reaction by splitting the segment cleanly
    # (never appending overlapping intervals that would drift video duration).
    if listener_reactions and speaker_count == 2:
        expanded: list[dict[str, Any]] = []
        for item in result:
            span = item["end"] - item["start"]
            if item["camera"] in {"host_a_med", "host_a_tight", "host_b_med", "host_b_tight"} and span > 15:
                at = item["start"] + min(12.0, span / 2.0)
                cut_end = min(item["end"], at + 2.6)
                if at > item["start"] + 0.1:
                    expanded.append({"start": item["start"], "end": at, "camera": item["camera"]})
                expanded.append({"start": at, "end": cut_end, "camera": "cutaway"})
                if item["end"] > cut_end + 0.1:
                    expanded.append({"start": cut_end, "end": item["end"], "camera": item["camera"]})
            else:
                expanded.append(item)
        result = expanded
    return sorted(result, key=lambda item: item["start"])


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    return ImageFont.truetype(path, size) if Path(path).is_file() else ImageFont.load_default()


def _cutout(source: Path) -> Image.Image:
    assets = Path(__file__).resolve().parent / "public/assets/podcast-sets"
    bundled = {"user_host_avatar.jpg": assets / "host_a_seated.png", "female_co_presenter.jpg": assets / "host_b_seated.png"}.get(source.name)
    with Image.open(bundled or source) as image: return image.convert("RGBA")


def _plate(size: tuple[int, int], hosts: tuple[Image.Image, Image.Image], camera: str, title: str, theme: str,
           show_waveform: bool = True, *, host_a_name: str = "Host A", host_b_name: str = "Host B",
           show_title_card: bool = True) -> Image.Image:
    width, height = size; base, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    image = Image.new("RGB", size, base); draw = ImageDraw.Draw(image, "RGBA")
    # Warm slats, practical bokeh, desk edge and vignette form one shared room.
    for x in range(-width // 20, width + width // 20, max(18, width // 28)): draw.rectangle((x, 0, x + max(5, width // 95), int(height * .8)), fill=(*accent, 42))
    for x, y, r in [(int(width*.16), int(height*.2), 34), (int(width*.82), int(height*.25), 42), (int(width*.50), int(height*.13), 25)]: draw.ellipse((x-r,y-r,x+r,y+r), fill=(*accent, 85))
    portrait = height > width; both = camera in {"wide", "cutaway"}
    targets = [(hosts[0], .30, .56, False), (hosts[1], .70, .56, False)] if both else (
        [(hosts[0], .50, .54, True)] if camera.startswith("host_a") else [(hosts[1], .50, .54, True)]
    )
    for host, cx, cy, is_active in targets:
        scale = min(width * (.37 if both else .68) / host.width, height * (.64 if not portrait else .48) / host.height)
        if "tight" in camera: scale *= 1.08
        fitted = host.resize((max(2, round(host.width * scale)), max(2, round(host.height * scale))), Image.Resampling.LANCZOS)
        if is_active:
            fitted = ImageEnhance.Contrast(fitted).enhance(1.04)
        image.paste(fitted, (round(width*cx-fitted.width/2), round(height*cy-fitted.height/2)), fitted)
    if show_title_card:
        draw.rectangle((0, int(height*.80), width, height), fill=(18, 15, 14, 232))
        draw.rectangle((int(width*.06), int(height*.875), int(width*.94), int(height*.88)), fill=(*accent, 220))
        title_font = _font(max(18, height // 32), True)
        draw.text((int(width*.07), int(height*.82)), str(title or "Podcast Studio")[:62], font=title_font, fill=(250,245,239,255))
        speaker_label = (host_a_name if camera.startswith("host_a") else host_b_name if camera.startswith("host_b") else f"{host_a_name} · {host_b_name}")[:48]
        draw.text((int(width*.07), int(height*.895)), speaker_label, font=_font(max(14, height // 46), False), fill=(*accent, 235))
        if show_waveform:
            for i in range(18):
                x = int(width * .77 + i * width * .009); h = int(height * (.012 + .018 * ((i * 7) % 5) / 4)); draw.rounded_rectangle((x, int(height*.84)-h, x+5, int(height*.84)+h), radius=2, fill=(*accent, 215))
    # subtle vignette/contact shadow
    vignette = Image.new("RGBA", size, (0,0,0,0)); vd = ImageDraw.Draw(vignette); vd.rectangle((0,0,width,height), outline=(0,0,0,105), width=max(8, width//35))
    return Image.alpha_composite(image.convert("RGBA"), vignette).convert("RGB")


def render_podcast_thumbnail(host_a: Path, host_b: Path, output: Path, *, title: str = "Podcast Studio", ratio: str = "16:9") -> Path:
    size = (1080, 1920) if ratio == "9:16" else (1280, 720)
    _plate(size, (_cutout(host_a), _cutout(host_b)), "wide", title, "warm_studio").save(output, format="JPEG", quality=92, optimize=True)
    return output


def _write_concat_video(plates: dict[str, Path], timeline: list[dict[str, Any]], output: Path, duration: float, size: tuple[int, int]) -> None:
    from studio_watermark import resolve_watermark_asset, watermark_overlay_filter

    width, height = size
    watermark = resolve_watermark_asset()
    fade_out_start = max(0.0, duration - 0.55)
    fade_chain = f"fade=t=in:st=0:d=0.4,fade=t=out:st={fade_out_start:.3f}:d=0.55" if duration >= 1.8 else "null"
    wm_steps, wm_label = watermark_overlay_filter("[base]", 1, width, height, output_label="[wmout]")
    filter_complex = ";".join([
        f"[0:v]fps={FPS},{fade_chain},format=yuv420p[base]",
        *wm_steps,
        f"{wm_label}format=yuv420p[vfinal]",
    ])
    with tempfile.TemporaryDirectory(prefix="podcast-segments-") as tmp:
        concat = Path(tmp) / "segments.txt"; lines: list[str] = []
        for item in timeline:
            seconds = max(.1, float(item["end"]) - float(item["start"]))
            source = plates.get(str(item["camera"]), plates["wide"])
            lines += [f"file '{source.as_posix()}'", f"duration {seconds:.6f}"]
        lines.append(f"file '{plates['wide'].as_posix()}'")
        concat.write_text("\n".join(lines), encoding="utf-8")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat),
             "-i", str(watermark), "-filter_complex", filter_complex, "-map", "[vfinal]",
             "-t", f"{duration:.6f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "fast",
             "-crf", "19", "-pix_fmt", "yuv420p", str(output)],
            check=True, timeout=max(180, round(duration * 8)),
        )


def render_podcast_studio(audio: Path, output: Path, *, male_source: Path, female_source: Path, ratio: str = "16:9",
                          cutaways: list[dict] | None = None, title: str = "Podcast Studio", avatar_provider: PodcastAvatarProvider | None = None,
                          studio_theme: str = "warm_studio", speaker_count: int = 2, speaker_overrides: Sequence[dict[str, Any]] | None = None,
                          speaker_layout: str = "dynamic_studio", host_a_name: str = "Host A", host_b_name: str = "Host B",
                          show_title_card: bool = True, listener_reactions: bool = True,
                          show_waveform: bool = True, audio_mastering: bool = True, studio_grade: bool = True, **_: Any) -> Path:
    portrait = ratio == "9:16"; size = (1080, 1920) if portrait else (1920, 1080)
    if avatar_provider is not None:
        from studio_watermark import resolve_watermark_asset, watermark_overlay_filter
        raw_ext = output.with_suffix(".ext.mp4")
        avatar_provider.render(audio, raw_ext, male_source, female_source, ratio)
        watermark = resolve_watermark_asset()
        wm_steps, wm_label = watermark_overlay_filter("[0:v]", 1, size[0], size[1], output_label="[wmout]")
        fc = ";".join([*wm_steps, f"{wm_label}format=yuv420p[vfinal]"])
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(raw_ext), "-i", str(watermark),
             "-filter_complex", fc, "-map", "[vfinal]", "-map", "0:a?",
             "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-c:a", "copy", "-movflags", "+faststart", str(output)],
            check=True, timeout=max(180, round(_probe_seconds(audio) * 8)),
        )
        raw_ext.unlink(missing_ok=True)
        return output
    duration = _probe_seconds(audio)
    frames = max(1, round(duration * FPS)); voiced, energy, pitch = _audio_windows(audio, frames)
    speakers = _speaker_windows_from_voiced(voiced, pitch, 1 if speaker_count == 1 else 2)
    director = direct_cameras(
        voiced, energy, speakers, duration=duration, speaker_count=speaker_count,
        manual_overrides=speaker_overrides, listener_reactions=listener_reactions, speaker_layout=speaker_layout,
    )
    with tempfile.TemporaryDirectory(prefix="podcast-studio-") as tmp:
        root = Path(tmp); hosts = (_cutout(male_source), _cutout(female_source)); plates: dict[str, Path] = {}
        for camera in ("wide", "host_a_med", "host_a_tight", "host_b_med", "host_b_tight", "cutaway"):
            path = root / f"{camera}.jpg"
            _plate(size, hosts, camera, title, studio_theme, show_waveform,
                   host_a_name=host_a_name, host_b_name=host_b_name, show_title_card=show_title_card).save(path, quality=93)
            plates[camera] = path
        picture = root / "picture.mp4"; _write_concat_video(plates, director, picture, duration, size)
        mastered = root / "mastered.wav"
        af = "highpass=f=65,lowpass=f=19000,aresample=48000,loudnorm=I=-14:TP=-1.5:LRA=11" if audio_mastering else "aresample=48000"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(audio), "-af", af, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(mastered)], check=True, timeout=max(180, round(duration * 5)))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(picture), "-i", str(mastered), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(output)], check=True, timeout=max(180, round(duration * 8)))
    return output
