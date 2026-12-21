"""CPU-first Podcast Studio compositor: two seated hosts facing each other on one dark stage."""
from __future__ import annotations

import hashlib
import math
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

FPS = 30
_BACKGROUND_CACHE: dict[tuple[int, int], Image.Image] = {}
_REMBG_SESSION = None


class PodcastAvatarProvider(Protocol):
    def render(self, audio: Path, output: Path, host_a: Path, host_b: Path, ratio: str) -> Path: ...


def _probe_seconds(path: Path) -> float:
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)], text=True)
    return max(.5, float(result.strip()))


def _pitch_track(samples: np.ndarray, frames: int, rate: int = 16000) -> np.ndarray:
    """Estimate voiced-frame fundamentals in bounded FFT batches (no network/model dependency)."""
    frame_size = 512
    hop = round(rate / FPS)
    needed = (frames - 1) * hop + frame_size
    padded = np.pad(samples.astype(np.float32, copy=False), (0, max(0, needed - samples.size)))[:needed]
    starts = np.arange(frames) * hop
    result = np.zeros(frames, dtype=np.float32)
    window = np.hanning(frame_size).astype(np.float32)
    min_lag, max_lag = round(rate / 320), round(rate / 65)
    for first in range(0, frames, 2048):
        last = min(frames, first + 2048)
        indices = starts[first:last, None] + np.arange(frame_size)[None, :]
        batch = padded[indices]
        batch = (batch - batch.mean(axis=1, keepdims=True)) * window
        spectrum = np.fft.rfft(batch, n=1024, axis=1)
        autocorrelation = np.fft.irfft(spectrum * np.conjugate(spectrum), n=1024, axis=1)[:, :max_lag + 1].real
        zero = np.maximum(autocorrelation[:, :1], 1e-8)
        normalized = autocorrelation / zero
        search = normalized[:, min_lag:max_lag + 1]
        local = np.argmax(search, axis=1)
        lag = local + min_lag
        clarity = search[np.arange(last - first), local]
        frequency = rate / np.maximum(lag, 1)
        result[first:last] = np.where(clarity >= .28, frequency, 0.)
    return result


