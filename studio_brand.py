"""Reusable channel artwork and narration-driven presenter animation."""
import io
import math
import json
import re
import subprocess
import wave
from dataclasses import dataclass

import numpy as np
from functools import lru_cache
from pathlib import Path
from statistics import quantiles

from PIL import Image, ImageDraw, ImageFont, ImageOps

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


# The presenter is a photographic, audio-driven portrait, not a separate
# audio/video generator. All geometry is in this particular 800px source.
PRESENTER_VERSION = "studio-host-v4"


@lru_cache(maxsize=1)
def _studio_face():
    with Image.open(ASSETS / "presenter_studio.webp") as source:
        return source.convert("RGB").resize((800, 800), Image.Resampling.LANCZOS)


@lru_cache(maxsize=1)
def _studio_matte():
    with Image.open(ASSETS / "presenter_matte.png") as source:
        return source.convert("L").copy()


@lru_cache(maxsize=1)
def _studio_background():
    with Image.open(ASSETS / "presenter_background.webp") as source:
        return ImageOps.fit(source.convert("RGB"), (768, 432), Image.Resampling.LANCZOS)


@dataclass(frozen=True)
class MouthPose:
    kind: str
    opening: float
    width: float
    teeth: float
    curve: float
    jaw: float


REST = MouthPose("open", 0, .93, 0, .85, 0)


def _mix(a, b, amount):
    q = min(1., max(0., amount))
    return MouthPose(a.kind, *(x+(y-x)*q for x,y in zip(
        (a.opening,a.width,a.teeth,a.curve,a.jaw),
        (b.opening,b.width,b.teeth,b.curve,b.jaw))))


def _smooth(q):
    q = np.clip(q, 0., 1.)
    return q*q*(3-2*q)


def _sample(image, x, y):
    """Subpixel interpolation; no integer-strip snapping between visemes."""
    a=np.asarray(image)
    x=np.clip(x,0,a.shape[1]-1.001)
    y=np.clip(y,0,a.shape[0]-1.001)
    ix=x.astype(np.int32)
    iy=y.astype(np.int32)
    dx=(x-ix)[...,None]
    dy=(y-iy)[...,None]
    return ((a[iy,ix]*(1-dx)+a[iy,ix+1]*dx)*(1-dy)
            +(a[iy+1,ix]*(1-dx)+a[iy+1,ix+1]*dx)*dy)


def _speaking_face(face, pose):
    """Continuous inverse warp of lips, real photographed teeth and jaw."""
    if isinstance(pose, tuple):
        kind, opening=pose
        pose=MouthPose(kind, opening, {"round":.78,"wide":1.06,"teeth":1.0}.get(kind,.93),
                       .93 if opening else 0, {"round":1.5,"wide":.65}.get(kind,.85), opening*.25)
    result=face.copy()
    x0,y0,x1,y1=307,291,493,446
    y,x=np.mgrid[y0:y1,x0:x1].astype(np.float32)
    # Mouth-corner movement decreases smoothly into cheeks and chin.
    dy=_smooth((y-291)/25)*_smooth((391-y)/35)
    # Monotonically map corners to their target width and then ease back
    # to the original cheek. Never fold or duplicate a strip of beard.
    delta=x-400
    mapped=np.sign(delta)*np.interp(np.abs(delta),[0,58*pose.width,92],[0,58,92])
    sx=x+(mapped-delta)*dy
    t=np.clip((sx-342)/116,0,1)
    profile=np.maximum(0,np.sin(np.pi*t))
    top=331-4*t+2.2*profile
    gap=np.maximum(.06,12*profile**.72)
    bottom=top+gap
    wanted=pose.opening*profile**pose.curve
    upper=top-max(0,pose.opening-12)*.16*profile
    lower=upper+wanted
    exposed=np.minimum(wanted,np.minimum(gap*pose.teeth,wanted))
    teeth_end=upper+exposed
    # The upper lip and lower lip move independently; jaw influence carries
    # into the beard instead of leaving a moving mouth pasted on a static chin.
    sy=np.where(y<upper, y0+(y-y0)*(top-y0)/np.maximum(1,upper-y0),
        np.where(y<teeth_end,top+(y-upper)*gap/np.maximum(.1,exposed),
        np.where(y<lower,bottom, bottom+(y-lower)*(y1-bottom)/np.maximum(1,y1-lower))))
    jaw_weight=_smooth((y-lower)/25)*_smooth((y1-y)/45)*profile
    sy-=pose.jaw*.42*jaw_weight
    # At lip corners and outside the mouth, leave the photographic texture
    # untouched vertically; the transition fades smoothly into the cheeks.
    sy=y+(sy-y)*_smooth(profile/.22)
    pixels=_sample(face,sx,sy)
    cavity=(y>=teeth_end)&(y<lower)&(profile>.02)
    q=np.clip((y-teeth_end)/np.maximum(1,lower-teeth_end),0,1)
    # Shaded oral cavity, borrowing warm colour from the source, with soft
    # falloff at the corners; teeth remain the individual photographed teeth.
    shade=np.stack((37+32*q,13+13*q,14+15*q),axis=-1)*(0.55+.45*profile[...,None])
    pixels[cavity]=shade[cavity]
    pixels=np.uint8(np.clip(pixels,0,255))
    result.paste(Image.fromarray(pixels),(x0,y0))
    return result


