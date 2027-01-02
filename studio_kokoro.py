"""Offline, quota-free full-precision FP32 Kokoro ONNX narration for LenxiQ Studio.

Shared universally across ALL 5 LenxiQ Studio video modes:
  1. Podcast Studio (`studio_podcast_engine.py`)
  2. Auto-Long (`worker.py` -> `studio_audio.py`)
  3. Auto-Short (`worker.py` -> `studio_audio.py`)
  4. AI Cinema (`worker.py` -> `studio_audio.py`)
  5. Custom Videos (`worker.py` -> `studio_audio.py`)

Model and voices are pinned strictly to the signed upstream model-files-v1.1
full-precision FP32 release (`kokoro-v1.0.onnx` — zero int8 / fp16 quantization).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.request
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

MODEL_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/"
MODEL_FILENAME = "kokoro-v1.0.onnx"
MODEL_PRECISION = "fp32"
VOICES_FILENAME = "voices-v1.0.bin"

FILES = {
    MODEL_FILENAME: ("beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a", 300_000_000),
    VOICES_FILENAME: ("bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d", 20_000_000),
}

DEFAULT_VOICE = "bm_george"
DEFAULT_FEMALE_VOICE = "bf_emma"
DEFAULT_SPEED = 1.09
DEFAULT_PITCH_SEMITONES = 0.0
SENTENCE_PAUSE = 0.20
CLAUSE_PAUSE = 0.075
FRAGMENT_PAUSE = 0.06
VOICE_PROFILE = "studio-fp32-blended-v7"

# Safe float32 peak ceiling (-2.0 dBFS) BEFORE WAV write or overlap mixing
# so Kokoro utterances never silently clip when serialized to 16-bit PCM.
SAFE_HEADROOM_PEAK = 10.0 ** (-2.0 / 20.0)  # ~0.794328
FADE_EDGE_MS = 15.0

VOICE_ALLOWLIST = {
    "af_heart", "af_bella", "af_sarah", "af_nicole", "af_aoede", "af_kore",
    "am_michael", "am_fenrir", "am_puck",
    "bf_emma", "bf_isabella", "bm_george", "bm_daniel",
}

# Canonical smooth, posh voice-embedding blends applied natively across ALL 5 modes.
# Combining UK posh timbre with multi-hour high-grade voices removes synthetic grain.
VOICE_BLENDS: dict[str, tuple[tuple[str, float], ...]] = {
    "bm_george": (("bm_george", 0.78), ("am_michael", 0.22)),
    "bm_daniel": (("bm_daniel", 0.70), ("bm_george", 0.30)),
    "bf_emma": (("bf_emma", 0.65), ("af_heart", 0.35)),
}

ROOT = Path(os.getenv("STUDIO_KOKORO_MODEL_DIR", ".kokoro-models")).expanduser()
MAX_FRAGMENT_WORDS = 52
MAX_FRAGMENT_CHARS = 350


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while fragment := stream.read(1024 * 1024):
            h.update(fragment)
    return h.hexdigest()


def assets_valid(directory: Path = ROOT) -> bool:
    return all(
        (directory / name).is_file()
        and (directory / name).stat().st_size >= smallest
        and _digest(directory / name) == expected
        for name, (expected, smallest) in FILES.items()
    )


def _download(name: str, directory: Path, *, retries: int = 3) -> None:
    expected, minimum = FILES[name]
    target = directory / name
    if target.exists() and target.stat().st_size >= minimum and _digest(target) == expected:
        return
    directory.mkdir(parents=True, exist_ok=True)
    for attempt in range(retries):
        temporary = target.with_suffix(target.suffix + ".download")
        try:
            # Only the hardcoded upstream release is ever downloaded.
            request = urllib.request.Request(MODEL_BASE + name, headers={"User-Agent": "LenxiQ-Kokoro/2.0"})
            with urllib.request.urlopen(request, timeout=180) as response, temporary.open("wb") as dst:
                while chunk := response.read(1024 * 1024):
                    dst.write(chunk)
            if temporary.stat().st_size < minimum or _digest(temporary) != expected:
                raise ValueError("Kokoro model asset failed checksum validation")
            temporary.replace(target)
            print(f"[kokoro] verified FP32 model asset {name}", flush=True)
            return
        except Exception:
            temporary.unlink(missing_ok=True)
            if attempt == retries - 1:
                raise RuntimeError("Could not download the verified FP32 Kokoro model from its upstream release")
            time.sleep(2 ** attempt)


def prepare(directory: Path = ROOT) -> None:
    for name in FILES:
        _download(name, directory)
    if not assets_valid(directory):
        raise RuntimeError("Kokoro FP32 model integrity verification failed")
    print(f"[kokoro] full-precision {MODEL_PRECISION.upper()} local model ({MODEL_FILENAME}) and voices verified", flush=True)


def available(directory: Path = ROOT) -> bool:
    # Asset verification is done once per worker start, not before every scene.
    try:
        return assets_valid(directory)
    except (OSError, ValueError):
        return False


def parse_voice_blend(voice: str) -> tuple[str, tuple[tuple[str, float], ...]]:
    """Resolve a voice ID or explicit blend string (`a:0.7+b:0.3`) into normalized weighted pairs."""
    raw = str(voice or DEFAULT_VOICE).strip()
    if "+" in raw:
        parts: list[tuple[str, float]] = []
        for piece in raw.split("+"):
            item = piece.strip()
            if not item:
                continue
            if ":" in item:
                name, weight_str = item.split(":", 1)
                name = name.strip()
                weight = float(weight_str.strip())
            else:
                name = item
                weight = 1.0
            if name not in VOICE_ALLOWLIST or not math.isfinite(weight) or weight <= 0:
                raise ValueError(f"Unsupported Kokoro voice blend component: {item!r}")
            parts.append((name, weight))
        if not parts:
            raise ValueError("Empty Kokoro voice blend specification")
        total = sum(w for _, w in parts)
        normalized = tuple((name, round(w / total, 4)) for name, w in parts)
        return normalized[0][0], normalized

    if raw not in VOICE_ALLOWLIST:
        raise ValueError("Unsupported Kokoro narration voice")
    blend = VOICE_BLENDS.get(raw)
    if blend:
        return raw, blend
    return raw, ((raw, 1.0),)


def voice_blend_label(voice: str) -> str:
    _, pairs = parse_voice_blend(voice)
    if len(pairs) == 1:
        return pairs[0][0]
    return "+".join(f"{name}*{weight:.2f}" for name, weight in pairs)


def _resolve_voice_input(model: Any, voice: str) -> tuple[Any, str]:
    """Return (voice_embedding_or_id, primary_lang) using smooth embedding blending when available."""
    primary, pairs = parse_voice_blend(voice)
    lang = "en-gb" if primary.startswith("b") else "en-us"
    get_style = getattr(model, "get_voice_style", None)
    if not callable(get_style):
        return primary, lang

    import numpy as np

    available_voices = getattr(model, "voices", None)
    blended = None
    used_weight = 0.0
    for name, weight in pairs:
        if available_voices is not None and name not in available_voices:
            continue
        style = np.asarray(get_style(name), dtype=np.float32)
        blended = (style * float(weight)) if blended is None else (blended + style * float(weight))
        used_weight += float(weight)

    if blended is None or used_weight <= 0.0:
        return primary, lang
    if abs(used_weight - 1.0) > 1e-4:
        blended = blended / float(used_weight)
    return blended.astype(np.float32, copy=False), lang


@lru_cache(maxsize=1)
def _model(directory: str):
    try:
        from kokoro_onnx import Kokoro
    except ImportError as error:
        raise RuntimeError("Offline Kokoro dependencies are missing from the render worker") from error
    root = Path(directory)
    if not assets_valid(root):
        raise RuntimeError("Offline Kokoro FP32 assets are missing or corrupted")
    model_path = str(root / MODEL_FILENAME)
    voices_path = str(root / VOICES_FILENAME)
    # Constrain internal CPU parallelism so FFmpeg stays responsive.
    try:
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, min(4, os.cpu_count() or 2))
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            model_path,
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        return Kokoro.from_session(session, voices_path)
    except (AttributeError, TypeError):
        # Preserve compatibility if an older implementation lacks from_session.
        return Kokoro(model_path, voices_path)


def _split_long_sentence(words: list[str], max_words: int, max_chars: int) -> list[str]:
    """Split an oversized single sentence cleanly on clause punctuation before falling back to words."""
    chunks: list[str] = []
    cursor = 0
    n = len(words)
    while cursor < n:
        end = cursor
        char_len = 0
        while end < n and (end - cursor) < max_words:
            add = len(words[end]) + (1 if end > cursor else 0)
            if end > cursor and char_len + add > max_chars:
                break
            char_len += add
            end += 1
        if end == cursor:
            end = cursor + 1
        if end < n:
            # Prefer a natural clause pause (; : , — –) in the back half of the window.
            floor = cursor + max(3, (end - cursor) // 2)
            for i in range(end - 1, floor - 1, -1):
                if re.search(r"[,;:—–][\"')\]]*$", words[i]):
                    end = i + 1
                    break
        chunks.append(" ".join(words[cursor:end]))
        cursor = end
    return chunks


def _fragments(
    text: str,
    max_words: int = MAX_FRAGMENT_WORDS,
    max_chars: int = MAX_FRAGMENT_CHARS,
) -> list[str]:
    """Split text into sentence-bounded chunks strictly under Kokoro's safe ~350-char phoneme ceiling."""
    words = text.split()
    if not words:
        raise ValueError("A Kokoro scene cannot have empty narration")

    # 1. Group words into natural sentences ending at . ! ?
    sentences: list[list[str]] = []
    current_sentence: list[str] = []
    for word in words:
        current_sentence.append(word)
        if re.search(r"[.!?][\"')\]]*$", word):
            sentences.append(current_sentence)
            current_sentence = []
    if current_sentence:
        sentences.append(current_sentence)

    # 2. Pack complete sentences into chunks without crossing max_chars or max_words.
    output: list[str] = []
    bucket_words: list[str] = []
    bucket_chars = 0

    def _flush() -> None:
        nonlocal bucket_words, bucket_chars
        if bucket_words:
            output.append(" ".join(bucket_words))
            bucket_words = []
            bucket_chars = 0

    for sent in sentences:
        sent_text = " ".join(sent)
        if len(sent) > max_words or len(sent_text) > max_chars:
            _flush()
            output.extend(_split_long_sentence(sent, max_words, max_chars))
            continue
        extra_chars = len(sent_text) + (1 if bucket_words else 0)
        if bucket_words and (len(bucket_words) + len(sent) > max_words or bucket_chars + extra_chars > max_chars):
            _flush()
        bucket_words.extend(sent)
        bucket_chars = len(" ".join(bucket_words))
    _flush()
    return output