def _audio_windows(path: Path, frames: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rate = 16000
    decoded = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ar", str(rate), "-ac", "2", "-"])
    stereo = np.frombuffer(decoded, dtype="<i2").reshape(-1, 2).astype(np.float32)
    hop = rate / FPS
    energy = np.zeros(frames, dtype=np.float32)
    pitch_samples = np.zeros(round((frames - 1) * hop) + 512, dtype=np.float32)
    pitch_hop = round(hop)
    for index in range(frames):
        begin, end = round(index * hop), round((index + 1) * hop)
        chunk = stereo[begin:end]
        if chunk.size:
            channel_power = np.mean(chunk * chunk, axis=0)
            energy[index] = float(np.sqrt(np.mean(channel_power)))
            # Use the louder channel for pitch analysis, avoiding anti-phase cancellation.
            mono = chunk[:, int(channel_power[1] > channel_power[0])]
            target_begin = index * pitch_hop
            pitch_samples[target_begin:target_begin + min(len(mono), pitch_samples.size - target_begin)] = mono[:max(0, pitch_samples.size - target_begin)]
    peak = max(81., float(np.percentile(energy, 92)))
    floor = min(max(80., float(np.percentile(energy, 25))), peak * .72)
    voiced = np.clip((energy - floor) / max(81., peak - floor), 0., 1.)
    voiced = np.convolve(voiced, np.ones(7, dtype=np.float32) / 7, mode="same").astype(np.float32)
    return voiced, energy, _pitch_track(pitch_samples, frames, rate)


def _speaker_windows_from_voiced(voiced: np.ndarray, pitch: np.ndarray | None = None) -> list[int]:
    """Map the two most distinct pitch clusters to lower/higher voices; silence stays idle.

    The Podcast input is one mixed track, so this is a lightweight voice-turn estimate,
    not formal diarization. When the track does not contain two reliably distinct pitch
    clusters, it avoids inventing alternating turns and assigns voiced speech to host A.
    """
    active = voiced > .10
    speakers = np.full(len(voiced), -1, dtype=np.int8)
    if pitch is None:
        speakers[active] = 0
        return speakers.tolist()
    valid = active & (pitch >= 65) & (pitch <= 320)
    values = np.log(np.maximum(pitch[valid], 1))
    if values.size < 24:
        speakers[active] = 0
        return speakers.tolist()
    centers = np.quantile(values, [.20, .80]).astype(np.float64)
    for _ in range(16):
        labels = np.argmin(np.abs(values[:, None] - centers[None, :]), axis=1)
        updated = np.array([values[labels == i].mean() if np.any(labels == i) else centers[i] for i in range(2)])
        if np.max(np.abs(updated - centers)) < 1e-4:
            break
        centers = updated
    counts = np.bincount(labels, minlength=2)
    separated = math.exp(abs(float(centers[1] - centers[0])))
    if min(counts) < max(8, int(values.size * .08)) or separated < 1.22:
        speakers[active] = 0
        return speakers.tolist()
    low_cluster = int(np.argmin(centers))
    frame_labels = np.argmin(np.abs(np.log(np.maximum(pitch, 1))[:, None] - centers[None, :]), axis=1)
    pitch_active = valid
    speakers[pitch_active] = (frame_labels[pitch_active] != low_cluster).astype(np.int8)
    # Bridge short unvoiced consonant gaps only inside an existing turn.
    last_speaker, gap = -1, 0
    for index in range(len(speakers)):
        if speakers[index] >= 0:
            last_speaker, gap = int(speakers[index]), 0
        elif active[index] and last_speaker >= 0 and gap < 4:
            speakers[index] = last_speaker
            gap += 1
        elif active[index]:
            gap += 1
        else:
            last_speaker, gap = -1, 0
    return speakers.tolist()


def speaker_windows(path: Path, frames: int) -> list[int]:
    voiced, _, pitch = _audio_windows(path, frames)
    return _speaker_windows_from_voiced(voiced, pitch)


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"]
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def _cutout(source: Path) -> Image.Image:
    """Load bundled inward-facing transparent art or cache a CPU-rembg cutout for custom hosts."""
    assets = Path(__file__).resolve().parent / "public/assets/podcast-sets"
    bundled = {"user_host_avatar.jpg": assets / "host_a_seated.png",
               "female_co_presenter.jpg": assets / "host_b_seated.png"}.get(source.name)
    if bundled and bundled.is_file():
        with Image.open(bundled) as image:
            return image.convert("RGBA")
    with Image.open(source) as image:
        result = image.copy() if image.mode == "RGBA" and image.getchannel("A").getextrema()[0] < 255 else None
    if result is None:
        cache = Path(os.getenv("STUDIO_PODCAST_CUTOUT_CACHE", str(Path(__file__).resolve().parent / ".podcast-cutouts")))
        cache.mkdir(parents=True, exist_ok=True)
        cached = cache / (hashlib.sha256(source.read_bytes()).hexdigest() + ".png")
        if cached.is_file():
            with Image.open(cached) as image:
                result = image.convert("RGBA")
        else:
            try:
                from rembg import new_session, remove
            except ImportError as error:
                raise RuntimeError("Install requirements-podcast.txt to remove custom Podcast host backgrounds.") from error
            global _REMBG_SESSION
            if _REMBG_SESSION is None:
                _REMBG_SESSION = new_session("u2netp")
            from io import BytesIO
            result = Image.open(BytesIO(remove(source.read_bytes(), session=_REMBG_SESSION))).convert("RGBA")
            result.save(cached, format="PNG", optimize=True)
    bbox = result.getchannel("A").point(lambda value: 255 if value > 5 else 0).getbbox()
    return result.crop(bbox) if bbox else result


def _background(size: tuple[int, int]) -> Image.Image:
    cached = _BACKGROUND_CACHE.get(size)
    if cached is not None:
        return cached.copy()
    width, height = size
    base = Image.new("RGBA", size, (2, 3, 5, 255))
    light = Image.new("RGBA", size, (0, 0, 0, 0))
    glow = ImageDraw.Draw(light)
    glow.ellipse((width*.08, height*.40, width*.92, height*1.18), fill=(107, 91, 82, 70))
    glow.ellipse((width*.23, height*.51, width*.77, height*1.02), fill=(176, 137, 101, 30))
    base = Image.alpha_composite(base, light.filter(ImageFilter.GaussianBlur(max(20, width//22))))
    draw = ImageDraw.Draw(base, "RGBA")
    stage_y = round(height * .84)
    draw.rectangle((0, stage_y, width, height), fill=(8, 8, 10, 255))
    draw.line((round(width*.08), stage_y, round(width*.92), stage_y), fill=(153, 129, 105, 70), width=max(2, height//500))
    _BACKGROUND_CACHE[size] = base
    return base.copy()


def _host_variants(hosts: tuple[Image.Image, Image.Image], size: tuple[int, int], portrait: bool):
    width, height = size
    target_h = round(height * (.51 if portrait else .53))
    target_w = round(width * (.49 if portrait else .46))
    variants: dict[tuple[int, int, int], Image.Image] = {}
    for index, source in enumerate(hosts):
        scale = min(target_h/source.height, target_w/source.width)
        fitted = source.resize((max(2, round(source.width*scale)), max(2, round(source.height*scale))), Image.Resampling.LANCZOS)
        for active in (0, 1):
            lit = ImageEnhance.Brightness(fitted).enhance(1.025 if active else .78)
            for bucket, zoom in enumerate((1., 1.012, 1.024)):
                variants[index, active, bucket] = lit.resize((round(lit.width*zoom), round(lit.height*zoom)), Image.Resampling.LANCZOS)
    return variants


def _animate_mouth(image: Image.Image, host_index: int, amount: float) -> Image.Image:
    """Add a restrained rhythmic mouth aperture to the two bundled, aligned host cutouts."""
    if amount <= .12:
        return image
    result = image.copy()
    draw = ImageDraw.Draw(result, "RGBA")
    # Mouth anchors are normalized to the two generated transparent cutout canvases.
    mx, my = ((.505, .355) if host_index == 0 else (.450, .340))
    cx, cy = round(result.width*mx), round(result.height*my)
    rx = max(3, round(result.width*.016))
    ry = max(1, round(result.height*(.002 + .006*min(1., amount))))
    draw.ellipse((cx-rx, cy-ry, cx+rx, cy+ry), fill=(132, 59, 67, 245))
    inner = max(1, round(ry*.60))
    draw.ellipse((cx-round(rx*.78), cy-inner, cx+round(rx*.78), cy+inner), fill=(32, 15, 18, 255))
    if amount > .72 and ry >= 4:
        draw.rounded_rectangle((cx-round(rx*.48), cy-1, cx+round(rx*.48), cy+1), radius=1, fill=(231, 215, 195, 235))
    return result


def _studio_canvas(size: tuple[int, int], left: Image.Image, right: Image.Image, active: int,
                   energy: float, voiced: float, portrait: bool, frame: int, duration: float,
                   title: str, host_panels: dict[tuple[int, int, int], Image.Image] | None = None) -> Image.Image:
    width, height = size
    canvas = _background(size)
    time_s = frame/FPS
    host_width = round(width*(.49 if portrait else .46))
    x_positions = (round(width*.012), width-host_width-round(width*.012))
    y = round(height*(.49 if portrait else .34))
    for index, (host, x) in enumerate(zip((left, right), x_positions)):
        bucket = min(2, max(0, round(energy*2)))
        is_active = int(active == index)
        if host_panels is None:
            scale = min((height*(.51 if portrait else .53))/host.height,
                        (width*(.49 if portrait else .46))/host.width)
            fitted = host.resize((max(2,round(host.width*scale)), max(2,round(host.height*scale))), Image.Resampling.LANCZOS)
            rendered = ImageEnhance.Brightness(fitted).enhance(1.025 if is_active else .78)
            zoom = 1 + .012*bucket
            rendered = rendered.resize((round(rendered.width*zoom), round(rendered.height*zoom)), Image.Resampling.LANCZOS)
        else:
            rendered = host_panels[index, is_active, bucket]
        pulse = abs(math.sin(time_s*2*math.pi*3.3 + index*.8))
        speech = min(1., max(0., voiced * (.50 + .50*pulse))) if is_active else 0.
        if is_active:
            rendered = _animate_mouth(rendered, index, speech)
        bob = round(math.sin(time_s*2.2+index*.7)*(1+3*energy)) if is_active else round(math.sin(time_s*1.15+index)*1.2)
        canvas.alpha_composite(rendered, (x-(rendered.width-host_width)//2, y+bob))

    draw = ImageDraw.Draw(canvas, "RGBA")
    table_y = round(height*(.745 if portrait else .705))
    depth = max(16, round(height*.035))
    left_edge, right_edge = round(width*.105), round(width*.895)
    band_y = round(height*(.895 if portrait else .865))
    band_h = round(height*(.075 if portrait else .095))
    draw.rectangle((0, table_y, width, band_y), fill=(37, 34, 33, 255))
    draw.polygon([(0, table_y+depth), (left_edge, table_y), (right_edge, table_y),
                  (width, table_y+depth), (width, table_y+depth+round(height*.022)),
                  (0, table_y+depth+round(height*.022))], fill=(56, 52, 49, 255))
    draw.line((left_edge, table_y+2, right_edge, table_y+2), fill=(203, 176, 146, 155), width=max(2, height//500))

    # Matching laptops and simple desk microphones make one shared conversation table.
    laptop_y = table_y-round(height*.072)
    laptop_w, laptop_h = round(width*.10), round(height*.068)
    for center in (round(width*.34), round(width*.66)):
        draw.rounded_rectangle((center-laptop_w//2, laptop_y, center+laptop_w//2, laptop_y+laptop_h), radius=max(3,width//500), fill=(24,27,31,255), outline=(157,160,162,235), width=max(2,width//700))
        draw.line((center-laptop_w//2-round(width*.012), laptop_y+laptop_h+2,
                   center+laptop_w//2+round(width*.012), laptop_y+laptop_h+2), fill=(180,178,172,255), width=max(2,height//400))
        mic_x = round(width*(.29 if center < width/2 else .71))
        draw.line((mic_x, table_y, mic_x, table_y-round(height*.12)), fill=(128,130,133,230), width=max(2,width//650))
        draw.line((mic_x, table_y-round(height*.12), mic_x+round(width*.035)*(1 if center < width/2 else -1), table_y-round(height*.12)), fill=(150,151,151,245), width=max(3,width//450))
        draw.ellipse((mic_x-round(width*.009), table_y-round(height*.13), mic_x+round(width*.009), table_y-round(height*.105)), fill=(43,45,48,255), outline=(169,169,167,230), width=max(1,width//1000))

    band_y = min(band_y, height-band_h-round(height*.02))
    draw.rounded_rectangle((round(width*.07), band_y, round(width*.93), band_y+band_h), radius=max(8,width//100), fill=(5,7,10,238), outline=(133,117,103,100), width=max(1,width//1000))
    draw.rectangle((round(width*.07), band_y, round(width*.078), band_y+band_h), fill=(205,166,125,255))
    name = "MALE HOST" if active == 0 else "FEMALE HOST" if active == 1 else "TWO-HOST CONVERSATION"
    title_font = _font(max(15,round(height*(.022 if portrait else .027))), True)
    sub_font = _font(max(12,round(height*(.015 if portrait else .018))))
    tx = round(width*.095)
    title_text = " ".join(str(title or "Podcast Studio").split()) or "Podcast Studio"
    while title_text and draw.textbbox((0,0), title_text, font=title_font)[2] > width*.68:
        title_text = title_text[:-2].rstrip()+"…"
    draw.text((tx,band_y+round(band_h*.13)),title_text,font=title_font,fill=(250,245,239,255))
    elapsed = min(duration,frame/FPS)
    draw.text((tx,band_y+round(band_h*.60)),f"{name}  ·  {int(elapsed//60):02d}:{int(elapsed%60):02d}",font=sub_font,fill=(191,185,177,245))
    meter_x, meter_y = round(width*.82), band_y+band_h//2
    step = max(5,round(width*.009))
    for index in range(10):
        pulse = max(.12,abs(math.sin(time_s*5+index*.7)))*(.24+.76*energy)
        bar_h = max(3,round(height*.018*pulse))
        xx = meter_x+index*step
        if xx < round(width*.92):
            draw.rounded_rectangle((xx,meter_y-bar_h,xx+max(3,step//3),meter_y+bar_h),radius=max(2,step//6),fill=(190,176,159,205 if voiced>.08 else 95))
    return canvas.convert("RGB")


def render_podcast_thumbnail(host_a: Path, host_b: Path, output: Path, *, title: str="Podcast Studio", ratio: str="16:9") -> Path:
    portrait = ratio == "9:16"
    size = (720,1280) if portrait else (1280,720)
    hosts = (_cutout(host_a),_cutout(host_b))
    canvas = _studio_canvas(size,*hosts,active=-1,energy=.18,voiced=0,portrait=portrait,frame=0,duration=0,title=title,host_panels=_host_variants(hosts,size,portrait))
    canvas.save(output,format="JPEG",quality=94,optimize=True)
    return output


def render_podcast_studio(audio: Path, output: Path, *, male_source: Path, female_source: Path, ratio: str="16:9",
                          cutaways: list[dict] | None=None, title: str="Podcast Studio",
                          avatar_provider: PodcastAvatarProvider | None=None) -> Path:
    """Render a full-resolution 1080p conversation stage and mux normalized source audio."""
    portrait = ratio == "9:16"
    size = (1080,1920) if portrait else (1920,1080)
    duration = _probe_seconds(audio)
    if avatar_provider is not None:
        return avatar_provider.render(audio,output,male_source,female_source,ratio)
    frames = max(1,round(duration*FPS))
    voiced,raw_energy,pitch = _audio_windows(audio,frames)
    speakers = _speaker_windows_from_voiced(voiced,pitch)
    with tempfile.TemporaryDirectory(prefix="podcast-studio-") as tmp:
        tmpdir = Path(tmp)
        normalized = tmpdir/"normalized.wav"
        picture = tmpdir/"hosts.mp4"
        subprocess.run(["ffmpeg","-y","-v","error","-xerror","-i",str(audio),"-af","loudnorm=I=-16:TP=-1.5:LRA=11","-ar","48000","-ac","2","-c:a","pcm_s16le",str(normalized)],check=True,timeout=max(120,round(duration*3)))
        hosts = (_cutout(male_source),_cutout(female_source))
        panels = _host_variants(hosts,size,portrait)
        with subprocess.Popen(["ffmpeg","-y","-v","error","-f","rawvideo","-pix_fmt","rgb24","-s",f"{size[0]}x{size[1]}","-r",str(FPS),"-i","-","-an","-c:v","libx264","-preset","veryfast","-crf","21","-pix_fmt","yuv420p",str(picture)],stdin=subprocess.PIPE) as encoder:
            assert encoder.stdin is not None
            peak = max(1.,float(np.percentile(raw_energy,92)))
            for frame,speaker in enumerate(speakers):
                energy = float(np.clip(raw_energy[frame]/peak,0.,1.))
                canvas = _studio_canvas(size,*hosts,speaker,energy,float(voiced[frame]),portrait,frame,duration,title,panels)
                encoder.stdin.write(canvas.tobytes())
            encoder.stdin.close()
            if encoder.wait()!=0:
                raise RuntimeError("Podcast studio picture encoding failed")
        subprocess.run(["ffmpeg","-y","-v","error","-xerror","-i",str(picture),"-i",str(normalized),"-map","0:v:0","-map","1:a:0","-r",str(FPS),"-c:v","copy","-c:a","aac","-b:a","160k","-shortest","-movflags","+faststart",str(output)],check=True,timeout=max(180,round(duration*10)))
    return output
