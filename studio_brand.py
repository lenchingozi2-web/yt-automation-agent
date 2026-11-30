"""Reusable channel artwork and narration-driven presenter animation."""
import io
import math
import json
import re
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


BRAND_VERSION = "lenxiq-presenter-v2"


def aligned_headline(title, headline):
    title = " ".join(str(title or "").split())
    headline = " ".join(str(headline or "").split())
    stop = set("the a an and or for with how why what this that your can does are is of in to on by from it at as be you more".split())
    def terms(value):
        return {re.sub(r"(?:ies|s)$", lambda m: "y" if m[0] == "ies" else "", word) if len(word) > 4 else word
                for word in re.findall(r"[a-z][a-z-]*", value.lower()) if word not in stop}
    words = terms(headline)
    shared = len(words & terms(title))
    if (4 <= len(headline.split()) <= 11 and len(headline) <= 76 and shared >= 2
            and shared >= math.ceil(len(words) * .5)
            and not re.search(r"[<>]|https?:|mind.?blowing|you won.t believe|miracle cure|shocking truth", headline, re.I)):
        return headline
    return title or headline or "LenxiQ"


def branded_thumbnail(headline, output, ratio, *, title=None):
    headline = aligned_headline(title, headline) if title else headline
    portrait = ratio == "9:16"
    width, height = (1080, 1920) if portrait else (1280, 720)
    canvas = Image.new("RGB", (width, height), NAVY)
    with Image.open(ASSETS / "thinking.webp") as art:
        side = 1000 if portrait else 490
        figure = art.convert("RGBA").resize((side, side), Image.Resampling.LANCZOS)
        canvas.paste(figure, (width - side, height - side), figure)
    with Image.open(ASSETS / "wordmark.webp") as logo:
        logo = ImageOps.contain(logo, (270, 80))
        canvas.paste(logo, (54, 52))
    x, top = 56, 154
    box_w, box_h = (968, 738) if portrait else (734, 518)
    lines, font, step = _headline_layout(" ".join(headline.split()) or "LenxiQ", box_w, box_h, 166 if portrait else 134)
    y = top + (box_h - step * len(lines)) // 2
    draw = ImageDraw.Draw(canvas)
    for i, line in enumerate(lines):
        draw.text((x, y), line, font=font, fill=YELLOW if i == len(lines)-1 else "white", anchor="lt")
        y += step
    canvas.save(output, "JPEG", quality=89, optimize=True)
    return output


