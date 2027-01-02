"""CPU-first Podcast Studio broadcast engine.

The renderer deliberately separates analysis from the source master. Analysis uses a
mono 16 kHz derivative (or exact `turns_timeline.json` from Dual-Host Kokoro); the
original source is only decoded again for final mastering. Pictures are rendered as
clean studio plates + broadcast glass cutaway cards and assembled with FFmpeg so the
hot path stays fast, crisp, and provably safe-zone compliant across 16:9 and 9:16.
"""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

FPS = 25
ANALYSIS_RATE = 16000
# Executive body-rhythm constants: slow down 25fps Wan2.2 body loops cleanly without
# ghosting or stutter, and keep short backchannels (< 2.5s) on calm listening posture.
SPEAKING_BODY_TEMPO = 0.52
LISTENING_BODY_TEMPO = 0.42
SHORT_TURN_LISTENING_THRESHOLD_SEC = 2.5
TURN_TRANSITION_FADE_SEC = 0.25
DIAGRAM_FADE_SEC = 0.25
_PALETTE = {
    # Dark cinematic broadcast set: deep charcoal room, warm key light, cool rim accent.
    "warm_studio": ((13, 15, 19), (202, 158, 96)),
    "obsidian_studio": ((10, 13, 18), (110, 150, 190)),
    "daylight_loft": ((34, 33, 30), (214, 184, 125)),
}
VALID_BROADCAST_MODES = ("showcase_panel", "popup_callout", "detail_pip")


class PodcastAvatarProvider(Protocol):
    def render(self, audio: Path, output: Path, host_a: Path, host_b: Path, ratio: str) -> Path: ...


