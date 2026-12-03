"""Add restrained, speech-timed upper-body movement to the neural face performance."""
import math
import subprocess
import wave

import numpy as np
from PIL import Image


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
                        mesh = motion_mesh(size, portrait, accent, breath)
                        picture = Image.frombytes("RGB", size, pixels)
                        writer.stdin.write(picture.transform(size, Image.Transform.MESH, mesh,
                                           Image.Resampling.BILINEAR).tobytes())
                finally:
                    writer.stdin.close()
                if writer.wait():
                    raise RuntimeError("Unable to encode presenter body movement")
        finally:
            reader.stdout.close()
        if reader.wait():
            raise RuntimeError("Unable to decode presenter performance")