def _speaking_face(face, opening, shape="open"):
    # Coordinates trace the closed lip seam in the bundled 700px portrait.
    result = face.copy()
    for x in range(301, 403):
        t = (x - 301) / 101
        seam = round(315 - 3*t - 2*math.sin(3*math.pi*t))
        # Distinct rounded, spread and teeth-contact shapes, not merely volume.
        curvature = {"round": 2.1, "wide": .48, "teeth": .7}.get(shape, .85)
        gap = round(opening * math.sin(math.pi*t)**curvature)
        if gap < 1:
            continue
        upper = seam - gap // 3
        lower = upper + gap
        for start, end, dest, stop in [(seam-19, seam, seam-19, upper), (seam, seam+30, lower, seam+30)]:
            strip = face.crop((x, start, x+1, end)).resize((1, stop-dest), Image.Resampling.BICUBIC)
            result.paste(strip, (x, dest))
        draw = ImageDraw.Draw(result)
        draw.line((x, upper, x, lower-1), fill=(53, 23, 25))
        if shape == "teeth" and gap >= 3:
            draw.line((x, upper, x, upper + min(2, gap-1)), fill=(207, 187, 173))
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
    frames = {}
    for shape, opening in [(shape, level) for shape in ("open", "round", "wide", "teeth") for level in (0, 3, 6, 10, 14, 19, 24)]:
        canvas = backdrop.copy()
        canvas.paste(_speaking_face(face, opening, shape).resize((side, side), Image.Resampling.LANCZOS),
                     ((size[0]-side)//2, y))
        buffer = io.BytesIO()
        canvas.save(buffer, "JPEG", quality=92)
        frames[(shape, opening)] = buffer.getvalue()
    return frames


def read_phonemes(audio, tempo=1):
    """Phoneme timings from Kokoro, mapped to final post-tempo narration."""
    try:
        entries = json.loads(audio.with_suffix(".visemes.json").read_text())
        marks = [(float(a)/tempo, float(b)/tempo, str(p)) for a, b, p in entries
                 if 0 <= float(a) < float(b)]
        return sorted(marks)
    except (OSError, ValueError, TypeError):
        return []


def phoneme_shape(phoneme):
    # IPA viseme groups: bilabial closures, rounded vowels, spread vowels,
    # labiodental contact, open vowels, then ordinary consonants.
    p = phoneme.strip("ˈˌːˑ")
    if not p or all(c in "mbp" for c in p):
        return "open", 0
    if any(c in "fv" for c in p):
        return "teeth", 6
    if any(c in "ouʊɔɒwɵʉ" for c in p):
        return "round", 14
    if any(c in "iɪeɛæj" for c in p):
        return "wide", 10
    if any(c in "aɑʌəɐɜɚɝ" for c in p):
        return "open", 24
    return "wide", 6


def presenter_poses(pcm, start_frame, frames, phonemes=()):
    """One pose per exact 30fps frame. Silence overrides even a timing mark.
    Audio-based fallback uses spectral activity as well as amplitude when a
    provider doesn't expose phoneme timings (legacy clips, Edge and Gemini).
    """
    activity = []
    with wave.open(str(pcm), "rb") as audio:
        rate, channels = audio.getframerate(), audio.getnchannels()
        audio.setpos(min(audio.getnframes(), round(start_frame * rate / 30)))
        for i in range(frames):
            count = round((start_frame+i+1)*rate/30)-round((start_frame+i)*rate/30)
            samples = array("h", audio.readframes(count))
            rms = math.sqrt(sum(v*v for v in samples)/max(1, len(samples)))
            mono = samples[::channels]
            changes = sum((a < 0) != (b < 0) for a, b in zip(mono, mono[1:]))
            activity.append((rms, changes / max(1, len(mono))))
    if not activity:
        return []
    audible = [rms for rms, _ in activity if rms >= 120]
    reference = max(800, quantiles(audible, n=10)[8] if len(audible)>1 else audible[0] if audible else 800)
    marks = [mark for mark in phonemes if mark[1] > start_frame/30 and mark[0] < (start_frame+frames)/30]
    index = 0
    prior = 0
    poses = []
    sizes = (0, 3, 6, 10, 14, 19, 24)
    for i, (rms, zcr) in enumerate(activity):
        t = (start_frame + i + .5) / 30
        while index < len(marks) and marks[index][1] <= t:
            index += 1
        if rms < max(120, reference*.025):
            shape, opening = "open", 0
        elif index < len(marks) and marks[index][0] <= t < marks[index][1]:
            shape, target = phoneme_shape(marks[index][2])
            opening = target * min(1, .55 + .45 * rms/reference)
            # Bilabial closures should remain closed on the exact phoneme.
            if target == 0:
                prior = 0
        else:
            shape = "teeth" if zcr > .17 else "wide" if zcr > .065 else "round" if zcr < .013 else "open"
            opening = min(24, 24 * math.sqrt(min(1, rms/reference)))
        # Smooth between consecutive voiced frames, but close immediately in
        # silence or for a bilabial closure. No moving average across cut points.
        opening = .78*opening + .22*prior if opening else 0
        prior = opening
        poses.append((shape if opening else "open", min(sizes, key=lambda n: abs(n-opening))))
    return poses


def presenter_clip(path, pcm, start_frame, frames, portrait, *, phonemes=()):
    poses = _presenter_frames(portrait)
    indexes = presenter_poses(pcm, start_frame, frames, phonemes)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-framerate", "30",
                    "-c:v", "mjpeg", "-i", "pipe:0", "-frames:v", str(frames),
                    "-an", "-threads", "1", "-c:v", "libx264", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120,
                   input=b"".join(poses[i] for i in indexes))