@lru_cache(maxsize=1)
def _presenter_faces():
    # Small diagnostic pose library. The actual render uses continuous poses.
    face=_studio_face()
    return {(shape,level):_speaking_face(face,(shape,level))
            for shape in ("open","round","wide","teeth") for level in (0,3,6,10,14,19,24)}


def _eyes(face, amount, gaze_x=0., gaze_y=0., right_amount=None):
    """Shift iris/sclera inside a stable eyelid contour, then close real lids."""
    result=face.copy()
    for cx,cy,half,close in [(335,227,31,amount),(459,222,30,amount if right_amount is None else right_amount)]:
        y0,y1=cy-25,cy+25
        x0,x1=cx-half-4,cx+half+5
        y,x=np.mgrid[y0:y1,x0:x1].astype(np.float32)
        ellipse=np.maximum(0,1-((x-cx)/half)**2)**.58
        upper=cy-10*ellipse
        lower=cy+9*ellipse
        # Tiny horizontal/vertical saccades with stationary corners/lids.
        gaze_weight=_smooth((1-((x-cx)/(half*.86))**2-((y-cy)/10)**2)*2)
        sx=x-gaze_x*gaze_weight
        closure=np.clip(close,0,1)
        slit=np.maximum(0,lower-upper-0.7)
        new_top=upper+slit*closure*.82
        new_bottom=lower-slit*closure*.18
        sy=np.where(y<new_top,y0+(y-y0)*(upper-y0)/np.maximum(.1,new_top-y0),
            np.where(y<new_bottom,upper+(y-new_top)*(lower-upper)/np.maximum(.1,new_bottom-new_top),
            lower+(y-new_bottom)*(y1-lower)/np.maximum(.1,y1-new_bottom)))
        sy-=gaze_y*gaze_weight*(1-closure)
        sy=y+(sy-y)*_smooth(ellipse/.2)
        result.paste(Image.fromarray(np.uint8(np.clip(_sample(face,sx,sy),0,255))),(x0,y0))
    return result


def _blink(face, amount):
    return _eyes(face,amount)


def _head_motion(face, seconds):
    # Gently move head/neck, not the backdrop or shoulder width.
    drift=3.2*math.sin(seconds*1.31)+1.5*math.sin(seconds*.71)
    nod=2.6*math.sin(seconds*1.93+.25)+.65*math.sin(seconds*2.7)
    tilt=.012*math.sin(seconds*1.12+.2)
    def mapped(x,y):
        w=max(0,1-((x-400)/285)**4)*max(0,1-((y-230)/280)**4)
        return (max(0,min(800,x-w*(drift+tilt*(y-230)))),
                max(0,min(800,y-w*(nod-tilt*(x-400)))))
    mesh=[]
    for y in range(0,800,40):
        for x in range(0,800,40):
            mesh.append(((x,y,x+40,y+40),(*mapped(x,y),*mapped(x,y+40),*mapped(x+40,y+40),*mapped(x+40,y))))
    return face.transform((800,800),Image.Transform.MESH,mesh,Image.Resampling.BICUBIC)


# Original picture and matte use precisely the same single camera scale.
# No nonlinear stretch; a separately photographed studio fills the sides.
LANDSCAPE_CROP_HEIGHT=590
LANDSCAPE_SCALE=416/LANDSCAPE_CROP_HEIGHT


