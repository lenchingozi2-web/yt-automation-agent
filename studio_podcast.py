"""CPU-first Podcast Studio compositor with one continuous two-host room set."""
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
DEFAULT_CUTAWAY_SECONDS = 4.0
_BACKGROUND_CACHE: dict[tuple[int, int], Image.Image] = {}
_REMBG_SESSION = None

class PodcastAvatarProvider(Protocol):
    def render(self, audio: Path, output: Path, host_a: Path, host_b: Path, ratio: str) -> Path: ...

def _probe_seconds(path: Path) -> float:
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)], text=True)
    return max(.5, float(result.strip()))

def _audio_windows(path: Path, frames: int) -> tuple[np.ndarray, np.ndarray]:
    rate = 16000
    decoded = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ar", str(rate), "-ac", "1", "-"])
    samples = np.frombuffer(decoded, dtype="<i2").astype(np.float32)
    energy = np.zeros(frames, dtype=np.float32)
    for index in range(frames):
        chunk = samples[round(index * rate / FPS):round((index + 1) * rate / FPS)]
        energy[index] = float(np.sqrt(np.mean(chunk ** 2))) if chunk.size else 0.0
    floor, peak = max(80., float(np.percentile(energy, 30))), max(81., float(np.percentile(energy, 92)))
    voiced = np.clip((energy - floor) / (peak - floor), 0., 1.)
    return np.convolve(voiced, np.ones(7, dtype=np.float32) / 7, mode="same").astype(np.float32), energy

def _speaker_windows_from_voiced(voiced: np.ndarray) -> list[int]:
    speaker, result, next_switch = 0, [], 4. * FPS
    for frame, value in enumerate(voiced):
        if frame >= next_switch and value > .22:
            speaker = 1 - speaker
            next_switch = frame + (2.5 + 4.5 * (.5 + .5 * math.sin(frame / 97))) * FPS
        result.append(speaker if value > .08 else -1)
    return result

def speaker_windows(path: Path, frames: int) -> list[int]:
    return _speaker_windows_from_voiced(_audio_windows(path, frames)[0])

def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                  "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"]
    for candidate in candidates:
        if Path(candidate).is_file(): return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()

def _cutout(source: Path) -> Image.Image:
    """Load a bundled alpha cutout or cache a CPU-rembg cutout for custom hosts."""
    assets = Path(__file__).resolve().parent / "public/assets/podcast-sets"
    bundled = {"user_host_avatar.jpg": assets / "host_a_cutout.png", "female_co_presenter.jpg": assets / "host_b_cutout.png"}.get(source.name)
    if bundled and bundled.is_file():
        with Image.open(bundled) as image: return image.convert("RGBA")
    with Image.open(source) as image:
        result = image.copy() if image.mode == "RGBA" and image.getchannel("A").getextrema()[0] < 255 else None
    if result is None:
        cache = Path(os.getenv("STUDIO_PODCAST_CUTOUT_CACHE", str(Path(__file__).resolve().parent / ".podcast-cutouts")))
        cache.mkdir(parents=True, exist_ok=True)
        cached = cache / (hashlib.sha256(source.read_bytes()).hexdigest() + ".png")
        if cached.is_file():
            with Image.open(cached) as image: result = image.convert("RGBA")
        else:
            try: from rembg import new_session, remove
            except ImportError as error: raise RuntimeError("Install requirements-podcast.txt to remove custom Podcast host backgrounds.") from error
            global _REMBG_SESSION
            if _REMBG_SESSION is None: _REMBG_SESSION = new_session("u2netp")
            from io import BytesIO
            result = Image.open(BytesIO(remove(source.read_bytes(), session=_REMBG_SESSION))).convert("RGBA")
            result.save(cached, format="PNG", optimize=True)
    bbox = result.getchannel("A").point(lambda value: 255 if value > 5 else 0).getbbox()
    return result.crop(bbox) if bbox else result