def _boundaries(words: list[str], seconds: float, timings=None) -> list[tuple[float, float, str]]:
    """Use timed phoneme groups if they correspond to all words; otherwise
    preserve complete captions with conservative weighted timing estimates.
    """
    if timings:
        spans = []
        start = None
        end = 0.0
        for t in [*timings, None]:
            if t is not None and str(getattr(t, "phoneme", "")) != " ":
                start = float(t.start) if start is None else start
                end = float(t.end)
            elif start is not None:
                spans.append((start, end))
                start = None
        if (len(spans) == len(words) and all(0 <= a < b <= seconds + .1 for a, b in spans)
                and all(b[0] >= a[0] for a, b in zip(spans, spans[1:]))):
            return [(a, b, word) for (a, b), word in zip(spans, words)]
    # Timing is approximate here; actual audio is still checked for non-silence.
    from studio_speech_backup import approximate_boundaries
    return approximate_boundaries(" ".join(words), seconds)


def speech_speed() -> float:
    """Validated pace shared by synthesis and cache fingerprints."""
    try:
        speed = float(os.getenv("STUDIO_KOKORO_SPEED", str(DEFAULT_SPEED)))
    except ValueError as error:
        raise ValueError("STUDIO_KOKORO_SPEED must be a decimal number") from error
    if not math.isfinite(speed) or not .85 <= speed <= 1.15:
        raise ValueError("Kokoro narration speed must remain between 0.85 and 1.15")
    return speed


