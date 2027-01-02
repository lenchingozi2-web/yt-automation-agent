"""Phase 2: Dual-Host Kokoro Podcast Engine (isolated male + female speaker tracks).

Parses HOST_A / HOST_B dialogue scripts (or structured turn lists / scenes),
synthesizes isolated per-turn Kokoro WAV files (`turn_001_host_a.wav`, ...),
computes exact millisecond timelines + RMS speech energy envelopes, assembles a
broadcast-normalized master track with natural conversational gaps (150-380 ms),
emits turn-accurate ASS captions, and exports `turns_timeline.json` for both
Phase 2 active-speaker camera framing and Phase 3 MuseTalk v1.5 lip-sync.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import wave
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np

from studio_audio_master import (
    ffmpeg_resample_48k_filter,
    master_audio_two_pass,
    master_audio_with_bed_two_pass,
    measure_audio_mastering_metrics,
)
from studio_kokoro import (
    MODEL_FILENAME,
    MODEL_PRECISION,
    SAFE_HEADROOM_PEAK,
    VOICE_ALLOWLIST,
    speech_pitch_semitones as kokoro_pitch_semitones,
    speech_speed as kokoro_speech_speed,
    voice_blend_label,
)

DEFAULT_HOST_A_VOICE = "bm_george"
DEFAULT_HOST_B_VOICE = "bf_emma"

MALE_KOKORO_VOICES: tuple[str, ...] = ("bm_george", "bm_daniel", "am_michael", "am_fenrir", "am_puck")
FEMALE_KOKORO_VOICES: tuple[str, ...] = (
    "bf_emma",
    "af_heart",
    "bf_isabella",
    "af_bella",
    "af_sarah",
    "af_nicole",
    "af_aoede",
    "af_kore",
)

VALID_DISPLAY_MODES: frozenset[str] = frozenset({"showcase_panel", "popup_callout", "detail_pip"})

_ASSET_CUE_RE = re.compile(r"\[\s*ASSET\s*:\s*([^\]|]+?)(?:\s*\|\s*([a-z_]+))?\s*\]", re.IGNORECASE)
_DISPLAY_CUE_RE = re.compile(r"\[\s*DISPLAY\s*:\s*([a-z_]+)\s*\]", re.IGNORECASE)


def validate_podcast_voice(voice: Any, fallback: str) -> str:
    """Return a validated Kokoro voice ID from studio_kokoro.VOICE_ALLOWLIST."""
    if isinstance(voice, str):
        cleaned = voice.strip()
        if cleaned in VOICE_ALLOWLIST:
            return cleaned
    return fallback if fallback in VOICE_ALLOWLIST else DEFAULT_HOST_A_VOICE


_INTERRUPT_RE = re.compile(r"\[\s*(?:interrupt|overlap)\s*\]", re.IGNORECASE)
_BACKCHANNEL_RE = re.compile(r"\[\s*backchannel\s*\]", re.IGNORECASE)
_PAUSE_RE = re.compile(r"\[\s*(?:pause|beat)\s*\]", re.IGNORECASE)
_EMOTION_RE = re.compile(
    r"\[\s*(laughs?|laughing|chuckles?|chuckling|sighs?|gasps?|nods?|smiles?|whispers?|excited|surprised)\s*\]",
    re.IGNORECASE,
)
_ANY_STAGE_TAG_RE = re.compile(
    r"\[\s*(?:interrupt|overlap|backchannel|pause|beat|laughs?|laughing|chuckles?|chuckling|"
    r"sighs?|gasps?|nods?|smiles?|whispers?|excited|surprised)\s*\]",
    re.IGNORECASE,
)
_LEAKED_SPEAKER_PREFIX_RE = re.compile(
    r"(?:^|(?<=[\s.!?,;—–\-)\"']))(?:\*\*|__)?\b(?:HOST[_\s-]?[AB]|Speaker[\s_-]?[AB12])\b(?:\*\*|__)?\s*:\s*",
    re.IGNORECASE,
)
_LEAK_DETECT_RE = re.compile(
    r"(?:\bHOST[_\s-]?[AB]\b|\bHost[\s-][AB]\s*:|\[\s*(?:interrupt|overlap|backchannel|pause|laughs?)\s*\])",
    re.IGNORECASE,
)


def sanitize_spoken_text(raw_text: str) -> str:
    """Strip 100% of residual speaker labels, stage cues, and asset/display markers from spoken text."""
    text = str(raw_text or "")
    text = _ASSET_CUE_RE.sub(" ", text)
    text = _DISPLAY_CUE_RE.sub(" ", text)
    text = _ANY_STAGE_TAG_RE.sub(" ", text)
    text = _LEAKED_SPEAKER_PREFIX_RE.sub(" ", text)
    # Also catch bare leading/stray HOST_A or HOST_B tokens without a colon.
    text = re.sub(r"\bHOST_[AB]\b\s*:?\s*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def assert_zero_speaker_leak(text: str, *, context: str = "tts", auto_clean: bool = False) -> str:
    """Deterministic zero-leak gate for TTS input, captions, and concept cards."""
    candidate = str(text or "")
    if _LEAK_DETECT_RE.search(candidate):
        if auto_clean:
            cleaned = sanitize_spoken_text(candidate)
            if _LEAK_DETECT_RE.search(cleaned):
                cleaned = _LEAK_DETECT_RE.sub(" ", cleaned)
                cleaned = re.sub(r"\s+", " ", cleaned).strip()
            return cleaned
        raise ValueError(f"Zero-leak gate failed ({context}): leaked speaker/stage token in {candidate[:120]!r}")
    return candidate


def _extract_cues(raw_text: str) -> tuple[str, str | None, str | None, bool, str, str | None]:
    """Extract `[ASSET: ...]`, `[DISPLAY: ...]`, overlap/interrupt/pause/emotion tags; strip from spoken text."""
    asset_cue: str | None = None
    display_mode: str | None = None
    source = str(raw_text or "")
    has_interrupt = bool(_INTERRUPT_RE.search(source))
    has_backchannel = bool(_BACKCHANNEL_RE.search(source))
    has_pause = bool(_PAUSE_RE.search(source))
    emo_match = _EMOTION_RE.search(source)
    emotion = emo_match.group(1).strip().lower() if emo_match else None

    if has_interrupt:
        overlap_mode = "interrupt"
    elif has_backchannel:
        overlap_mode = "backchannel"
    elif has_pause:
        overlap_mode = "pause"
    else:
        overlap_mode = "normal"

    def _on_asset(match: re.Match[str]) -> str:
        nonlocal asset_cue, display_mode
        if asset_cue is None:
            candidate = match.group(1).strip()
            if candidate:
                asset_cue = candidate
        if match.group(2):
            mode = match.group(2).strip().lower()
            if mode in VALID_DISPLAY_MODES:
                display_mode = mode
        return " "

    def _on_display(match: re.Match[str]) -> str:
        nonlocal display_mode
        mode = match.group(1).strip().lower()
        if mode in VALID_DISPLAY_MODES:
            display_mode = mode
        return " "

    cleaned = _ASSET_CUE_RE.sub(_on_asset, source)
    cleaned = _DISPLAY_CUE_RE.sub(_on_display, cleaned)
    cleaned = _ANY_STAGE_TAG_RE.sub(" ", cleaned)
    cleaned = sanitize_spoken_text(cleaned)
    return cleaned, asset_cue, display_mode, (has_interrupt or has_backchannel), overlap_mode, emotion


def _speaker_label_variants(host_a_name: str, host_b_name: str) -> list[str]:
    """Return longest-first speaker cue tokens covering HOST_A/HOST_B, Host A/B, Host-A/B, and named hosts."""
    labels = [
        "HOST_A",
        "HOST_B",
        "HOST A",
        "HOST B",
        "Host-A",
        "Host-B",
        "Host A",
        "Host B",
        "Speaker A",
        "Speaker B",
        "Speaker_A",
        "Speaker_B",
        "Speaker 1",
        "Speaker 2",
        "Host 1",
        "Host 2",
        host_a_name.strip(),
        host_b_name.strip(),
    ]
    deduped = list(dict.fromkeys(lbl for lbl in labels if lbl))
    deduped.sort(key=len, reverse=True)
    return deduped


def _split_inline_speaker_cues(text: str, label_variants: Sequence[str]) -> list[str]:
    """Split a text block into separate lines whenever a speaker label appears inline or at line start."""
    if not text or not label_variants:
        return [text] if text else []
    alt = "|".join(re.escape(lbl) for lbl in label_variants)
    # Match speaker cues followed by ':' anywhere (start of string or preceded by whitespace/punctuation),
    # handling optional markdown bold/italic wrappers like **HOST_B:** or __Host B:__
    inline_cue_re = re.compile(
        r"(?<!\w)(?:\*\*|__)?(?:(?:" + alt + r"))(?:\*\*|__)?\s*:",
        re.IGNORECASE,
    )
    out_lines: list[str] = []
    for raw_line in str(text).replace("\r\n", "\n").replace("\r", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        matches = list(inline_cue_re.finditer(line))
        if len(matches) <= 1:
            if len(matches) == 1 and matches[0].start() > 0:
                prefix = line[: matches[0].start()].strip()
                rest = line[matches[0].start() :].strip()
                if prefix:
                    out_lines.append(prefix)
                if rest:
                    out_lines.append(rest)
            else:
                out_lines.append(line)
            continue
        pos = 0
        for idx, m in enumerate(matches):
            if idx == 0 and m.start() > 0:
                lead = line[: m.start()].strip()
                if lead:
                    out_lines.append(lead)
            start = m.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(line)
            chunk = line[start:end].strip()
            if chunk:
                out_lines.append(chunk)
            pos = end
        if pos < len(line):
            tail = line[pos:].strip()
            if tail:
                out_lines.append(tail)
    return out_lines


def _normalize_speaker(raw: Any, *, host_a_name: str, host_b_name: str, speaker_count: int = 2) -> str | None:
    if speaker_count == 1:
        return "host_a"
    if not isinstance(raw, str):
        return None
    token = re.sub(r"^[\*_`\[\]\(\)\s]+|[\*_`\[\]\(\)\s]+$", "", raw).strip().lower()
    token = re.sub(r"\s+", " ", token)
    a_norm = re.sub(r"\s+", " ", host_a_name.strip().lower())
    b_norm = re.sub(r"\s+", " ", host_b_name.strip().lower())
    if token in {"host_a", "host a", "host-a", "hosta", "speaker a", "speaker_a", "speaker 1", "host 1", "a", "male", a_norm}:
        return "host_a"
    if token in {"host_b", "host b", "host-b", "hostb", "speaker b", "speaker_b", "speaker 2", "host 2", "b", "female", b_norm}:
        return "host_b"
    if a_norm and token.startswith(a_norm + " "):
        return "host_a"
    if b_norm and token.startswith(b_norm + " "):
        return "host_b"
    return None


def parse_podcast_dialogue(
    script_or_scenes: str | Sequence[dict[str, Any]],
    *,
    host_a_name: str = "Host A",
    host_b_name: str = "Host B",
    host_a_voice: str = DEFAULT_HOST_A_VOICE,
    host_b_voice: str = DEFAULT_HOST_B_VOICE,
    speaker_count: int = 2,
    structured_turns: Sequence[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Parse HOST_A/HOST_B script text, structured turns, or scenes into normalized turns."""
    voice_a = validate_podcast_voice(host_a_voice, DEFAULT_HOST_A_VOICE)
    voice_b = validate_podcast_voice(host_b_voice, DEFAULT_HOST_B_VOICE)
    effective_count = 1 if speaker_count == 1 else 2
    if effective_count == 2 and voice_a == voice_b:
        voice_a = DEFAULT_HOST_A_VOICE
        voice_b = DEFAULT_HOST_B_VOICE
    name_a = (host_a_name or "Host A").strip()[:80] or "Host A"
    name_b = (host_b_name or "Host B").strip()[:80] or "Host B"
    label_variants = _speaker_label_variants(name_a, name_b)
    label_re = re.compile(
        r"^\s*(?:\*\*|__)?(" + "|".join(re.escape(lbl) for lbl in label_variants) + r")(?:\*\*|__)?\s*[:\-–—]\s*(.*)$",
        re.IGNORECASE,
    )

    raw_turns: list[dict[str, Any]] = []

    if structured_turns:
        for idx, item in enumerate(structured_turns):
            if not isinstance(item, dict):
                continue
            raw_text = str(item.get("text") or item.get("narration") or "").strip()
            if not raw_text:
                continue
            default_speaker = _normalize_speaker(
                item.get("speaker") or item.get("host"),
                host_a_name=name_a,
                host_b_name=name_b,
                speaker_count=effective_count,
            ) or ("host_a" if effective_count == 1 or idx % 2 == 0 else "host_b")
            explicit_asset = str(item.get("asset_id") or item.get("asset_cue") or "").strip() or None
            raw_display = str(item.get("display_mode") or "").strip().lower()
            explicit_display = raw_display if raw_display in VALID_DISPLAY_MODES else None
            explicit_interrupt = bool(item.get("interrupt"))
            explicit_overlap = str(item.get("overlap_mode") or "").strip().lower() or None
            explicit_emotion = str(item.get("emotion") or "").strip().lower() or None

            # Even structured turns may accidentally contain inline merged speaker cues; split them!
            sub_lines = _split_inline_speaker_cues(raw_text, label_variants)
            for sub_idx, sub_line in enumerate(sub_lines):
                m = label_re.match(sub_line)
                if m:
                    sub_speaker = _normalize_speaker(
                        m.group(1),
                        host_a_name=name_a,
                        host_b_name=name_b,
                        speaker_count=effective_count,
                    ) or default_speaker
                    body = m.group(2).strip()
                else:
                    sub_speaker = default_speaker
                    body = sub_line
                spoken, inline_asset, inline_display, inline_interrupt, inline_overlap, inline_emotion = _extract_cues(body)
                spoken = assert_zero_speaker_leak(spoken, context="parse_structured", auto_clean=True)
                if not spoken:
                    continue
                is_first = sub_idx == 0
                eff_overlap = inline_overlap if inline_overlap != "normal" else (explicit_overlap if (is_first and explicit_overlap) else "normal")
                eff_interrupt = bool(inline_interrupt or (is_first and explicit_interrupt) or eff_overlap in {"interrupt", "backchannel"})
                raw_turns.append({
                    "speaker": sub_speaker,
                    "text": spoken,
                    "asset_cue": (explicit_asset if is_first else None) or inline_asset,
                    "display_mode": (explicit_display if is_first else None) or inline_display,
                    "interrupt": eff_interrupt,
                    "overlap_mode": eff_overlap,
                    "emotion": inline_emotion or (explicit_emotion if is_first else None),
                })
    else:
        # Assemble text lines either from a raw string or scene narration list.
        blocks: list[str] = []
        if isinstance(script_or_scenes, str):
            blocks = [script_or_scenes]
        else:
            for scene in script_or_scenes:
                if isinstance(scene, dict):
                    narration = str(scene.get("narration") or scene.get("voiceover") or scene.get("text") or "").strip()
                    if narration:
                        blocks.append(narration)

        labeled_any = False
        pending_lines: list[tuple[str | None, str]] = []
        for block in blocks:
            for line in _split_inline_speaker_cues(block, label_variants):
                match = label_re.match(line)
                if match:
                    labeled_any = True
                    who = _normalize_speaker(
                        match.group(1),
                        host_a_name=name_a,
                        host_b_name=name_b,
                        speaker_count=effective_count,
                    )
                    pending_lines.append((who, match.group(2).strip()))
                else:
                    pending_lines.append((None, line))

        if labeled_any:
            current_speaker = "host_a"
            for who, text_part in pending_lines:
                if who is not None:
                    current_speaker = who
                    if not text_part:
                        continue
                    spoken, asset_cue, display_mode, interrupt, overlap_mode, emotion = _extract_cues(text_part)
                    spoken = assert_zero_speaker_leak(spoken, context="parse_labeled", auto_clean=True)
                    if spoken:
                        raw_turns.append({
                            "speaker": current_speaker,
                            "text": spoken,
                            "asset_cue": asset_cue,
                            "display_mode": display_mode,
                            "interrupt": interrupt,
                            "overlap_mode": overlap_mode,
                            "emotion": emotion,
                        })
                else:
                    spoken, asset_cue, display_mode, interrupt, overlap_mode, emotion = _extract_cues(text_part)
                    spoken = assert_zero_speaker_leak(spoken, context="parse_cont", auto_clean=True)
                    if not spoken:
                        continue
                    if raw_turns and raw_turns[-1]["speaker"] == current_speaker:
                        raw_turns[-1]["text"] = f"{raw_turns[-1]['text']} {spoken}".strip()
                        if asset_cue and not raw_turns[-1]["asset_cue"]:
                            raw_turns[-1]["asset_cue"] = asset_cue
                        if display_mode and not raw_turns[-1]["display_mode"]:
                            raw_turns[-1]["display_mode"] = display_mode
                        if interrupt:
                            raw_turns[-1]["interrupt"] = True
                        if overlap_mode != "normal" and raw_turns[-1].get("overlap_mode") == "normal":
                            raw_turns[-1]["overlap_mode"] = overlap_mode
                        if emotion and not raw_turns[-1].get("emotion"):
                            raw_turns[-1]["emotion"] = emotion
                    else:
                        raw_turns.append({
                            "speaker": current_speaker,
                            "text": spoken,
                            "asset_cue": asset_cue,
                            "display_mode": display_mode,
                            "interrupt": interrupt,
                            "overlap_mode": overlap_mode,
                            "emotion": emotion,
                        })
        else:
            # Unlabeled scenes/paragraphs: split into clean alternating host turns.
            paragraphs: list[str] = []
            for block in blocks:
                for chunk in re.split(r"\n\s*\n+", block.strip()):
                    chunk = chunk.strip()
                    if chunk:
                        paragraphs.append(chunk)
            for idx, para in enumerate(paragraphs):
                spoken, asset_cue, display_mode, interrupt, overlap_mode, emotion = _extract_cues(para)
                spoken = assert_zero_speaker_leak(spoken, context="parse_unlabeled", auto_clean=True)
                if not spoken:
                    continue
                speaker = "host_a" if effective_count == 1 or idx % 2 == 0 else "host_b"
                raw_turns.append({
                    "speaker": speaker,
                    "text": spoken,
                    "asset_cue": asset_cue,
                    "display_mode": display_mode,
                    "interrupt": interrupt,
                    "overlap_mode": overlap_mode,
                    "emotion": emotion,
                })

    turns: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_turns, start=1):
        speaker = "host_a" if effective_count == 1 or entry["speaker"] != "host_b" else "host_b"
        clean_text = assert_zero_speaker_leak(entry["text"], context=f"turn_{idx}", auto_clean=False)
        turns.append({
            "index": idx,
            "speaker": speaker,
            "speaker_index": 0 if speaker == "host_a" else 1,
            "speaker_name": name_a if speaker == "host_a" else name_b,
            "voice": voice_a if speaker == "host_a" else voice_b,
            "text": clean_text,
            "asset_cue": entry.get("asset_cue"),
            "display_mode": entry.get("display_mode"),
            "interrupt": bool(entry.get("interrupt")),
            "overlap_mode": str(entry.get("overlap_mode") or ("interrupt" if entry.get("interrupt") else "normal")),
            "emotion": entry.get("emotion"),
        })
    return turns


