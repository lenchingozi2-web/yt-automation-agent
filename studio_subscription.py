"""Preserve a single spoken subscription request on unapproved long-form renders."""
from __future__ import annotations

import json
import re

from studio_maintenance import metadata


def subscription_scenes(row: dict):
    details = metadata(row)
    # Approved masters, targeted edits and resumable checkpoints are immutable here.
    if (row.get("status") not in ("pending", "rendering") or details.get("revision")
            or details.get("render_checkpoint") or details.get("publish_approved_at")):
        return None
    seconds = details.get("duration_seconds") or details.get("duration") or 0
    try:
        if float(seconds) < 300:
            return None
    except (TypeError, ValueError):
        return None
    packed = row.get("scenes")
    try:
        scenes = json.loads(packed) if isinstance(packed, str) else packed
    except ValueError:
        return None
    if not isinstance(scenes, list) or len(scenes) < 3 or not all(isinstance(s, dict) for s in scenes):
        return None
    def narration(scene):
        return str(scene.get("narration") or scene.get("voiceover") or scene.get("text") or "")
    if any(re.search(r"\bsubscribe\b", narration(scene), re.I) for scene in scenes):
        return None
    # Append to a logical scene: no scene-cap increase or shifted revision indices.
    at = next((i for i, s in enumerate(scenes) if len(scenes) * .72 <= i < len(scenes)-1
               and s.get("chapter_title")), max(1, len(scenes)-2))
    updated = [dict(s) for s in scenes]
    updated[at]["narration"] = narration(scenes[at]).rstrip() + " If this breakdown helped, like this video and subscribe to LenxiQ for more."
    return json.dumps(updated) if isinstance(packed, str) else updated
