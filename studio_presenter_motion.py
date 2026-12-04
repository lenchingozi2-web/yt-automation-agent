"""Add restrained, speech-timed upper-body movement to the neural face performance."""
import math
import subprocess
import wave

import numpy as np
from functools import lru_cache
from PIL import Image, ImageDraw, ImageFilter


def speech_accents(audio, frames):
    with wave.open(str(audio), "rb") as wav:
        rate = wav.getframerate()
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        samples = samples.reshape(-1, wav.getnchannels()).astype(np.float32)
    # The inference audio includes six context frames before the visible shot.
    power = []
    for index in range(frames):
        part = samples[round((index + 6) * rate / 30):round((index + 7) * rate / 30)]
        power.append(float(np.sqrt(np.mean(part * part))) if part.size else 0)
    energy = np.asarray(power) / max(350, np.percentile(power, 85))
    accents = np.zeros(frames)
    last = -21
    for i, level in enumerate(energy):
        if level > .65 and i - last >= 21 and level > np.mean(energy[max(0, i-6):i+1]) + .12:
            last = i
            for j in range(max(0, i-3), min(frames, i+17)):
                accents[j] += math.exp(-((j-i-4)/6)**2) * min(1.3, level)
    return accents


@lru_cache(maxsize=1)
def portrait_motion_mask(size):
    # Coordinates in the final 432x768 seated shot. The resting hand and the
    # desk are outside the mask. Feather inside the outline to pin the edges.
    mask = Image.new("L", (432, 768))
    draw = ImageDraw.Draw(mask)
    draw.polygon([(181,228),(191,221),(244,221),(259,230),(328,256),
                  (350,299),(366,342),(386,387),(386,408),(371,428),
                  (346,451),(314,457),(271,459),(261,450),(267,439),
                  (263,434),(282,421),(275,408),(279,403),(301,410),
                  (321,418),(337,399),(320,377),(309,354),(302,414),
                  (141,415),(130,353),(96,396),(95,409),(57,426),
                  (42,408),(43,382),(64,345),(87,301),(119,254)], fill=255)
    soft = mask.filter(ImageFilter.GaussianBlur(2))
    return Image.composite(soft, Image.new("L", mask.size), mask).resize(size)


def portrait_mesh(size, accent, breath):
    width,height = size
    def point(x,y):
        # Rotate the expressive hand around the cuff. The elbow and resting
        # fingertips provide stable contacts through each small phrase beat.
        u,v = x*432/width, y*768/height
        arm = math.exp(-((u-302)/69)**4 - ((v-434)/43)**4)
        angle = .042*accent*arm
        dx,dy = u-347,v-438
        chest = math.exp(-((u-218)/113)**4 - ((v-305)/80)**4)
        return (x+(dx*(math.cos(angle)-1)+dy*math.sin(angle)+.50*breath*chest)*width/432,
                y+(-dx*math.sin(angle)+dy*(math.cos(angle)-1)+.86*breath*chest)*height/768)
    xs=list(range(0,width,12))+[width]
    ys=list(range(0,height,12))+[height]
    grid={(x,y):point(x,y) for x in xs for y in ys}
    return [((l,t,r,b),(*grid[l,t],*grid[l,b],*grid[r,b],*grid[r,t]))
            for l,r in zip(xs,xs[1:]) for t,b in zip(ys,ys[1:])]


def motion_mesh(size, portrait, accent, breath):
    width, height = size
    # Landmark positions in the two final seated compositions.
    shoulder, wrist = (.34, .57) if portrait else (.445, .86)
    # Mappings are inverse displacements; desk, room and lower border stay fixed.
    def source(x, y):
        u, v = x/width, y/height
        chest = math.exp(-((u-.5)/.18)**4 - ((v-shoulder)/.15)**4)
        hand = math.exp(-((u-(.69 if portrait else .625))/.073)**2 - ((v-wrist)/.09)**2)
        other = math.exp(-((u-(.28 if portrait else .36))/.07)**2 - ((v-wrist)/.075)**2)
        return (x-width*(.0024*chest*breath+.0035*hand*accent),
                y+height*(.004*chest*breath+.017*hand*accent+.004*other*accent))
    xs = list(range(0, width, 24)) + [width]
    ys = list(range(0, height, 24)) + [height]
    grid = {(x,y):source(x,y) for x in xs for y in ys}
    return [((l,t,r,b), (*grid[l,t],*grid[l,b],*grid[r,b],*grid[r,t]))
            for l,r in zip(xs,xs[1:]) for t,b in zip(ys,ys[1:])]


def animate_body(source, output, audio, frames, size, portrait, start_frame):
    width,height = size
    accents = speech_accents(audio, frames)
    with subprocess.Popen(["ffmpeg","-v","error","-i",str(source),"-f","rawvideo",
                           "-pix_fmt","rgb24","-threads","1","pipe:1"], stdout=subprocess.PIPE) as reader:
        try:
            with subprocess.Popen(["ffmpeg","-v","error","-y","-f","rawvideo","-pixel_format","rgb24",
                        "-video_size",f"{width}x{height}","-framerate","30","-i","pipe:0","-an",
                        "-c:v","libx264","-threads","1","-preset","veryfast","-pix_fmt","yuv420p",str(output)],
                        stdin=subprocess.PIPE) as writer:
                try:
                    for index, accent in enumerate(accents):
                        pixels = reader.stdout.read(width*height*3)
                        if len(pixels) != width*height*3:
                            raise RuntimeError("Neural presenter video ended before its narration")
                        breath = math.sin((start_frame+index)/30*1.45) + .28*accent
                        mesh = portrait_mesh(size, accent, breath) if portrait else motion_mesh(size, False, accent, breath)
                        picture = Image.frombytes("RGB", size, pixels)
                        moved = picture.transform(size, Image.Transform.MESH, mesh, Image.Resampling.BILINEAR)
                        if portrait:
                            moved = Image.composite(moved, picture, portrait_motion_mask(size))
                        writer.stdin.write(moved.tobytes())
                finally:
                    writer.stdin.close()
                if writer.wait():
                    raise RuntimeError("Unable to encode presenter body movement")
        finally:
            reader.stdout.close()
        if reader.wait():
            raise RuntimeError("Unable to decode presenter performance")
