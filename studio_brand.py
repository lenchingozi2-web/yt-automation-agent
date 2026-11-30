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


# The new 800px photographic studio asset is separate from the thumbnail art.
# Measured anatomical landmarks of this particular avatar. Never stretch a
# stock photograph into a passport inset or add an independent audio track.
PRESENTER_VERSION = "studio-host-v3"


@lru_cache(maxsize=1)
def _studio_face():
    with Image.open(ASSETS / "presenter_studio.webp") as source:
        return source.convert("RGB").resize((800, 800), Image.Resampling.LANCZOS)


def _scale_strip(image, x, start, end, destination, height, result, target_x=None):
    """Resample a photographic feature (lip/eyelid), preserving its texture."""
    if height <= 0 or end <= start:
        return
    crop = image.crop((x, start, x+1, end)).resize((1, height), Image.Resampling.BICUBIC)
    result.paste(crop, (x if target_x is None else target_x, destination))


def _speaking_face(face, opening, shape="open"):
    # The source genuinely shows teeth. Preserve the photographed tooth row,
    # rather than drawing a white rectangle or a dark line over a closed mouth.
    result = face.copy()
    center, half = 400, 58
    spread = {"round": .78, "wide": 1.06, "teeth": 1.0, "open": .96}.get(shape, 1)
    if opening == 0:
        spread = 1
    for x in range(320, 480):
        delta = x-center
        influence = max(0, 1-abs(delta)/80)
        sx = round(x + (delta/spread-delta)*min(1, influence*3))
        if abs(sx-center) >= half:
            continue
        t = (sx-center+half)/(2*half)
        profile = math.sin(math.pi*t)
        # Lip aperture traces the ascending photographic seam in the original.
        top = round(331-4*t+2.2*profile)
        source_gap = max(1, round(12.0*profile**.72))
        bottom = top+source_gap
        curvature = {"round": 1.55, "wide": .48, "teeth": .65}.get(shape, .85)
        wanted = round(opening * profile**curvature)
        upper = top-round(max(0,wanted-source_gap)*.18)
        lower = upper+wanted
        y0, y1 = 301, 410
        _scale_strip(face, sx, y0, top, y0, upper-y0, result, x)
        if wanted:
            # Actual visible teeth retain their individual texture and shape.
            exposed = min(wanted, max(1, round(source_gap*(.72 if shape=="round" else .94))))
            _scale_strip(face, sx, top, bottom, upper, exposed, result, x)
            if wanted > exposed:
                # Natural shaded oral cavity below the photographed upper teeth.
                for y in range(upper+exposed, lower):
                    q = (y-upper-exposed)/max(1,wanted-exposed)
                    result.putpixel((x,y), (round(49+22*q), round(19+9*q), round(18+10*q)))
        _scale_strip(face, sx, bottom, y1, lower, y1-lower, result, x)
    return result


@lru_cache(maxsize=1)
def _presenter_faces():
    face = _studio_face()
    return {(shape, level): _speaking_face(face, level, shape) for shape in ("open","round","wide","teeth")
            for level in (0,3,6,10,14,19,24)}


def _blink(face, amount):
    if amount < .04:
        return face
    result = face.copy()
    # Close the actual upper and lower eyelids, not a drawn black stripe.
    for cx, cy, half in [(335,227,31), (459,222,30)]:
        for x in range(cx-half,cx+half+1):
            curve = max(0,1-((x-cx)/half)**2)**.58
            upper = round(cy-10*curve)
            lower = round(cy+9*curve)
            close = max(0, lower-upper-1)
            if not close:
                continue
            new_top = min(lower-1, upper+round(close*amount*.82))
            new_bottom = max(new_top+1, lower-round(close*amount*.18))
            y0, y1 = cy-24, cy+24
            _scale_strip(face,x,y0,upper,y0,new_top-y0,result)
            _scale_strip(face,x,upper,lower,new_top,new_bottom-new_top,result)
            _scale_strip(face,x,lower,y1,new_bottom,y1-new_bottom,result)
    return result


