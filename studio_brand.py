"""Reusable channel artwork and narration-driven presenter animation."""
import io
import math
import subprocess
import wave
from array import array
from functools import lru_cache
from pathlib import Path
from statistics import quantiles

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

ASSETS = Path(__file__).resolve().parent / "brand"
NAVY = "#081a32"
YELLOW = "#ffd12a"


def _headline_layout(text, width, height, max_size):
    for size in range(max_size, 5, -2):
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", size)
        lines = []
        for word in text.split():
            if lines and font.getlength(lines[-1] + " " + word) <= width:
                lines[-1] += " " + word
            else:
                lines.append(word)
        step = round(size * 1.13)
        if len(lines) * step <= height and all(font.getlength(line) <= width for line in lines):
            return lines, font, step
    raise ValueError("Thumbnail headline exceeds the available print area")


def branded_thumbnail(headline, output, ratio):
    portrait = ratio == "9:16"
    width, height = (1080, 1920) if portrait else (1280, 720)
    canvas = Image.new("RGB", (width, height), NAVY)
    with Image.open(ASSETS / "thinking.webp") as art:
        side = 1030 if portrait else 625
        figure = art.convert("RGBA").resize((side, side), Image.Resampling.LANCZOS)
        canvas.paste(figure, (width - side, height - side), figure)
    with Image.open(ASSETS / "wordmark.webp") as logo:
        logo = ImageOps.contain(logo, (270, 80))
        canvas.paste(logo, (54, 52))
    x, top = 56, 160
    box_w, box_h = (968, 700) if portrait else (600, 490)
    lines, font, step = _headline_layout(" ".join(headline.split()) or "LenxiQ", box_w, box_h, 154 if portrait else 112)
    y = top + (box_h - step * len(lines)) // 2
    draw = ImageDraw.Draw(canvas)
    for i, line in enumerate(lines):
        draw.text((x, y), line, font=font, fill=YELLOW if i == len(lines)-1 else "white", anchor="lt")
        y += step
    canvas.save(output, "JPEG", quality=89, optimize=True)
    return output


def _speaking_face(face, opening):
    # Coordinates trace the closed lip seam in the bundled 700px portrait.
    result = face.copy()
    for x in range(301, 403):
        t = (x - 301) / 101
        seam = round(315 - 3*t - 2*math.sin(3*math.pi*t))
        gap = round(opening * math.sin(math.pi*t)**0.85)
        if gap < 1:
            continue
        upper = seam - gap // 3
        lower = upper + gap
        for start, end, dest, stop in [(seam-19, seam, seam-19, upper), (seam, seam+30, lower, seam+30)]:
            strip = face.crop((x, start, x+1, end)).resize((1, stop-dest), Image.Resampling.BICUBIC)
            result.paste(strip, (x, dest))
        ImageDraw.Draw(result).line((x, upper, x, lower-1), fill=(70, 31, 32))
    return result


@lru_cache(maxsize=2)
def _presenter_frames(portrait):
    size = (432, 768) if portrait else (768, 432)
    with Image.open(ASSETS / "presenter.webp") as source:
        face = source.convert("RGB")
    backdrop = ImageOps.fit(face, size).filter(ImageFilter.GaussianBlur(35))
    backdrop = Image.blend(backdrop, Image.new("RGB", size, NAVY), .77)
    side = min(size)
    y = (size[1] - side)//3
    frames = []
    for opening in (0, 4, 9, 15, 21):
        canvas = backdrop.copy()
        canvas.paste(_speaking_face(face, opening).resize((side, side), Image.Resampling.LANCZOS),
                     ((size[0]-side)//2, y))
        buffer = io.BytesIO()
        canvas.save(buffer, "JPEG", quality=92)
        frames.append(buffer.getvalue())
    return frames


def presenter_clip(path, pcm, start_frame, frames, portrait):
    # Read only this shot from the final, tempo-adjusted 48 kHz stereo master.
    levels = []
    with wave.open(str(pcm), "rb") as audio:
        audio.setpos(round(start_frame * audio.getframerate()/30))
        for offset in range(0, frames, 2):
            samples = array("h", audio.readframes(round(min(2, frames-offset)*audio.getframerate()/30)))
            levels.append(math.sqrt(sum(v*v for v in samples)/max(1, len(samples))))
    reference = max(800, quantiles(levels, n=10)[8] if len(levels)>1 else levels[0])
    poses = _presenter_frames(portrait)
    indexes = [0 if rms < 120 else min(4, max(1, round(4*rms/reference))) for rms in levels]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-framerate", "15",
                    "-c:v", "mjpeg", "-i", "pipe:0", "-vf", "fps=30", "-frames:v", str(frames),
                    "-an", "-threads", "1", "-c:v", "libx264", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120,
                   input=b"".join(poses[i] for i in indexes))
