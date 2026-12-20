"""Audio-driven two-host Podcast Studio compositor.

The uploaded track remains the source of truth. The baseline renderer is deterministic,
CPU-safe, and produces a cohesive broadcast frame at 1080p (or 1080x1920 portrait).
Speaker diarization is intentionally optional: when no diarization track exists, the
renderer uses voiced-energy turn-taking rather than pretending to identify speakers.
"""
from __future__ import annotations

import math
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

FPS = 30
DEFAULT_CUTAWAY_SECONDS = 4.0
_BACKGROUND_CACHE: dict[tuple[int, int], Image.Image] = {}


class PodcastAvatarProvider(Protocol):
    """Optional external avatar/lip-sync adapter contract.

    Providers are disabled by default. An external adapter can implement this contract
    and return a rendered video with the same duration and output geometry.
    """

    def render(self, audio: Path, output: Path, host_a: Path, host_b: Path, ratio: str) -> Path: ...


def _probe_seconds(path: Path) -> float:
    result = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(path)
    ], text=True)
    return max(0.5, float(result.strip()))


def _audio_windows(path: Path, frames: int) -> tuple[np.ndarray, np.ndarray]:
    rate = 16000
    decoded = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ar", str(rate), "-ac", "1", "-"
    ])
    samples = np.frombuffer(decoded, dtype="<i2").astype(np.float32)
    energy = np.zeros(frames, dtype=np.float32)
    for index in range(frames):
        left = round(index * rate / FPS)
        right = round((index + 1) * rate / FPS)
        chunk = samples[left:right]
        energy[index] = float(np.sqrt(np.mean(chunk ** 2))) if chunk.size else 0.0
    floor = max(80.0, float(np.percentile(energy, 30)))
    peak = max(floor + 1.0, float(np.percentile(energy, 92)))
    voiced = np.clip((energy - floor) / (peak - floor), 0.0, 1.0)
    # Smooth the envelope so spotlight, breathing and mouth cues do not chatter.
    kernel = np.ones(7, dtype=np.float32) / 7
    voiced = np.convolve(voiced, kernel, mode="same").astype(np.float32)
    return voiced, energy


def _speaker_windows_from_voiced(voiced: np.ndarray) -> list[int]:
    speaker = 0
    result: list[int] = []
    next_switch = 4.0 * FPS
    for frame, value in enumerate(voiced):
        if frame >= next_switch and value > 0.22:
            speaker = 1 - speaker
            next_switch = frame + (2.5 + 4.5 * (0.5 + 0.5 * math.sin(frame / 97))) * FPS
        result.append(speaker if value > 0.08 else -1)
    return result


def speaker_windows(path: Path, frames: int) -> list[int]:
    """Return an energy-gated alternating cadence when diarization is unavailable."""
    voiced, _ = _audio_windows(path, frames)
    return _speaker_windows_from_voiced(voiced)


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def _card(source: Path, size: tuple[int, int]) -> Image.Image:
    with Image.open(source) as image:
        image = ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS, centering=(0.5, 0.36))
    # Match exposure and saturation so two source images belong to one broadcast.
    image = ImageEnhance.Color(image).enhance(0.88)
    image = ImageEnhance.Contrast(image).enhance(1.04)
    return ImageEnhance.Brightness(image).enhance(0.98)


def _background(size: tuple[int, int]) -> Image.Image:
    cached = _BACKGROUND_CACHE.get(size)
    if cached is not None:
        return cached.copy()
    width, height = size
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    x = np.linspace(-1, 1, width, dtype=np.float32)[None, :]
    vignette = np.clip(1 - 0.20 * (x * x + (y * 2 - 1) ** 2), 0.72, 1)
    pixels = np.zeros((height, width, 3), dtype=np.uint8)
    pixels[:, :, 0] = np.clip((18 + 28 * (1 - y)) * vignette, 0, 255)
    pixels[:, :, 1] = np.clip((22 + 24 * (1 - y)) * vignette, 0, 255)
    pixels[:, :, 2] = np.clip((31 + 36 * (1 - y)) * vignette, 0, 255)
    result = Image.fromarray(pixels, "RGB")
    _BACKGROUND_CACHE[size] = result
    return result.copy()


