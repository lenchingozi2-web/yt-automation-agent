"""Deterministic CPU podcast-studio compositor for two seated hosts.

The uploaded track remains the source of truth. We use short energy windows and a
stable alternating turn model so the active host gets mouth/body accents while the
listener stays still and attentive. This intentionally avoids a GPU or hosted avatar
service and is safe to run in GitHub Actions.
"""
from __future__ import annotations

import math
import subprocess
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

FPS = 30
DEFAULT_CUTAWAY_SECONDS = 4.0


def _probe_seconds(path: Path) -> float:
    result = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(path)
    ], text=True)
    return max(0.5, float(result.strip()))


def _audio_windows(path: Path, frames: int) -> tuple[np.ndarray, np.ndarray]:
    rate = 16000
    channels = 1
    decoded = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-"
    ])
    samples = np.frombuffer(decoded, dtype="<i2")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    else:
        samples = samples.astype(np.float32)
    energy = np.zeros(frames, dtype=np.float32)
    for index in range(frames):
        left = round(index * rate / FPS)
        right = round((index + 1) * rate / FPS)
        chunk = samples[left:right]
        energy[index] = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2))) if chunk.size else 0.0
    floor = max(80.0, float(np.percentile(energy, 30)))
    peak = max(floor + 1.0, float(np.percentile(energy, 92)))
    voiced = np.clip((energy - floor) / (peak - floor), 0.0, 1.0)
    return voiced, energy


def speaker_windows(path: Path, frames: int) -> list[int]:
    """Return one host index per frame, switching at voiced phrase boundaries.

    NotebookLM-style tracks do not expose diarization labels. The bounded turn model
    alternates every 2.5–7 seconds, delaying a switch until speech is present, which
    gives natural turn-taking without pretending to identify a speaker from a mixed
    track.
    """
    voiced, _ = _audio_windows(path, frames)
    speaker = 0
    result: list[int] = []
    next_switch = 4.0 * FPS
    for frame in range(frames):
        if frame >= next_switch and voiced[frame] > 0.22:
            speaker = 1 - speaker
            # Phrase lengths vary but remain bounded for a predictable edit rhythm.
            next_switch = frame + (2.5 + 4.5 * (0.5 + 0.5 * math.sin(frame / 97))) * FPS
        result.append(speaker if voiced[frame] > 0.08 else -1)
    return result


def _card(source: Path, size: tuple[int, int]) -> Image.Image:
    with Image.open(source) as image:
        return ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS, centering=(0.5, 0.35))


def _host_frame(card: Image.Image, active: bool, energy: float, host: int, size: tuple[int, int]) -> Image.Image:
    frame = card.copy()
    draw = ImageDraw.Draw(frame, "RGBA")
    width, height = size
    # Host cards are fitted once before the frame loop. Re-sampling a 960x700
    # image for every 30-fps frame made long podcast jobs needlessly CPU-bound.
    # Approximate mouth region is deliberately soft and small; it is a cadence cue,
    # not a pasted talking-head mouth. Listener mouths remain closed.
    cx, cy = (width * 0.50, height * (0.43 if host == 0 else 0.39))
    opening = (2.0 + 12.0 * energy) if active else 1.2
    draw.ellipse((cx - 13, cy - opening, cx + 13, cy + opening), fill=(42, 18, 22, 155 if active else 50))
    if active:
        draw.arc((cx - 18, cy - 9, cx + 18, cy + 12), 15, 165, fill=(255, 220, 210, 150), width=2)
    # Active host edge light; the listener gets a quieter warm rim.
    draw.rounded_rectangle((3, 3, width - 4, height - 4), radius=18,
                           outline=(255, 209, 112, 190 if active else 55), width=4 if active else 2)
    return frame


