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

from studio_kokoro import VOICE_ALLOWLIST

DEFAULT_HOST_A_VOICE = "am_michael"
DEFAULT_HOST_B_VOICE = "af_heart"

MALE_KOKORO_VOICES: tuple[str, ...] = ("am_michael", "am_fenrir", "am_puck", "bm_george")
FEMALE_KOKORO_VOICES: tuple[str, ...] = (
    "af_heart",
    "af_bella",
    "af_sarah",
    "af_nicole",
    "af_aoede",
    "af_kore",
    "bf_emma",
    "bf_isabella",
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


def _extract_cues(raw_text: str) -> tuple[str, str | None, str | None, bool]:
    """Extract optional `[ASSET: ...]`, `[DISPLAY: ...]`, and `[interrupt]` cues; strip from spoken text."""
    asset_cue: str | None = None
    display_mode: str | None = None
    interrupt = bool(_INTERRUPT_RE.search(raw_text or ""))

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

    cleaned = _ASSET_CUE_RE.sub(_on_asset, raw_text)
    cleaned = _DISPLAY_CUE_RE.sub(_on_display, cleaned)
    cleaned = _INTERRUPT_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, asset_cue, display_mode, interrupt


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
    name_a = (host_a_name or "Host A").strip()[:80] or "Host A"
    name_b = (host_b_name or "Host B").strip()[:80] or "Host B"
    effective_count = 1 if speaker_count == 1 else 2

    raw_turns: list[dict[str, Any]] = []

    if structured_turns:
        for idx, item in enumerate(structured_turns):
            if not isinstance(item, dict):
                continue
            raw_text = str(item.get("text") or item.get("narration") or "").strip()
            if not raw_text:
                continue
            spoken, inline_asset, inline_display, inline_interrupt = _extract_cues(raw_text)
            if not spoken:
                continue
            speaker = _normalize_speaker(
                item.get("speaker") or item.get("host"),
                host_a_name=name_a,
                host_b_name=name_b,
                speaker_count=effective_count,
            ) or ("host_a" if effective_count == 1 or idx % 2 == 0 else "host_b")
            explicit_asset = str(item.get("asset_id") or item.get("asset_cue") or "").strip() or inline_asset
            raw_display = str(item.get("display_mode") or "").strip().lower()
            display_mode = raw_display if raw_display in VALID_DISPLAY_MODES else inline_display
            raw_turns.append({
                "speaker": speaker,
                "text": spoken,
                "asset_cue": explicit_asset,
                "display_mode": display_mode,
                "interrupt": bool(inline_interrupt or item.get("interrupt")),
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

        # Build speaker label regex covering HOST_A/HOST_B, Host A/Host B, and custom host names.
        escaped_names = [
            re.escape(label)
            for label in dict.fromkeys(
                [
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
                    "Speaker 1",
                    "Speaker 2",
                    name_a,
                    name_b,
                ]
            )
            if label.strip()
        ]
        label_re = re.compile(
            r"^\s*(?:\*\*|__)?(" + "|".join(escaped_names) + r")(?:\*\*|__)?\s*[:\-–—]\s*(.*)$",
            re.IGNORECASE,
        )

        labeled_any = False
        pending_lines: list[tuple[str | None, str]] = []
        for block in blocks:
            for raw_line in block.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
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
                    spoken, asset_cue, display_mode, interrupt = _extract_cues(text_part)
                    if spoken:
                        raw_turns.append({
                            "speaker": current_speaker,
                            "text": spoken,
                            "asset_cue": asset_cue,
                            "display_mode": display_mode,
                            "interrupt": interrupt,
                        })
                else:
                    spoken, asset_cue, display_mode, interrupt = _extract_cues(text_part)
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
                    else:
                        raw_turns.append({
                            "speaker": current_speaker,
                            "text": spoken,
                            "asset_cue": asset_cue,
                            "display_mode": display_mode,
                            "interrupt": interrupt,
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
                spoken, asset_cue, display_mode, interrupt = _extract_cues(para)
                if not spoken:
                    continue
                speaker = "host_a" if effective_count == 1 or idx % 2 == 0 else "host_b"
                raw_turns.append({
                    "speaker": speaker,
                    "text": spoken,
                    "asset_cue": asset_cue,
                    "display_mode": display_mode,
                    "interrupt": interrupt,
                })

    turns: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_turns, start=1):
        speaker = "host_a" if effective_count == 1 or entry["speaker"] != "host_b" else "host_b"
        turns.append({
            "index": idx,
            "speaker": speaker,
            "speaker_index": 0 if speaker == "host_a" else 1,
            "speaker_name": name_a if speaker == "host_a" else name_b,
            "voice": voice_a if speaker == "host_a" else voice_b,
            "text": entry["text"],
            "asset_cue": entry.get("asset_cue"),
            "display_mode": entry.get("display_mode"),
            "interrupt": bool(entry.get("interrupt")),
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

    Quick exchanges and explicit `[interrupt]` turns overlap (-120..-280 ms) with the previous
    speaker ducked underneath; backchannels land on top of the tail; long explanatory turns
    keep only a short breath gap instead of dead air.
    """
    if next_turn is None:
        return 0
    cur_words = len(str(current_turn.get("text") or "").split())
    next_words = len(str(next_turn.get("text") or "").split())
    same_speaker = current_turn.get("speaker") == next_turn.get("speaker")
    jitter = int(hashlib.sha256(f"pace:{turn_index}:{cur_words}:{next_words}".encode("utf-8")).hexdigest()[:2], 16) % 41
    cur_text = str(current_turn.get("text") or "").strip()
    if next_turn.get("interrupt") and not same_speaker:
        return -(225 + jitter)  # -225..-265 ms interruption overlap
    if not same_speaker and next_words <= 5:
        return -(150 + jitter)  # backchannel volley over the tail
    if not same_speaker and (cur_text.endswith("?") or cur_words <= 10):
        return -(120 + jitter)  # fast question/answer volley
    if same_speaker:
        return 90 + jitter  # continuation breath
    if cur_words >= 32 and next_words >= 20:
        return 140 + jitter  # long explanation -> long answer: short breath, no dead air
    return 130 + jitter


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
    font_size = 58 if portrait else 46
    margin_v = 300 if portrait else 100
    margin_lr = 64 if portrait else 150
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
        timings = turn.get("word_timings") or []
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
                line = _escape_ass(" ".join(str(item[2]) for item in chunk_words))
                if line:
                    events.append(f"Dialogue: 0,{_ass_timestamp(start)},{_ass_timestamp(end)},{style},,0,0,0,,{line}")
        else:
            start = float(turn.get("start_sec", 0.0))
            turn_end = max(start + 0.2, float(turn.get("end_sec", start + 0.5)))
            words = str(turn.get("text") or "").split()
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
                line = _escape_ass(" ".join(line_words))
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

    target_rate = 24000
    prepared: list[dict[str, Any]] = []

    for idx, raw_turn in enumerate(turns):
        turn_num = idx + 1
        speaker = "host_b" if raw_turn.get("speaker") == "host_b" else "host_a"
        voice = validate_podcast_voice(raw_turn.get("voice"), voice_a if speaker == "host_a" else voice_b)
        text = str(raw_turn.get("text") or "").strip()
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
            # Duck the previous tail (1.0 -> 0.35 raised cosine) and fade the new turn in over it.
            ramp = np.linspace(0.0, 1.0, overlap_samples, endpoint=False, dtype=np.float32)
            smooth = (0.5 - 0.5 * np.cos(np.pi * ramp)).astype(np.float32)
            joined[start:prev_end] *= (1.0 - 0.65 * smooth)
            fade_in = (0.30 + 0.70 * smooth).astype(np.float32)
            joined[start : start + overlap_samples] += samples[:overlap_samples] * fade_in
            joined[start + overlap_samples : end] += samples[overlap_samples:]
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
    peak = float(np.max(np.abs(joined))) if joined.size else 0.0
    if peak > 0.94:
        joined = joined * (0.94 / peak)

    raw_master = work_dir / "podcast_raw_master.wav"
    with wave.open(str(raw_master), "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(target_rate)
        out_wf.writeframes((np.clip(joined, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())

    total_duration = round(joined.size / float(target_rate), 4)
    master_wav = work_dir / "podcast_master.wav"

    if bed_audio and bed_audio.is_file():
        norm_step = ",loudnorm=I=-14:TP=-1.5:LRA=11" if audio_mastering else ""
        fc = (
            "[0:a]highpass=f=65,lowpass=f=19000,aresample=48000,aformat=channel_layouts=stereo,asplit=2[vox_mix][vox_sc];"
            "[1:a]aresample=48000,aformat=channel_layouts=stereo,volume=-24dB[bed];"
            "[bed][vox_sc]sidechaincompress=threshold=0.02:ratio=10:attack=25:release=650[bed_duck];"
            f"[vox_mix][bed_duck]amix=inputs=2:duration=first:normalize=0{norm_step}[aout]"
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
        af = "highpass=f=65,lowpass=f=19000,aresample=48000,loudnorm=I=-14:TP=-1.5:LRA=11" if audio_mastering else "aresample=48000"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(raw_master),
                "-af", af,
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(master_wav),
            ],
            check=True,
            timeout=max(120, round(total_duration * 5)),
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
        "turns": timeline_turns,
    }
    timeline_path = work_dir / "turns_timeline.json"
    timeline_path.write_text(json.dumps(timeline, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "master_audio": master_wav,
        "timeline_path": timeline_path,
        "timeline": timeline,
    }
