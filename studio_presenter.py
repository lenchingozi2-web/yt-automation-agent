"""Seated speech-driven presenter, with the original CTA/fallback shot policy.

Neural head pose and expression are combined with speech-timed seated body motion. It reads
final narration PCM; its own audio is discarded so the original voice stays in sync.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import wave
from PIL import Image
from studio_presenter_motion import animate_body

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "brand/presenter_seated.webp"
PORTRAIT_SOURCE = ROOT / "brand/presenter_seated_portrait.webp"
VERSION = "seated-neural-host-v2"
_MODEL_LOCK = threading.Lock()


def _run(command, **kwargs):
    try:
        subprocess.run(command, check=True, timeout=kwargs.pop("timeout", 180), **kwargs)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Speech-driven presenter rendering failed; the static portrait was not substituted.") from exc


def runtime():
    root = Path(os.environ.get("STUDIO_PRESENTER_HOME", ROOT / ".presenter-runtime/SadTalker")).resolve()
    # Keep the venv launcher path: resolving its symlink selects system Python
    # and discards the isolated site-packages that contain the neural model.
    python = Path(os.environ.get("STUDIO_PRESENTER_PYTHON", ROOT / ".presenter-runtime/venv/bin/python")).absolute()
    if not python.is_file() or not (root / "inference.py").is_file():
        raise RuntimeError("Speech-driven presenter runtime is missing. Run scripts/prepare_presenter.sh before rendering.")
    return root, python


def extract_window(pcm, output, start_frame, frames, *, context=6):
    """Sample-exact final speech, with 200ms context trimmed after inference."""
    if start_frame < 0 or frames <= 0:
        raise ValueError("Invalid presenter frame range")
    with wave.open(str(pcm), "rb") as source:
        rate = source.getframerate()
        sample_bytes = source.getnchannels() * source.getsampwidth()
        first = round((start_frame-context)*rate/30)
        last = round((start_frame+frames+context)*rate/30)
        begin = max(0, first)
        source.setpos(min(source.getnframes(), begin))
        samples = b"\0" * (max(0, -first)*sample_bytes)
        samples += source.readframes(max(0, last-begin))
        samples += b"\0" * max(0, (last-first)*sample_bytes-len(samples))
        with wave.open(str(output), "wb") as target:
            target.setparams(source.getparams())
            target.writeframes(samples)


def validate_clip(path, frames, size):
    result = subprocess.check_output(["ffprobe", "-v", "error", "-count_frames",
        "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_read_frames,avg_frame_rate",
        "-of", "json", str(path)], timeout=60)
    streams = json.loads(result)["streams"]
    if not streams:
        raise RuntimeError("Presenter output has no video stream")
    stream = streams[0]
    if (int(stream["nb_read_frames"]) != frames or (stream["width"], stream["height"]) != size
            or stream["avg_frame_rate"] != "30/1"):
        raise RuntimeError("Presenter output failed frame-count, size or sync validation")


def presenter_clip(path, pcm, start_frame, frames, portrait, *, phonemes=()):
    path, pcm = Path(path), Path(pcm)
    root, python = runtime()
    size = (432, 768) if portrait else (768, 432)
    source = PORTRAIT_SOURCE if portrait else SOURCE
    profile = VERSION + ("-portrait-v2" if portrait else "")
    digest = hashlib.sha256(profile.encode()+source.read_bytes())
    with tempfile.TemporaryDirectory(prefix="host-", dir=path.parent) as temporary:
        # Inference runs with the model checkout as cwd; all media paths cross that boundary.
        temporary = Path(temporary).resolve()
        audio = temporary / "speech.wav"
        extract_window(pcm, audio, start_frame, frames)
        digest.update(audio.read_bytes())
        digest.update(str(portrait).encode())
        receipt = path.with_suffix(".host.json")
        key = digest.hexdigest()
        if path.is_file() and receipt.is_file() and receipt.read_text() == key:
            validate_clip(path, frames, size)
            return path
        results = temporary / "result"
        # Compact repository assets; the upstream compositor accepts PNG/JPEG.
        model_source = temporary / ("source-portrait.png" if portrait else "source.png")
        with Image.open(source) as picture:
            if portrait:
                # Give face fitting the final composition, without the surplus wall and floor.
                picture = picture.crop((170, 400, 770, 1466))
            picture.convert("RGB").save(model_source)
        command = [str(python), "inference.py", "--source_image", str(model_source),
            "--driven_audio", str(audio), "--result_dir", str(results),
            "--checkpoint_dir", str(root/"checkpoints"), "--preprocess", "full",
            "--size", "256", "--batch_size", "1", "--expression_scale", "1.07" if portrait else "1.0", "--cpu"]
        environment = {**os.environ, "OMP_NUM_THREADS": "2", "MKL_NUM_THREADS": "2"}
        # Encoders may run in parallel; neural model copies must not compete for RAM.
        with _MODEL_LOCK:
            _run(command, cwd=root, env=environment, timeout=max(600, round(frames/30*270)))
        outputs = list(results.glob("*.mp4"))
        if len(outputs) != 1:
            raise RuntimeError("Presenter model did not return one completed video")
        width, height = size
        # Dedicated vertical composition keeps torso and both hands visible.
        filters = (f"fps=30,trim=start=0.2,setpts=PTS-STARTPTS,"
                   f"scale={width}:{height}:flags=lanczos,setsar=1")
        partial = temporary / "encoded.mp4"
        _run(["ffmpeg", "-y", "-v", "error", "-i", str(outputs[0]),
            "-vf", filters, "-frames:v", str(frames), "-an", "-c:v", "libx264",
            "-r", "30", "-fps_mode", "cfr", "-threads", "1", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", str(partial)])
        performed = temporary / "performance.mp4"
        animate_body(partial, performed, audio, frames, size, portrait, start_frame)
        validate_clip(performed, frames, size)
        performed.replace(path)
        receipt.write_text(key)
    return path