def speech_pitch_semitones() -> float:
    """Optional subtle formant-preserving pitch offset (-0.3..+0.3 semitones; default 0.0)."""
    try:
        st = float(os.getenv("STUDIO_KOKORO_PITCH_SEMITONES", str(DEFAULT_PITCH_SEMITONES)))
    except ValueError:
        return DEFAULT_PITCH_SEMITONES
    if not math.isfinite(st):
        return DEFAULT_PITCH_SEMITONES
    return max(-0.3, min(0.3, st))


def voice_profile(voice: str | None = None) -> str:
    blend_tag = f":blend={voice_blend_label(voice)}" if voice else ""
    return (
        f"{VOICE_PROFILE}:{MODEL_PRECISION}:speed={speech_speed():.3f}"
        f":pitch={speech_pitch_semitones():+.2f}"
        f":pause={SENTENCE_PAUSE:.3f}/{CLAUSE_PAUSE:.3f}/{FRAGMENT_PAUSE:.3f}{blend_tag}"
    )


def kokoro_config_summary(voice: str = DEFAULT_VOICE) -> dict[str, Any]:
    """Return structured telemetry summary of the active Kokoro FP32 configuration."""
    return {
        "model": MODEL_FILENAME,
        "precision": MODEL_PRECISION,
        "voice": voice,
        "blend": voice_blend_label(voice),
        "speed": speech_speed(),
        "pitch_semitones": speech_pitch_semitones(),
        "max_fragment_chars": MAX_FRAGMENT_CHARS,
        "fade_edge_ms": FADE_EDGE_MS,
        "headroom_dbfs": -2.0,
    }