def render_podcast_thumbnail(host_a: Path, host_b: Path, output: Path, *, title: str = "Podcast Studio",
                             ratio: str = "16:9") -> Path:
    """Render the Podcast-specific cover with both presenters and broadcast captions."""
    portrait = ratio == "9:16"
    size = (720, 1280) if portrait else (1280, 720)
    canvas = _background(size).convert("RGBA")
    draw = ImageDraw.Draw(canvas, "RGBA")
    width, height = size
    draw.rounded_rectangle((28, 28, width - 28, height - 28), radius=28,
                           outline=(241, 192, 100, 105), width=3)
    draw.text((54, 48), "LENXIQ PODCAST STUDIO", font=_font(max(20, width // 38), True),
              fill=(241, 192, 100, 245))
    title_font = _font(max(25, width // 24), True)
    # Keep the headline readable and bounded even when a generated title is long.
    words = " ".join(str(title or "Podcast Studio").split())[:100]
    lines: list[str] = []
    current = ""
    for word in words.split():
        candidate = (current + " " + word).strip()
        if draw.textbbox((0, 0), candidate, font=title_font)[2] > width - 108 and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    draw.multiline_text((54, 98), "\n".join(lines[:3]), font=title_font, spacing=5,
                        fill=(255, 244, 221, 255))
    if portrait:
        card_w, card_h = width - 108, round(height * .34)
        positions = [(54, round(height * .34)), (54, round(height * .62))]
    else:
        card_w, card_h = round(width * .42), round(height * .59)
        positions = [(54, 205), (width - card_w - 54, 205)]
    for index, source in enumerate((host_a, host_b)):
        card = _card(source, (card_w, card_h))
        x, y = positions[index]
        frame = _rounded_host(card, (card_w, card_h), False, 0.0, index, 0)
        canvas.alpha_composite(frame, (x, y))
        label = "HOST A · LENXIQ" if index == 0 else "HOST B · CO-PRESENTER"
        label_y = y + card_h - 58
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((x + 18, label_y, x + min(card_w - 18, 310), label_y + 38),
                               radius=10, fill=(7, 10, 18, 225))
        draw.text((x + 30, label_y + 7), label, font=_font(max(15, width // 68), True),
                  fill=(255, 238, 201, 250))
    draw.rounded_rectangle((54, height - 82, width - 54, height - 42), radius=12,
                           fill=(13, 17, 28, 230))
    draw.text((72, height - 75), "Two voices · one conversation", font=_font(max(15, width // 70)),
              fill=(191, 204, 221, 240))
    canvas.convert("RGB").save(output, format="JPEG", quality=94, optimize=True)
    return output


def _rounded_host(card: Image.Image, size: tuple[int, int], active: bool, energy: float, host: int, time_s: float) -> Image.Image:
    width, height = size
    breath = 1.0 + (0.004 + 0.006 * energy) * math.sin(time_s * 1.7 + host * 0.8)
    if active:
        breath += 0.004 * energy
    rendered = ImageOps.fit(card, (round(width * breath), round(height * breath)), Image.Resampling.LANCZOS, centering=(0.5, 0.36))
    rendered = ImageOps.fit(rendered, (width - 16, height - 16), Image.Resampling.LANCZOS, centering=(0.5, 0.36))
    panel = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.rounded_rectangle((8, 10, width - 2, height - 2), radius=26, fill=(0, 0, 0, 190))
    panel.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    mask = Image.new("L", (width - 16, height - 16), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 16, height - 16), radius=22, fill=255)
    framed = Image.new("RGBA", (width - 16, height - 16), (0, 0, 0, 0))
    framed.paste(rendered.convert("RGBA"), (0, 0), mask)
    panel.alpha_composite(framed, (8, 8))
    draw = ImageDraw.Draw(panel, "RGBA")
    accent = (241, 192, 100, 235 if active else 95)
    draw.rounded_rectangle((8, 8, width - 8, height - 8), radius=24, outline=accent, width=5 if active else 2)
    # A restrained face-area cadence cue; real lip-sync providers can replace this layer.
    cx, cy = width * 0.50, height * (0.43 if host == 0 else 0.40)
    opening = 1.0 + (7.5 * energy if active else 0.5)
    draw.ellipse((cx - 10, cy - opening, cx + 10, cy + opening), fill=(34, 15, 20, 105 if active else 28))
    return panel


def _studio_canvas(size: tuple[int, int], left: Image.Image, right: Image.Image, active: int,
                   energy: float, voiced: float, portrait: bool, frame: int, duration: float,
                   title: str, host_panels: dict[tuple[int, int, int], Image.Image] | None = None) -> Image.Image:
    width, height = size
    canvas = _background(size).convert("RGBA")
    draw = ImageDraw.Draw(canvas, "RGBA")
    time_s = frame / FPS
    # Broadcast header and studio depth lines.
    draw.rounded_rectangle((42, 34, width - 42, height - 34), radius=34, outline=(255, 220, 158, 42), width=2)
    draw.ellipse((width * .50 - 300, height * .03, width * .50 + 300, height * .48), fill=(151, 74, 70, 22))
    draw.line((0, height * .80, width, height * .80), fill=(238, 176, 93, 72), width=max(2, height // 500))
    draw.rectangle((0, height * .80, width, height), fill=(8, 10, 17, 205))
    if portrait:
        panel_w, panel_h = round(width * .82), round(height * .33)
        boxes = [(round(width * .09), round(height * .12), panel_w, panel_h),
                 (round(width * .09), round(height * .47), panel_w, panel_h)]
    else:
        panel_w, panel_h = round(width * .43), round(height * .62)
        boxes = [(round(width * .06), round(height * .14), panel_w, panel_h),
                 (width - panel_w - round(width * .06), round(height * .14), panel_w, panel_h)]
    for index, (host, box) in enumerate(((left, boxes[0]), (right, boxes[1]))):
        x, y, w, h = box
        energy_bucket = min(3, max(0, round(energy * 3)))
        rendered = (host_panels[(index, int(active == index), energy_bucket)].copy()
                    if host_panels is not None else _rounded_host(host, (w, h), active == index, energy, index, time_s))
        # Tiny camera drift keeps the frame alive without shaking the set.
        dx = round(math.sin(time_s * .43 + index) * 2) if active == index else 0
        canvas.alpha_composite(rendered, (x + dx, y))
        label = "HOST A · LENXIQ" if index == 0 else "HOST B · CO-PRESENTER"
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((x + 24, y + h - 56, x + 270, y + h - 20), radius=12, fill=(7, 10, 18, 220))
        draw.text((x + 38, y + h - 50), label, font=_font(max(16, height // 65), True), fill=(255, 238, 201, 245))
    # Active-speaker status and lower-third; kept in the safe lower margin.
    active_name = "LenxiQ host" if active == 0 else "Female co-presenter" if active == 1 else "Both hosts"
    draw.rounded_rectangle((54, height * .835, width - 54, height * .965), radius=18, fill=(13, 17, 28, 232), outline=(241, 192, 100, 120), width=2)
    draw.rectangle((54, height * .835, 66, height * .965), fill=(241, 192, 100, 235))
    draw.text((86, height * .855), title[:72], font=_font(max(18, height // 48), True), fill=(255, 244, 221, 250))
    elapsed = min(duration, frame / FPS)
    segment = f"{int(elapsed // 60):02d}:{int(elapsed % 60):02d}  ·  {active_name}"
    draw.text((86, height * .915), segment, font=_font(max(14, height // 72)), fill=(191, 204, 221, 235))
    # A quiet live meter confirms that motion follows the uploaded audio.
    meter_x = width - 250
    for i in range(12):
        bar = 6 + round((8 + 24 * energy) * max(0, math.sin(time_s * 5 + i * .7)))
        draw.rounded_rectangle((meter_x + i * 14, height * .91 - bar, meter_x + 8 + i * 14, height * .91 + bar), radius=4, fill=(117, 211, 185, 170 if voiced > .08 else 55))
    return canvas.convert("RGB")


def render_podcast_studio(audio: Path, output: Path, *, male_source: Path, female_source: Path,
                          ratio: str = "16:9", cutaways: list[dict] | None = None,
                          title: str = "Podcast Studio", avatar_provider: PodcastAvatarProvider | None = None) -> Path:
    """Create a cohesive 30-fps 1080p two-host picture and mux normalized source audio.

    ``avatar_provider`` is an opt-in extension point. The worker leaves it unset unless
    an external provider is explicitly configured, so the deterministic compositor is
    always the non-breaking baseline.
    """
    portrait = ratio == "9:16"
    size = (1080, 1920) if portrait else (1920, 1080)
    duration = _probe_seconds(audio)
    if avatar_provider is not None:
        return avatar_provider.render(audio, output, male_source, female_source, ratio)
    frames = max(1, round(duration * FPS))
    voiced, raw_energy = _audio_windows(audio, frames)
    speakers = _speaker_windows_from_voiced(voiced)
    with tempfile.TemporaryDirectory(prefix="podcast-studio-") as tmp:
        tmpdir = Path(tmp)
        normalized = tmpdir / "normalized.wav"
        picture = tmpdir / "hosts.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-xerror", "-i", str(audio),
                        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2",
                        "-c:a", "pcm_s16le", str(normalized)], check=True, timeout=max(120, round(duration * 3)))
        left = _card(male_source, (960, 700))
        right = _card(female_source, (960, 700))
        if portrait:
            panel_w, panel_h = round(size[0] * .82), round(size[1] * .33)
        else:
            panel_w, panel_h = round(size[0] * .43), round(size[1] * .62)
        host_panels: dict[tuple[int, int, int], Image.Image] = {}
        # Resampling source artwork is expensive at 1080p. Quantized variants preserve
        # the active-speaker cue while avoiding two full image transforms on every frame.
        for host_index, source in enumerate((left, right)):
            for is_active in (0, 1):
                for energy_bucket in range(4):
                    host_panels[(host_index, is_active, energy_bucket)] = _rounded_host(
                        source, (panel_w, panel_h), bool(is_active), energy_bucket / 3, host_index, 0)
        with subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                               "-s", f"{size[0]}x{size[1]}", "-r", str(FPS), "-i", "-", "-an",
                               "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                               str(picture)], stdin=subprocess.PIPE) as encoder:
            assert encoder.stdin is not None
            for frame, speaker in enumerate(speakers):
                energy = float(np.clip((raw_energy[frame] / max(1.0, np.percentile(raw_energy, 92))), 0.0, 1.0))
                canvas = _studio_canvas(size, left, right, speaker, energy, float(voiced[frame]), portrait, frame, duration, title, host_panels)
                encoder.stdin.write(canvas.tobytes())
            encoder.stdin.close()
            if encoder.wait() != 0:
                raise RuntimeError("Podcast studio picture encoding failed")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-xerror", "-i", str(picture), "-i", str(normalized),
                        "-map", "0:v:0", "-map", "1:a:0", "-r", str(FPS), "-c:v", "copy", "-c:a", "aac",
                        "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(output)],
                       check=True, timeout=max(180, round(duration * 10)))
    return output