def _even(value: float, minimum: int = 2) -> int:
    return max(minimum, int(round(value)) // 2 * 2)


def rects_overlap(a: dict[str, int], b: dict[str, int]) -> bool:
    """Return True if two axis-aligned pixel rectangles (x, y, w, h) overlap."""
    ax1, ay1 = int(a["x"]), int(a["y"])
    ax2, ay2 = ax1 + int(a["w"]), ay1 + int(a["h"])
    bx1, by1 = int(b["x"]), int(b["y"])
    bx2, by2 = bx1 + int(b["w"]), by1 + int(b["h"])
    return ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1


def safe_zones(width: int, height: int) -> dict[str, dict[str, int]]:
    """Return reserved top-right LenxiQ watermark and bottom caption/lower-third zones."""
    from studio_watermark import watermark_geometry

    wm = watermark_geometry(width, height)
    wm_w = int(wm["width"])
    # Brand wordmark aspect ratio is ~3.5:1; reserve conservative 0.44 height ratio.
    wm_h = _even(max(36, wm_w * 0.44))
    wm_rect = {
        "x": int(width - wm_w - int(wm["pad_x"])),
        "y": int(wm["pad_y"]),
        "w": wm_w,
        "h": wm_h,
    }
    portrait = height > width
    if portrait:
        # Captions sit at MarginV=300 with ~150px 2-line box -> y >= 1448 reserved.
        cap_top = int(round(height * 0.754))
    else:
        # Captions sit at MarginV=100 + lower-third bar -> y >= 836 reserved.
        cap_top = int(round(height * 0.774))
    cap_rect = {
        "x": 0,
        "y": cap_top,
        "w": int(width),
        "h": int(height - cap_top),
    }
    return {"watermark": wm_rect, "captions": cap_rect}


def broadcast_layout_geometry(
    width: int,
    height: int,
    mode: str = "showcase_panel",
    active_speaker: str = "host_a",
) -> dict[str, Any]:
    """Compute provably non-overlapping broadcast layout rectangles for 16:9 and 9:16.

    All returned panel / PiP coordinates stay strictly clear of:
      - Top-right LenxiQ watermark (`safe_zones(w, h)["watermark"]`)
      - Bottom burned-in captions & lower-third (`safe_zones(w, h)["captions"]`)
    """
    zones = safe_zones(width, height)
    wm = zones["watermark"]
    cap = zones["captions"]
    portrait = height > width
    display_mode = mode if mode in VALID_BROADCAST_MODES else "showcase_panel"
    speaker = "host_b" if active_speaker == "host_b" else "host_a"

    # Guaranteed vertical safe band strictly below watermark and strictly above captions.
    top_safe = _even(wm["y"] + wm["h"] + max(20, int(round(height * 0.022))))
    bottom_safe = _even(cap["y"] - max(18, int(round(height * 0.02))))
    avail_h = _even(max(120, bottom_safe - top_safe), 64)
    margin_x = _even(max(24, int(round(width * (0.048 if portrait else 0.036)))))

    if display_mode == "popup_callout":
        if portrait:
            panel_w = _even(width * 0.86, 64)
            panel_h = _even(min(avail_h * 0.40, height * 0.25), 64)
            panel = {"x": _even((width - panel_w) // 2, 0), "y": int(top_safe), "w": panel_w, "h": panel_h}
        else:
            # 16:9 Unbroken Studio upper-center editorial card: floats cleanly in the open dark
            # ceiling ABOVE both hosts (y + h <= 326 at 1080p, strictly above hair at ~y=335)
            # and >= 150px clear of the top-right LenxiQ watermark. Spacious enough (~1114x304)
            # for mobile-readable pathways, bullets, AND compact 2-column comparisons without
            # ever dividing the screen.
            panel_y = _even(max(22, int(round(height * 0.020))), 2)
            max_bottom = _even(int(round(height * (326.0 / 1080.0))), 64)
            panel_h = _even(min(height * 0.282, max(120, max_bottom - panel_y)), 64)
            max_clear_w = max(320, (wm["x"] - 48 - width // 2) * 2)
            panel_w = _even(min(width * 0.58, max_clear_w), 64)
            panel = {"x": _even((width - panel_w) // 2, 0), "y": int(panel_y), "w": panel_w, "h": panel_h}
        return {
            "mode": display_mode,
            "panel": panel,
            "pip": None,
            "host_plate": "wide",
            "full_canvas_diagram": False,
            "safe_zones": zones,
        }

    # showcase_panel & detail_pip (Verified R2 Medical Diagrams ONLY):
    # NEVER divide the screen with a split-screen host box. Fade smoothly (0.25s) into a
    # rock-steady full-frame centered `object-contain` diagram on a clean obsidian canvas
    # strictly clear of top-right watermark and bottom captions, then fade back to the
    # unbroken 2-host studio.
    panel_w = _even(width - margin_x * 2, 64)
    panel_h = _even(avail_h, 64)
    panel = {"x": _even((width - panel_w) // 2, 0), "y": int(top_safe), "w": panel_w, "h": panel_h}
    return {
        "mode": display_mode,
        "panel": panel,
        "pip": None,
        "host_plate": "wide",
        "full_canvas_diagram": True,
        "safe_zones": zones,
    }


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
    starts = np.arange(frames) * hop
    result = np.zeros(frames, dtype=np.float32)
    window = np.hanning(frame_size).astype(np.float32)
    min_lag, max_lag = round(rate / 320), round(rate / 65)
    for first in range(0, frames, 2048):
        last = min(frames, first + 2048)
        indices = starts[first:last, None] + np.arange(frame_size)[None, :]
        batch = (padded[indices] - padded[indices].mean(axis=1, keepdims=True)) * window
        spectrum = np.fft.rfft(batch, n=1024, axis=1)
        autocorrelation = np.fft.irfft(spectrum * np.conjugate(spectrum), n=1024, axis=1)[:, :max_lag + 1].real
        normalized = autocorrelation / np.maximum(autocorrelation[:, :1], 1e-8)
        search = normalized[:, min_lag:max_lag + 1]
        local = np.argmax(search, axis=1)
        lag = local + min_lag
        result[first:last] = np.where(search[np.arange(last - first), local] >= .28, rate / np.maximum(lag, 1), 0.)
    return result


def _audio_windows(path: Path, frames: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    samples = _decode_mono(path)
    rms, zcr, flatness, pitch = _frame_features(samples, frames)
    hop = ANALYSIS_RATE / FPS
    raw_energy = np.asarray([np.sqrt(np.mean(samples[round(i * hop):round((i + 1) * hop)] ** 2)) if samples[round(i * hop):round((i + 1) * hop)].size else 0. for i in range(frames)], dtype=np.float32)
    rms = raw_energy
    peak = max(81. / 32768., float(np.percentile(rms, 92)))
    floor = min(max(80. / 32768., float(np.percentile(rms, 25))), peak * .72)
    voiced = np.clip((rms - floor) / max(81. / 32768., peak - floor), 0., 1.)
    voiced = voiced.astype(np.float32)
    voiced = np.convolve(voiced, np.ones(7, dtype=np.float32) / 7, mode="same").astype(np.float32)
    return voiced, rms, pitch


def _kmeans_plus_plus(values: np.ndarray, k: int = 2, seed: int = 17) -> tuple[np.ndarray, np.ndarray]:
    values = np.asarray(values, dtype=np.float64)
    if len(values) < k:
        return np.zeros(len(values), dtype=np.int8), np.zeros(k)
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
        if np.allclose(updated, centers, atol=1e-5):
            break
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
    if values.size < 24:
        speakers[active] = 0
        return speakers.tolist()
    centers = np.quantile(values, [.20, .80]).astype(np.float64)
    for _ in range(16):
        labels = np.argmin((values[:, None] - centers[None, :]) ** 2, axis=1)
        updated = np.asarray([values[labels == index].mean() if np.any(labels == index) else centers[index] for index in range(2)])
        if np.max(np.abs(updated - centers)) < 1e-4:
            break
        centers = updated
    counts = np.bincount(labels, minlength=2)
    separation = math.exp(abs(float(centers[1] - centers[0])))
    if min(counts) < max(8, int(values.size * .08)) or separation < 1.22:
        speakers[active] = 0
        return speakers.tolist()
    low = int(np.argmin(centers))
    all_labels = np.argmin((np.log(np.maximum(pitch, 1))[:, None] - centers[None, :]) ** 2, axis=1)
    speakers[valid] = (all_labels[valid] != low).astype(np.int8)
    for i in range(1, len(speakers) - 1):
        if speakers[i] >= 0 and speakers[i - 1] == speakers[i + 1] >= 0:
            speakers[i] = speakers[i - 1]
    for i in range(1, len(speakers) - 1):
        if speakers[i] < 0 and active[i] and speakers[i - 1] == speakers[i + 1] >= 0:
            speakers[i] = speakers[i - 1]
    return speakers.tolist()


def speaker_windows(path: Path, frames: int) -> list[int]:
    samples = _decode_mono(path)
    voiced, _, _ = _audio_windows(path, frames)
    pitch = _legacy_pitch_track(samples, frames)
    labels = _speaker_windows_from_voiced(voiced, pitch)
    for i in range(len(labels)):
        if labels[i] >= 0:
            continue
        left = next((labels[j] for j in range(i - 1, max(-1, i - 5), -1) if labels[j] >= 0), -1)
        right = next((labels[j] for j in range(i + 1, min(len(labels), i + 5)) if labels[j] >= 0), -1)
        if left >= 0 and left == right:
            labels[i] = left
    for i in range(len(labels) - 1):
        if labels[i] < 0:
            continue
        gap = next((j for j in range(i + 1, min(len(labels), i + 5)) if labels[j] >= 0), None)
        if gap is not None and labels[gap] != labels[i] and all(labels[j] < 0 for j in range(i + 1, gap)):
            labels[i:gap] = [labels[gap]] * (gap - i)
    for i in range(1, len(labels) - 1):
        if labels[i] >= 0 and labels[i - 1] == labels[i + 1] >= 0:
            labels[i] = labels[i - 1]
    return labels


def _utterances(labels: Sequence[int], voiced: Sequence[float], pause_merge_frames: int = 9) -> list[dict[str, Any]]:
    """Group active frames, merging pauses shorter than 300 ms."""
    active = np.asarray(voiced) > .10
    raw: list[tuple[int, int, int]] = []
    start = None
    last = -1
    speaker = -1
    for index, value in enumerate(labels):
        if value >= 0 and start is None:
            start, speaker, last = index, int(value), index
        elif value >= 0 and start is not None:
            if index - last <= pause_merge_frames:
                last = index
            else:
                raw.append((start, last, speaker))
                start, speaker, last = index, int(value), index
        elif start is not None and index - last > pause_merge_frames:
            raw.append((start, last, speaker))
            start = None
            speaker = -1
            last = -1
    if start is not None:
        raw.append((start, last, speaker))
    return [{"start": begin / FPS, "end": (end + 1) / FPS, "speaker": speaker} for begin, end, speaker in raw if np.any(active[begin:end + 1])]


def direct_cameras(
    voiced: np.ndarray,
    energy: np.ndarray,
    speakers: Sequence[int],
    *,
    duration: float,
    speaker_count: int = 2,
    manual_overrides: Sequence[dict[str, Any]] | None = None,
    listener_reactions: bool = True,
    speaker_layout: str = "dynamic_studio",
) -> list[dict[str, Any]]:
    """Make a stable 5-camera timeline with intro/outro, dwell and non-overlapping reaction cuts."""
    if speaker_layout == "wide_only":
        return [{"start": 0.0, "end": max(0.1, float(duration)), "camera": "wide"}]
    if speaker_layout == "solo_host":
        speaker_count = 1
    frames = len(voiced)
    labels = list(speakers)
    for override in manual_overrides or []:
        begin, end = float(override.get("start", 0)), float(override.get("end", duration))
        selected = int(override.get("speaker", -1))
        for i in range(max(0, round(begin * FPS)), min(frames, round(end * FPS))):
            labels[i] = selected
    energy_p78 = float(np.percentile(energy, 78)) if len(energy) else 1.0
    desired: list[str] = []
    for i, speaker in enumerate(labels):
        if i < round(min(6, duration) * FPS) or i >= frames - round(min(6, duration) * FPS):
            camera = "wide"
        elif speaker == 0:
            camera = "host_a_tight" if energy[i] > energy_p78 else "host_a_med"
        elif speaker == 1 and speaker_count == 2:
            camera = "host_b_tight" if energy[i] > energy_p78 else "host_b_med"
        else:
            camera = "wide"
        desired.append(camera)
    # Hysteresis: no camera can replace an established shot before 2 seconds.
    result: list[dict[str, Any]] = []
    current = desired[0] if desired else "wide"
    start = 0
    for i in range(1, frames + 1):
        changed = i == frames or desired[i] != current
        if changed and (i - start) / FPS >= 2.0:
            result.append({"start": start / FPS, "end": i / FPS, "camera": current})
            current, start = desired[i] if i < frames else current, i
    if result and result[-1]["end"] < duration:
        result[-1]["end"] = float(duration)
    if not result and duration:
        result = [{"start": 0., "end": float(duration), "camera": "wide"}]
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


def direct_cameras_from_turns(
    turns_timeline: dict[str, Any],
    *,
    duration: float,
    ratio: str = "16:9",
    speaker_count: int = 2,
    listener_reactions: bool = True,
    speaker_layout: str = "dynamic_studio",
    cutaways: Sequence[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build a rock-steady unbroken-studio camera timeline from Dual-Host Kokoro `turns_timeline.json`.

    Unbroken Studio Architecture:
      - Dual-host mode stays continuously on the single unified 2-host `"wide"` studio room
        with ZERO split-screen host boxes (`host_a_ots_left` / `host_b_ots_right` deleted)
        and ZERO jarring `host_a_med` micro-flashes around editorial cards.
      - Verified medical diagrams smoothly fade full-frame (`0.25s`) cleanly on top of the
        steady studio canvas without cutting or desynchronizing the host layer.
      - Solo-host mode stays continuously on `"host_a_med"`.
    """
    total = max(0.2, float(duration))
    turns = turns_timeline.get("turns") or []
    first_speaker = "host_a"
    if turns and speaker_count == 2 and speaker_layout != "solo_host":
        first_speaker = "host_b" if turns[0].get("speaker") == "host_b" else "host_a"

    if speaker_count == 1 or speaker_layout == "solo_host":
        return [{"start": 0.0, "end": total, "camera": "host_a_med", "speaker": "host_a"}]
    return [{"start": 0.0, "end": total, "camera": "wide", "speaker": first_speaker}]


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/system/fonts/Roboto-Bold.ttf",
            "/system/fonts/NotoSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/system/fonts/Roboto-Regular.ttf",
            "/system/fonts/NotoSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _cutout(source: Path) -> Image.Image:
    assets = Path(__file__).resolve().parent / "public/assets/podcast-sets"
    bundled = {"user_host_avatar.jpg": assets / "host_a_seated.png", "female_co_presenter.jpg": assets / "host_b_seated.png"}.get(source.name)
    with Image.open(bundled or source) as image:
        return image.convert("RGBA")


def _presentation_speaker_card_rect(size: tuple[int, int], camera: str) -> dict[str, int] | None:
    """Return the exact even-aligned speaker camera card rect on 16:9 Dedicated Presentation Slides."""
    width, height = size
    if height >= width:
        return None
    if camera not in {"host_a_ots_left", "host_b_ots_right"}:
        return None
    zones = safe_zones(width, height)
    wm = zones["watermark"]
    cap = zones["captions"]
    top_safe = wm["y"] + wm["h"] + max(20, int(round(height * 0.022)))
    bottom_safe = cap["y"] - max(18, int(round(height * 0.02)))
    avail_h = max(120, bottom_safe - top_safe)
    pres_margin_x = _even(max(36, width * 0.023))
    card_w = _even(width * 0.244)
    card_h = _even(min(avail_h - 8, height * 0.622))
    card_y = _even(top_safe + max(0, (avail_h - card_h) // 2))
    card_x = pres_margin_x if camera == "host_a_ots_left" else _even(width - pres_margin_x - card_w)
    return {"x": int(card_x), "y": int(card_y), "w": int(card_w), "h": int(card_h)}


def _render_presentation_speaker_crop(
    host: Image.Image,
    card_size: tuple[int, int],
    *,
    side: str = "left",
    theme: str = "warm_studio",
) -> Image.Image:
    """Render a crisp, zoomed-in waist/chest-up speaker portrait crop for the Presentation Slide camera card."""
    w, h = _even(card_size[0], 64), _even(card_size[1], 64)
    _, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    cool = (108, 152, 198)
    card_bg = Image.new("RGBA", (w, h), (18, 22, 31, 255))
    cd = ImageDraw.Draw(card_bg, "RGBA")
    for row in range(0, h, 2):
        t = row / max(1, h - 1)
        r = int(21 - 7 * t)
        g = int(25 - 8 * t)
        b = int(34 - 9 * t)
        cd.rectangle((0, row, w, min(h, row + 2)), fill=(r, g, b, 255))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    key_col = accent if side == "left" else cool
    gd.ellipse((-int(w * 0.12), -int(h * 0.08), int(w * 1.12), int(h * 0.62)), fill=(*key_col, 34))
    card_bg.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=max(18, w // 7))))

    graded = _grade_host_for_dark_studio(host, side=side, is_active=True)
    # Trim empty transparent margins so head/shoulders scale consistently into a medium close-up.
    bbox = graded.getbbox()
    cropped = graded.crop(bbox) if bbox else graded
    cw, ch = max(2, cropped.width), max(2, cropped.height)
    # Zoom waist/chest-up: fill card height ~1.28x (shows head, shoulders, collar/tie cleanly; trims lower torso).
    scale = max((w * 1.16) / cw, (h * 1.24) / ch)
    fw = max(2, round(cw * scale))
    fh = max(2, round(ch * scale))
    fitted = cropped.resize((fw, fh), Image.Resampling.LANCZOS)
    paste_x = (w - fw) // 2
    paste_y = int(round(h * 0.055))
    card_bg.alpha_composite(fitted, (paste_x, paste_y))

    # Subtle radial edge vignette so the speaker sits naturally inside the studio camera lens.
    vig = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vig)
    vd.rectangle((0, 0, w, h), outline=(6, 9, 14, 150), width=max(14, w // 14))
    vig = vig.filter(ImageFilter.GaussianBlur(radius=max(14, w // 16)))
    card_bg.alpha_composite(vig)
    return card_bg.convert("RGB")


def _render_presentation_card_mask_png(card_size: tuple[int, int], output_path: Path, *, radius: int = 24) -> Path:
    """Create a silky antialiased rounded-rect grayscale mask for live Ditto Presentation Slide camera cards."""
    w, h = _even(card_size[0], 64), _even(card_size[1], 64)
    ss = 2
    mask = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius=radius * ss, fill=255)
    mask = mask.resize((w, h), Image.Resampling.LANCZOS)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    mask.save(output_path, format="PNG")
    return output_path


def _render_presentation_card_bezel_png(
    card_size: tuple[int, int],
    output_path: Path,
    *,
    theme: str = "warm_studio",
    radius: int = 24,
) -> Path:
    """Render a transparent-center rounded broadcast camera bezel + soft bottom vignette overlay."""
    w, h = _even(card_size[0], 64), _even(card_size[1], 64)
    _, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    ss = 2
    sw, sh = w * ss, h * ss
    bezel = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bezel, "RGBA")

    # Subtle lower edge vignette gradient inside the camera card
    vig_h = max(24 * ss, int(sh * 0.16))
    for i in range(vig_h):
        alpha = int(125 * ((i + 1) / vig_h) ** 1.7)
        bd.line((0, sh - vig_h + i, sw, sh - vig_h + i), fill=(7, 10, 16, alpha))

    # Clip inner vignette to rounded rectangle
    rmask = Image.new("L", (sw, sh), 0)
    ImageDraw.Draw(rmask).rounded_rectangle((0, 0, sw - 1, sh - 1), radius=radius * ss, fill=255)
    bezel.putalpha(Image.composite(bezel.getchannel("A"), Image.new("L", (sw, sh), 0), rmask))

    # Crisp 2px outer metallic rim + subtle 1px inner highlight
    bd = ImageDraw.Draw(bezel, "RGBA")
    bd.rounded_rectangle((ss, ss, sw - ss - 1, sh - ss - 1), radius=radius * ss, outline=(*accent, 145), width=max(2, int(2.2 * ss)))
    bd.rounded_rectangle((3 * ss, 3 * ss, sw - 3 * ss - 1, sh - 3 * ss - 1), radius=max(4, (radius - 2) * ss), outline=(255, 255, 255, 36), width=ss)

    out = bezel.resize((w, h), Image.Resampling.LANCZOS)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(output_path, format="PNG")
    return output_path


def _desk_top_y(height: int, portrait: bool) -> int:
    """Canonical y-coordinate of the shared studio desk top edge in 16:9 and 9:16."""
    return int(round(height * (0.71 if portrait else 0.725)))


def _ground_host_y(
    y1_centered: int,
    fh: int,
    height: int,
    portrait: bool,
    camera: str,
) -> int:
    """Anchor seated hosts cleanly behind the shared foreground desk (zero floating gap in 16:9 & 9:16)."""
    if camera in {"host_a_ots_left", "host_b_ots_right"} and not portrait:
        return max(0, y1_centered)
    desk_top = _desk_top_y(height, portrait)
    # Tuck the host's lower waist/chair >= 3.6% of frame height behind the desk apron so
    # zero black floating gap can ever appear between chairs/elbows and the desk top edge.
    min_bottom = desk_top + max(28, int(round(height * (0.038 if portrait else 0.036))))
    grounded_y1 = min_bottom - fh
    return max(0, min(max(0, height - fh), max(y1_centered, grounded_y1)))


def host_slot_rect(
    size: tuple[int, int],
    host_size: tuple[int, int],
    camera: str,
    speaker: str,
) -> dict[str, int] | None:
    """Return the exact even-aligned pixel rectangle of ``speaker`` on ``camera`` plate.

    Matches `_plate()` placement so Ditto / MuseTalk receives a single-face crop and composites back
    onto the studio room (or Dedicated Presentation Slide camera card) with zero seam and zero drift.
    """
    width, height = size
    hw, hh = max(2, int(host_size[0])), max(2, int(host_size[1]))
    portrait = height > width
    spk = "host_b" if speaker == "host_b" else "host_a"
    cam = str(camera or "wide")

    if cam == "cutaway":
        return None
    if cam == "host_a_ots_left":
        if spk != "host_a":
            return None
        card_rect = _presentation_speaker_card_rect(size, cam)
        if card_rect is not None:
            return card_rect
        cx, cy, max_w_frac, max_h_frac = 0.195, 0.55, 0.36, 0.68
    elif cam == "host_b_ots_right":
        if spk != "host_b":
            return None
        card_rect = _presentation_speaker_card_rect(size, cam)
        if card_rect is not None:
            return card_rect
        cx, cy, max_w_frac, max_h_frac = 0.805, 0.55, 0.36, 0.68
    elif cam == "wide":
        if portrait:
            cx, cy = (0.255, 0.64) if spk == "host_a" else (0.745, 0.64)
            max_w_frac, max_h_frac = 0.50, 0.48
        else:
            cx, cy = (0.28, 0.55) if spk == "host_a" else (0.72, 0.55)
            max_w_frac, max_h_frac = 0.43, 0.67
    elif cam == "host_a_lower":
        if spk != "host_a":
            return None
        cx, cy, max_w_frac, max_h_frac = 0.50, 0.61, 0.78, 0.38
    elif cam == "host_b_lower":
        if spk != "host_b":
            return None
        cx, cy, max_w_frac, max_h_frac = 0.50, 0.61, 0.78, 0.38
    elif cam.startswith("host_a"):
        if spk != "host_a":
            return None
        cx, cy = (0.50, 0.60 if portrait else 0.55)
        max_w_frac, max_h_frac = (0.86 if portrait else 0.68), (0.52 if portrait else 0.68)
    elif cam.startswith("host_b"):
        if spk != "host_b":
            return None
        cx, cy = (0.50, 0.60 if portrait else 0.55)
        max_w_frac, max_h_frac = (0.86 if portrait else 0.68), (0.52 if portrait else 0.68)
    else:
        return None

    scale = min(width * max_w_frac / hw, height * max_h_frac / hh)
    if "tight" in cam:
        scale *= 1.08
    fw = max(64, round(hw * scale))
    fh = max(64, round(hh * scale))
    x1 = max(0, min(max(0, width - fw), round(width * cx - fw / 2)))
    y1 = _ground_host_y(round(height * cy - fh / 2), fh, height, portrait, cam)
    x2 = min(width, x1 + fw)
    y2 = min(height, y1 + fh)
    w = _even(max(64, x2 - x1), 64)
    h = _even(max(64, y2 - y1), 64)
    x = max(0, min(width - w, x1 - (x1 % 2)))
    y = max(0, min(height - h, y1 - (y1 % 2)))
    return {"x": int(x), "y": int(y), "w": int(w), "h": int(h)}


def _grade_host_for_dark_studio(host: Image.Image, *, side: str = "left", is_active: bool = False) -> Image.Image:
    """Match a seated host cutout's exposure, contrast, and shadow edge to the unified dark studio."""
    rgba = host.convert("RGBA")
    rgb = rgba.convert("RGB")
    alpha = rgba.getchannel("A")
    # Gently bring bright studio-cutout exposure into the moody dark broadcast room
    # so both left and right hosts share identical contrast and room tone.
    rgb = ImageEnhance.Brightness(rgb).enhance(0.92 if is_active else 0.87)
    rgb = ImageEnhance.Contrast(rgb).enhance(1.07 if is_active else 1.04)
    rgb = ImageEnhance.Color(rgb).enhance(0.95)
    out = rgb.convert("RGBA")
    # Soft 1px alpha anti-aliasing along silhouette edge eliminates harsh white cutout halos.
    soft_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=0.8))
    arr_a = np.asarray(alpha, dtype=np.float32)
    arr_s = np.asarray(soft_alpha, dtype=np.float32)
    clean_a = np.clip(np.minimum(arr_a, arr_s * 1.15), 0, 255).astype(np.uint8)
    out.putalpha(Image.fromarray(clean_a, mode="L"))
    return out


def _draw_broadcast_mic(
    draw: ImageDraw.ImageDraw,
    *,
    tip_x: float,
    tip_y: float,
    base_x: float,
    base_y: float,
    scale: float,
    facing: str,
    accent: tuple[int, int, int],
) -> None:
    """Draw a sleek Shure SM7B-style dark broadcast condenser mic + angled boom arm."""
    direction = 1.0 if facing == "right" else -1.0
    # Boom arm rising smoothly from desk to shock-mount elbow
    elbow_x = base_x + direction * (28.0 * scale)
    elbow_y = tip_y + (54.0 * scale)
    arm_w = max(4, int(round(10 * scale)))
    # Outer shadow & metallic dark graphite arm
    draw.line([(base_x, base_y), (elbow_x, elbow_y), (tip_x - direction * 20 * scale, tip_y + 18 * scale)], fill=(8, 10, 14, 245), width=arm_w + 4)
    draw.line([(base_x, base_y), (elbow_x, elbow_y), (tip_x - direction * 20 * scale, tip_y + 18 * scale)], fill=(34, 38, 46, 255), width=arm_w)
    draw.line([(base_x + 2, base_y), (elbow_x + 2, elbow_y)], fill=(76, 84, 98, 115), width=max(1, arm_w // 4))

    # Desk clamp / circular grommet mount
    gr_r = max(6, int(round(15 * scale)))
    draw.ellipse((base_x - gr_r, base_y - gr_r * 0.45, base_x + gr_r, base_y + gr_r * 0.45), fill=(26, 30, 38, 255), outline=(72, 78, 92, 160), width=max(1, int(scale)))

    # Elbow hinge joint
    j_r = max(4, int(round(9 * scale)))
    draw.ellipse((elbow_x - j_r, elbow_y - j_r, elbow_x + j_r, elbow_y + j_r), fill=(48, 53, 64, 255), outline=(18, 20, 26, 255), width=max(1, int(scale)))

    # Broadcast mic capsule (angled smoothly toward speaker's lower chin without occluding face)
    body_len = 74.0 * scale
    body_r = 19.0 * scale
    ang = -0.34 if facing == "right" else math.pi + 0.34
    dx, dy = math.cos(ang), math.sin(ang)
    px, py = -dy, dx

    rear_x = tip_x - dx * body_len
    rear_y = tip_y - dy * body_len
    poly = [
        (rear_x + px * body_r, rear_y + py * body_r),
        (tip_x + px * body_r, tip_y + py * body_r),
        (tip_x - px * body_r, tip_y - py * body_r),
        (rear_x - px * body_r, rear_y - py * body_r),
    ]
    draw.polygon(poly, fill=(22, 25, 32, 255))
    # Matte foam windscreen tip
    draw.ellipse((tip_x - body_r, tip_y - body_r, tip_x + body_r, tip_y + body_r), fill=(18, 20, 26, 255), outline=(56, 62, 74, 150), width=max(1, int(scale)))
    # Subtle rear cap & brushed accent band
    draw.ellipse((rear_x - body_r * 0.9, rear_y - body_r * 0.9, rear_x + body_r * 0.9, rear_y + body_r * 0.9), fill=(32, 36, 44, 255))
    ring_x = rear_x + dx * (body_len * 0.34)
    ring_y = rear_y + dy * (body_len * 0.34)
    draw.line(
        [(ring_x + px * (body_r * 0.96), ring_y + py * (body_r * 0.96)), (ring_x - px * (body_r * 0.96), ring_y - py * (body_r * 0.96))],
        fill=(*accent, 210),
        width=max(2, int(round(4 * scale))),
    )
    # Subtle studio rim highlight along upper capsule edge
    draw.line(
        [(rear_x + px * (body_r * 0.65), rear_y + py * (body_r * 0.65)), (tip_x + px * (body_r * 0.65), tip_y + py * (body_r * 0.65))],
        fill=(255, 255, 255, 42),
        width=max(1, int(round(2.5 * scale))),
    )


def _draw_studio_laptop(
    draw: ImageDraw.ImageDraw,
    *,
    x: float,
    y: float,
    width_px: float,
    height_px: float,
    tilt: str,
) -> None:
    """Draw a sleek dark matte broadcast laptop resting on the shared studio table."""
    slant = width_px * (0.14 if tilt == "right" else -0.14)
    lid = [
        (x + slant, y - height_px),
        (x + width_px + slant * 0.45, y - height_px * 0.92),
        (x + width_px, y),
        (x, y + height_px * 0.05),
    ]
    # Matte anodized obsidian-aluminum lid
    draw.polygon(lid, fill=(24, 28, 36, 250))
    draw.line([lid[0], lid[1], lid[2], lid[3], lid[0]], fill=(82, 92, 110, 145), width=max(1, int(width_px // 95)))
    # Subtle brushed top highlight
    draw.line([lid[0], lid[1]], fill=(165, 180, 205, 120), width=max(1, int(width_px // 90)))
    # Slim dark base resting on table surface
    base_h = max(4, int(round(height_px * 0.11)))
    draw.rounded_rectangle(
        (min(x, x + width_px) - 6, y - 2, max(x, x + width_px) + 8, y + base_h),
        radius=max(2, base_h // 2),
        fill=(18, 21, 28, 255),
        outline=(70, 78, 92, 120),
        width=1,
    )


def _desk_strip_image(size: tuple[int, int], theme: str = "warm_studio", camera: str = "wide") -> Image.Image:
    """Continuous dark broadcast podcast desk + dual broadcast mics + dark laptops foreground.

    Rendered at 2x supersampling for silky antialiased hardware silhouettes. Physically
    overlaps both hosts' lower torsos so they inhabit ONE continuous shared studio table
    with ZERO striped panels and ZERO split-screen seams.
    """
    width, height = size
    _, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    portrait = height > width
    ss = 2
    sw, sh = width * ss, height * ss
    desk_top = _desk_top_y(sh, portrait)
    table_depth = max(24 * ss, int(sh * (0.055 if portrait else 0.072)))
    front_edge = desk_top + table_depth

    desk = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    dd = ImageDraw.Draw(desk, "RGBA")

    # 1. Soft ambient occlusion drop shadow above the tabletop surface
    shadow_band = max(14 * ss, int(sh * 0.022))
    for i in range(shadow_band):
        alpha = int(115 * ((i + 1) / shadow_band) ** 1.6)
        dd.line((0, desk_top - shadow_band + i, sw, desk_top - shadow_band + i), fill=(0, 0, 0, alpha))

    # 2. Continuous dark matte studio tabletop surface (smooth charcoal-walnut perspective gradient)
    for row in range(table_depth):
        t = row / max(1, table_depth - 1)
        r = int(26 - 8 * t)
        g = int(29 - 9 * t)
        b = int(36 - 11 * t)
        dd.line((0, desk_top + row, sw, desk_top + row), fill=(r, g, b, 252))

    # Subtle key-light pool reflection across center of tabletop (unifies left & right sides!)
    sheen = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheen)
    sd.ellipse((int(sw * 0.08), desk_top - int(table_depth * 0.3), int(sw * 0.48), front_edge + int(table_depth * 0.2)), fill=(*accent, 22))
    sd.ellipse((int(sw * 0.52), desk_top - int(table_depth * 0.3), int(sw * 0.92), front_edge + int(table_depth * 0.2)), fill=(120, 165, 210, 18))
    sheen = sheen.filter(ImageFilter.GaussianBlur(radius=max(16, sw // 60)))
    # Clip sheen strictly to tabletop band
    sheen_mask = Image.new("L", (sw, sh), 0)
    ImageDraw.Draw(sheen_mask).rectangle((0, desk_top, sw, front_edge), fill=255)
    sheen.putalpha(Image.composite(sheen.getchannel("A"), Image.new("L", (sw, sh), 0), sheen_mask))
    desk.alpha_composite(sheen)

    # Crisp thin top bevel rim + warm/metallic front lip of the shared podcast desk
    dd.rectangle((0, desk_top, sw, desk_top + max(2, ss * 2)), fill=(255, 255, 255, 34))
    dd.rectangle((0, front_edge - max(3, ss * 2), sw, front_edge + max(2, ss)), fill=(*accent, 115))

    # 3. Clean obsidian desk front apron (zero stripes — pure high-contrast caption anchor zone)
    apron_h = max(1, sh - front_edge)
    for row in range(0, apron_h, 2):
        t = row / max(1, apron_h - 1)
        val = int(12 - 4 * t)
        dd.rectangle((0, front_edge + row, sw, min(sh, front_edge + row + 2)), fill=(val, val + 1, val + 4, 255))

    # 4. Shared studio desk hardware: sleek laptops & dual broadcast mics (kept below face zones!)
    cam = str(camera or "wide")
    hw_scale = (sw / 1920.0) * (0.76 if portrait else 0.96)
    table_y = desk_top + int(table_depth * 0.56)

    if cam in {"wide", "cutaway"}:
        if not portrait:
            _draw_studio_laptop(dd, x=sw * 0.055, y=table_y + 12 * hw_scale, width_px=210 * hw_scale, height_px=120 * hw_scale, tilt="right")
            _draw_studio_laptop(dd, x=sw * 0.835, y=table_y + 12 * hw_scale, width_px=210 * hw_scale, height_px=120 * hw_scale, tilt="left")
            _draw_broadcast_mic(
                dd,
                tip_x=sw * 0.375,
                tip_y=desk_top - 48 * hw_scale,
                base_x=sw * 0.445,
                base_y=table_y,
                scale=hw_scale,
                facing="left",
                accent=accent,
            )
            _draw_broadcast_mic(
                dd,
                tip_x=sw * 0.625,
                tip_y=desk_top - 48 * hw_scale,
                base_x=sw * 0.555,
                base_y=table_y,
                scale=hw_scale,
                facing="right",
                accent=accent,
            )
        else:
            _draw_broadcast_mic(
                dd,
                tip_x=sw * 0.34,
                tip_y=desk_top - 34 * hw_scale,
                base_x=sw * 0.44,
                base_y=table_y,
                scale=hw_scale * 0.82,
                facing="left",
                accent=accent,
            )
            _draw_broadcast_mic(
                dd,
                tip_x=sw * 0.66,
                tip_y=desk_top - 34 * hw_scale,
                base_x=sw * 0.56,
                base_y=table_y,
                scale=hw_scale * 0.82,
                facing="right",
                accent=accent,
            )
    elif cam == "host_a_ots_left":
        _draw_studio_laptop(dd, x=sw * 0.02, y=table_y + 10 * hw_scale, width_px=175 * hw_scale, height_px=100 * hw_scale, tilt="right")
        _draw_broadcast_mic(
            dd,
            tip_x=sw * 0.30,
            tip_y=desk_top - 44 * hw_scale,
            base_x=sw * 0.355,
            base_y=table_y,
            scale=hw_scale * 0.92,
            facing="left",
            accent=accent,
        )
        # Keep the right 60% showcase diagram zone completely dark and clean (no desk edge peeking under slide).
        dd.rectangle((int(sw * 0.385), desk_top - shadow_band, sw, front_edge + max(4, ss * 2)), fill=(10, 12, 17, 255))
    elif cam == "host_b_ots_right":
        _draw_studio_laptop(dd, x=sw * 0.89, y=table_y + 10 * hw_scale, width_px=175 * hw_scale, height_px=100 * hw_scale, tilt="left")
        _draw_broadcast_mic(
            dd,
            tip_x=sw * 0.70,
            tip_y=desk_top - 44 * hw_scale,
            base_x=sw * 0.645,
            base_y=table_y,
            scale=hw_scale * 0.92,
            facing="right",
            accent=accent,
        )
        # Keep the left 60% showcase diagram zone completely dark and clean (no desk edge peeking under slide).
        dd.rectangle((0, desk_top - shadow_band, int(sw * 0.615), front_edge + max(4, ss * 2)), fill=(10, 12, 17, 255))
    elif cam.startswith("host_a"):
        if not portrait:
            _draw_studio_laptop(dd, x=sw * 0.14, y=table_y + 12 * hw_scale, width_px=220 * hw_scale, height_px=122 * hw_scale, tilt="right")
        _draw_broadcast_mic(
            dd,
            tip_x=sw * (0.61 if not portrait else 0.66),
            tip_y=desk_top - 52 * hw_scale,
            base_x=sw * (0.71 if not portrait else 0.78),
            base_y=table_y,
            scale=hw_scale * (1.05 if not portrait else 0.9),
            facing="left",
            accent=accent,
        )
    elif cam.startswith("host_b"):
        if not portrait:
            _draw_studio_laptop(dd, x=sw * 0.74, y=table_y + 12 * hw_scale, width_px=220 * hw_scale, height_px=122 * hw_scale, tilt="left")
        _draw_broadcast_mic(
            dd,
            tip_x=sw * (0.39 if not portrait else 0.34),
            tip_y=desk_top - 52 * hw_scale,
            base_x=sw * (0.29 if not portrait else 0.22),
            base_y=table_y,
            scale=hw_scale * (1.05 if not portrait else 0.9),
            facing="right",
            accent=accent,
        )

    return desk.resize((width, height), Image.Resampling.LANCZOS)


def _host_loop_feather_mask(width: int, height: int) -> Image.Image:
    """Create a smooth elliptical/edge-feathered studio alpha matte so host loops melt invisibly into the dark room."""
    mask = Image.new("L", (width, height), 0)
    md = ImageDraw.Draw(mask)
    pad_x = max(12, int(round(width * 0.14)))
    pad_top = max(10, int(round(height * 0.08)))
    # Keep bottom solid down into the desk occlusion zone; feather left, right, and top smoothly.
    md.rounded_rectangle(
        (pad_x, pad_top, max(pad_x + 4, width - pad_x), height + pad_top),
        radius=max(24, min(width, height) // 3),
        fill=255,
    )
    blur_r = max(16.0, min(width, height) * 0.095)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=blur_r))
    # Force outer 4px left/right/top strictly 0 so ZERO rectangular seam pixel can ever exist.
    arr = np.asarray(mask, dtype=np.uint8).copy()
    arr[:4, :] = 0
    arr[:, :4] = 0
    arr[:, -4:] = 0
    return Image.fromarray(arr, mode="L")


def _plate(
    size: tuple[int, int],
    hosts: tuple[Image.Image, Image.Image],
    camera: str,
    title: str,
    theme: str,
    show_waveform: bool = False,
    *,
    host_a_name: str = "Host A",
    host_b_name: str = "Host B",
    show_title_card: bool = False,
    backdrop_only: bool = False,
) -> Image.Image:
    width, height = size
    base, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    portrait = height > width

    # Dedicated Full-Canvas Broadcast Presentation Slide for 16:9 showcase_panel
    # (host_a_ots_left / host_b_ots_right): clean deep-charcoal Keynote canvas with NO wide-shot
    # studio room or desk behind the slide, plus a sleek rounded zoomed-in active-speaker camera card.
    if not portrait and camera in {"host_a_ots_left", "host_b_ots_right"}:
        pres_img = Image.new("RGBA", size, (10, 13, 19, 255))
        pd = ImageDraw.Draw(pres_img, "RGBA")
        zones = safe_zones(width, height)
        cap_top = int(zones["captions"]["y"])
        # Smooth deep-obsidian Keynote slide gradient above the caption anchor strip
        bands = 48
        for band in range(bands):
            y0 = int(band * cap_top / bands)
            y1 = int((band + 1) * cap_top / bands) + 1
            t = band / max(1, bands - 1)
            r = int(11 + 5 * math.sin(t * math.pi))
            g = int(14 + 6 * math.sin(t * math.pi))
            b = int(20 + 8 * math.sin(t * math.pi))
            pd.rectangle((0, y0, width, min(cap_top, y1)), fill=(r, g, b, 255))

        # Ultra-subtle editorial ambient light behind the presentation zone
        slide_glow = Image.new("RGBA", size, (0, 0, 0, 0))
        sg = ImageDraw.Draw(slide_glow)
        if camera == "host_a_ots_left":
            sg.ellipse((int(width * 0.28), int(height * 0.04), int(width * 0.98), int(height * 0.78)), fill=(*accent, 14))
            sg.ellipse((int(width * 0.45), int(height * 0.14), int(width * 1.02), int(height * 0.82)), fill=(108, 152, 198, 14))
        else:
            sg.ellipse((int(width * 0.02), int(height * 0.04), int(width * 0.72), int(height * 0.78)), fill=(*accent, 14))
            sg.ellipse((int(-width * 0.02), int(height * 0.14), int(width * 0.55), int(height * 0.82)), fill=(108, 152, 198, 14))
        pres_img.alpha_composite(slide_glow.filter(ImageFilter.GaussianBlur(radius=max(32, width // 22))))

        # Solid obsidian bottom caption anchor band with a subtle hairline separator above it
        pd = ImageDraw.Draw(pres_img, "RGBA")
        pd.rectangle((0, cap_top, width, height), fill=(9, 11, 16, 255))
        pd.line((44, cap_top - 4, width - 44, cap_top - 4), fill=(255, 255, 255, 22), width=1)

        if not backdrop_only:
            card_rect = _presentation_speaker_card_rect(size, camera)
            if card_rect is not None:
                cx, cy, cw, ch = card_rect["x"], card_rect["y"], card_rect["w"], card_rect["h"]
                radius = 24
                # Soft drop shadow behind the speaker camera card
                sh_layer = Image.new("RGBA", size, (0, 0, 0, 0))
                ImageDraw.Draw(sh_layer).rounded_rectangle(
                    (cx, cy + 8, cx + cw, cy + ch + 8),
                    radius=radius,
                    fill=(2, 4, 8, 190),
                )
                pres_img.alpha_composite(sh_layer.filter(ImageFilter.GaussianBlur(radius=12)))

                spk_host = hosts[0] if camera == "host_a_ots_left" else hosts[1]
                spk_side = "left" if camera == "host_a_ots_left" else "right"
                crop_rgb = _render_presentation_speaker_crop(spk_host, (cw, ch), side=spk_side, theme=theme).convert("RGBA")
                # Mask to silky rounded corners (2x supersampled)
                rmask = Image.new("L", (cw * 2, ch * 2), 0)
                ImageDraw.Draw(rmask).rounded_rectangle((0, 0, cw * 2 - 1, ch * 2 - 1), radius=radius * 2, fill=255)
                crop_rgb.putalpha(rmask.resize((cw, ch), Image.Resampling.LANCZOS))
                pres_img.alpha_composite(crop_rgb, (cx, cy))

                # Crisp 2px metallic bezel + soft lower inner vignette
                with tempfile.TemporaryDirectory(prefix="pres-bezel-") as btmp:
                    bp = _render_presentation_card_bezel_png((cw, ch), Path(btmp) / "bezel.png", theme=theme, radius=radius)
                    with Image.open(bp) as bim:
                        pres_img.alpha_composite(bim.convert("RGBA"), (cx, cy))

        return pres_img.convert("RGB")

    image = Image.new("RGB", size, base)
    draw = ImageDraw.Draw(image, "RGBA")
    # Unified dark cinematic broadcast studio backdrop: deep charcoal room with soft
    # motivated key/rim studio lighting and gentle architectural depth (ZERO stripes/boxes).
    bands = 64
    horizon = int(height * 0.56)
    for band in range(bands):
        y0 = int(band * height / bands)
        y1 = int((band + 1) * height / bands) + 1
        t = band / max(1, bands - 1)
        glow = max(0.0, 1.0 - abs(t - horizon / height) * 2.8)
        top = tuple(int(base[c] * (0.68 + 0.14 * t)) for c in range(3))
        col = tuple(int(top[c] + (accent[c] - top[c]) * glow * 0.08) for c in range(3))
        draw.rectangle((0, y0, width, y1), fill=col)
    image = image.convert("RGBA")
    draw = ImageDraw.Draw(image, "RGBA")
    glow_layer = Image.new("RGBA", size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow_layer)
    # Subtle warm studio key-light falloff behind Host A (left) and cool rim behind Host B (right)
    warm_r = max(80, int(width * 0.22))
    gd.ellipse((int(width * .24) - warm_r, int(height * .40) - warm_r, int(width * .24) + warm_r, int(height * .40) + warm_r), fill=(*accent, 42))
    cool = (108, 152, 198)
    cool_r = max(80, int(width * 0.21))
    gd.ellipse((int(width * .76) - cool_r, int(height * .38) - cool_r, int(width * .76) + cool_r, int(height * .38) + cool_r), fill=(*cool, 34))
    # Unifying soft central room ambient glow connecting both sides into ONE studio wall
    gd.ellipse((int(width * .24), int(height * .26), int(width * .76), int(height * .68)), fill=(220, 210, 195, 16))
    image.alpha_composite(glow_layer.filter(ImageFilter.GaussianBlur(radius=max(26, width // 28))))

    portrait = height > width
    both = camera in {"wide", "cutaway"}
    if both:
        if portrait:
            targets = [
                (hosts[0], "left", .255, .64, False, .50, .48),
                (hosts[1], "right", .745, .64, False, .50, .48),
            ]
        else:
            targets = [
                (hosts[0], "left", .28, .55, False, .43, .67),
                (hosts[1], "right", .72, .55, False, .43, .67),
            ]
    elif camera == "host_a_ots_left":
        targets = [(hosts[0], "left", .195, .55, True, .36, .68)]
    elif camera == "host_b_ots_right":
        targets = [(hosts[1], "right", .805, .55, True, .36, .68)]
    elif camera == "host_a_lower":
        targets = [(hosts[0], "left", .50, .61, True, .78, .38)]
    elif camera == "host_b_lower":
        targets = [(hosts[1], "right", .50, .61, True, .78, .38)]
    elif camera.startswith("host_a"):
        targets = [(hosts[0], "left", .50, .60 if portrait else .55, True, .86 if portrait else .68, .52 if portrait else .68)]
    else:
        targets = [(hosts[1], "right", .50, .60 if portrait else .55, True, .86 if portrait else .68, .52 if portrait else .68)]

    if not backdrop_only:
        for host, side, cx, cy, is_active, max_w_frac, max_h_frac in targets:
            graded = _grade_host_for_dark_studio(host, side=side, is_active=is_active)
            scale = min(width * max_w_frac / graded.width, height * max_h_frac / graded.height)
            if "tight" in camera:
                scale *= 1.07
            fw = max(2, round(graded.width * scale))
            fh = max(2, round(graded.height * scale))
            fitted = graded.resize((fw, fh), Image.Resampling.LANCZOS)
            px = max(0, min(max(0, width - fw), round(width * cx - fw / 2)))
            py = _ground_host_y(round(height * cy - fh / 2), fh, height, portrait, camera)
            image.alpha_composite(fitted, (px, py))

    # Shared continuous foreground podcast desk + dual broadcast mics + laptops
    # overlapping both hosts' lower torsos so they physically inhabit ONE studio room.
    if not backdrop_only:
        image.alpha_composite(_desk_strip_image(size, theme, camera=camera))

    if show_title_card:
        bar_top = int(height * (.86 if portrait else .82))
        draw.rectangle((0, bar_top, width, height), fill=(18, 15, 14, 232))
        line_y = int(bar_top + (height - bar_top) * 0.44)
        draw.rectangle((int(width * .06), line_y, int(width * .94), line_y + max(3, height // 240)), fill=(*accent, 220))
        title_font = _font(max(18, height // 36), True)
        draw.text((int(width * .07), int(bar_top + (height - bar_top) * 0.12)), str(title or "Podcast Studio")[:62], font=title_font, fill=(250, 245, 239, 255))
        speaker_label = (host_a_name if camera.startswith("host_a") else host_b_name if camera.startswith("host_b") else f"{host_a_name} · {host_b_name}")[:48]
        draw.text((int(width * .07), int(line_y + max(8, height // 95))), speaker_label, font=_font(max(14, height // 50), False), fill=(*accent, 235))
        if show_waveform:
            for i in range(18):
                x = int(width * .77 + i * width * .009)
                h = int(height * (.010 + .015 * ((i * 7) % 5) / 4))
                mid = int(bar_top + (height - bar_top) * 0.28)
                draw.rounded_rectangle((x, mid - h, x + 5, mid + h), radius=2, fill=(*accent, 215))

    vignette = Image.new("RGBA", size, (0, 0, 0, 0))
    vd = ImageDraw.Draw(vignette)
    vd.rectangle((0, 0, width, height), outline=(0, 0, 0, 115), width=max(10, width // 30))
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=max(12, width // 55)))
    return Image.alpha_composite(image.convert("RGBA"), vignette).convert("RGB")


def _probe_video_dims(path: Path, default: tuple[int, int] = (1280, 704)) -> tuple[int, int]:
    """Return (width, height) of a video file via ffprobe, or default if unavailable."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(path)],
            text=True, timeout=30, stdin=subprocess.DEVNULL,
        )
        stream = json.loads(out)["streams"][0]
        return max(32, int(stream["width"])), max(32, int(stream["height"]))
    except Exception:
        return default


def _prepare_calmed_host_loops(
    host_loops: dict[str, dict[str, Path]],
    work_dir: Path,
    *,
    speaking_tempo: float = SPEAKING_BODY_TEMPO,
    listening_tempo: float = LISTENING_BODY_TEMPO,
) -> dict[str, dict[str, Path]]:
    """Slow 25fps body loops cleanly to calm executive tempo (0.52x speaking, 0.42x listening) at strict CFR 25fps.

    Uses FFmpeg's temporally-clean `framerate=fps=25` linear interpolator (zero blurry ghosting,
    zero AI finger warping, zero frame-stutter stripes, <1s per loop).
    """
    calm_dir = Path(work_dir) / "host-loops-calm"
    calm_dir.mkdir(parents=True, exist_ok=True)
    calmed: dict[str, dict[str, Path]] = {}
    for speaker, mapping in (host_loops or {}).items():
        if not isinstance(mapping, dict):
            continue
        out_map: dict[str, Path] = {}
        for kind, raw_path in mapping.items():
            src = Path(str(raw_path))
            if not src.is_file():
                continue
            tempo = float(speaking_tempo if kind == "speaking" else listening_tempo)
            tempo = max(0.30, min(1.0, tempo))
            if tempo >= 0.99:
                out_map[kind] = src
                continue
            dst = calm_dir / f"{speaker}_{kind}_calm_{int(round(tempo * 100))}.mp4"
            if not dst.is_file():
                pts_scale = 1.0 / tempo
                vf = (
                    f"settb=AVTB,setpts=PTS-STARTPTS,"
                    f"setpts={pts_scale:.6f}*PTS,"
                    f"framerate=fps={FPS}:interp_start=64:interp_end=192:scene=100,"
                    f"settb=AVTB,setpts=PTS-STARTPTS,format=yuv420p"
                )
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error", "-i", str(src),
                        "-vf", vf,
                        "-r", str(FPS), "-fps_mode", "cfr",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-threads", "0",
                        "-pix_fmt", "yuv420p", "-bf", "0", "-g", str(FPS * 2), "-keyint_min", str(FPS * 2),
                        "-sc_threshold", "0", "-an", str(dst),
                    ],
                    check=True,
                    timeout=180,
                    stdin=subprocess.DEVNULL,
                )
            out_map[kind] = dst
        if out_map:
            calmed[speaker] = out_map
    return calmed


def _build_loop_plate_videos(
    size: tuple[int, int],
    hosts: tuple[Image.Image, Image.Image],
    host_loops: dict[str, dict[str, Path]],
    cameras_needed: Sequence[str],
    work_dir: Path,
    *,
    title: str = "Podcast Studio",
    studio_theme: str = "warm_studio",
) -> dict[str, Path]:
    """Composite permanent R2 720p seated-host body loops seamlessly into ONE unified dark studio room.

    Every stream is locked to strict CFR 25fps (`fps=25,settb=AVTB,setpts=PTS-STARTPTS`) with
    even coordinates/dimensions and single-frame `alphamerge=eof_action=repeat` perimeter mattes
    so ZERO seams, stripes, or timestamp drift can ever occur.
    """
    width, height = size
    loop_dir = Path(work_dir) / "host-loops"
    loop_dir.mkdir(parents=True, exist_ok=True)
    backdrop = _plate(size, hosts, "wide", title, studio_theme, False, show_title_card=False, backdrop_only=True)
    backdrop_path = loop_dir / "backdrop.jpg"
    backdrop.save(backdrop_path, quality=93)

    specs: dict[str, list[tuple[str, str]]] = {
        "wide": [("host_a", "listening"), ("host_b", "listening")],
        "wide_host_a": [("host_a", "speaking"), ("host_b", "listening")],
        "wide_host_b": [("host_a", "listening"), ("host_b", "speaking")],
        "cutaway": [("host_a", "listening"), ("host_b", "listening")],
        "host_a_med": [("host_a", "speaking")],
        "host_a_tight": [("host_a", "speaking")],
        "host_b_med": [("host_b", "speaking")],
        "host_b_tight": [("host_b", "speaking")],
    }
    mask_cache: dict[tuple[int, int], Path] = {}
    desk_cache: dict[str, Path] = {}
    loop_dims_cache: dict[Path, tuple[int, int]] = {}
    built: dict[str, Path] = {}
    for camera in dict.fromkeys(cameras_needed):
        spec = specs.get(camera)
        if not spec:
            continue
        rect_camera = "wide" if camera.startswith("wide") or camera == "cutaway" else camera

        if rect_camera not in desk_cache:
            dp = loop_dir / f"desk_{rect_camera}.png"
            _desk_strip_image(size, studio_theme, camera=rect_camera).save(dp, format="PNG")
            desk_cache[rect_camera] = dp
        desk_path = desk_cache[rect_camera]

        inputs: list[str] = ["-loop", "1", "-framerate", str(FPS), "-i", str(backdrop_path)]
        steps: list[str] = [f"[0:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,format=rgba[bg]"]
        current = "[bg]"
        next_idx = 1
        ok = True
        for slot, (speaker, kind) in enumerate(spec):
            loop_path = host_loops.get(speaker, {}).get(kind) or host_loops.get(speaker, {}).get("speaking")
            if loop_path is None or not Path(loop_path).is_file():
                ok = False
                break
            lp = Path(loop_path)
            if lp not in loop_dims_cache:
                loop_dims_cache[lp] = _probe_video_dims(lp, default=(1280, 704))
            rect = host_slot_rect(size, loop_dims_cache[lp], rect_camera, speaker)
            if rect is None:
                ok = False
                break
            rw, rh = _even(rect["w"], 32), _even(rect["h"], 32)
            rx, ry = _even(rect["x"], 0), _even(rect["y"], 0)
            dim_key = (rw, rh)
            if dim_key not in mask_cache:
                mp = loop_dir / f"mask_{rw}x{rh}.png"
                _host_loop_feather_mask(rw, rh).save(mp, format="PNG")
                mask_cache[dim_key] = mp
            mask_path = mask_cache[dim_key]

            vid_idx = next_idx
            mask_idx = next_idx + 1
            next_idx += 2
            inputs += [
                "-stream_loop", "-1", "-i", str(loop_path),
                "-i", str(mask_path),
            ]
            steps.append(
                f"[{vid_idx}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,"
                f"scale={rw}:{rh}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={rw}:{rh},setsar=1,format=rgba[hlv{slot}]"
            )
            steps.append(f"[{mask_idx}:v]settb=AVTB,setpts=PTS-STARTPTS,format=gray[hlm{slot}]")
            steps.append(f"[hlv{slot}][hlm{slot}]alphamerge=eof_action=repeat[hl{slot}]")
            out = f"[lp{slot}]"
            steps.append(f"{current}[hl{slot}]overlay=x={rx}:y={ry}:eof_action=pass:format=auto{out}")
            current = out
        if not ok:
            continue
        desk_idx = next_idx
        inputs += ["-i", str(desk_path)]
        steps.append(f"[{desk_idx}:v]settb=AVTB,setpts=PTS-STARTPTS,format=rgba[desk]")
        steps.append(f"{current}[desk]overlay=x=0:y=0:eof_action=repeat:format=auto,format=yuv420p[vout]")
        out_path = loop_dir / f"{camera}.mp4"
        first_loop = host_loops.get(spec[0][0], {}).get(spec[0][1]) or host_loops.get(spec[0][0], {}).get("speaking")
        loop_dur = 8.0
        if first_loop and Path(first_loop).is_file():
            try:
                loop_dur = max(2.0, min(16.0, _probe_seconds(Path(first_loop))))
            except Exception:
                loop_dur = 8.0
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(steps),
             "-map", "[vout]", "-t", f"{loop_dur:.3f}", "-r", str(FPS), "-fps_mode", "cfr",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-threads", "0",
             "-pix_fmt", "yuv420p", "-bf", "0", "-g", str(FPS * 2), "-keyint_min", str(FPS * 2),
             "-sc_threshold", "0", "-an", str(out_path)],
            check=True, timeout=300, stdin=subprocess.DEVNULL,
        )
        built[camera] = out_path
    if "wide" in desk_cache:
        built["_desk_wide"] = desk_cache["wide"]
    return built


def _render_glass_card_png(
    image_path: Path,
    card_size: tuple[int, int],
    output_path: Path,
    *,
    caption_label: str = "",
    theme: str = "warm_studio",
) -> Path:
    """Render a crisp rounded dark-glass broadcast card PNG with soft drop shadow & thin bottom caption."""
    w, h = _even(card_size[0], 32), _even(card_size[1], 32)
    _, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    pad = 14
    inner_w = max(24, w - pad * 2)
    inner_h = max(24, h - pad * 2)
    radius = min(22, max(10, min(inner_w, inner_h) // 18))

    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    # Soft outer drop shadow
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle((pad, pad + 5, w - pad, h - pad + 5), radius=radius, fill=(4, 7, 12, 165))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=8))
    canvas.alpha_composite(shadow)

    # Frosted dark glass backing card
    card = Image.new("RGBA", (inner_w, inner_h), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    cd.rounded_rectangle((0, 0, inner_w - 1, inner_h - 1), radius=radius, fill=(14, 18, 26, 238))

    clean_caption = str(caption_label or "").strip()[:76]
    caption_h = max(36, int(round(inner_h * 0.11))) if clean_caption else 0
    frame_pad = max(10, min(inner_w, inner_h) // 36)
    media_box_w = max(16, inner_w - frame_pad * 2)
    media_box_h = max(16, inner_h - frame_pad * 2 - caption_h)

    with Image.open(image_path) as src:
        rgba = ImageOps.exif_transpose(src).convert("RGBA")
        # Aspect-preserving contain fit so microscope/diagram labels and clinical faces are never cropped off.
        scale = min(media_box_w / max(1, rgba.width), media_box_h / max(1, rgba.height))
        fitted = rgba.resize((max(2, round(rgba.width * scale)), max(2, round(rgba.height * scale))), Image.Resampling.LANCZOS)
        paste_x = frame_pad + (media_box_w - fitted.width) // 2
        paste_y = frame_pad + (media_box_h - fitted.height) // 2
        card.paste(fitted, (paste_x, paste_y), fitted)

    if clean_caption:
        bar_y = inner_h - caption_h
        cd.rectangle((0, bar_y, inner_w, inner_h), fill=(10, 14, 21, 224))
        cd.line((frame_pad, bar_y, inner_w - frame_pad, bar_y), fill=(*accent, 185), width=2)
        cap_font = _font(max(14, min(26, int(caption_h * 0.44))), True)
        cd.text((frame_pad + 4, bar_y + max(6, (caption_h - cap_font.size) // 2 - 2)), clean_caption, font=cap_font, fill=(246, 248, 252, 255))

    # Apply rounded corner alpha mask & crisp glass border rim
    mask = Image.new("L", (inner_w, inner_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, inner_w - 1, inner_h - 1), radius=radius, fill=255)
    card.putalpha(Image.composite(card.getchannel("A"), Image.new("L", (inner_w, inner_h), 0), mask))

    border = Image.new("RGBA", (inner_w, inner_h), (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle((1, 1, inner_w - 2, inner_h - 2), radius=radius, outline=(255, 255, 255, 72), width=2)
    card.alpha_composite(border)

    canvas.alpha_composite(card, (pad, pad))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    return output_path


def _render_full_diagram_png(
    image_path: Path,
    frame_size: tuple[int, int],
    panel_rect: dict[str, int],
    output_path: Path,
    *,
    caption_label: str = "",
    theme: str = "warm_studio",
) -> Path:
    """Render a rock-steady full-frame obsidian canvas with a centered `object-contain` verified diagram.

    Used ONLY when a verified R2 medical diagram matches — smoothly fades (0.25s) in and out
    over the unbroken 2-host studio with ZERO split-screen host box, keeping captions cleanly
    in the solid bottom band and the LenxiQ watermark crisp at top-right.
    """
    fw, fh = _even(frame_size[0], 64), _even(frame_size[1], 64)
    canvas = Image.new("RGBA", (fw, fh), (10, 13, 19, 255))
    cd = ImageDraw.Draw(canvas, "RGBA")
    zones = safe_zones(fw, fh)
    cap_top = int(zones["captions"]["y"])
    # Subtle deep charcoal top-to-bottom studio gradient above the caption anchor strip
    for band in range(36):
        y0 = int(band * cap_top / 36)
        y1 = int((band + 1) * cap_top / 36) + 1
        t = band / 35.0
        r = int(11 + 4 * math.sin(t * math.pi))
        g = int(14 + 5 * math.sin(t * math.pi))
        b = int(20 + 7 * math.sin(t * math.pi))
        cd.rectangle((0, y0, fw, min(cap_top, y1)), fill=(r, g, b, 255))
    cd.rectangle((0, cap_top, fw, fh), fill=(9, 11, 16, 255))

    pw, ph = _even(panel_rect["w"], 64), _even(panel_rect["h"], 64)
    px, py = _even(panel_rect["x"], 0), _even(panel_rect["y"], 0)
    with tempfile.TemporaryDirectory(prefix="full-diag-") as dtmp:
        card_path = _render_glass_card_png(
            image_path,
            (pw, ph),
            Path(dtmp) / "diagram_card.png",
            caption_label=caption_label,
            theme=theme,
        )
        with Image.open(card_path) as cim:
            canvas.alpha_composite(cim.convert("RGBA"), (px, py))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    return output_path


def _render_host_pip_png(
    host_img: Image.Image,
    pip_size: tuple[int, int],
    output_path: Path,
    *,
    speaker_name: str = "Host",
    theme: str = "warm_studio",
) -> Path:
    """Render a crisp rounded corner live-host PiP bubble for `detail_pip` mode."""
    w, h = _even(pip_size[0], 32), _even(pip_size[1], 32)
    base, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    pad = 8
    inner_w, inner_h = max(24, w - pad * 2), max(24, h - pad * 2)
    radius = min(18, max(8, min(inner_w, inner_h) // 10))

    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((pad, pad + 3, w - pad, h - pad + 3), radius=radius, fill=(4, 7, 12, 175))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6))
    canvas.alpha_composite(shadow)

    tile = Image.new("RGBA", (inner_w, inner_h), (*base, 255))
    scale = max(inner_w / max(1, host_img.width), inner_h / max(1, host_img.height))
    fitted = host_img.resize((max(2, round(host_img.width * scale)), max(2, round(host_img.height * scale))), Image.Resampling.LANCZOS)
    px = (inner_w - fitted.width) // 2
    py = max(0, (inner_h - fitted.height) // 4)
    tile.paste(fitted, (px, py), fitted)

    td = ImageDraw.Draw(tile, "RGBA")
    pill_h = max(24, int(round(inner_h * 0.19)))
    td.rectangle((0, inner_h - pill_h, inner_w, inner_h), fill=(10, 14, 21, 210))
    p_font = _font(max(12, min(18, int(pill_h * 0.56))), True)
    td.text((10, inner_h - pill_h + max(3, (pill_h - p_font.size) // 2 - 1)), str(speaker_name or "Host")[:22], font=p_font, fill=(248, 250, 252, 255))

    mask = Image.new("L", (inner_w, inner_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, inner_w - 1, inner_h - 1), radius=radius, fill=255)
    tile.putalpha(mask)

    rim = Image.new("RGBA", (inner_w, inner_h), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle((1, 1, inner_w - 2, inner_h - 2), radius=radius, outline=(*accent, 215), width=3)
    tile.alpha_composite(rim)

    canvas.alpha_composite(tile, (pad, pad))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    return output_path


def _text_width_px(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> float:
    """Measure exact rendered pixel width of a single line using PIL font metrics."""
    if not text:
        return 0.0
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(max(0, bbox[2] - bbox[0]))


def _wrap_text_to_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width_px: float,
    *,
    max_lines: int = 2,
) -> list[str]:
    """Wrap text strictly by measured pixel width so NO character ever clips past a border."""
    words = str(text or "").split()
    if not words:
        return []
    budget = max(24.0, float(max_width_px))
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip() if current else word
        if _text_width_px(draw, candidate, font) <= budget:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = word
        else:
            # Single token wider than budget: keep it for font-size step-down or safe split
            lines.append(word)
            current = ""
    if current:
        lines.append(current)
    return lines[:max_lines]


def _fit_text_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    *,
    start_size: int,
    min_size: int,
    max_width_px: float,
    max_lines: int = 2,
    bold: bool = True,
    prefer_single_line: bool = False,
) -> tuple[ImageFont.ImageFont, int, list[str]]:
    """Auto-fit text by exact pixel measurement: steps font down or wraps cleanly with ZERO clipping."""
    clean = str(text or "").strip()
    budget = max(24.0, float(max_width_px))
    if not clean:
        return _font(start_size, bold), start_size, []

    if prefer_single_line:
        for size in range(start_size, min_size - 1, -1):
            font = _font(size, bold)
            if _text_width_px(draw, clean, font) <= budget:
                return font, size, [clean]

    # Try wrapping across [start_size .. min_size], requiring EVERY word to fit inside max_lines AND budget
    words = clean.split()
    for size in range(start_size, min_size - 1, -1):
        font = _font(size, bold)
        lines: list[str] = []
        current = ""
        overflowed = False
        for word in words:
            candidate = f"{current} {word}".strip() if current else word
            if _text_width_px(draw, candidate, font) <= budget:
                current = candidate
            elif current:
                lines.append(current)
                current = word
                if len(lines) >= max_lines or _text_width_px(draw, current, font) > budget:
                    overflowed = True
                    break
            else:
                overflowed = True
                break
        if not overflowed and current:
            lines.append(current)
        if not overflowed and len(lines) <= max_lines and all(_text_width_px(draw, ln, font) <= budget for ln in lines):
            return font, size, lines

    # Guaranteed fallback at min_size: wrap and strictly bound every line within pixel budget
    font = _font(min_size, bold)
    lines = _wrap_text_to_width(draw, clean, font, budget, max_lines=max_lines)
    safe_lines: list[str] = []
    for ln in lines:
        trimmed = ln
        while len(trimmed) > 3 and _text_width_px(draw, trimmed, font) > budget:
            trimmed = trimmed[:-1].rstrip()
        safe_lines.append(trimmed)
    return font, min_size, safe_lines


def _render_concept_card_png(cut: dict[str, Any], card_size: tuple[int, int], output_path: Path, *, theme: str = "warm_studio") -> Path:
    """Render a bold, minimalist, mobile-readable broadcast editorial graphic (comparison, pathway, or bullets).

    Zero top micro-kicker (nothing ever clips against the gold top bar), generous 32px top/bottom
    padding below the gold bar, strict pixel-measured auto-fit & wrapping with >=26px inner padding
    so NO character ever clips against a border.
    """
    from studio_podcast_engine import assert_zero_speaker_leak

    w, h = _even(card_size[0], 32), _even(card_size[1], 32)
    _, accent = _PALETTE.get(theme, _PALETTE["warm_studio"])
    cool_accent = (122, 186, 232)
    pad = 14
    inner_w = max(64, w - pad * 2)
    inner_h = max(64, h - pad * 2)
    radius = min(22, max(12, min(inner_w, inner_h) // 16))
    is_large_panel = inner_w >= 900 and inner_h >= 460

    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((pad, pad + 6, w - pad, h - pad + 6), radius=radius, fill=(2, 5, 10, 185))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(radius=10)))

    card = Image.new("RGBA", (inner_w, inner_h), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card, "RGBA")
    cd.rounded_rectangle((0, 0, inner_w - 1, inner_h - 1), radius=radius, fill=(13, 16, 23, 240))
    accent_h = 5 if is_large_panel else 4
    cd.rectangle((0, 0, inner_w, accent_h), fill=(*accent, 238))

    layout = str(cut.get("concept_layout") or "bullets").strip().lower()
    if layout not in {"comparison", "pathway", "bullets"}:
        layout = "bullets"

    title = assert_zero_speaker_leak(str(cut.get("concept_title") or cut.get("title") or "Key Concept"), context="card_title", auto_clean=True).strip()[:64]

    margin_x = max(26, int(inner_w * (0.044 if layout != "comparison" else 0.028)))
    pad_top = (
        max(16, min(22, int(round(inner_h * 0.068))))
        if (layout == "comparison" and not is_large_panel)
        else max(22, min(36, int(round(32 * min(1.0, inner_h / 260.0)))))
    )
    pad_bottom = pad_top

    # NO top micro-kicker line — pixel-measured headline auto-fits cleanly within inner_w - 2*margin_x.
    if is_large_panel:
        title_start = max(36, min(44, int(inner_w * 0.039)))
    elif layout == "comparison":
        title_start = max(26, min(32, int(min(inner_h * 0.115, inner_w * 0.032))))
    else:
        title_start = max(28, min(38, int(min(inner_h * 0.145, inner_w * 0.046))))
    title_font, title_size, title_lines = _fit_text_lines(
        cd,
        title,
        start_size=title_start,
        min_size=max(20, title_start - 10),
        max_width_px=inner_w - margin_x * 2,
        max_lines=1 if (layout == "comparison" and not is_large_panel) else 2,
        bold=True,
        prefer_single_line=True,
    )

    y = accent_h + pad_top
    for line in title_lines:
        tb = cd.textbbox((0, 0), line, font=title_font)
        cd.text((margin_x, y - min(0, int(tb[1]))), line, font=title_font, fill=(248, 250, 252, 255))
        y += int(title_size * 1.16)

    y += 10 if is_large_panel else (4 if layout == "comparison" else 6)
    cd.line((margin_x, y, inner_w - margin_x, y), fill=(255, 255, 255, 32), width=2 if is_large_panel else 1)
    y += 22 if is_large_panel else (10 if layout == "comparison" else 14)

    avail_w = inner_w - margin_x * 2
    avail_h = max(48, inner_h - y - pad_bottom)

    if layout == "comparison" and cut.get("concept_left") and cut.get("concept_right"):
        left_col = cut["concept_left"]
        right_col = cut["concept_right"]
        gap = max(18, int(avail_w * 0.024))
        col_w = max(140, (avail_w - gap) // 2)
        col_pad_x = max(20, int(col_w * 0.045)) if not is_large_panel else max(26, int(col_w * 0.058))
        col_text_w = max(80, col_w - col_pad_x * 2)
        col_specs = [
            (margin_x, left_col, accent),
            (margin_x + col_w + gap, right_col, cool_accent),
        ]
        head_start = (
            max(28, min(34, int(min(avail_h * 0.105, col_w * 0.068))))
            if is_large_panel
            else max(21, min(25, int(min(avail_h * 0.155, col_w * 0.054))))
        )
        item_start = (
            max(26, min(31, int(min(avail_h * 0.09, col_w * 0.062))))
            if is_large_panel
            else max(19, min(22, int(min(avail_h * 0.135, col_w * 0.048))))
        )
        col_h = min(avail_h, max(int(avail_h * 0.78), int(head_start * 2.6 + 3 * item_start * 3.1))) if is_large_panel else avail_h
        col_y = y + max(0, (avail_h - col_h) // 2)

        # Pick ONE harmonized column-header font size so both columns look visually balanced AND never clip!
        col_titles = [
            assert_zero_speaker_leak(str(col_data.get("header") or ""), context="card_col", auto_clean=True).strip()[:40]
            for _, col_data, _ in col_specs
        ]
        fitted_heads = [
            _fit_text_lines(
                cd,
                ct,
                start_size=head_start,
                min_size=max(16, head_start - 8),
                max_width_px=col_text_w,
                max_lines=1 if not is_large_panel else 2,
                bold=True,
                prefer_single_line=True,
            )
            for ct in col_titles
        ]
        shared_head_size = min(fh[1] for fh in fitted_heads)
        shared_head_font = _font(shared_head_size, True)

        for idx_col, (cx, col_data, col_acc) in enumerate(col_specs):
            cd.rounded_rectangle((cx, col_y, cx + col_w, col_y + col_h), radius=14 if not is_large_panel else 18, fill=(20, 25, 36, 235), outline=(*col_acc, 105), width=2)
            cd.rectangle((cx + 14, col_y, cx + col_w - 14, col_y + (5 if is_large_panel else 4)), fill=(*col_acc, 240))
            col_title = col_titles[idx_col]
            _, _, head_lines = _fit_text_lines(
                cd,
                col_title,
                start_size=shared_head_size,
                min_size=max(15, shared_head_size - 4),
                max_width_px=col_text_w,
                max_lines=1 if not is_large_panel else 2,
                bold=True,
                prefer_single_line=True,
            )
            cy = col_y + (max(28, int(col_h * 0.085)) if is_large_panel else max(14, int(col_h * 0.095)))
            for h_ln in head_lines:
                cd.text((cx + col_pad_x, cy), h_ln, font=shared_head_font, fill=(*col_acc, 255))
                cy += int(shared_head_size * 1.22)
            cy += max(18, int(shared_head_size * 0.55)) if is_large_panel else max(10, int(shared_head_size * 0.42))

            max_pts = 3 if is_large_panel else 2
            pts = [
                assert_zero_speaker_leak(str(p), context="card_point", auto_clean=True).strip()
                for p in (col_data.get("points") or [])
                if str(p).strip()
            ][:max_pts]
            for pt in pts:
                dot_r = max(4, item_start // 6)
                indent = dot_r * 2 + 12
                item_font, item_size, wrapped_pt = _fit_text_lines(
                    cd,
                    pt,
                    start_size=item_start,
                    min_size=max(15, item_start - 5),
                    max_width_px=col_text_w - indent,
                    max_lines=2 if is_large_panel else 1,
                    bold=False,
                    prefer_single_line=not is_large_panel,
                )
                if cy + item_size > col_y + col_h - 10:
                    break
                dot_cy = cy + int(item_size * 0.58)
                cd.ellipse((cx + col_pad_x, dot_cy - dot_r, cx + col_pad_x + dot_r * 2, dot_cy + dot_r), fill=(*col_acc, 242))
                for ln in wrapped_pt:
                    if cy + item_size > col_y + col_h - 8:
                        break
                    cd.text((cx + col_pad_x + indent, cy), ln, font=item_font, fill=(238, 242, 249, 255))
                    cy += int(item_size * (1.40 if is_large_panel else 1.28))
                cy += max(18, int(item_size * 0.65)) if is_large_panel else max(10, int(item_size * 0.48))
    elif layout == "pathway" and cut.get("concept_steps"):
        steps = [
            assert_zero_speaker_leak(str(s), context="card_step", auto_clean=True).strip()[:36]
            for s in (cut.get("concept_steps") or [])
            if str(s).strip()
        ][:3]
        n = max(1, len(steps))
        horizontal = inner_w >= inner_h * 1.25 and n <= 3
        if horizontal:
            arrow_w = max(32, int(avail_w * 0.055))
            box_w = max(100, (avail_w - arrow_w * (n - 1)) // n)
            box_h = min(max(86, int(avail_h * 0.84)), avail_h)
            by = y + max(0, (avail_h - box_h) // 2)
            box_pad_x = max(16, int(box_w * 0.07))
            step_start = max(24, min(28, int(min(box_h * 0.25, box_w * 0.095)))) if not is_large_panel else max(26, min(32, int(box_w * 0.095)))
            for idx, step_text in enumerate(steps):
                bx = margin_x + idx * (box_w + arrow_w)
                is_last = idx == n - 1
                rim = (*accent, 210) if is_last else (255, 255, 255, 72)
                fill_c = (30, 25, 20, 240) if is_last else (20, 25, 36, 236)
                cd.rounded_rectangle((bx, by, bx + box_w, by + box_h), radius=14, fill=fill_c, outline=rim, width=2 if is_last else 1)
                step_font, step_size, lines = _fit_text_lines(
                    cd,
                    step_text,
                    start_size=step_start,
                    min_size=max(16, step_start - 8),
                    max_width_px=box_w - box_pad_x * 2,
                    max_lines=2,
                    bold=True,
                )
                total_th = len(lines) * int(step_size * 1.25)
                ty = by + max(8, (box_h - total_th) // 2)
                for ln in lines:
                    tw = _text_width_px(cd, ln, step_font)
                    cd.text((bx + max(box_pad_x, int((box_w - tw) / 2)), ty), ln, font=step_font, fill=(248, 250, 252, 255))
                    ty += int(step_size * 1.25)
                if not is_last:
                    ax1 = bx + box_w + 6
                    ax2 = bx + box_w + arrow_w - 7
                    ay = by + box_h // 2
                    cd.line([(ax1, ay), (ax2, ay)], fill=(*accent, 238), width=4)
                    cd.polygon([(ax2, ay), (ax2 - 10, ay - 7), (ax2 - 10, ay + 7)], fill=(*accent, 238))
        else:
            arrow_h = max(20, int(avail_h * 0.08))
            box_h = max(44, (avail_h - arrow_h * (n - 1)) // n)
            step_start = max(22, min(28, int(box_h * 0.44)))
            for idx, step_text in enumerate(steps):
                by = y + idx * (box_h + arrow_h)
                is_last = idx == n - 1
                rim = (*accent, 210) if is_last else (255, 255, 255, 72)
                fill_c = (30, 25, 20, 240) if is_last else (20, 25, 36, 236)
                cd.rounded_rectangle((margin_x, by, margin_x + avail_w, by + box_h), radius=12, fill=fill_c, outline=rim, width=2 if is_last else 1)
                step_font, step_size, lines = _fit_text_lines(
                    cd,
                    step_text,
                    start_size=step_start,
                    min_size=16,
                    max_width_px=avail_w - 48,
                    max_lines=1,
                    bold=True,
                    prefer_single_line=True,
                )
                cd.text((margin_x + 24, by + max(6, (box_h - step_size) // 2 - 2)), lines[0] if lines else step_text[:40], font=step_font, fill=(248, 250, 252, 255))
                if not is_last:
                    ax = margin_x + avail_w // 2
                    ay1 = by + box_h + 2
                    ay2 = by + box_h + arrow_h - 3
                    cd.line([(ax, ay1), (ax, ay2)], fill=(*accent, 238), width=3)
                    cd.polygon([(ax, ay2), (ax - 6, ay2 - 8), (ax + 6, ay2 - 8)], fill=(*accent, 238))
    else:
        raw_bullets = [
            assert_zero_speaker_leak(str(b), context="card_bullet", auto_clean=True).strip()
            for b in (cut.get("concept_bullets") or [])
            if str(b).strip()
        ][:3]
        bullets: list[str] = []
        for b in raw_bullets:
            words = b.split()
            bullets.append(" ".join(words[:6]).rstrip(",;:-") if (not is_large_panel and len(words) > 6) else b)
        n_bul = max(1, len(bullets))
        body_start = max(28, min(34, int(avail_h / max(3.6, n_bul * 1.9)))) if is_large_panel else max(24, min(28, int(avail_h / max(2.8, n_bul * 1.55))))
        dot_r = max(4, body_start // 5)
        indent = dot_r * 2 + 14
        fitted_bullets = [
            _fit_text_lines(
                cd,
                b,
                start_size=body_start,
                min_size=max(18, body_start - 6),
                max_width_px=avail_w - indent,
                max_lines=1 if not is_large_panel else 2,
                bold=False,
                prefer_single_line=not is_large_panel,
            )
            for b in bullets
        ]
        line_h = int(body_start * 1.32)
        gap_b = max(10, int(body_start * 0.42))
        total_h = sum(len(fb[2]) * line_h for fb in fitted_bullets) + gap_b * max(0, n_bul - 1)
        cy = y + max(0, (avail_h - total_h) // 2)
        for body_font, body_size, wrapped in fitted_bullets:
            if cy + body_size > inner_h - pad_bottom + 6:
                break
            dot_cy = cy + int(body_size * 0.56)
            cd.ellipse((margin_x, dot_cy - dot_r, margin_x + dot_r * 2, dot_cy + dot_r), fill=(*accent, 240))
            for ln in wrapped:
                if cy + body_size > inner_h - pad_bottom + 6:
                    break
                cd.text((margin_x + indent, cy), ln, font=body_font, fill=(238, 242, 249, 255))
                cy += int(body_size * 1.32)
            cy += gap_b

    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, inner_w - 1, inner_h - 1), radius=radius, fill=255)
    card.putalpha(Image.composite(card.getchannel("A"), Image.new("L", card.size, 0), mask))

    border = Image.new("RGBA", card.size, (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle((1, 1, inner_w - 2, inner_h - 2), radius=radius, outline=(255, 255, 255, 48), width=1)
    card.alpha_composite(border)

    canvas.alpha_composite(card, (pad, pad))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    return output_path


def _render_full_diagram_png(
    image_path: Path,
    frame_size: tuple[int, int],
    panel_rect: dict[str, int],
    output_path: Path,
    *,
    caption_label: str = "",
    theme: str = "warm_studio",
) -> Path:
    """Render a rock-steady full-frame obsidian canvas with a centered `object-contain` verified diagram.

    Used ONLY when a verified R2 medical diagram matches — smoothly fades (0.25s) in and out
    over the unbroken 2-host studio with ZERO split-screen host box, keeping captions cleanly
    in the solid bottom band and the LenxiQ watermark crisp at top-right.
    """
    fw, fh = _even(frame_size[0], 64), _even(frame_size[1], 64)
    canvas = Image.new("RGBA", (fw, fh), (10, 13, 19, 255))
    cd = ImageDraw.Draw(canvas, "RGBA")
    zones = safe_zones(fw, fh)
    cap_top = int(zones["captions"]["y"])
    # Subtle deep charcoal top-to-bottom studio gradient above the caption anchor strip
    for band in range(36):
        y0 = int(band * cap_top / 36)
        y1 = int((band + 1) * cap_top / 36) + 1
        t = band / 35.0
        r = int(11 + 4 * math.sin(t * math.pi))
        g = int(14 + 5 * math.sin(t * math.pi))
        b = int(20 + 7 * math.sin(t * math.pi))
        cd.rectangle((0, y0, fw, min(cap_top, y1)), fill=(r, g, b, 255))
    cd.rectangle((0, cap_top, fw, fh), fill=(9, 11, 16, 255))

    pw, ph = _even(panel_rect["w"], 64), _even(panel_rect["h"], 64)
    px, py = _even(panel_rect["x"], 0), _even(panel_rect["y"], 0)
    with tempfile.TemporaryDirectory(prefix="full-diag-") as dtmp:
        card_path = _render_glass_card_png(
            image_path,
            (pw, ph),
            Path(dtmp) / "diagram_card.png",
            caption_label=caption_label,
            theme=theme,
        )
        with Image.open(card_path) as cim:
            canvas.alpha_composite(cim.convert("RGBA"), (px, py))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    return output_path


def _escape_subtitles_path(path: Path) -> str:
    return path.as_posix().replace("\\", "\\\\").replace(":", r"\:").replace("'", r"\'")


def build_podcast_overlay_filtergraph(
    base_label: str,
    overlay_specs: Sequence[dict[str, Any]],
    wm_input_index: int,
    width: int,
    height: int,
    *,
    captions_ass: Path | None = None,
    lipsync_overlays: Sequence[dict[str, Any]] | None = None,
    idle_overlays: Sequence[dict[str, Any]] | None = None,
    desk_input_index: int | None = None,
) -> tuple[list[str], str]:
    """Build deterministic CFR-locked FFmpeg filtergraph compositing hosts, foreground desk, cards/diagrams, captions, and watermark.

    Every stream is locked to exact `fps=25,settb=AVTB,setpts=PTS-STARTPTS` with strictly even
    pixel coordinates/dimensions and ZERO `zoompan` jitter so master and review MP4s are 100%
    rock-steady with zero stripes, zero strobe spikes, and smooth 0.25s turn/card transitions.
    """
    from studio_watermark import watermark_overlay_filter

    steps: list[str] = []
    current = base_label

    # Pre-split any shared grayscale feather masks cleanly so NO filter input is reused illegally.
    mask_usage: dict[int, list[int]] = {}
    for lidx, lspec in enumerate(lipsync_overlays or []):
        m_idx = lspec.get("mask_input_index")
        if m_idx is not None:
            mask_usage.setdefault(int(m_idx), []).append(lidx)
    mask_label_for_clip: dict[int, str] = {}
    for m_idx, clip_indices in mask_usage.items():
        if len(clip_indices) == 1:
            lbl = f"[ls_mask_{clip_indices[0]}]"
            steps.append(f"[{m_idx}:v]settb=AVTB,setpts=PTS-STARTPTS,format=gray{lbl}")
            mask_label_for_clip[clip_indices[0]] = lbl
        else:
            split_labels = [f"[ls_mask_{ci}]" for ci in clip_indices]
            steps.append(
                f"[{m_idx}:v]settb=AVTB,setpts=PTS-STARTPTS,format=gray,split={len(clip_indices)}"
                + "".join(split_labels)
            )
            for ci, lbl in zip(clip_indices, split_labels):
                mask_label_for_clip[ci] = lbl

    # 0. Optional calm idle listener loops (used only when static portrait fallback is active).
    for iidx, ispec in enumerate(idle_overlays or []):
        in_idx = int(ispec["input_index"])
        rect = ispec["rect"]
        enable_expr = str(ispec.get("enable_expr") or "1")
        w, h = _even(rect["w"], 32), _even(rect["h"], 32)
        x, y = _even(rect["x"], 0), _even(rect["y"], 0)
        id_lbl = f"[idle_{iidx}]"
        id_out = f"[stage_idle_{iidx}]"
        steps.append(
            f"[{in_idx}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,scale={w}:{h}:flags=lanczos,setsar=1,format=yuv420p{id_lbl}"
        )
        steps.append(
            f"{current}{id_lbl}overlay=x={x}:y={y}:enable='{enable_expr}':eof_action=pass:shortest=0{id_out}"
        )
        current = id_out

    # 1. Active-speaker host slots BEFORE foreground desk & overlays, with smooth 0.25s alpha fades.
    for lidx, lspec in enumerate(lipsync_overlays or []):
        in_idx = int(lspec["input_index"])
        rect = lspec["rect"]
        start = max(0.0, float(lspec["start"]))
        end = max(start + 0.1, float(lspec["end"]))
        dur = max(0.1, end - start)
        fade = min(float(lspec.get("fade_sec", TURN_TRANSITION_FADE_SEC)), dur * 0.25)
        fade_in = 0.0 if start < 0.05 else fade
        fade_out_st = max(0.0, dur - fade)
        w, h = _even(rect["w"], 32), _even(rect["h"], 32)
        x, y = _even(rect["x"], 0), _even(rect["y"], 0)
        ls_lbl = f"[ls_{lidx}]"
        ls_out = f"[stage_ls_{lidx}]"
        fade_parts: list[str] = []
        if fade_in >= 0.02:
            fade_parts.append(f"fade=t=in:st=0:d={fade_in:.6f}:alpha=1")
        if fade >= 0.02:
            fade_parts.append(f"fade=t=out:st={fade_out_st:.6f}:d={fade:.6f}:alpha=1")
        fade_expr = ("," + ",".join(fade_parts)) if fade_parts else ""

        trim_expr = f"trim=start=0:end={dur:.6f},setpts=PTS-STARTPTS," if lspec.get("loop_source") else ""
        if lidx in mask_label_for_clip:
            ls_raw = f"[ls_raw_{lidx}]"
            ls_m = f"[ls_mscaled_{lidx}]"
            steps.append(
                f"[{in_idx}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,{trim_expr}"
                f"scale={w}:{h}:flags=lanczos,setsar=1,format=rgba{ls_raw}"
            )
            steps.append(f"{mask_label_for_clip[lidx]}scale={w}:{h}:flags=lanczos,format=gray{ls_m}")
            # Apply alphamerge & local alpha fades at PTS=0 BEFORE shifting to timeline start!
            steps.append(
                f"{ls_raw}{ls_m}alphamerge=eof_action=repeat{fade_expr},"
                f"setpts=PTS-STARTPTS+({start:.6f}/TB){ls_lbl}"
            )
            steps.append(
                f"{current}{ls_lbl}overlay=x={x}:y={y}:enable='between(t,{start:.6f},{end:.6f})':eof_action=pass:shortest=0:format=auto{ls_out}"
            )
            current = ls_out
        else:
            steps.append(
                f"[{in_idx}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,{trim_expr}"
                f"scale={w}:{h}:flags=lanczos,setsar=1,format=rgba{fade_expr},"
                f"setpts=PTS-STARTPTS+({start:.6f}/TB){ls_lbl}"
            )
            steps.append(
                f"{current}{ls_lbl}overlay=x={x}:y={y}:enable='between(t,{start:.6f},{end:.6f})':eof_action=pass:shortest=0:format=auto{ls_out}"
            )
            current = ls_out

    # 1b. Lock the continuous shared foreground studio desk + broadcast mics + laptops cleanly ON TOP
    # of all host layers so hands stay physically behind the desk and mics NEVER ghost on fades.
    if desk_input_index is not None:
        desk_lbl = "[fg_desk]"
        desk_out = "[stage_desk]"
        steps.append(
            f"[{int(desk_input_index)}:v]settb=AVTB,setpts=PTS-STARTPTS,scale={width}:{height}:flags=lanczos,format=rgba{desk_lbl}"
        )
        steps.append(f"{current}{desk_lbl}overlay=x=0:y=0:eof_action=repeat:format=auto{desk_out}")
        current = desk_out

    # 2. Rock-steady floating upper concept cards & smooth 0.25s full-frame verified medical diagrams.
    # ZERO `zoompan` anywhere — eliminates integer-pixel card shaking/strobing completely.
    for idx, spec in enumerate(overlay_specs):
        in_idx = int(spec["input_index"])
        rect = spec["rect"]
        start = max(0.0, float(spec["start"]))
        end = max(start + 0.2, float(spec["end"]))
        dur = max(0.2, end - start)
        fade = min(float(spec.get("fade_sec", DIAGRAM_FADE_SEC)), max(0.08, dur * 0.18))
        is_video = bool(spec.get("is_video"))
        w, h = _even(rect["w"], 32), _even(rect["h"], 32)
        x, y = _even(rect["x"], 0), _even(rect["y"], 0)
        lbl = f"[ov_{idx}]"
        out_lbl = f"[stage_{idx}]"

        if is_video:
            steps.append(
                f"[{in_idx}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,"
                f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={w}:{h},setsar=1,format=rgba,"
                f"fade=t=in:st=0:d={fade:.6f}:alpha=1,"
                f"fade=t=out:st={max(0.0, dur - fade):.6f}:d={fade:.6f}:alpha=1,"
                f"setpts=PTS-STARTPTS+({start:.6f}/TB){lbl}"
            )
        else:
            steps.append(
                f"[{in_idx}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,"
                f"scale={w}:{h}:flags=lanczos,setsar=1,format=rgba,"
                f"fade=t=in:st={start:.6f}:d={fade:.6f}:alpha=1,"
                f"fade=t=out:st={max(start, end - fade):.6f}:d={fade:.6f}:alpha=1{lbl}"
            )

        steps.append(
            f"{current}{lbl}overlay=x={x}:y={y}:enable='between(t,{start:.6f},{end:.6f})':eof_action=pass:shortest=0:format=auto{out_lbl}"
        )
        current = out_lbl

    if captions_ass and captions_ass.is_file():
        escaped = _escape_subtitles_path(captions_ass)
        steps.append(f"{current}subtitles='{escaped}'[subbed]")
        current = "[subbed]"

    wm_steps, wm_label = watermark_overlay_filter(current, wm_input_index, width, height, output_label="[wmout]")
    steps.extend(wm_steps)
    steps.append(f"{wm_label}fps={FPS},settb=AVTB,format=yuv420p[vfinal]")
    return steps, "[vfinal]"


def render_podcast_thumbnail(host_a: Path, host_b: Path, output: Path, *, title: str = "Podcast Studio", ratio: str = "16:9") -> Path:
    size = (1080, 1920) if ratio == "9:16" else (1280, 720)
    _plate(size, (_cutout(host_a), _cutout(host_b)), "wide", title, "warm_studio").save(output, format="JPEG", quality=92, optimize=True)
    return output


def _write_concat_video(
    plates: dict[str, Path],
    timeline: list[dict[str, Any]],
    output: Path,
    duration: float,
    size: tuple[int, int],
    *,
    cutaways: Sequence[dict[str, Any]] | None = None,
    hosts: tuple[Image.Image, Image.Image] | None = None,
    host_a_name: str = "Host A",
    host_b_name: str = "Host B",
    studio_theme: str = "warm_studio",
    captions_ass: Path | None = None,
    lipsync_plate_clips: Sequence[dict[str, Any]] | None = None,
    lipsync_pip_clips: dict[int, dict[str, Any]] | None = None,
    lipsync_idle_clips: Sequence[dict[str, Any]] | None = None,
    loop_plates: dict[str, Path] | None = None,
) -> None:
    from studio_watermark import resolve_watermark_asset

    width, height = size
    watermark = resolve_watermark_asset()
    fade_out_start = max(0.0, duration - 0.55)
    fade_chain = f"fade=t=in:st=0:d=0.4,fade=t=out:st={fade_out_start:.3f}:d=0.55" if duration >= 1.8 else "null"

    def _base_loop_key_for(item: dict[str, Any]) -> str:
        cam = str(item.get("camera") or "wide")
        # In unbroken 2-host wide studio, ALWAYS use the continuous calmed listening base `wide`
        # underneath active-speaker Ditto clips (zero camera-cut concat drift, zero hand snaps!).
        if cam == "wide" and loop_plates and "wide" in loop_plates:
            return "wide"
        return cam

    with tempfile.TemporaryDirectory(prefix="podcast-segments-") as tmp:
        tmp_dir = Path(tmp)
        loop_mode = bool(loop_plates)
        loop_keys: list[str] = []
        loop_input_index: dict[str, int] = {}
        if loop_mode:
            for item in timeline:
                key = _base_loop_key_for(item)
                if key in (loop_plates or {}) and key not in loop_keys:
                    loop_keys.append(key)
            if not loop_keys:
                loop_mode = False
        if loop_mode:
            ffmpeg_inputs = []
            for idx, key in enumerate(loop_keys):
                ffmpeg_inputs += ["-stream_loop", "-1", "-i", str(loop_plates[key])]
                loop_input_index[key] = idx
            next_input = len(loop_keys)
        else:
            concat = tmp_dir / "segments.txt"
            lines: list[str] = []
            for item in timeline:
                seconds = max(.1, float(item["end"]) - float(item["start"]))
                source = plates.get(str(item["camera"]), plates["wide"])
                lines += [f"file '{source.as_posix()}'", f"duration {seconds:.6f}"]
            lines.append(f"file '{plates['wide'].as_posix()}'")
            concat.write_text("\n".join(lines), encoding="utf-8")
            ffmpeg_inputs = ["-f", "concat", "-safe", "0", "-i", str(concat)]
            next_input = 1
        lipsync_overlays: list[dict[str, Any]] = []
        idle_overlays: list[dict[str, Any]] = []
        overlay_specs: list[dict[str, Any]] = []

        # Optional calm Ditto idle listener clips (used ONLY when falling back to static portraits).
        wide_ranges: list[str] = []
        for seg in timeline:
            if str(seg.get("camera") or "wide") != "wide":
                continue
            ws = max(0.0, float(seg.get("start", 0.0)))
            we = min(duration, float(seg.get("end", 0.0)))
            if we > ws + 0.05:
                wide_ranges.append(f"between(t,{ws:.4f},{we:.4f})")
        if wide_ranges and lipsync_idle_clips:
            wide_enable = "+".join(wide_ranges)
            for item in lipsync_idle_clips:
                clip_path = Path(str(item.get("clip_path") or ""))
                rect = item.get("rect")
                if not clip_path.is_file() or not isinstance(rect, dict):
                    continue
                ffmpeg_inputs += ["-stream_loop", "-1", "-i", str(clip_path)]
                idle_overlays.append({
                    "input_index": next_input,
                    "rect": rect,
                    "enable_expr": wide_enable,
                })
                next_input += 1

        # Register active-speaker Ditto clips with soft feathered perimeter mattes & 0.25s alpha fades.
        feather_mask_cache: dict[tuple[int, int], int] = {}
        for item in lipsync_plate_clips or []:
            clip_path = Path(str(item.get("clip_path") or ""))
            rect = item.get("rect")
            if not clip_path.is_file() or not isinstance(rect, dict):
                continue
            start = max(0.0, float(item.get("start", 0.0)))
            end = min(duration, float(item.get("end", start)))
            if end - start < 0.15:
                continue
            rw, rh = _even(rect["w"], 32), _even(rect["h"], 32)
            rx, ry = _even(rect["x"], 0), _even(rect["y"], 0)
            if item.get("loop_source"):
                ffmpeg_inputs += ["-stream_loop", "-1", "-i", str(clip_path)]
            else:
                ffmpeg_inputs += ["-i", str(clip_path)]
            ls_entry: dict[str, Any] = {
                "input_index": next_input,
                "rect": {"x": rx, "y": ry, "w": rw, "h": rh},
                "start": start,
                "end": end,
                "fade_sec": TURN_TRANSITION_FADE_SEC,
                "loop_source": bool(item.get("loop_source")),
            }
            next_input += 1
            if str(item.get("camera") or "wide") == "wide":
                dim_key = (rw, rh)
                if dim_key not in feather_mask_cache:
                    m_path = tmp_dir / f"host_feather_{rw}x{rh}.png"
                    _host_loop_feather_mask(rw, rh).save(m_path, format="PNG")
                    ffmpeg_inputs += ["-i", str(m_path)]
                    feather_mask_cache[dim_key] = next_input
                    next_input += 1
                ls_entry["mask_input_index"] = feather_mask_cache[dim_key]
            lipsync_overlays.append(ls_entry)

        # Register stationary foreground studio desk + mics ON TOP of wide host overlays so desk
        # hardware stays razor-sharp and never ghosts during 0.25s hand fades.
        desk_input_index: int | None = None
        all_wide = all(str(seg.get("camera") or "wide") == "wide" for seg in timeline)
        if all_wide and lipsync_overlays:
            desk_png = (loop_plates or {}).get("_desk_wide")
            if desk_png is None or not Path(desk_png).is_file():
                desk_png = tmp_dir / "desk_wide.png"
                _desk_strip_image(size, studio_theme, camera="wide").save(desk_png, format="PNG")
            ffmpeg_inputs += ["-i", str(desk_png)]
            desk_input_index = next_input
            next_input += 1

        # Register floating upper editorial concept cards & smooth 0.25s full-frame verified diagrams.
        for idx, cut in enumerate(cutaways or []):
            is_concept = str(cut.get("source") or "") == "concept_card"
            local_raw = cut.get("local_path")
            if not local_raw and not is_concept:
                continue
            src_path = Path(str(local_raw)) if local_raw else Path("")
            if not is_concept and not src_path.is_file():
                continue
            start = max(0.0, float(cut.get("start", 0.0)))
            end = min(duration, float(cut.get("end", start)))
            if end - start < 0.35:
                continue

            # Concept cards ALWAYS use upper-center floating `popup_callout` (NEVER split-screen).
            mode = "popup_callout" if is_concept else str(cut.get("display_mode") or "showcase_panel")
            speaker = "host_b" if cut.get("speaker") == "host_b" else "host_a"
            geom = broadcast_layout_geometry(width, height, mode, speaker)
            panel = geom["panel"]
            is_video = (not is_concept) and src_path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v", ".mkv"}

            if is_concept:
                card_png = tmp_dir / f"concept_{idx:03d}.png"
                _render_concept_card_png(cut, (panel["w"], panel["h"]), card_png, theme=studio_theme)
                ffmpeg_inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(card_png)]
                panel_input_idx = next_input
                next_input += 1
                overlay_rect = panel
            elif is_video:
                ffmpeg_inputs += ["-stream_loop", "-1", "-i", str(src_path)]
                panel_input_idx = next_input
                next_input += 1
                overlay_rect = panel
            elif geom.get("full_canvas_diagram"):
                # Verified R2 medical diagram: full-frame obsidian canvas with centered `object-contain`
                # diagram (zero split-screen host box), fading smoothly in/out over 0.25s.
                diag_png = tmp_dir / f"diagram_{idx:03d}.png"
                _render_full_diagram_png(
                    src_path,
                    (width, height),
                    panel,
                    diag_png,
                    caption_label=str(cut.get("caption_label") or cut.get("title") or ""),
                    theme=studio_theme,
                )
                ffmpeg_inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(diag_png)]
                panel_input_idx = next_input
                next_input += 1
                overlay_rect = {"x": 0, "y": 0, "w": width, "h": height}
            else:
                card_png = tmp_dir / f"card_{idx:03d}.png"
                _render_glass_card_png(
                    src_path,
                    (panel["w"], panel["h"]),
                    card_png,
                    caption_label=str(cut.get("caption_label") or cut.get("title") or ""),
                    theme=studio_theme,
                )
                ffmpeg_inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(card_png)]
                panel_input_idx = next_input
                next_input += 1
                overlay_rect = panel

            overlay_specs.append({
                "input_index": panel_input_idx,
                "rect": overlay_rect,
                "start": start,
                "end": end,
                "is_video": is_video,
                "fade_sec": DIAGRAM_FADE_SEC,
            })

        # Watermark is always the final input so it overlays cleanly on top of everything.
        wm_input_index = next_input
        ffmpeg_inputs += ["-i", str(watermark)]

        overlay_steps, final_label = build_podcast_overlay_filtergraph(
            "[base]",
            overlay_specs,
            wm_input_index,
            width,
            height,
            captions_ass=captions_ass,
            lipsync_overlays=lipsync_overlays,
            idle_overlays=idle_overlays,
            desk_input_index=desk_input_index,
        )
        # Single unbroken CFR 25fps studio base (NO multi-segment trim/concat drift!).
        if loop_mode and len(timeline) == 1:
            only_key = _base_loop_key_for(timeline[0])
            base_steps = [
                f"[{loop_input_index[only_key]}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,"
                f"scale={width}:{height}:flags=lanczos,setsar=1,{fade_chain},format=yuv420p[base]"
            ]
        elif loop_mode:
            # Explicit split if any loop input is referenced by >1 timeline segment
            seg_counts: dict[int, int] = {}
            for item in timeline:
                k = loop_input_index[_base_loop_key_for(item)]
                seg_counts[k] = seg_counts.get(k, 0) + 1
            split_steps: list[str] = []
            split_queues: dict[int, list[str]] = {}
            for k, cnt in seg_counts.items():
                if cnt == 1:
                    split_queues[k] = [f"[{k}:v]"]
                else:
                    lbls = [f"[lsrc_{k}_{i}]" for i in range(cnt)]
                    split_steps.append(f"[{k}:v]split={cnt}" + "".join(lbls))
                    split_queues[k] = lbls
            seg_steps: list[str] = [*split_steps]
            seg_labels: list[str] = []
            for seg_idx, item in enumerate(timeline):
                seg_dur = max(.1, float(item["end"]) - float(item["start"]))
                k = loop_input_index[_base_loop_key_for(item)]
                src_lbl = split_queues[k].pop(0)
                seg_steps.append(
                    f"{src_lbl}fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,trim=start=0:end={seg_dur:.6f},setpts=PTS-STARTPTS[fseg{seg_idx}]"
                )
                seg_labels.append(f"[fseg{seg_idx}]")
            if len(seg_labels) == 1:
                seg_steps.append("[fseg0]null[basecat]")
            else:
                seg_steps.append("".join(seg_labels) + f"concat=n={len(seg_labels)}:v=1:a=0[basecat]")
            base_steps = [*seg_steps, f"[basecat]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,scale={width}:{height}:flags=lanczos,setsar=1,{fade_chain},format=yuv420p[base]"]
        else:
            base_steps = [f"[0:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,scale={width}:{height}:flags=lanczos,setsar=1,{fade_chain},format=yuv420p[base]"]
        filter_complex = ";".join([*base_steps, *overlay_steps])

        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                *ffmpeg_inputs,
                "-filter_complex", filter_complex,
                "-map", final_label,
                "-t", f"{duration:.6f}", "-r", str(FPS), "-fps_mode", "cfr",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-threads", "0", "-pix_fmt", "yuv420p",
                "-bf", "0", "-g", str(FPS * 2), "-keyint_min", str(FPS * 2), "-sc_threshold", "0",
                "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
                str(output),
            ],
            check=True,
            timeout=max(180, round(duration * 10)),
        )


def _prepare_podcast_lipsync_clips(
    *,
    video_id: str,
    turns_timeline: dict[str, Any],
    director: list[dict[str, Any]],
    cutaways: Sequence[dict[str, Any]] | None,
    plates: dict[str, Path],
    hosts: tuple[Image.Image, Image.Image],
    size: tuple[int, int],
    work_dir: Path,
    host_a_name: str,
    host_b_name: str,
    studio_theme: str,
    db: Any = None,
    cache_dir: Path | None = None,
    lipsync_runner: Callable[..., dict[str, Any]] | None = None,
    host_loops: dict[str, dict[str, Path]] | None = None,
    loop_plates: dict[str, Path] | None = None,
    speaker_count: int = 2,
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Select active on-camera speaking windows, crop single-host regions, run Ditto (MuseTalk fallback), and map back."""
    from studio_lipsync import (
        DEFAULT_LIPSYNC_FPS,
        generate_ambient_idle_wav,
        lipsync_turn_windows,
        select_podcast_lipsync_windows,
        slice_audio_window,
    )

    selected, skipped = select_podcast_lipsync_windows(turns_timeline, director, cutaways)
    meta: dict[str, Any] = {
        "engine": "ditto",
        "selected_windows": len(selected),
        "skipped_windows": len(skipped),
        "rendered": 0,
        "idle_rendered": 0,
        "cache_hits": 0,
        "fallback_count": 0,
        "total_gpu_seconds": 0.0,
        "total_cost_usd": 0.0,
        "warnings": [],
    }
    if not selected:
        return [], {}, [], meta

    width, height = size
    ls_dir = work_dir / "lipsync"
    ls_dir.mkdir(parents=True, exist_ok=True)
    crop_cache: dict[tuple[str, str], tuple[Path, dict[str, int]]] = {}
    pip_crop_cache: dict[str, Path] = {}
    loop_frame_cache: dict[str, Path] = {}
    runner_windows: list[dict[str, Any]] = []
    window_lookup: dict[str, dict[str, Any]] = {}

    # --- Moving-video MuseTalk sources -------------------------------------------------
    # A still PNG crop freezes the speaker's head/body: Modal repeats the single
    # frame and animates only the lower face. Prefer a cropped clip from the
    # composited loop plate (exact rect geometry), then the raw speaking loop,
    # and only as a last resort the static PNG crop.
    def _loop_plate_for(camera: str, speaker: str, body_kind: str = "speaking") -> Path | None:
        if not loop_plates:
            return None
        if camera == "wide":
            if body_kind == "listening" and "wide" in loop_plates:
                return loop_plates["wide"]
            if f"wide_{speaker}" in loop_plates:
                return loop_plates[f"wide_{speaker}"]
        found = loop_plates.get(camera)
        return found if found and Path(found).is_file() else None

    def _even_px(value: float) -> int:
        return max(2, int(round(value)) // 2 * 2)

    def _probe_dims(path: Path) -> tuple[int, int]:
        import json as _json
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(path)],
            text=True, timeout=60, stdin=subprocess.DEVNULL,
        )
        stream = _json.loads(out)["streams"][0]
        return int(stream["width"]), int(stream["height"])

    def _encode_crop(source: Path, vf: str, out: Path) -> Path:
        dur = 12.0
        try:
            dur = max(2.0, min(14.0, _probe_seconds(source)))
        except Exception:
            dur = 12.0
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(source), "-vf", vf,
             "-t", f"{dur:.3f}", "-r", str(DEFAULT_LIPSYNC_FPS), "-fps_mode", "cfr",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-threads", "0",
             "-pix_fmt", "yuv420p", "-bf", "0", "-g", str(DEFAULT_LIPSYNC_FPS * 2),
             "-keyint_min", str(DEFAULT_LIPSYNC_FPS * 2), "-sc_threshold", "0", "-an", str(out)],
            check=True, timeout=300, stdin=subprocess.DEVNULL,
        )
        return out

    video_crop_cache: dict[tuple[str, str, str], Path | None] = {}
    pip_video_cache: dict[str, Path | None] = {}

    def _plate_video_crop(camera: str, speaker: str, rect: dict[str, int], *, body_kind: str = "speaking") -> Path | None:
        key = (camera, speaker, body_kind)
        if key in video_crop_cache:
            return video_crop_cache[key]
        result: Path | None = None
        plate_video = _loop_plate_for(camera, speaker, body_kind=body_kind)
        if plate_video is not None:
            try:
                rw, rh = _even_px(rect["w"]), _even_px(rect["h"])
                rx, ry = _even_px(rect["x"]) if rect["x"] > 0 else 0, _even_px(rect["y"]) if rect["y"] > 0 else 0
                out = ls_dir / f"vcrop_{plate_video.stem}_{body_kind}_{rx}_{ry}_{rw}x{rh}.mp4"
                result = _encode_crop(
                    plate_video,
                    f"crop={rw}:{rh}:{rx}:{ry},fps={DEFAULT_LIPSYNC_FPS},settb=AVTB,setpts=PTS-STARTPTS,setsar=1,format=yuv420p",
                    out,
                )
            except Exception as crop_err:
                print(f"[podcast:lipsync] loop-plate video crop unavailable for {camera}/{speaker}/{body_kind} ({crop_err}); trying host loop.", flush=True)
                result = None
        if result is None:
            loop_src = (host_loops or {}).get(speaker, {}).get(body_kind) or (host_loops or {}).get(speaker, {}).get("speaking")
            if loop_src is not None and Path(loop_src).is_file():
                try:
                    fw, fh = _probe_dims(Path(loop_src))
                    fx0 = _even_px(rect["x"] / max(1, width) * fw)
                    fy0 = _even_px(rect["y"] / max(1, height) * fh)
                    cw = _even_px(min(fw - fx0, rect["w"] / max(1, width) * fw))
                    ch = _even_px(min(fh - fy0, rect["h"] / max(1, height) * fh))
                    out = ls_dir / f"vloop_{Path(loop_src).stem}_{fx0}_{fy0}_{cw}x{ch}.mp4"
                    result = _encode_crop(
                        Path(loop_src),
                        f"crop={cw}:{ch}:{fx0}:{fy0},fps={DEFAULT_LIPSYNC_FPS},settb=AVTB,setpts=PTS-STARTPTS,setsar=1,format=yuv420p",
                        out,
                    )
                except Exception as loop_err:
                    print(f"[podcast:lipsync] host-loop video crop unavailable for {speaker} ({loop_err}); using static crop.", flush=True)
                    result = None
        video_crop_cache[key] = result
        return result

    def _pip_video_crop(speaker: str, pip_rect: dict[str, int]) -> Path | None:
        if speaker in pip_video_cache:
            return pip_video_cache[speaker]
        result: Path | None = None
        med_plate = _loop_plate_for(f"{speaker}_med", speaker)
        if med_plate is not None:
            try:
                pw, ph = _even_px(pip_rect["w"]), _even_px(pip_rect["h"])
                out = ls_dir / f"pipvid_{speaker}_{pw}x{ph}.mp4"
                result = _encode_crop(
                    med_plate,
                    f"scale={pw}:{ph}:force_original_aspect_ratio=increase:flags=lanczos,crop={pw}:{ph},fps={FPS},setsar=1,format=yuv420p",
                    out,
                )
            except Exception as pip_err:
                print(f"[podcast:lipsync] PiP video crop unavailable for {speaker} ({pip_err}); using static PiP.", flush=True)
                result = None
        pip_video_cache[speaker] = result
        return result

    print(f"[podcast:lipsync] prep: {len(selected)} window(s) selected, {len(skipped)} skipped", flush=True)
    for win in selected:
        wid = str(win["window_id"])
        speaker = "host_b" if win["speaker"] == "host_b" else "host_a"
        host_img = hosts[0] if speaker == "host_a" else hosts[1]
        audio_slice = ls_dir / f"{wid}.wav"
        try:
            slice_audio_window(
                Path(str(win["audio_file"])),
                audio_slice,
                offset_sec=float(win.get("audio_offset_sec", 0.0)),
                duration_sec=float(win["duration_sec"]),
            )
        except Exception as err:
            meta["warnings"].append(f"Audio slice failed for {wid}: {err}")
            continue
        print(f"[podcast:lipsync] prep window {wid} camera={win.get('camera')} placement={win.get('placement')} slice_ok", flush=True)

        if win.get("placement") == "detail_pip":
            geom = broadcast_layout_geometry(width, height, "detail_pip", speaker)
            pip_rect = geom.get("pip")
            if not pip_rect:
                continue
            pip_video = _pip_video_crop(speaker, pip_rect)
            if pip_video is not None:
                runner_windows.append({
                    "window_id": wid,
                    "source_path": pip_video,
                    "source_kind": "video",
                    "audio_path": audio_slice,
                    "duration_sec": float(win["duration_sec"]),
                })
            else:
                if speaker not in pip_crop_cache:
                    pip_png = ls_dir / f"pip_src_{speaker}.png"
                    _render_host_pip_png(
                        host_img,
                        (pip_rect["w"], pip_rect["h"]),
                        pip_png,
                        speaker_name=host_a_name if speaker == "host_a" else host_b_name,
                        theme=studio_theme,
                    )
                    pip_crop_cache[speaker] = pip_png
                runner_windows.append({
                    "window_id": wid,
                    "source_path": pip_crop_cache[speaker],
                    "source_kind": "image",
                    "audio_path": audio_slice,
                    "duration_sec": float(win["duration_sec"]),
                })
            window_lookup[wid] = {**win, "rect": pip_rect}
        else:
            camera = str(win.get("camera") or f"{speaker}_med")
            plate_path = plates.get(camera) or plates.get("wide")
            # Match exact pixel geometry of loop plates (720p 1280x704 loops) when active!
            slot_host_size = host_img.size
            if loop_plates:
                spk_loop = (host_loops or {}).get(speaker, {}).get("speaking")
                if spk_loop is not None and Path(spk_loop).is_file():
                    slot_host_size = _probe_video_dims(Path(spk_loop), default=(1280, 704))
            rect = host_slot_rect(size, slot_host_size, camera, speaker)
            if rect is None:
                continue
            # Short turns / backchannels (< 2.5s) stay on the calm `listening` body posture
            # while Ditto drives crisp lip-sync + gentle head poise (zero abrupt hand-snaps!).
            win_dur = float(win["duration_sec"])
            body_kind = "listening" if win_dur < SHORT_TURN_LISTENING_THRESHOLD_SEC else "speaking"
            video_crop = _plate_video_crop(camera, speaker, rect, body_kind=body_kind)
            if video_crop is not None:
                runner_windows.append({
                    "window_id": wid,
                    "source_path": video_crop,
                    "source_kind": "video",
                    "audio_path": audio_slice,
                    "duration_sec": win_dur,
                })
                window_lookup[wid] = {**win, "rect": rect, "body_kind": body_kind}
                continue
            if not plate_path or not plate_path.is_file():
                continue
            cache_pair = (camera, speaker)
            if cache_pair not in crop_cache:
                crop_png = ls_dir / f"crop_{camera}_{speaker}.png"
                if width > height and camera in {"host_a_ots_left", "host_b_ots_right"}:
                    # Send clean borderless zoomed-in medium close-up portrait crop to Ditto so the
                    # rounded 2px Keynote bezel stays razor-sharp & stationary when composited back.
                    _render_presentation_speaker_crop(
                        host_img,
                        (rect["w"], rect["h"]),
                        side="left" if speaker == "host_a" else "right",
                        theme=studio_theme,
                    ).save(crop_png, format="PNG")
                else:
                    # Static fallback only: prefer a frame from the permanent speaking-base
                    # loop (lit, grounded, face-stable); fall back to the static plate crop.
                    loop_speaking = (host_loops or {}).get(speaker, {}).get("speaking")
                    loop_cropped = False
                    if loop_speaking is not None and Path(loop_speaking).is_file():
                        try:
                            if speaker not in loop_frame_cache:
                                frame_png = ls_dir / f"loopframe_{speaker}.png"
                                subprocess.run(
                                    ["ffmpeg", "-y", "-v", "error", "-ss", "1.0", "-i", str(loop_speaking),
                                     "-frames:v", "1", str(frame_png)],
                                    check=True, timeout=120,
                                )
                                loop_frame_cache[speaker] = frame_png
                            frame_path = loop_frame_cache[speaker]
                            if frame_path.is_file():
                                with Image.open(frame_path) as frame_im:
                                    fw, fh = frame_im.size
                                    fx0 = max(0, int(rect["x"] / max(1, width) * fw))
                                    fy0 = max(0, int(rect["y"] / max(1, height) * fh))
                                    fx1 = min(fw, int((rect["x"] + rect["w"]) / max(1, width) * fw))
                                    fy1 = min(fh, int((rect["y"] + rect["h"]) / max(1, height) * fh))
                                    if fx1 - fx0 >= 48 and fy1 - fy0 >= 48:
                                        frame_im.crop((fx0, fy0, fx1, fy1)).save(crop_png, format="PNG")
                                        loop_cropped = True
                        except Exception as loop_err:
                            print(f"[podcast:lipsync] speaking-loop frame unavailable for {speaker} ({loop_err}); using plate crop.", flush=True)
                            loop_cropped = False
                    if not loop_cropped:
                        with Image.open(plate_path) as plate_im:
                            cropped = plate_im.crop((rect["x"], rect["y"], rect["x"] + rect["w"], rect["y"] + rect["h"]))
                            cropped.save(crop_png, format="PNG")
                crop_cache[cache_pair] = (crop_png, rect)
            crop_png, rect = crop_cache[cache_pair]
            runner_windows.append({
                "window_id": wid,
                "source_path": crop_png,
                "source_kind": "image",
                "audio_path": audio_slice,
                "duration_sec": float(win["duration_sec"]),
            })
            window_lookup[wid] = {**win, "rect": rect}

    # Add reusable 6-second calm Ditto idle listener clips for both hosts on 'wide' shots
    # so the listening co-host breathes & blinks naturally instead of looking frozen.
    idle_lookup: dict[str, dict[str, Any]] = {}
    has_wide_shots = any(str(seg.get("camera") or "wide") == "wide" for seg in director)
    if lipsync_runner is None and loop_plates is None and speaker_count == 2 and has_wide_shots and plates.get("wide") and Path(plates["wide"]).is_file():
        idle_wav = generate_ambient_idle_wav(ls_dir / "idle_ambient_6s.wav", duration_sec=6.0)
        for spk_idx, spk in enumerate(("host_a", "host_b")):
            idle_rect = host_slot_rect(size, hosts[spk_idx].size, "wide", spk)
            if idle_rect is None:
                continue
            cache_pair = ("wide", spk)
            if cache_pair not in crop_cache:
                crop_png = ls_dir / f"crop_wide_{spk}.png"
                with Image.open(plates["wide"]) as plate_im:
                    plate_im.crop((idle_rect["x"], idle_rect["y"], idle_rect["x"] + idle_rect["w"], idle_rect["y"] + idle_rect["h"])).save(crop_png, format="PNG")
                crop_cache[cache_pair] = (crop_png, idle_rect)
            idle_crop_png, idle_rect = crop_cache[cache_pair]
            idle_wid = f"idle_wide_{spk}"
            runner_windows.append({
                "window_id": idle_wid,
                "source_path": idle_crop_png,
                "source_kind": "image",
                "audio_path": idle_wav,
                "duration_sec": 6.0,
                "motion_preset": "idle",
            })
            idle_lookup[idle_wid] = {"speaker": spk, "rect": idle_rect}

    print(f"[podcast:lipsync] prep done: {len(runner_windows)} runner window(s) (incl. {len(idle_lookup)} calm idle clips), calling Ditto runner", flush=True)
    if not runner_windows:
        return [], {}, [], meta

    if lipsync_runner is not None:
        report = lipsync_runner(
            video_id,
            runner_windows,
            work_dir=ls_dir,
            cache_dir=cache_dir,
            fps=DEFAULT_LIPSYNC_FPS,
            db=db,
        )
    else:
        report = lipsync_turn_windows(
            video_id,
            runner_windows,
            work_dir=ls_dir,
            cache_dir=cache_dir,
            fps=DEFAULT_LIPSYNC_FPS,
            engine="ditto",
            fallback_engine="musetalk",
            db=db,
        )
    meta.update({
        "engine": str(report.get("engine") or "ditto"),
        "rendered": int(report.get("rendered", 0)),
        "cache_hits": int(report.get("cache_hits", 0)),
        "fallback_count": int(report.get("fallback_count", 0)),
        "budget_cap_reached": bool(report.get("budget_cap_reached", False)),
        "total_gpu_seconds": float(report.get("total_gpu_seconds", 0.0)),
        "total_cost_usd": float(report.get("total_cost_usd", 0.0)),
        "warnings": [*meta["warnings"], *(report.get("warnings") or [])],
    })
    for warn in meta["warnings"]:
        print(f"[podcast:lipsync] {warn}", flush=True)

    plate_clips: list[dict[str, Any]] = []
    pip_clips: dict[int, dict[str, Any]] = {}
    idle_clips: list[dict[str, Any]] = []
    returned_clips = report.get("clips") or {}
    for wid, clip_path in returned_clips.items():
        if not Path(str(clip_path)).is_file():
            continue
        if wid in idle_lookup:
            idle_clips.append({
                "speaker": idle_lookup[wid]["speaker"],
                "clip_path": Path(str(clip_path)),
                "rect": idle_lookup[wid]["rect"],
            })
            continue
        info = window_lookup.get(wid)
        if not info:
            continue
        if info.get("placement") == "detail_pip" and info.get("cutaway_index") is not None:
            pip_clips[int(info["cutaway_index"])] = {
                "clip_path": Path(str(clip_path)),
                "start": float(info["start"]),
                "end": float(info["end"]),
            }
        else:
            plate_clips.append({
                "clip_path": Path(str(clip_path)),
                "rect": info["rect"],
                "camera": str(info.get("camera") or ""),
                "start": float(info["start"]),
                "end": float(info["end"]),
            })
    meta["idle_rendered"] = len(idle_clips)
    return plate_clips, pip_clips, idle_clips, meta


def render_podcast_studio(
    audio: Path,
    output: Path,
    *,
    male_source: Path,
    female_source: Path,
    ratio: str = "16:9",
    cutaways: list[dict] | None = None,
    turns_timeline: dict[str, Any] | None = None,
    captions_ass: Path | None = None,
    title: str = "Podcast Studio",
    avatar_provider: PodcastAvatarProvider | None = None,
    studio_theme: str = "warm_studio",
    speaker_count: int = 2,
    speaker_overrides: Sequence[dict[str, Any]] | None = None,
    speaker_layout: str = "dynamic_studio",
    host_a_name: str = "Host A",
    host_b_name: str = "Host B",
    show_title_card: bool = False,
    listener_reactions: bool = True,
    show_waveform: bool = False,
    audio_mastering: bool = True,
    studio_grade: bool = True,
    lipsync_enabled: bool = False,
    lipsync_video_id: str | None = None,
    lipsync_db: Any = None,
    lipsync_cache_dir: Path | None = None,
    lipsync_runner: Callable[..., dict[str, Any]] | None = None,
    lipsync_status_callback: Callable[[str], None] | None = None,
    host_loops: dict[str, dict[str, Path]] | None = None,
    **_: Any,
) -> Path:
    portrait = ratio == "9:16"
    size = (1080, 1920) if portrait else (1920, 1080)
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
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "0", "-c:a", "copy", "-movflags", "+faststart", str(output)],
            check=True, timeout=max(180, round(_probe_seconds(audio) * 8)),
        )
        raw_ext.unlink(missing_ok=True)
        return output

    duration = _probe_seconds(audio)
    if turns_timeline and turns_timeline.get("turns"):
        director = direct_cameras_from_turns(
            turns_timeline,
            duration=duration,
            ratio=ratio,
            speaker_count=speaker_count,
            listener_reactions=listener_reactions,
            speaker_layout=speaker_layout,
            cutaways=cutaways,
        )
    else:
        frames = max(1, round(duration * FPS))
        voiced, energy, pitch = _audio_windows(audio, frames)
        speakers = _speaker_windows_from_voiced(voiced, pitch, 1 if speaker_count == 1 else 2)
        director = direct_cameras(
            voiced, energy, speakers, duration=duration, speaker_count=speaker_count,
            manual_overrides=speaker_overrides, listener_reactions=listener_reactions, speaker_layout=speaker_layout,
        )

    plate_cameras = (
        "wide",
        "host_a_med",
        "host_a_tight",
        "host_b_med",
        "host_b_tight",
        "cutaway",
        "host_a_ots_left",
        "host_b_ots_right",
        "host_a_lower",
        "host_b_lower",
    )

    _stage_t0 = time.monotonic()
    _stage_marks: dict[str, float] = {}

    def _stage(mark: str) -> None:
        now = time.monotonic()
        _stage_marks[mark] = now - _stage_t0
        print(f"[podcast:timing] stage={mark} elapsed={now - _stage_t0:.1f}s", flush=True)

    with tempfile.TemporaryDirectory(prefix="podcast-studio-") as tmp:
        root = Path(tmp)
        hosts = (_cutout(male_source), _cutout(female_source))
        # Never allow bottom title/waveform/progress-line chrome to collide with captions.
        effective_title_card = bool(show_title_card) and not bool(captions_ass and Path(captions_ass).is_file())
        effective_waveform = bool(show_waveform) and effective_title_card

        plates: dict[str, Path] = {}
        for camera in plate_cameras:
            path = root / f"{camera}.png"
            _plate(
                size,
                hosts,
                camera,
                title,
                studio_theme,
                effective_waveform,
                host_a_name=host_a_name,
                host_b_name=host_b_name,
                show_title_card=effective_title_card,
            ).save(path, format="PNG")
            plates[camera] = path
        _stage("plates")

        # Permanent R2 720p host loops (when present) are slowed cleanly to executive tempo
        # (0.52x speaking, 0.42x listening at strict CFR 25fps) before compositing the unified
        # dark studio base plates; any failure falls back cleanly to static portraits.
        effective_host_loops: dict[str, dict[str, Path]] | None = None
        loop_plates: dict[str, Path] | None = None
        if host_loops:
            try:
                effective_host_loops = _prepare_calmed_host_loops(
                    host_loops,
                    root,
                    speaking_tempo=SPEAKING_BODY_TEMPO,
                    listening_tempo=LISTENING_BODY_TEMPO,
                ) or host_loops
                needed: set[str] = set()
                for item in director:
                    cam = str(item.get("camera") or "wide")
                    needed.add(cam)
                    if cam == "wide":
                        needed.update({"wide", "wide_host_a", "wide_host_b"})
                loop_plates = _build_loop_plate_videos(
                    size, hosts, effective_host_loops, sorted(needed), root,
                    title=title, studio_theme=studio_theme,
                ) or None
                if loop_plates:
                    plate_names = sorted(k for k in loop_plates if not k.startswith("_"))
                    print(
                        f"[podcast:loops] using {len(plate_names)} calmed CFR {FPS}fps host-loop plate(s) "
                        f"(speaking={SPEAKING_BODY_TEMPO:.2f}x listening={LISTENING_BODY_TEMPO:.2f}x): {plate_names}",
                        flush=True,
                    )
            except Exception as loop_err:
                print(f"[podcast:loops] unavailable ({loop_err}); falling back to static plates.", flush=True)
                effective_host_loops = host_loops
                loop_plates = None
        _stage("loop_plates")

        lipsync_plate_clips: list[dict[str, Any]] = []
        lipsync_pip_clips: dict[int, dict[str, Any]] = {}
        lipsync_idle_clips: list[dict[str, Any]] = []
        if lipsync_enabled and turns_timeline and turns_timeline.get("turns"):
            try:
                lipsync_plate_clips, lipsync_pip_clips, lipsync_idle_clips, ls_meta = _prepare_podcast_lipsync_clips(
                    video_id=str(lipsync_video_id or output.stem or "podcast"),
                    turns_timeline=turns_timeline,
                    director=director,
                    cutaways=cutaways,
                    plates=plates,
                    hosts=hosts,
                    size=size,
                    work_dir=root,
                    host_a_name=host_a_name,
                    host_b_name=host_b_name,
                    studio_theme=studio_theme,
                    db=lipsync_db,
                    cache_dir=lipsync_cache_dir,
                    lipsync_runner=lipsync_runner,
                    host_loops=effective_host_loops,
                    loop_plates=loop_plates,
                    speaker_count=speaker_count,
                )
                eng_name = "Ditto TalkingHead" if ls_meta.get("engine") == "ditto" else "MuseTalk v1.5"
                print(
                    f"[podcast:lipsync] engine={ls_meta.get('engine')} selected={ls_meta['selected_windows']} "
                    f"skipped={ls_meta['skipped_windows']} rendered={ls_meta['rendered']} "
                    f"idle_listeners={ls_meta.get('idle_rendered', 0)} cached={ls_meta['cache_hits']} "
                    f"fallback={ls_meta['fallback_count']} gpu_s={ls_meta['total_gpu_seconds']:.2f} "
                    f"cost=${ls_meta['total_cost_usd']:.4f}",
                    flush=True,
                )
                if lipsync_status_callback is not None:
                    first_warning = str((ls_meta.get("warnings") or [""])[0])[:180]
                    if int(ls_meta.get("rendered", 0)) == 0 and int(ls_meta.get("fallback_count", 0)) > 0:
                        status_msg = (
                            f"{eng_name} lip-sync did not apply: {ls_meta['fallback_count']} turn(s) fell back to studio visuals "
                            f"(cost $0.00). {first_warning}".strip()
                        )
                    else:
                        status_msg = (
                            f"{eng_name} applied to {ls_meta['rendered']} clip(s) "
                            f"(${ls_meta['total_cost_usd']:.4f})."
                        )
                    try:
                        lipsync_status_callback(status_msg)
                    except Exception:
                        pass
            except Exception as ls_err:
                print(f"[podcast:lipsync] non-fatal lip-sync error ({ls_err}); falling back to Phase 2 studio visuals.", flush=True)
                if lipsync_status_callback is not None:
                    try:
                        lipsync_status_callback(f"Lip-sync unavailable ({str(ls_err)[:160]}); using studio visuals.")
                    except Exception:
                        pass

        _stage("lipsync")
        # If lip-sync is off or any >=2.5s speaking turn fell back, overlay the calmed 0.52x
        # speaking host slot with smooth 0.25s alpha fades while keeping <2.5s backchannels
        # calmly on the continuous listening base (zero abrupt hand snaps even in $0 mode).
        if loop_plates and turns_timeline and turns_timeline.get("turns") and speaker_count == 2 and speaker_layout != "solo_host":
            covered_ranges = [(float(c["start"]), float(c["end"])) for c in lipsync_plate_clips]
            fallback_crop_cache: dict[str, tuple[Path, dict[str, int]]] = {}
            fb_dir = root / "fallback_speaking_crops"
            for turn in turns_timeline.get("turns") or []:
                ts = max(0.0, float(turn.get("start_sec", 0.0)))
                te = min(duration, float(turn.get("end_sec", ts)))
                if te - ts < SHORT_TURN_LISTENING_THRESHOLD_SEC:
                    continue
                if any(min(te, ce) - max(ts, cs) >= 0.4 for cs, ce in covered_ranges):
                    continue
                spk = "host_b" if turn.get("speaker") == "host_b" else "host_a"
                spk_plate = loop_plates.get(f"wide_{spk}")
                if spk_plate is None or not Path(spk_plate).is_file():
                    continue
                if spk not in fallback_crop_cache:
                    spk_loop = (effective_host_loops or {}).get(spk, {}).get("speaking")
                    slot_dims = _probe_video_dims(Path(spk_loop), default=(1280, 704)) if (spk_loop and Path(spk_loop).is_file()) else (1280, 704)
                    rect = host_slot_rect(size, slot_dims, "wide", spk)
                    if rect is None:
                        continue
                    fb_dir.mkdir(parents=True, exist_ok=True)
                    rw, rh = _even(rect["w"], 32), _even(rect["h"], 32)
                    rx, ry = _even(rect["x"], 0), _even(rect["y"], 0)
                    crop_out = fb_dir / f"fb_{spk}.mp4"
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", str(spk_plate),
                            "-vf", f"crop={rw}:{rh}:{rx}:{ry},fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,setsar=1,format=yuv420p",
                            "-t", f"{min(16.0, max(6.0, _probe_seconds(Path(spk_plate)))):.3f}",
                            "-r", str(FPS), "-fps_mode", "cfr",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-threads", "0",
                            "-pix_fmt", "yuv420p", "-bf", "0", "-g", str(FPS * 2), "-keyint_min", str(FPS * 2),
                            "-sc_threshold", "0", "-an", str(crop_out),
                        ],
                        check=True, timeout=180, stdin=subprocess.DEVNULL,
                    )
                    fallback_crop_cache[spk] = (crop_out, {"x": rx, "y": ry, "w": rw, "h": rh})
                if spk in fallback_crop_cache:
                    fb_path, fb_rect = fallback_crop_cache[spk]
                    lipsync_plate_clips.append({
                        "clip_path": fb_path,
                        "rect": fb_rect,
                        "camera": "wide",
                        "start": ts,
                        "end": te,
                        "loop_source": True,
                    })

        picture = root / "picture.mp4"
        _write_concat_video(
            plates,
            director,
            picture,
            duration,
            size,
            cutaways=cutaways,
            hosts=hosts,
            host_a_name=host_a_name,
            host_b_name=host_b_name,
            studio_theme=studio_theme,
            captions_ass=captions_ass,
            lipsync_plate_clips=lipsync_plate_clips,
            lipsync_pip_clips=lipsync_pip_clips,
            lipsync_idle_clips=lipsync_idle_clips,
            loop_plates=loop_plates,
        )
        _stage("picture_encode")

        # Dual-Host Kokoro master is already 2-pass mastered; uploaded audio gets identical 2-pass mastering.
        if turns_timeline and turns_timeline.get("engine") == "dual_kokoro":
            mastered = audio
        else:
            from studio_audio_master import ffmpeg_resample_48k_filter, master_audio_two_pass
            mastered = root / "mastered.wav"
            if audio_mastering:
                master_audio_two_pass(
                    audio,
                    mastered,
                    apply_voice_polish=True,
                    apply_compressor=True,
                    channels=2,
                    sample_rate=48000,
                    timeout=max(180, round(duration * 5)),
                )
            else:
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(audio), "-af", ffmpeg_resample_48k_filter(), "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(mastered)],
                    check=True,
                    timeout=max(180, round(duration * 5)),
                )

        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(picture), "-i", str(mastered),
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-shortest", "-movflags", "+faststart", str(output)],
            check=True,
            timeout=max(180, round(duration * 8)),
        )
        _stage("mux")
        print(
            "[podcast:timing] total_render="
            + f"{time.monotonic() - _stage_t0:.1f}s stages="
            + ",".join(f"{k}={v:.1f}s" for k, v in _stage_marks.items()),
            flush=True,
        )
    return output