def _clean_float_utterance(samples, sample_rate: int, *, fade_ms: float = FADE_EDGE_MS, peak_ceiling: float = SAFE_HEADROOM_PEAK):
    """Remove DC offset, apply smooth raised-cosine edge fades, and enforce -2 dBFS float32 headroom."""
    import numpy as np

    out = np.asarray(samples, dtype=np.float32).flatten().copy()
    if out.size == 0:
        return out
    out -= float(np.mean(out, dtype=np.float64))
    ramp = min(int(round(sample_rate * (fade_ms / 1000.0))), out.size // 2)
    if ramp > 1:
        t_ramp = np.linspace(0.0, 1.0, ramp, dtype=np.float32)
        fade = (0.5 - 0.5 * np.cos(np.pi * t_ramp)).astype(np.float32)
        out[:ramp] *= fade
        out[-ramp:] *= fade[::-1]
        out[0] = 0.0
        out[-1] = 0.0
    peak = float(np.max(np.abs(out)))
    if peak > peak_ceiling and peak > 0.0:
        out *= float(peak_ceiling) / peak
    return out


def generate_samples(
    text: str,
    voice: str = DEFAULT_VOICE,
    *,
    directory: Path = ROOT,
) -> tuple[Any, int, list[tuple[float, float, str]], list[tuple[float, float, str]]]:
    """Synthesize clean float32 Kokoro FP32 audio with blended voice style, DC removal, 15ms fades & -2 dBFS headroom."""
    parse_voice_blend(voice)  # validates voice / blend components upfront
    if not text.strip():
        raise ValueError("Empty narration")
    import numpy as np

    speed = speech_speed()
    model = _model(str(directory))
    voice_input, lang = _resolve_voice_input(model, voice)
    spoken = []
    all_timings = []
    phonemes = []
    sample_rate = 0
    elapsed = 0.0

    for index, fragment in enumerate(_fragments(text)):
        try:
            audio, rate, timings = model.create_timed(
                fragment,
                voice=voice_input,
                speed=speed,
                lang=lang,
                sentence_pause=SENTENCE_PAUSE,
                clause_pause=CLAUSE_PAUSE,
                continuous=False,
            )
        except Exception as error:
            raise RuntimeError(f"Offline Kokoro FP32 failed synthesizing narration fragment {index + 1}") from error
        audio = np.asarray(audio, dtype=np.float32).flatten()
        if rate < 16000 or not len(audio) or not np.isfinite(audio).all() or float(np.max(np.abs(audio))) < .001:
            raise ValueError("Offline Kokoro returned empty or invalid speech")
        if sample_rate and sample_rate != rate:
            raise ValueError("Offline Kokoro sample rate changed across scene fragments")
        sample_rate = int(rate)
        if index:
            silence = np.zeros(int(sample_rate * FRAGMENT_PAUSE), dtype=np.float32)
            spoken.append(silence)
            elapsed += len(silence) / sample_rate
        fragment_seconds = len(audio) / sample_rate
        timings = list(timings or [])
        for mark in timings or []:
            try:
                a, b, p = float(mark.start), float(mark.end), str(mark.phoneme)
                if p.strip() and 0 <= a < b <= fragment_seconds + .1:
                    phonemes.append((elapsed + a, elapsed + min(b, fragment_seconds), p))
            except (AttributeError, TypeError, ValueError):
                continue
        for a, b, word in _boundaries(fragment.split(), fragment_seconds, timings):
            all_timings.append((elapsed + a, elapsed + b, word))
        # Per-chunk DC removal + smooth 15ms raised-cosine fades + safe headroom before join
        audio = _clean_float_utterance(audio, sample_rate, fade_ms=FADE_EDGE_MS, peak_ceiling=SAFE_HEADROOM_PEAK)
        spoken.append(audio)
        elapsed += fragment_seconds

    joined = np.concatenate(spoken)
    joined = _clean_float_utterance(joined, sample_rate, fade_ms=FADE_EDGE_MS, peak_ceiling=SAFE_HEADROOM_PEAK)
    if len(joined) < len(text.split()) * sample_rate / 6:
        raise ValueError("Kokoro output appears truncated")
    return joined, sample_rate, all_timings, phonemes


def generate(
    text: str,
    wav: Path,
    voice: str = DEFAULT_VOICE,
    *,
    directory: Path = ROOT,
) -> tuple[list[tuple[float, float, str]], float]:
    joined, sample_rate, all_timings, phonemes = generate_samples(text, voice=voice, directory=directory)
    wav.parent.mkdir(parents=True, exist_ok=True)
    temporary = wav.with_suffix(".kokoro.tmp.wav")
    try:
        with wave.open(str(temporary), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(sample_rate)
            output.writeframes((joined * 32767.0).astype("<i2").tobytes())
        temporary.replace(wav)
        wav.with_suffix(".visemes.json").write_text(json.dumps(phonemes, ensure_ascii=False))
    finally:
        temporary.unlink(missing_ok=True)
    return all_timings, len(joined) / sample_rate


def smoke() -> None:
    from studio_audio import validate_audio
    from studio_audio_master import master_audio_two_pass, measure_audio_mastering_metrics
    from studio_podcast_engine import parse_podcast_dialogue, synthesize_dual_host_turns

    print(
        f"[kokoro:gate1] config={json.dumps({'male': kokoro_config_summary(DEFAULT_VOICE), 'female': kokoro_config_summary(DEFAULT_FEMALE_VOICE)})}",
        flush=True,
    )
    phrase = (
        "Welcome back to LenxiQ. Today we are building a calm, broadcast-grade medical studio "
        "that runs completely offline, keeps every voice smooth and crackle-free, and preserves every single word."
    )
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        # 1. Single-narrator Cinema / Custom / Auto-Video sample (~10s) + 2-pass mastering proof
        cinema_script = (
            "Inside the coronary microcirculation, platelets circulate without a nucleus. "
            "A single low dose of aspirin irreversibly acetylates cyclooxygenase one, silencing thromboxane A2 for seven to ten days. "
            "Meanwhile, nucleated endothelial cells swiftly synthesize fresh enzyme and restore protective prostacyclin within hours."
        )
        raw_single = root / "cinema_raw.wav"
        master_single = root / "cinema_master.wav"
        start = time.monotonic()
        marks, seconds = generate(cinema_script, raw_single, voice=DEFAULT_VOICE)
        validate_audio(raw_single, words=len(cinema_script.split()))
        assert " ".join(word for _, _, word in marks) == cinema_script
        assert seconds >= 8.0
        master_audio_two_pass(raw_single, master_single, pitch_semitones=speech_pitch_semitones())
        single_metrics = measure_audio_mastering_metrics(master_single)
        print(
            f"[kokoro:gate1] single_narrator_10s duration={seconds:.1f}s elapsed={time.monotonic()-start:.1f}s "
            f"metrics={json.dumps(single_metrics)}",
            flush=True,
        )
        assert single_metrics["clipped_samples"] == 0, f"Single narrator clipped: {single_metrics}"
        assert single_metrics["true_peak_dbfs"] <= -1.5, f"Single narrator true peak too high: {single_metrics}"
        assert -17.5 <= single_metrics["integrated_lufs"] <= -14.5, f"Single narrator LUFS off target: {single_metrics}"

        # 2. Overlapping dual-host Podcast sample (~15s) + 2-pass mastering proof
        podcast_script = (
            "HOST_A: Welcome back to LenxiQ! Today we are breaking down why low-dose aspirin protects the heart better than high doses.\n"
            "HOST_B: [interrupt] Wait, pause — shouldn't a bigger dose block clotting even harder?\n"
            "HOST_A: Platelets have no nucleus, so once low-dose aspirin blocks COX-1, they stay inhibited for seven to ten days.\n"
            "HOST_B: [backchannel] Right, and endothelial cells keep their nucleus so they recover prostacyclin within hours!\n"
        )
        turns = parse_podcast_dialogue(podcast_script, host_a_voice=DEFAULT_VOICE, host_b_voice=DEFAULT_FEMALE_VOICE)
        p_start = time.monotonic()
        synth = synthesize_dual_host_turns(
            turns,
            root / "podcast_gate1",
            host_a_voice=DEFAULT_VOICE,
            host_b_voice=DEFAULT_FEMALE_VOICE,
            audio_mastering=True,
        )
        pod_metrics = measure_audio_mastering_metrics(Path(synth["master_audio"]))
        pod_dur = float(synth["timeline"]["total_duration_sec"])
        print(
            f"[kokoro:gate1] podcast_overlap_15s duration={pod_dur:.1f}s elapsed={time.monotonic()-p_start:.1f}s "
            f"overlaps={synth['timeline']['speaker_stats']['overlap_transitions']} "
            f"metrics={json.dumps(pod_metrics)}",
            flush=True,
        )
        assert pod_metrics["clipped_samples"] == 0, f"Podcast overlap clipped: {pod_metrics}"
        assert pod_metrics["true_peak_dbfs"] <= -1.5, f"Podcast overlap true peak too high: {pod_metrics}"
        assert -17.5 <= pod_metrics["integrated_lufs"] <= -14.5, f"Podcast overlap LUFS off target: {pod_metrics}"

        # 3. Presenter phoneme timing verification
        path = root / "sample.wav"
        marks_p, secs_p = generate(phrase, path)
        validate_audio(path, words=len(phrase.split()))
        assert " ".join(word for _, _, word in marks_p) == phrase
        from studio_brand import presenter_clip, presenter_poses, read_phonemes
        phonemes = read_phonemes(path)
        assert len(phonemes) > 8, "Real Kokoro phoneme timing data was not preserved"
        frame_count = min(90, int(secs_p * 30))
        poses = presenter_poses(path, 0, frame_count, phonemes)
        assert len(poses) == frame_count and len(set(poses)) > 3
        clip = root / "presenter.mp4"
        presenter_clip(clip, path, 0, frame_count, False, phonemes=phonemes)
        from studio_audio import probe
        track = next(s for s in probe(clip)["streams"] if s["codec_type"] == "video")
        assert int(track["nb_frames"]) == frame_count
        print(f"[presenter] PASS: generated {frame_count} exact 30fps frames using {len(phonemes)} real timed phonemes", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"--prepare", "--smoke"}:
        raise SystemExit("Use --prepare to verify assets or --smoke to synthesize Gate 1 speech samples")
    if sys.argv[1] == "--prepare":
        prepare()
    else:
        smoke()