def conversational_gap_ms(
    current_turn: dict[str, Any],
    next_turn: dict[str, Any] | None,
    *,
    turn_index: int = 1,
) -> int:
    """Return natural conversational pause (150-380 ms) between podcast turns."""
    if next_turn is None:
        return 0
    text = str(current_turn.get("text") or "").strip()
    words = len(text.split())
    same_speaker = current_turn.get("speaker") == next_turn.get("speaker")
    has_cue_shift = bool(next_turn.get("asset_cue"))
    # Small deterministic jitter so cadence feels conversational, not robotic.
    jitter = int(hashlib.sha256(f"{turn_index}:{text[:40]}".encode("utf-8")).hexdigest()[:2], 16) % 45

    if same_speaker:
        base = 175 + (jitter // 2)
    elif text.endswith("?") or words <= 10:
        base = 165 + jitter
    elif has_cue_shift or words >= 32:
        base = 305 + min(65, jitter + 20)
    else:
        base = 230 + jitter
    return max(150, min(380, int(base)))


def turn_pacing_ms(
    current_turn: dict[str, Any],
    next_turn: dict[str, Any] | None,
    *,
    turn_index: int = 1,
) -> int:
    """NotebookLM-style pacing between turns: negative = overlap, positive = silence gap (ms).

    Interruptions and backchannels overlap (-140..-260 ms) with the previous speaker
    ducked underneath; long explanatory turns keep only a short breath gap instead of dead air.
    """
    if next_turn is None:
        return 0
    cur_words = len(str(current_turn.get("text") or "").split())
    next_words = len(str(next_turn.get("text") or "").split())
    same_speaker = current_turn.get("speaker") == next_turn.get("speaker")
    jitter = int(hashlib.sha256(f"pace:{turn_index}:{cur_words}:{next_words}".encode("utf-8")).hexdigest()[:2], 16) % 41
    cur_text = str(current_turn.get("text") or "").strip()
    next_mode = str(next_turn.get("overlap_mode") or "").strip().lower()
    if next_mode == "pause":
        return 240 + jitter  # intentional brief dramatic beat
    if not same_speaker and (next_mode == "interrupt" or next_turn.get("interrupt")):
        return -(210 + jitter)  # -210..-250 ms interruption overlap
    if not same_speaker and (next_mode == "backchannel" or next_words <= 5):
        return -(150 + jitter)  # -150..-190 ms backchannel volley over the tail
    if not same_speaker and (cur_text.endswith("?") or cur_words <= 10):
        return -(140 + min(30, jitter))  # -140..-170 ms fast question/answer volley
    if same_speaker:
        return 90 + jitter  # continuation breath
    if cur_words >= 32 and next_words >= 20:
        return 140 + jitter  # long explanation -> long answer: short breath, no dead air
    return 125 + jitter


def _read_wav_mono_float(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"Expected 16-bit PCM WAV for {path.name}, got {width * 8}-bit")
    data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, int(rate)


def _resample_linear(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or samples.size == 0:
        return samples.astype(np.float32, copy=False)
    dst_len = max(1, int(round(samples.size * (dst_rate / float(src_rate)))))
    x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def _apply_micro_fades(samples: np.ndarray, sample_rate: int, fade_ms: float = 15.0) -> np.ndarray:
    """Remove DC offset, apply 15ms raised-cosine fades, and enforce -2 dBFS headroom before mixing."""
    if samples.size < 4 or sample_rate <= 0:
        return samples
    out = samples.astype(np.float32, copy=True)
    # Remove any slight DC bias before fade
    out -= float(np.mean(out, dtype=np.float64))
    ramp = min(int(round(sample_rate * (fade_ms / 1000.0))), out.size // 2)
    if ramp > 1:
        t = np.linspace(0.0, 1.0, ramp, dtype=np.float32)
        curve = (0.5 - 0.5 * np.cos(np.pi * t)).astype(np.float32)
        out[:ramp] *= curve
        out[-ramp:] *= curve[::-1]
        out[0] = 0.0
        out[-1] = 0.0
    peak = float(np.max(np.abs(out)))
    if peak > SAFE_HEADROOM_PEAK and peak > 0.0:
        out *= float(SAFE_HEADROOM_PEAK) / peak
    return out


def _soft_limit_float32(samples: np.ndarray, *, knee: float = 0.78, ceiling: float = 0.89) -> np.ndarray:
    """Transparent float32 soft-limiter protecting overlapping peaks with zero hard clipping."""
    out = np.asarray(samples, dtype=np.float32).copy()
    if out.size == 0:
        return out
    mag = np.abs(out)
    over = mag > knee
    if np.any(over):
        span = max(1e-4, ceiling - knee)
        excess = (mag[over] - knee) / span
        limited = knee + span * np.tanh(excess)
        out[over] = np.sign(out[over]) * limited
    return np.clip(out, -ceiling, ceiling)


def _turn_energy_stats(samples: np.ndarray, sample_rate: int, fps: int = 30) -> tuple[float, float, list[float]]:
    if samples.size == 0 or sample_rate <= 0:
        return 0.0, 0.0, []
    rms_mean = float(np.sqrt(np.mean(samples * samples) + 1e-12))
    rms_peak = float(np.max(np.abs(samples)))
    hop = max(1, int(round(sample_rate / float(fps))))
    n_frames = max(1, int(math.ceil(samples.size / hop)))
    curve: list[float] = []
    for i in range(n_frames):
        seg = samples[i * hop : (i + 1) * hop]
        val = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
        curve.append(round(min(1.0, val * 3.2), 4))
    return round(rms_mean, 5), round(rms_peak, 5), curve


def _default_kokoro_synthesizer(text: str, wav_path: Path, voice: str) -> tuple[list[tuple[float, float, str]], float]:
    from studio_kokoro import generate

    return generate(text, wav_path, voice=voice)


def _ass_timestamp(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    rem = sec % 60
    centis = int(round((rem - int(rem)) * 100))
    whole = int(rem)
    if centis >= 100:
        whole += 1
        centis = 0
    return f"{hours}:{minutes:02d}:{whole:02d}.{centis:02d}"


def _escape_ass(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\r", " ")
        .replace("\n", " ")
        .strip()
    )


def write_podcast_captions_ass(
    turns_timeline: dict[str, Any],
    output_path: Path,
    *,
    width: int,
    height: int,
    max_words_per_line: int = 5,
) -> Path:
    """Write turn-accurate synced ASS captions anchored safely in the bottom caption zone.

    Lines are capped by BOTH word count (2-5 per beat) and an estimated pixel-width budget
    derived from the frame width minus side margins, so long medical terms can never clip
    off the left/right edges on 9:16 or 16:9.
    """
    portrait = height > width
    font_size = 56 if portrait else 48
    margin_v = 290 if portrait else 78
    margin_lr = 68 if portrait else 220
    max_chars_per_line = max(14, int((width - margin_lr * 2) / (font_size * 0.60)))

    header = "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: HostA,DejaVu Sans,{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3,1,2,{margin_lr},{margin_lr},{margin_v},1",
        f"Style: HostB,DejaVu Sans,{font_size},&H00D8F3FF,&H00D8F3FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3,1,2,{margin_lr},{margin_lr},{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ])

    events: list[str] = []
    for turn in turns_timeline.get("turns") or []:
        style = "HostA" if turn.get("speaker") == "host_a" else "HostB"
        raw_timings = turn.get("word_timings") or []
        timings = []
        for mark in raw_timings:
            try:
                w_clean = assert_zero_speaker_leak(str(mark[2]), context="caption_word", auto_clean=True)
                if w_clean:
                    timings.append([mark[0], mark[1], w_clean])
            except (IndexError, TypeError):
                continue
        if timings:
            offset = 0
            while offset < len(timings):
                chunk_words: list[Any] = []
                chunk_chars = 0
                while offset < len(timings) and len(chunk_words) < max_words_per_line:
                    word = str(timings[offset][2])
                    extra = len(word) + (1 if chunk_words else 0)
                    if chunk_words and chunk_chars + extra > max_chars_per_line:
                        break
                    chunk_words.append(timings[offset])
                    chunk_chars += extra
                    offset += 1
                if not chunk_words:
                    break
                start = float(chunk_words[0][0])
                end = max(start + 0.12, float(chunk_words[-1][1]))
                raw_line = " ".join(str(item[2]) for item in chunk_words)
                safe_line = assert_zero_speaker_leak(raw_line, context="caption_line", auto_clean=True)
                line = _escape_ass(safe_line)
                if line:
                    events.append(f"Dialogue: 0,{_ass_timestamp(start)},{_ass_timestamp(end)},{style},,0,0,0,,{line}")
        else:
            start = float(turn.get("start_sec", 0.0))
            turn_end = max(start + 0.2, float(turn.get("end_sec", start + 0.5)))
            clean_turn_text = assert_zero_speaker_leak(str(turn.get("text") or ""), context="caption_turn", auto_clean=True)
            words = clean_turn_text.split()
            cursor = start
            idx = 0
            while idx < len(words):
                line_words: list[str] = []
                line_chars = 0
                while idx < len(words) and len(line_words) < max_words_per_line:
                    extra = len(words[idx]) + (1 if line_words else 0)
                    if line_words and line_chars + extra > max_chars_per_line:
                        break
                    line_words.append(words[idx])
                    line_chars += extra
                    idx += 1
                if not line_words:
                    break
                span = max(0.3, (turn_end - start) * (len(line_words) / max(1, len(words))))
                safe_line = assert_zero_speaker_leak(" ".join(line_words), context="caption_fallback", auto_clean=True)
                line = _escape_ass(safe_line)
                if line:
                    events.append(f"Dialogue: 0,{_ass_timestamp(cursor)},{_ass_timestamp(min(turn_end, cursor + span))},{style},,0,0,0,,{line}")
                cursor += span

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(header + "\n" + "\n".join(events) + "\n", encoding="utf-8")
    return output_path


def synthesize_dual_host_turns(
    turns: Sequence[dict[str, Any]],
    work_dir: Path,
    *,
    host_a_name: str = "Host A",
    host_b_name: str = "Host B",
    host_a_voice: str = DEFAULT_HOST_A_VOICE,
    host_b_voice: str = DEFAULT_HOST_B_VOICE,
    bed_audio: Path | None = None,
    audio_mastering: bool = True,
    synthesizer: Callable[[str, Path, str], tuple[list[tuple[float, float, str]], float]] | None = None,
) -> dict[str, Any]:
    """Synthesize isolated per-turn WAVs, master track, and `turns_timeline.json`.

    Returns a dictionary containing:
      - `master_audio`: Path to broadcast-mastered stereo 48 kHz WAV
      - `timeline_path`: Path to `turns_timeline.json`
      - `timeline`: Full timeline metadata dict (Phase 2 camera + Phase 3 MuseTalk ready)
    """
    if not turns:
        raise ValueError("At least one dialogue turn is required for Dual-Host Kokoro synthesis.")

    work_dir.mkdir(parents=True, exist_ok=True)
    turns_dir = work_dir / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)
    synth_fn = synthesizer or _default_kokoro_synthesizer

    voice_a = validate_podcast_voice(host_a_voice, DEFAULT_HOST_A_VOICE)
    voice_b = validate_podcast_voice(host_b_voice, DEFAULT_HOST_B_VOICE)
    if voice_a == voice_b:
        voice_a = DEFAULT_HOST_A_VOICE
        voice_b = DEFAULT_HOST_B_VOICE

    target_rate = 24000
    prepared: list[dict[str, Any]] = []

    for idx, raw_turn in enumerate(turns):
        turn_num = idx + 1
        speaker = "host_b" if raw_turn.get("speaker") == "host_b" else "host_a"
        # Strict voice isolation: host_a ALWAYS uses voice_a (male), host_b ALWAYS uses voice_b (female).
        requested_voice = raw_turn.get("voice")
        fallback_voice = voice_a if speaker == "host_a" else voice_b
        voice = validate_podcast_voice(requested_voice, fallback_voice)
        if speaker == "host_a" and voice == voice_b and voice_a != voice_b:
            voice = voice_a
        elif speaker == "host_b" and voice == voice_a and voice_a != voice_b:
            voice = voice_b
        text = assert_zero_speaker_leak(str(raw_turn.get("text") or "").strip(), context=f"tts_turn_{turn_num}", auto_clean=True)
        if not text:
            continue

        turn_filename = f"turn_{turn_num:03d}_{speaker}.wav"
        turn_wav = turns_dir / turn_filename
        word_marks, _ = synth_fn(text, turn_wav, voice)
        samples, src_rate = _read_wav_mono_float(turn_wav)
        if idx == 0 and src_rate >= 16000:
            target_rate = src_rate
        elif src_rate != target_rate:
            samples = _resample_linear(samples, src_rate, target_rate)
        # Apply 15ms raised-cosine micro-fades + -2 dBFS float32 headroom on every turn before mixing.
        samples = _apply_micro_fades(samples, target_rate, fade_ms=15.0)

        rms_mean, rms_peak, energy_curve = _turn_energy_stats(samples, target_rate, fps=30)
        prepared.append({
            "turn_num": turn_num,
            "raw_turn": raw_turn,
            "speaker": speaker,
            "voice": voice,
            "text": text,
            "turn_wav": turn_wav,
            "turn_filename": turn_filename,
            "samples": samples,
            "word_marks": word_marks or [],
            "rms_mean": rms_mean,
            "rms_peak": rms_peak,
            "energy_curve": energy_curve,
        })

    if not prepared:
        raise ValueError("No spoken dialogue turns could be synthesized.")

    # Placement pass: negative pacing overlaps the next turn over a ducked tail,
    # positive pacing leaves a short breath gap. Timings are computed AFTER placement
    # so captions, cameras, lip-sync windows and cutaways stay sample-accurate.
    placements: list[dict[str, Any]] = []
    cursor = 0
    for idx, seg in enumerate(prepared):
        dur_samples = int(seg["samples"].size)
        start = cursor
        end = start + dur_samples
        nxt = prepared[idx + 1]["raw_turn"] if idx + 1 < len(prepared) else None
        pacing_ms = turn_pacing_ms(seg["raw_turn"], nxt, turn_index=int(seg["turn_num"])) if nxt is not None else 0
        overlap_ms = -pacing_ms if pacing_ms < 0 else 0
        placements.append({**seg, "start_sample": start, "end_sample": end, "pacing_after_ms": pacing_ms, "overlap_after_ms": overlap_ms})
        cursor = end + int(round(target_rate * (pacing_ms / 1000.0)))

    tail_samples = int(round(target_rate * 0.18))
    total_samples = max(1, placements[-1]["end_sample"] + tail_samples)
    joined = np.zeros(total_samples, dtype=np.float32)
    timeline_turns: list[dict[str, Any]] = []
    prev_end = 0
    for seg in placements:
        samples = seg["samples"]
        start = int(seg["start_sample"])
        end = int(seg["end_sample"])
        overlap_samples = max(0, prev_end - start)
        if overlap_samples > 0:
            # Sample-accurate float32 overlap mix: smoothly duck the prior speaker's
            # overlapping tail to 0.35 over a 40ms raised-cosine ramp, hold 0.35 across
            # the remainder of the tail, and add both float32 waveforms cleanly.
            duck_ramp = max(2, min(overlap_samples, int(round(target_rate * 0.040))))
            duck_env = np.full(overlap_samples, 0.35, dtype=np.float32)
            t_duck = np.linspace(0.0, 1.0, duck_ramp, endpoint=False, dtype=np.float32)
            duck_env[:duck_ramp] = (1.0 - 0.65 * (0.5 - 0.5 * np.cos(np.pi * t_duck))).astype(np.float32)
            joined[start:prev_end] *= duck_env
            joined[start:end] += samples
        else:
            joined[start:end] += samples
        prev_end = end

        start_sec = start / float(target_rate)
        duration_sec = samples.size / float(target_rate)
        end_sec = end / float(target_rate)
        shifted_words: list[list[Any]] = []
        for mark in seg["word_marks"]:
            try:
                a, b, word = float(mark[0]), float(mark[1]), str(mark[2])
                shifted_words.append([round(start_sec + a, 4), round(start_sec + min(b, duration_sec), 4), word])
            except (IndexError, TypeError, ValueError):
                continue
        raw_turn = seg["raw_turn"]
        timeline_turns.append({
            "index": int(seg["turn_num"]),
            "speaker": seg["speaker"],
            "speaker_index": 0 if seg["speaker"] == "host_a" else 1,
            "speaker_name": str(raw_turn.get("speaker_name") or (host_a_name if seg["speaker"] == "host_a" else host_b_name)),
            "voice": seg["voice"],
            "audio_file": str(seg["turn_wav"]),
            "audio_relpath": f"turns/{seg['turn_filename']}",
            "text": seg["text"],
            "asset_cue": raw_turn.get("asset_cue"),
            "display_mode": raw_turn.get("display_mode"),
            "interrupt": bool(raw_turn.get("interrupt")),
            "overlap_mode": str(raw_turn.get("overlap_mode") or ("interrupt" if raw_turn.get("interrupt") else "normal")),
            "emotion": raw_turn.get("emotion"),
            "start_sec": round(start_sec, 4),
            "end_sec": round(end_sec, 4),
            "start_ms": int(round(start_sec * 1000)),
            "end_ms": int(round(end_sec * 1000)),
            "duration_sec": round(duration_sec, 4),
            "pause_after_ms": int(seg["pacing_after_ms"]) if int(seg["pacing_after_ms"]) > 0 else 0,
            "overlap_after_ms": int(seg["overlap_after_ms"]),
            "rms_mean": seg["rms_mean"],
            "rms_peak": seg["rms_peak"],
            "energy_30fps": seg["energy_curve"],
            "word_timings": shifted_words,
        })
    joined -= float(np.mean(joined, dtype=np.float64)) if joined.size else 0.0
    joined = _soft_limit_float32(joined, knee=0.78, ceiling=0.89)

    raw_master = work_dir / "podcast_raw_master.wav"
    with wave.open(str(raw_master), "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(target_rate)
        out_wf.writeframes((np.clip(joined, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())

    total_duration = round(joined.size / float(target_rate), 4)
    master_wav = work_dir / "podcast_master.wav"
    resample_48k = ffmpeg_resample_48k_filter()
    pitch_st = kokoro_pitch_semitones()

    if bed_audio and bed_audio.is_file():
        if audio_mastering:
            master_audio_with_bed_two_pass(
                raw_master,
                bed_audio,
                master_wav,
                duration_sec=total_duration,
                apply_voice_polish=True,
                apply_compressor=True,
                pitch_semitones=pitch_st,
                bed_volume="-24dB",
                duck_ratio=10.0,
                timeout=max(180, round(total_duration * 6)),
            )
        else:
            fc = (
                f"[0:a]{resample_48k},aformat=channel_layouts=stereo,asplit=2[vox_mix][vox_sc];"
                f"[1:a]{resample_48k},aformat=channel_layouts=stereo,volume=-24dB[bed];"
                "[bed][vox_sc]sidechaincompress=threshold=0.02:ratio=10:attack=25:release=650[bed_duck];"
                "[vox_mix][bed_duck]amix=inputs=2:duration=first:normalize=0[aout]"
            )
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-i", str(raw_master),
                    "-stream_loop", "-1", "-i", str(bed_audio),
                    "-filter_complex", fc,
                    "-map", "[aout]",
                    "-t", f"{total_duration:.4f}",
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                    str(master_wav),
                ],
                check=True,
                timeout=max(120, round(total_duration * 6)),
            )
    else:
        if audio_mastering:
            master_audio_two_pass(
                raw_master,
                master_wav,
                apply_voice_polish=True,
                apply_compressor=True,
                pitch_semitones=pitch_st,
                channels=2,
                sample_rate=48000,
                timeout=max(180, round(total_duration * 5)),
            )
        else:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-i", str(raw_master),
                    "-af", resample_48k,
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                    str(master_wav),
                ],
                check=True,
                timeout=max(120, round(total_duration * 5)),
            )

    master_metrics: dict[str, Any] = {}
    if audio_mastering:
        try:
            master_metrics = measure_audio_mastering_metrics(master_wav)
        except Exception:
            master_metrics = {}
    cur_speed = kokoro_speech_speed()
    blend_a = voice_blend_label(voice_a)
    blend_b = voice_blend_label(voice_b)
    if master_metrics:
        print(
            f"[podcast:audio] model={MODEL_FILENAME}({MODEL_PRECISION}) "
            f"lufs={master_metrics.get('integrated_lufs')} "
            f"true_peak_dbfs={master_metrics.get('true_peak_dbfs')} "
            f"clipped={master_metrics.get('clipped_samples')} "
            f"voices={blend_a} | {blend_b} speed={cur_speed:.2f} pitch_st={pitch_st:+.2f}",
            flush=True,
        )

    host_a_turns = [t for t in timeline_turns if t["speaker"] == "host_a"]
    host_b_turns = [t for t in timeline_turns if t["speaker"] == "host_b"]
    host_a_sec = round(sum(float(t["duration_sec"]) for t in host_a_turns), 3)
    host_b_sec = round(sum(float(t["duration_sec"]) for t in host_b_turns), 3)
    spoken_total_sec = max(0.001, host_a_sec + host_b_sec)
    overlap_count = sum(1 for t in timeline_turns if int(t.get("overlap_after_ms") or 0) > 0)
    speaker_stats = {
        "host_a": {
            "voice": voice_a,
            "turns": len(host_a_turns),
            "duration_sec": host_a_sec,
            "share_pct": round(100.0 * host_a_sec / spoken_total_sec, 1),
        },
        "host_b": {
            "voice": voice_b,
            "turns": len(host_b_turns),
            "duration_sec": host_b_sec,
            "share_pct": round(100.0 * host_b_sec / spoken_total_sec, 1),
        },
        "overlap_transitions": overlap_count,
    }
    print(
        f"[podcast:voices] host_a({voice_a}): turns={len(host_a_turns)} duration={host_a_sec:.1f}s "
        f"({speaker_stats['host_a']['share_pct']}%) | host_b({voice_b}): turns={len(host_b_turns)} "
        f"duration={host_b_sec:.1f}s ({speaker_stats['host_b']['share_pct']}%) | overlaps={overlap_count}",
        flush=True,
    )

    timeline = {
        "version": 2,
        "engine": "dual_kokoro",
        "sample_rate": target_rate,
        "total_duration_sec": total_duration,
        "hosts": {
            "host_a": {"name": host_a_name, "voice": voice_a},
            "host_b": {"name": host_b_name, "voice": voice_b},
        },
        "speaker_stats": speaker_stats,
        "audio_metrics": master_metrics,
        "speech_speed": cur_speed,
        "turns": timeline_turns,
    }
    timeline_path = work_dir / "turns_timeline.json"
    timeline_path.write_text(json.dumps(timeline, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "master_audio": master_wav,
        "timeline_path": timeline_path,
        "timeline": timeline,
    }