def _background(size: tuple[int, int]) -> Image.Image:
    cached = _BACKGROUND_CACHE.get(size)
    if cached is not None: return cached.copy()
    width, height = size
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    x = np.linspace(-1, 1, width, dtype=np.float32)[None, :]
    vignette = np.clip(1 - .25 * (x*x + (y*1.7-.8)**2), .62, 1)
    pixels = np.zeros((height, width, 3), dtype=np.uint8)
    pixels[:,:,0] = np.clip((45+46*(1-y))*vignette,0,255)
    pixels[:,:,1] = np.clip((31+32*(1-y))*vignette,0,255)
    pixels[:,:,2] = np.clip((28+23*(1-y))*vignette,0,255)
    room = Image.fromarray(pixels, "RGB").convert("RGBA")
    wall_end = round(height*.74)
    draw = ImageDraw.Draw(room, "RGBA")
    spacing = max(20, width//42)
    for i, x_pos in enumerate(range(0,width,spacing)):
        tone = 18 if i%2 else 7
        draw.rectangle((x_pos,round(height*.04),x_pos+max(3,spacing//5),wall_end),fill=(6+tone,7+tone,8+tone,115))
    shelf_y=round(height*.40)
    draw.rectangle((0,shelf_y,width,shelf_y+max(5,height//90)),fill=(106,61,37,150))
    draw.rectangle((0,shelf_y+height//45,width,shelf_y+height//45+max(3,height//180)),fill=(16,12,13,155))
    glow=Image.new("RGBA",size,(0,0,0,0)); gd=ImageDraw.Draw(glow)
    for cx in (round(width*.12),round(width*.88)):
        gd.ellipse((cx-width*.11,height*.07,cx+width*.11,height*.56),fill=(244,154,83,50))
        gd.ellipse((cx-width*.027,height*.22,cx+width*.027,height*.29),fill=(255,205,133,165))
    room=Image.alpha_composite(room,glow.filter(ImageFilter.GaussianBlur(max(18,width//55))))
    draw=ImageDraw.Draw(room,"RGBA")
    draw.rectangle((0,wall_end,width,height),fill=(19,15,16,255))
    draw.rectangle((0,wall_end,width,wall_end+max(3,height//260)),fill=(181,107,62,100))
    _BACKGROUND_CACHE[size]=room
    return room.copy()

def _host_variants(hosts: tuple[Image.Image,Image.Image], size: tuple[int,int], portrait: bool):
    width,height=size
    heights=(.58,.53) if portrait else (.90,.74)
    variants={}
    for index, source in enumerate(hosts):
        h=round(height*heights[index]); w=max(2,round(source.width*h/source.height))
        fitted=source.resize((w,h),Image.Resampling.LANCZOS)
        for active in (0,1):
            lit=ImageEnhance.Brightness(fitted).enhance(1.025 if active else .92)
            for bucket, zoom in enumerate((1.,1.02,1.04)):
                variants[index,active,bucket]=lit.resize((round(w*zoom),round(h*zoom)),Image.Resampling.LANCZOS)
    return variants

def _studio_canvas(size: tuple[int,int], left: Image.Image, right: Image.Image, active: int, energy: float, voiced: float,
                   portrait: bool, frame: int, duration: float, title: str,
                   host_panels: dict[tuple[int,int,int],Image.Image] | None=None) -> Image.Image:
    width,height=size; canvas=_background(size); time_s=frame/FPS
    heights=(.58,.53) if portrait else (.90,.74)
    anchors=((round(-.10*width),round(.12*height)),(round(.46*width),round(.12*height))) if portrait else ((round(-.08*width),round(.01*height)),(round(.65*width),round(.08*height)))
    for index,(host,(x,y)) in enumerate(zip((left,right),anchors)):
        bucket=min(2,max(0,round(energy*2))); is_active=int(active==index)
        h=round(height*heights[index]); base_w=round(host.width*h/host.height)
        if host_panels is None:
            zoom=1+.02*bucket+(.02*energy if is_active else 0)
            rendered=host.resize((round(base_w*zoom),round(h*zoom)),Image.Resampling.LANCZOS)
            rendered=ImageEnhance.Brightness(rendered).enhance(1.025 if is_active else .92)
        else: rendered=host_panels[index,is_active,bucket]
        dx=round(math.sin(time_s*.43+index)*max(1,width//600)) if is_active else 0
        canvas.alpha_composite(rendered,(x+dx-(rendered.width-base_w)//2,y-(rendered.height-h)//2))
    draw=ImageDraw.Draw(canvas,"RGBA")
    desk_y=round(height*(.71 if portrait else .70)); bevel=max(22,height//24)
    band_y=round(height*(.855 if portrait else .835)); band_h=round(height*(.105 if portrait else .125))
    draw.rectangle((0,desk_y,width,height),fill=(19,15,16,255))
    draw.rectangle((0,desk_y,width,band_y),fill=(78,42,29,255))
    draw.polygon([(0,desk_y),(round(width*.08),desk_y-bevel),(round(width*.92),desk_y-bevel),(width,desk_y)],fill=(139,78,45,255))
    draw.rectangle((0,desk_y,width,desk_y+max(10,height//40)),fill=(78,42,29,255))
    draw.rectangle((0,desk_y+max(10,height//40),width,desk_y+max(12,height//35)),fill=(24,18,18,255))
    draw.line((round(width*.08),desk_y-bevel+3,round(width*.92),desk_y-bevel+3),fill=(237,166,106,105),width=max(2,height//480))
    draw.rectangle((round(width*.035),band_y,round(width*.965),band_y+band_h),fill=(9,12,18,232))
    draw.rectangle((round(width*.035),band_y,round(width*.042),band_y+band_h),fill=(231,177,102,255))
    name="LENXIQ HOST" if active==0 else "CO-PRESENTER" if active==1 else "TWO-HOST PODCAST"
    title_font=_font(max(15,round(height*(.025 if portrait else .033))),True)
    sub_font=_font(max(12,round(height*(.016 if portrait else .021))))
    tx=round(width*.065); title_text=" ".join(str(title or "Podcast Studio").split()) or "Podcast Studio"
    while title_text and draw.textbbox((0,0),title_text,font=title_font)[2]>width*.70: title_text=title_text[:-2].rstrip()+"…"
    draw.text((tx,band_y+round(band_h*.17)),title_text,font=title_font,fill=(255,244,221,255))
    elapsed=min(duration,frame/FPS)
    draw.text((tx,band_y+round(band_h*.62)),f"{name}  ·  {int(elapsed//60):02d}:{int(elapsed%60):02d}",font=sub_font,fill=(203,190,172,245))
    meter_x=round(width*.81); meter_y=band_y+band_h//2; step=max(6,round(width*.012))
    for index in range(10):
        pulse=max(.12,abs(math.sin(time_s*5+index*.7)))*(.28+.72*energy); bar_h=max(4,round(height*.026*pulse)); xx=meter_x+index*step
        if xx<round(width*.95): draw.rounded_rectangle((xx,meter_y-bar_h,xx+max(3,step//3),meter_y+bar_h),radius=max(2,step//6),fill=(131,205,175,205 if voiced>.08 else 95))
    return canvas.convert("RGB")

def render_podcast_thumbnail(host_a: Path, host_b: Path, output: Path, *, title: str="Podcast Studio", ratio: str="16:9") -> Path:
    portrait=ratio=="9:16"; size=(720,1280) if portrait else (1280,720); hosts=(_cutout(host_a),_cutout(host_b))
    canvas=_studio_canvas(size,*hosts,active=-1,energy=.22,voiced=0,portrait=portrait,frame=0,duration=0,title=title,host_panels=_host_variants(hosts,size,portrait))
    ImageDraw.Draw(canvas).text((round(size[0]*.055),round(size[1]*.055)),"LENXIQ PODCAST STUDIO",font=_font(max(17,size[0]//34),True),fill=(255,211,146))
    canvas.save(output,format="JPEG",quality=94,optimize=True)
    return output

def render_podcast_studio(audio: Path, output: Path, *, male_source: Path, female_source: Path, ratio: str="16:9",
                          cutaways: list[dict] | None=None, title: str="Podcast Studio",
                          avatar_provider: PodcastAvatarProvider | None=None) -> Path:
    """Render a full-resolution 1080p shared-set master and mux normalized source audio."""
    portrait=ratio=="9:16"; size=(1080,1920) if portrait else (1920,1080); duration=_probe_seconds(audio)
    if avatar_provider is not None: return avatar_provider.render(audio,output,male_source,female_source,ratio)
    frames=max(1,round(duration*FPS)); voiced,raw_energy=_audio_windows(audio,frames); speakers=_speaker_windows_from_voiced(voiced)
    with tempfile.TemporaryDirectory(prefix="podcast-studio-") as tmp:
        tmpdir=Path(tmp); normalized=tmpdir/"normalized.wav"; picture=tmpdir/"hosts.mp4"
        subprocess.run(["ffmpeg","-y","-v","error","-xerror","-i",str(audio),"-af","loudnorm=I=-16:TP=-1.5:LRA=11","-ar","48000","-ac","2","-c:a","pcm_s16le",str(normalized)],check=True,timeout=max(120,round(duration*3)))
        hosts=(_cutout(male_source),_cutout(female_source)); panels=_host_variants(hosts,size,portrait)
        with subprocess.Popen(["ffmpeg","-y","-v","error","-f","rawvideo","-pix_fmt","rgb24","-s",f"{size[0]}x{size[1]}","-r",str(FPS),"-i","-","-an","-c:v","libx264","-preset","veryfast","-crf","21","-pix_fmt","yuv420p",str(picture)],stdin=subprocess.PIPE) as encoder:
            assert encoder.stdin is not None
            peak=max(1.,float(np.percentile(raw_energy,92)))
            for frame,speaker in enumerate(speakers):
                energy=float(np.clip(raw_energy[frame]/peak,0.,1.))
                canvas=_studio_canvas(size,*hosts,speaker,energy,float(voiced[frame]),portrait,frame,duration,title,panels)
                encoder.stdin.write(canvas.tobytes())
            encoder.stdin.close()
            if encoder.wait()!=0: raise RuntimeError("Podcast studio picture encoding failed")
        subprocess.run(["ffmpeg","-y","-v","error","-xerror","-i",str(picture),"-i",str(normalized),"-map","0:v:0","-map","1:a:0","-r",str(FPS),"-c:v","copy","-c:a","aac","-b:a","160k","-shortest","-movflags","+faststart",str(output)],check=True,timeout=max(180,round(duration*10)))
    return output