def _studio_background(size: tuple[int, int], portrait: bool) -> Image.Image:
    width, height = size
    canvas = Image.new("RGB", size, (43, 27, 30))
    draw = ImageDraw.Draw(canvas, "RGBA")
    # Warm acoustic wall and desk.
    for y in range(height):
        color = (55 + round(25 * y / max(1, height)), 35 + round(15 * y / max(1, height)), 38)
        draw.line((0, y, width, y), fill=color)
    draw.rectangle((0, round(height * 0.78), width, height), fill=(68, 39, 28, 255))
    draw.line((0, round(height * 0.78), width, round(height * 0.78)), fill=(255, 185, 84, 140), width=max(2, height // 220))
    # This layer is static for the whole render; do not rebuild thousands of
    # scanlines for every video frame.
    for x in (round(width * .26), round(width * .74)) if not portrait else (round(width * .18), round(width * .82)):
        draw.ellipse((x - 18, round(height * .73), x + 18, round(height * .73) + 36), fill=(20, 18, 20, 240))
        draw.line((x, round(height * .73) + 34, x, round(height * .83)), fill=(20, 18, 20, 230), width=5)
    return canvas


def _studio_canvas(size: tuple[int, int], left: Image.Image, right: Image.Image, active: int, energy: float, portrait: bool, frame: int, background: Image.Image | None = None) -> Image.Image:
    width, height = size
    canvas = (background if background is not None else _studio_background(size, portrait)).copy()
    draw = ImageDraw.Draw(canvas, "RGBA")
    panel_w = round(width * (0.82 if portrait else 0.46))
    panel_h = round(height * (0.43 if portrait else 0.73))
    if portrait:
        left_box = (round(width * .09), round(height * .08), panel_w, panel_h)
        right_box = (round(width * .09), round(height * .51), panel_w, panel_h)
    else:
        left_box = (round(width * .03), round(height * .10), panel_w, panel_h)
        right_box = (width - panel_w - round(width * .03), round(height * .10), panel_w, panel_h)
    for index, (host, box) in enumerate(((left, left_box), (right, right_box))):
        x, y, w, h = box
        rendered = _host_frame(host, active == index, energy, index, (w, h))
        canvas.paste(rendered, (x, y))
        label = "HOST A · MALE" if index == 0 else "HOST B · FEMALE"
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((x + 14, y + h - 48, x + 190, y + h - 14), radius=10, fill=(18, 12, 16, 205))
        draw.text((x + 26, y + h - 40), label, fill=(255, 236, 194, 240))
    return canvas.filter(ImageFilter.GaussianBlur(0.05))


def render_podcast_studio(audio: Path, output: Path, *, male_source: Path, female_source: Path,
                          ratio: str = "16:9", cutaways: list[dict] | None = None) -> Path:
    """Create a 30-fps two-host picture and mux normalized source audio."""
    portrait = ratio == "9:16"
    size = (1080, 1920) if portrait else (1920, 1080)
    duration = _probe_seconds(audio)
    frames = max(1, round(duration * FPS))
    speakers = speaker_windows(audio, frames)
    with tempfile.TemporaryDirectory(prefix="podcast-studio-") as tmp:
        tmpdir = Path(tmp)
        normalized = tmpdir / "normalized.wav"
        picture = tmpdir / "hosts.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-xerror", "-i", str(audio),
                        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2",
                        "-c:a", "pcm_s16le", str(normalized)], check=True, timeout=max(120, round(duration * 3)))
        left = _card(male_source, (960, 700))
        right = _card(female_source, (960, 700))
        panel_w = round(size[0] * (0.82 if portrait else 0.46))
        panel_h = round(size[1] * (0.43 if portrait else 0.73))
        left = ImageOps.fit(left, (panel_w, panel_h), Image.Resampling.LANCZOS, centering=(0.5, 0.4))
        right = ImageOps.fit(right, (panel_w, panel_h), Image.Resampling.LANCZOS, centering=(0.5, 0.4))
        background = _studio_background(size, portrait)
        encoder_deadline = time.monotonic() + max(300.0, duration * 30.0)
        with subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                               "-s", f"{size[0]}x{size[1]}", "-r", str(FPS), "-i", "-", "-an",
                               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                               str(picture)], stdin=subprocess.PIPE) as encoder:
            assert encoder.stdin is not None
            for frame, speaker in enumerate(speakers):
                if time.monotonic() > encoder_deadline:
                    encoder.kill()
                    encoder.wait()
                    raise TimeoutError("Podcast studio picture encoding exceeded its time limit")
                energy = 0.18 + 0.82 * min(1.0, abs(math.sin(frame / 11.0))) if speaker >= 0 else 0.08
                canvas = _studio_canvas(size, left, right, speaker, energy, portrait, frame, background)
                encoder.stdin.write(canvas.tobytes())
            encoder.stdin.close()
            if encoder.wait() != 0:
                raise RuntimeError("Podcast studio picture encoding failed")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-xerror", "-i", str(picture), "-i", str(normalized),
                        "-map", "0:v:0", "-map", "1:a:0", "-r", str(FPS), "-c:v", "copy", "-c:a", "aac",
                        "-b:a", "160k", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-shortest", "-movflags", "+faststart",
                        str(output)], check=True, timeout=max(180, round(duration * 10)))
    return output