def _head_motion(face, seconds, speaking):
    # A local continuous head/neck deformation: the studio set stays fixed.
    # Slow head turns, gentle nods and expression-led motion, not camera shake.
    drift = 6.0*math.sin(seconds*1.65) + 2.0*math.sin(seconds*.71)
    nod = 4.5*math.sin(seconds*2.21+.25) + (2.0*math.sin(seconds*3.0) if speaking else 0)
    tilt = .019*math.sin(seconds*1.22+.2)
    def mapped(x,y):
        wx = max(0,1-((x-400)/300)**4)
        wy = max(0,1-((y-265)/315)**4)
        w = wx*wy
        return (max(0,min(800,x-w*(drift+tilt*(y-265)))),
                max(0,min(800,y-w*(nod-tilt*(x-400)))))
    mesh=[]
    for y in range(0,800,40):
        for x in range(0,800,40):
            box=(x,y,x+40,y+40)
            mesh.append((box, (*mapped(x,y),*mapped(x,y+40),*mapped(x+40,y+40),*mapped(x+40,y))))
    return face.transform((800,800), Image.Transform.MESH, mesh, Image.Resampling.BICUBIC)


def _frame_studio(face, portrait):
    # Full-bleed, unboxed camera shot in each aspect ratio. In landscape,
    # expand only the peripheral studio set; preserve face/body proportions.
    if portrait:
        return face.crop((175,0,625,800)).resize((432,768),Image.Resampling.LANCZOS)
    height=650
    # The central 460px of the photo spans 306px at the output's camera scale.
    # Peripheral edges extend seamlessly to fill the entire 768px canvas.
    center_width=round(460*432/height)
    left=(768-center_width)//2
    return face.transform((768,432), Image.Transform.MESH, [
        ((0,0,left,432),(0,0,0,height,170,height,170,0)),
        ((left,0,left+center_width,432),(170,0,170,height,630,height,630,0)),
        ((left+center_width,0,768,432),(630,0,630,height,800,height,800,0)),
    ],Image.Resampling.BICUBIC)


def _presenter_frame(pose, frame, portrait):
    seconds=(frame+.5)/30
    # Natural 150–200ms blinks, varying the interval a little.
    phase=(seconds+.9)%3.83
    blink=max(0,1-abs(phase-2.1)/.105)
    blink=math.sin(blink*math.pi/2)**.8
    face=_presenter_faces()[pose]
    face=_blink(face,blink)
    face=_head_motion(face,seconds,pose[1]>0)
    return _frame_studio(face,portrait)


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
    poses = presenter_poses(pcm, start_frame, frames, phonemes)
    # Generate exact 30fps frames from final audio, including actual phoneme
    # boundaries, quiet-mouth closures, visible teeth and subtle facial motion.
    # Keep the only video stream full-frame and silent; render_scene joins the
    # original prepared PCM once. No audio/video crossfade or inset.
    command = ["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-framerate", "30",
               "-c:v", "mjpeg", "-i", "pipe:0", "-frames:v", str(frames),
               "-an", "-threads", "1", "-c:v", "libx264", "-preset", "veryfast",
               "-pix_fmt", "yuv420p", str(path)]
    # Stream images to bound peak memory even for a long fallback or CTA.
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE) as process:
        try:
            for index, pose in enumerate(poses):
                frame = _presenter_frame(pose, start_frame+index, portrait)
                buffer = io.BytesIO()
                frame.save(buffer, "JPEG", quality=94)
                process.stdin.write(buffer.getvalue())
            process.stdin.close()
            process.stdin = None
            _, error = process.communicate(timeout=180)
            if process.returncode:
                raise RuntimeError("Presenter encoding failed: " + error.decode(errors="replace")[-500:])
        except BaseException:
            process.kill()
            process.wait()
            raise
