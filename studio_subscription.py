"""A single editorial subscription call and its full-frame presentation cut."""
from __future__ import annotations

import json
import re

from studio_maintenance import metadata

# A viewer invitation, not an incidental discussion of subscriptions.
SUBSCRIBE = re.compile(
    r"\b(?:subscribe\s+(?:to\s+(?:lenxiq|(?:(?:this|the|our|my)\s+)?channel)|for\s+more|and\s+(?:like|follow|stay|turn))"
    r"|(?:like|enjoyed|helped|please|remember|don't forget|consider|make sure|hit|tap|click)\b[^.!?]*?\bsubscribe\b"
    r"|subscribe\b[^.!?]*?\b(?:button|notification|channel))\b", re.I)
SENTENCES = re.compile(r"[^.!?]+[.!?]*|[.!?]+")
FALLBACK_PROMPT = "Like this video and subscribe to LenxiQ for more."


def is_subscription_prompt(text: str) -> bool:
    return bool(SUBSCRIBE.search(text))


def subscription_sentences(text: str) -> list[str]:
    return [sentence.strip() for sentence in SENTENCES.findall(text) if is_subscription_prompt(sentence)]


def subscription_scenes(row: dict):
    details = metadata(row)
    # Approved masters, targeted edits, resumable checkpoints, and verbatim AI Cinema scripts are immutable.
    if (row.get("status") not in ("pending", "rendering") or details.get("revision")
            or details.get("render_checkpoint") or details.get("publish_approved_at")
            or details.get("verbatim_script") is True
            or (details.get("ai_cinema_mode") is True and float(details.get("duration_seconds") or 60) < 60)):
        return None
    packed = row.get("scenes")
    try:
        scenes = json.loads(packed) if isinstance(packed, str) else packed
    except ValueError:
        return None
    if not isinstance(scenes, list) or not scenes or not all(isinstance(s, dict) for s in scenes):
        return None
    def narration(scene):
        return str(scene.get("narration") or scene.get("voiceover") or scene.get("text") or "")
    if any(is_subscription_prompt(narration(scene)) for scene in scenes):
        return None
    # Keep the original logical scene indices and all factual narration.
    at = next((i for i, s in enumerate(scenes) if len(scenes) * .72 <= i < len(scenes)-1
               and s.get("chapter_title")), max(0, len(scenes)-2))
    updated = [dict(s) for s in scenes]
    spoken = narration(scenes[at]).rstrip()
    updated[at]["narration"] = spoken + (" " if spoken.endswith((".", "!", "?")) else ". ") + FALLBACK_PROMPT
    return json.dumps(updated) if isinstance(packed, str) else updated


def _tokens(text: str) -> list[str]:
    return re.findall(r"[\w]+", text.casefold().replace("’", "'"))


def presenter_range(cues, seconds: float, narration: str) -> tuple[int, int] | None:
    """Map the actual invitation sentence to the final narration's timed captions.
    Cues contain real speech timings; use their boundaries, never a stock-image search.
    A pure CTA scene always gets the presenter for its entire duration.
    """
    sentences = subscription_sentences(narration)
    if not sentences:
        return None
    frames = max(1, round(seconds * 30))
    sentence = sentences[0]
    words = _tokens(sentence)
    if words == _tokens(narration):
        return 0, frames
    tokens = []
    for start, end, caption in cues:
        for word in _tokens(caption):
            tokens.append((word, start, end))
    labels = [token[0] for token in tokens]
    # Exact caption-token alignment can span multiple cues.
    for i in range(len(labels) - len(words) + 1):
        if labels[i:i+len(words)] == words:
            left = max(0, min(frames-1, round(tokens[i][1] * 30)))
            right = min(frames, max(left+1, round(tokens[i+len(words)-1][2] * 30)))
            return left, right
    # Pronunciation normalization can change a few words. Anchor on the actual
    # spoken subscribe cue then expand only to the sentence's approximate span.
    if "subscribe" in words:
        anchor = next((i for i, word in enumerate(labels) if word == "subscribe"), None)
        if anchor is not None:
            offset = words.index("subscribe")
            lo = max(0, anchor-offset)
            hi = min(len(labels)-1, anchor + len(words)-offset-1)
            left = max(0, min(frames-1, round(tokens[lo][1]*30)))
            right = min(frames, max(left+1, round(tokens[hi][2]*30)))
            return left, right
    # Captions can be unavailable in legacy imports; retain the whole short
    # renderer chunk rather than hiding the required host. No inset ever.
    return 0, frames


def presenter_shot_plan(cues, seconds: float, maximum: float, narration: str, *, allow_cta=True):
    """Frame-exact stock windows plus a separate full-screen CTA shot."""
    frames = max(1, round(seconds*30))
    cta = presenter_range(cues, seconds, narration) if allow_cta else None
    sections = [(0, frames, False)] if cta is None else [
        (0, cta[0], False), (cta[0], cta[1], True), (cta[1], frames, False)]
    windows = []
    for left, right, presenter in sections:
        if right <= left:
            continue
        count = 1 if presenter else max(1, (right-left+round(maximum*30)-1)//round(maximum*30))
        for i in range(count):
            a = left+round(i*(right-left)/count)
            b = left+round((i+1)*(right-left)/count)
            text = " ".join(caption for start,end,caption in cues if start < b/30 and end > a/30)
            windows.append((b-a, text or narration, presenter))
    return windows