def _frame_studio(face, portrait):
    if portrait:
        return face.crop((175,0,625,800)).resize((432,768),Image.Resampling.LANCZOS).convert("RGB")
    canvas=_studio_background().copy()
    if face.mode!="RGBA":
        face=face.copy()
        face.putalpha(_studio_matte())
    width=round(800*LANDSCAPE_SCALE)
    foreground=face.crop((0,0,800,LANDSCAPE_CROP_HEIGHT)).resize((width,416),Image.Resampling.LANCZOS)
    canvas.paste(foreground,((768-width)//2,16),foreground)
    return canvas


def _eye_motion(t):
    # Irregular short blinks and held eye contact, with small, eased gaze
    # changes rather than periodic wandering or constantly moving eyeballs.
    period=15.4
    cycle=t%period
    blinks=(1.24,4.26,7.85,10.1,13.72)
    def blink(offset):
        return max((math.sin(math.pi/2*max(0,1-abs(cycle-b-offset)/.105))**.7 for b in blinks), default=0.)
    holds=((0.,0.,0.),(2.1,-1.55,.5),(4.85,.65,-.35),(8.2,1.9,.25),
           (10.65,-.4,.45),(13.1,0.,0.),(15.4,0.,0.))
    gx=gy=0.
    for i in range(1,len(holds)):
        if cycle<holds[i][0]:
            p,a,b=holds[i-1]
            q=float(_smooth((cycle-p)/.14))
            old=holds[max(0,i-2)]
            gx=old[1]+(a-old[1])*q
            gy=old[2]+(b-old[2])*q
            break
    return blink(0),blink(.012),gx,gy


def _presenter_frame(pose, frame, portrait):
    seconds=(frame+.5)/30
    left,right,gx,gy=_eye_motion(seconds)
    face=_eyes(_speaking_face(_studio_face(),pose),left,gx,gy,right)
    if not portrait:
        face.putalpha(_studio_matte())
    face=_head_motion(face,seconds)
    return _frame_studio(face,portrait)


def read_phonemes(audio, tempo=1):
    """Phoneme timings from Kokoro, mapped to final post-tempo narration."""
    try:
        entries=json.loads(audio.with_suffix(".visemes.json").read_text())
        marks=[(float(a)/tempo,float(b)/tempo,str(p)) for a,b,p in entries
               if 0<=float(a)<float(b)]
        return sorted(marks)
    except (OSError,ValueError,TypeError):
        return []


def _phoneme_target(phoneme):
    p=phoneme.strip("ˈˌːˑ")
    if not p or all(c in "mbp" for c in p) or all(c in ".,!?;:—–…" for c in p):
        return REST
    def target(kind,opening,width,teeth,curve=.85,jaw=None):
        return MouthPose(kind,opening,width,teeth,curve,opening*.35 if jaw is None else jaw)
    if any(c in "fv" for c in p):
        return target("teeth",5,.94,.95,.67,0.5)
    if any(c in "ʃʒ" for c in p):
        return target("round",9,.79,.8,1.3)
    if any(c in "sz" for c in p):
        return target("teeth",4.8,1.03,.94,.6,1)
    if any(c in "θð" for c in p):
        return target("teeth",7.5,.96,.71,.77)
    if any(c in "uʊwʉ" for c in p):
        return target("round",12,.74,.68,1.55)
    if any(c in "oɔɒɵ" for c in p):
        return target("round",20,.83,.79,1.43)
    if any(c in "iɪj" for c in p):
        return target("wide",10,1.04,.95,.63)
    if any(c in "eɛæ" for c in p):
        return target("wide",17,1.025,.95,.72)
    if any(c in "aɑ" for c in p):
        return target("open",26,.98,.99,.85)
    if any(c in "ʌəɐɜɚɝ" for c in p):
        return target("open",17,.91,.95,.92)
    if any(c in "ɹr" for c in p):
        return target("round",7,.85,.83,1.1)
    if any(c in "tdnl" for c in p):
        return target("wide",7,.98,.88,.72)
    return target("open",11,.94,.9,.88)


def _mark_target(mark,t):
    start,end,phoneme=mark
    p=phoneme.strip("ˈˌːˑ")
    # Kokoro may emit a compound IPA token; move through both vowel targets.
    if p in ("aɪ","aʊ","ɔɪ","eɪ","oʊ","əʊ"):
        return _mix(_phoneme_target(p[0]),_phoneme_target(p[1]),float(_smooth((t-start)/(end-start))))
    return _phoneme_target(p)


def phoneme_shape(phoneme):
    p=_phoneme_target(phoneme)
    return p.kind,p.opening


def _resolve_modifiers(marks):
    """Kokoro times IPA stress and length symbols as individual tokens.
    Carry the neighbouring articulatory target through their assigned time
    rather than closing the mouth in the middle of a stressed vowel.
    """
    result=[]
    for i,(start,end,p) in enumerate(marks):
        if p and all(c in "ˈˌːˑ" for c in p):
            direction=1 if p[0] in "ˈˌ" else -1
            neighbour=i+direction
            while 0<=neighbour<len(marks):
                a,b,q=marks[neighbour]
                gap=a-end if direction>0 else start-b
                if gap>.12:
                    break
                if q.strip("ˈˌːˑ"):
                    p=q
                    break
                neighbour+=direction
        result.append((start,end,p))
    return result


def presenter_motion(pcm,start_frame,frames,phonemes=()):
    """Frame-centred IPA poses from final PCM and post-tempo timed phonemes.
    Use short coarticulation windows while preserving consonant closure and
    real silence, with no cumulative smoothing lag or coarse pose snapping.
    """
    activity=[]
    with wave.open(str(pcm),"rb") as audio:
        rate,channels=audio.getframerate(),audio.getnchannels()
        audio.setpos(min(audio.getnframes(),round(start_frame*rate/30)))
        for i in range(frames):
            count=round((start_frame+i+1)*rate/30)-round((start_frame+i)*rate/30)
            samples=np.frombuffer(audio.readframes(count),dtype="<i2").astype(np.float32)
            rms=float(np.sqrt(np.mean(samples*samples))) if len(samples) else 0.
            mono=samples[::channels]
            zcr=float(np.mean((mono[:-1]<0)!=(mono[1:]<0))) if len(mono)>1 else 0.
            activity.append((rms,zcr))
    audible=[r for r,_ in activity if r>=120]
    reference=max(800,quantiles(audible,n=10)[8] if len(audible)>1 else audible[0] if audible else 800)
    marks=[m for m in _resolve_modifiers(phonemes) if m[1]>start_frame/30-.05 and m[0]<(start_frame+frames)/30+.05]
    index=0
    poses=[]
    for i,(rms,zcr) in enumerate(activity):
        t=(start_frame+i+.5)/30
        while index<len(marks) and marks[index][1]<=t:
            index+=1
        if rms<35 and (i==0 or activity[i-1][0]<35) and (i+1==len(activity) or activity[i+1][0]<35):
            # Fully silent padded/paused regions remain at rest, even if a
            # duration estimate places the edge of a phoneme there.
            pose=REST
        elif index<len(marks) and marks[index][0]<=t<marks[index][1]:
            mark=marks[index]
            pose=_mark_target(mark,t)
            if pose.opening:
                # Anticipation and release around adjacent phonemes only;
                # never blend away an exact m/b/p closure.
                for adjacent,dist in ((index-1,t-mark[0]),(index+1,mark[1]-t)):
                    if 0<=adjacent<len(marks) and dist<.045:
                        other=marks[adjacent]
                        gap=mark[0]-other[1] if adjacent<index else other[0]-mark[1]
                        if abs(gap)<.035:
                            pose=_mix(pose,_mark_target(other,t),.46*(1-float(_smooth(dist/.045))))
                # Low-amplitude consonants retain an articulatory pose.
                # Light energy modulation, not a hard gate on unvoiced f/s.
                energy=min(1.,.78+.22*rms/reference)
                pose=MouthPose(pose.kind,pose.opening*energy,pose.width,pose.teeth,pose.curve,pose.jaw*energy)
        elif rms<max(120,reference*.025):
            pose=REST
        else:
            kind="teeth" if zcr>.17 else "wide" if zcr>.065 else "round" if zcr<.013 else "open"
            target=_phoneme_target({"teeth":"s","wide":"i","round":"o","open":"a"}[kind])
            level=math.sqrt(min(1.,rms/reference))
            pose=_mix(target,REST,1-level)
            if poses and poses[-1].opening:
                pose=_mix(pose,poses[-1],.16)
        poses.append(pose)
    return poses


def presenter_poses(pcm,start_frame,frames,phonemes=()):
    """Diagnostic projection of the continuous render poses."""
    return [(p.kind,p.opening) for p in presenter_motion(pcm,start_frame,frames,phonemes)]


def presenter_clip(path, pcm, start_frame, frames, portrait, *, phonemes=()):
    poses = presenter_motion(pcm, start_frame, frames, phonemes)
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
