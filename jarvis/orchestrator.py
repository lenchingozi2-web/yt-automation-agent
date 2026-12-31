"""Jarvis autonomous orchestrator: non-blocking sweep, Drive podcast synthesis, auto long+teaser short, analytics."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .analytics import next_growth_playbook, run_analytics_pass
from .drive_reader import (
    ReadOnlyDriveClient,
    get_keyless_access_token,
    prioritize_high_yield_exam_text,
)
from .state_machine import (
    MIN_SCHEDULE_MINUTES,
    append_journal,
    assert_mode_allowed,
    assert_not_promotions_action,
    assert_schedule_safe,
    create_ticket,
    ensure_day_slots,
    is_render_timed_out,
    is_retry_due,
    lagos_day,
    load_state,
    record_ticket_failure,
    resolve_course_for_day,
    save_state,
    schedule_ticket_retry,
    transition_ticket,
    utc_now,
)
from .studio_client import LenxiQMcpClient, SupabaseRestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = REPO_ROOT / "memory" / "jarvis_state.json"
JOURNAL_PATH = REPO_ROOT / "memory" / "jarvis_journal.md"

EXISTING_PROMPT_RE = re.compile(
    r"\b(?:like (?:this|the) video|hit (?:the )?like|(?:like and |and )subscribe|"
    r"subscribe (?:to (?:this|the|our|my) channel|to LenxiQ|for more)|give (?:this|it) a like)\b",
    re.IGNORECASE,
)

AUTO_LONG_TOPICS: tuple[str, ...] = (
    "Evidence-based ways AI clinical decision support changes diagnostic accuracy without replacing physicians",
    "Why active recall and spaced repetition outperform rereading for medical board exams",
    "How antimicrobial stewardship studies test real-world resistance outcomes",
    "Understanding diagnostic test sensitivity, specificity, and pretest probability in clinical practice",
    "How pharmacokinetics determines safe dosing intervals in renal and hepatic impairment",
)


DEFAULT_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
)


def _gemini_model_candidates() -> list[str]:
    """Mirror src/lib/studio-research.ts model selection and fallback order."""
    configured = (os.getenv("JARVIS_SCRIPT_MODEL") or os.getenv("STUDIO_SCRIPT_MODEL") or "").strip()
    candidates: list[str] = []
    for model in (configured, *DEFAULT_GEMINI_MODELS):
        if model and model not in candidates:
            candidates.append(model)
    return candidates


def _call_llm_json(prompt: str, max_tokens: int = 8000) -> dict[str, Any]:
    """Generate structured JSON via GEMINI_API_KEY (REST, stdlib only) with model fallback."""
    gemini_key = (
        os.getenv("GEMINI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("GOOGLE_GENERATIVE_AI_API_KEY")
        or ""
    ).strip().strip('"').strip("'")
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY is not configured for script synthesis.")

    failures: list[str] = []
    for model in _gemini_model_candidates():
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(model, safe='')}:generateContent"
        )
        gen_config: dict[str, Any] = {
            "responseMimeType": "application/json",
            "maxOutputTokens": max_tokens,
            "temperature": 0.4,
        }
        if "3." in model:
            gen_config["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
        elif model == "gemini-2.5-flash":
            gen_config["thinkingConfig"] = {"thinkingBudget": 0}
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt + "\nReturn only valid JSON."}]}],
            "generationConfig": gen_config,
        }).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key},
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            if err.code in (404, 429, 500, 502, 503, 504):
                failures.append(f"{model}: HTTP {err.code}")
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as err:
            failures.append(f"{model}: {type(err).__name__}")
            continue
        parts = (raw.get("candidates") or [{}])[0].get("content", {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
        if not text:
            failures.append(f"{model}: empty response")
            continue
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            failures.append(f"{model}: invalid JSON")
            continue

    raise RuntimeError(
        "Gemini JSON synthesis failed across all candidate models: " + "; ".join(failures)
    )


def build_teaser_short_payload(long_video_row: dict[str, Any], *, short_job_id: str, ticket_id: str) -> dict[str, Any] | None:
    """Mirror Studio's teaserDraft() strictly from the completed, uploaded Auto long video."""
    scenes_raw = long_video_row.get("scenes")
    if isinstance(scenes_raw, str):
        scenes_raw = json.loads(scenes_raw)
    if not isinstance(scenes_raw, list) or not scenes_raw:
        return None
    meta = scenes_raw[0].get("_studio", {}) if isinstance(scenes_raw[0], dict) else {}
    youtube_url = str(meta.get("youtube_url") or "")
    youtube_id = str(meta.get("youtube_id") or "")
    if not youtube_url and youtube_id:
        youtube_url = f"https://www.youtube.com/watch?v={youtube_id}"
    if not youtube_url:
        return None
    duration = int(meta.get("actual_duration_seconds") or meta.get("duration_seconds") or 0)
    if duration < 300:
        return None

    selected: list[dict[str, Any]] = []
    word_count = 0
    for scene in scenes_raw:
        if not isinstance(scene, dict):
            continue
        narration = str(scene.get("narration") or "").strip()
        if not narration or EXISTING_PROMPT_RE.search(narration):
            continue
        w = len(narration.split())
        if word_count + w > 155 and selected:
            break
        selected.append({
            "scene_number": len(selected) + 1,
            "narration": narration,
            "search_queries": scene.get("search_queries") or ["medical education"],
            "source_ids": scene.get("source_ids") or [],
        })
        word_count += w
        if word_count >= 116:
            break
    if word_count < 65:
        return None

    selected.append({
        "scene_number": len(selected) + 1,
        "narration": "For the full breakdown, watch the longer video on LenxiQ.",
        "search_queries": selected[-1]["search_queries"],
        "source_ids": [],
    })
    title = str(long_video_row.get("title") or "LenxiQ Highlight")[:100]
    tags = list(meta.get("tags") or ["lenxiq", "medicine", "shorts"])[:20]
    description = f"An excerpt from {title}\n\nFull video\n{youtube_url}"
    short_duration = max(60, min(180, round(word_count / 2.25) + 8))

    selected[0]["_studio"] = {
        "aspect_ratio": "9:16",
        "format": "9:16",
        "duration_seconds": short_duration,
        "description": description,
        "tags": tags,
        "thumbnail_title": str(meta.get("thumbnail_title") or title)[:76],
        "thumbnail_mode": "video_frame",
        "custom_creation": False,
        "podcast_mode": False,
        "ai_cinema_mode": False,
        "jarvis_ticket_id": ticket_id,
        "derived_from_video_id": str(long_video_row.get("id") or ""),
        "derived_from_youtube_url": youtube_url,
    }
    return {
        "id": short_job_id,
        "title": title,
        "status": "pending",
        "scenes": selected,
    }


def _select_verified_podcast_assets(mcp: LenxiQMcpClient, course: str) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch verified podcast assets for visual cues + select a podcast-assets thumbnail key."""
    if not mcp.configured:
        return [], None
    try:
        assets = mcp.search_podcast_assets(course, verified_only=True, limit=12)
    except Exception:
        return [], None
    thumb_key: str | None = None
    for asset in assets:
        r2_key = str(asset.get("r2_key") or "").strip()
        if r2_key.startswith("podcast-assets/"):
            thumb_key = r2_key
            break
    return assets, thumb_key


def _synthesize_mb_podcast(course: str, episode_num: int, exam_text: str, assets: list[dict[str, Any]]) -> dict[str, Any]:
    asset_summary = [
        {
            "id": a.get("id"),
            "label": a.get("caption_label") or a.get("title"),
            "structures": a.get("visible_structures"),
            "negative_tags": a.get("negative_tags"),
        }
        for a in assets[:8]
        if a.get("id")
    ]
    focus = (
        "MCQs & rapid high-yield exam traps"
        if episode_num == 1
        else "Theory questions, practical/OSPE spots & differential diagnosis"
    )
    prompt = f"""You are Jarvis writing Episode {episode_num} of a 30-minute dual-host MB medical exam review podcast for LenxiQ.
Course: {course}
Episode Focus: {focus}

Style rules:
- Teach like an experienced medical mentor preparing students for MB exams.
- High-yield, exam-focused, zero fluff, conversational back-and-forth.
- Open in the first 15 seconds with a sharp exam stem or trap (NO generic greeting).
- Format every speaking turn as HOST_A: or HOST_B: in the script string.
- Never invent [ASSET: <uuid>] IDs; only embed UUIDs listed in Verified Assets below when relevant, respecting negative_tags.
- Never mention or use YouTube Promotions.

Verified Assets (may be empty):
{json.dumps(asset_summary, ensure_ascii=False)}

Extracted Lecture Text (text-only; MCQs, theory, practical prioritized):
{prioritize_high_yield_exam_text(exam_text, max_chars=16000)}

Return JSON with keys:
- title (<= 95 chars, high-yield organic exam title mentioning {course})
- description (clean YouTube description with study focus + organic exam keywords, no URLs)
- tags (array of 8-15 concise medical exam tags)
- script (rich dual-host HOST_A: / HOST_B: dialogue script targeting ~30 minutes of teaching; dense exam reasoning, comparisons, and memory hooks)
"""
    return _call_llm_json(prompt, max_tokens=8000)


def parse_wakeup_payload(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    """Parse repository_dispatch jarvis_wakeup client_payload safely."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def sweep_active_tickets(
    state: dict[str, Any],
    mcp: LenxiQMcpClient,
    supabase: SupabaseRestClient,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
    wakeup_payload: dict[str, Any] | None = None,
) -> list[str]:
    """Reconcile all in-flight tickets against Studio without any sleep loops."""
    ts = now or utc_now()
    notes: list[str] = []
    tickets = state.get("tickets") or {}
    wake = parse_wakeup_payload(wakeup_payload)
    wake_video_id = str(wake.get("video_id") or "").strip()
    wake_yt_id = str(wake.get("youtube_video_id") or wake.get("youtube_id") or "").strip()
    if wake_video_id and wake_yt_id:
        for t in tickets.values():
            if str(t.get("job_id") or "") == wake_video_id:
                t["youtube_id"] = wake_yt_id
                t["youtube_url"] = f"https://www.youtube.com/watch?v={wake_yt_id}"
                if t.get("state") in {"QUEUED", "RENDERING", "READY"}:
                    transition_ticket(t, "UPLOADED", note=f"jarvis_wakeup confirmed upload ({wake_yt_id})", now=ts)
                notes.append(f"{t['ticket_id']}: wakeup linked YouTube ID {wake_yt_id}.")
    if not tickets:
        return notes

    queue_by_id: dict[str, dict[str, Any]] = {}
    if mcp.configured and not dry_run:
        try:
            for job in mcp.list_queue(limit=50):
                if job.get("job_id"):
                    queue_by_id[str(job["job_id"])] = job
        except Exception as exc:
            notes.append(f"Sweep could not read Studio MCP list_queue: {exc}")

    for ticket in list(tickets.values()):
        st = ticket.get("state")
        job_id = str(ticket.get("job_id") or "")
        if st in {"QUEUED", "RENDERING"}:
            if is_render_timed_out(ticket, ts):
                retryable = record_ticket_failure(ticket, "Render exceeded 4h timeout window.", now=ts)
                notes.append(f"{ticket['ticket_id']}: timed out -> FAILED (retryable={retryable}).")
                continue
            job = queue_by_id.get(job_id)
            if not job and mcp.configured and not dry_run and job_id:
                try:
                    job = mcp.get_job_status(job_id)
                except Exception:
                    job = None
            if not job:
                continue
            jstatus = str(job.get("status") or "").lower()
            if jstatus == "rendering" and st == "QUEUED":
                transition_ticket(ticket, "RENDERING", note="Studio worker rendering", now=ts)
                notes.append(f"{ticket['ticket_id']}: QUEUED -> RENDERING.")
            elif jstatus == "completed" and job.get("download_ready"):
                transition_ticket(ticket, "READY", note="Render completed and MP4 ready", now=ts)
                notes.append(f"{ticket['ticket_id']}: {st} -> READY.")
            elif jstatus == "failed":
                err = str(job.get("error_message") or job.get("progress_note") or "Render failed in Studio worker")
                retryable = record_ticket_failure(ticket, err, now=ts)
                notes.append(f"{ticket['ticket_id']}: {st} -> FAILED (retryable={retryable}).")

        elif st == "READY":
            if dry_run or not mcp.configured:
                continue
            publish_at = (ts + timedelta(minutes=MIN_SCHEDULE_MINUTES)).isoformat()
            assert_schedule_safe("private", publish_at, ts)
            stage_res = mcp.stage_youtube_upload({
                "job_id": job_id,
                "privacy_status": "private",
                "schedule_minutes": MIN_SCHEDULE_MINUTES,
                "title": ticket.get("title"),
            })
            if stage_res.get("ok"):
                ticket["publish_at"] = (stage_res.get("data") or {}).get("publish_at") or publish_at
                transition_ticket(ticket, "SCHEDULED_1H", note="Staged private +60m to Public", now=ts)
                notes.append(f"{ticket['ticket_id']}: READY -> SCHEDULED_1H ({ticket['publish_at']}).")
            else:
                notes.append(f"{ticket['ticket_id']}: stage_youtube_upload deferred ({stage_res.get('error')}).")

        elif st in {"UPLOADED", "SCHEDULED_1H"}:
            # Check if YouTube ID landed via Studio worker.
            if not ticket.get("youtube_id") and job_id in queue_by_id:
                yt_id = queue_by_id[job_id].get("youtube_id")
                if yt_id:
                    ticket["youtube_id"] = str(yt_id)
                    ticket["youtube_url"] = f"https://www.youtube.com/watch?v={yt_id}"
            # For auto_long with an uploaded YouTube video, derive & queue the paired teaser Short once.
            day_slots = (state.get("daily_slots") or {}).get(str(ticket["day"])) or {}
            already_spawned = bool(
                ticket.get("teaser_job_id")
                or ticket.get("child_short_ticket_id")
                or day_slots.get("auto_short")
            )
            if (
                ticket.get("slot") == "auto_long"
                and ticket.get("youtube_id")
                and not already_spawned
                and not dry_run
                and supabase.configured
            ):
                long_row = supabase.get_video(job_id)
                if long_row:
                    short_ticket, created = create_ticket(
                        state,
                        day=str(ticket["day"]),
                        slot="auto_short",
                        mode="auto_short",
                        title=str(ticket.get("title") or "LenxiQ Short"),
                        source_ticket_id=ticket["ticket_id"],
                        thumbnail_mode="video_frame",
                        now=ts,
                    )
                    if created:
                        payload = build_teaser_short_payload(
                            long_row,
                            short_job_id=short_ticket["job_id"],
                            ticket_id=short_ticket["ticket_id"],
                        )
                        if payload:
                            assert_mode_allowed(payload["scenes"][0].get("_studio", {}))
                            assert_not_promotions_action(payload)
                            supabase.insert_video(payload)
                            ticket["child_short_ticket_id"] = short_ticket["ticket_id"]
                            ticket["teaser_job_id"] = short_ticket["job_id"]
                            short_ticket["source_video_id"] = job_id
                            transition_ticket(ticket, "RENDERING_SHORT", note=f"Teaser short {short_ticket['ticket_id']} queued", now=ts)
                            notes.append(f"{ticket['ticket_id']}: queued paired teaser Short {short_ticket['ticket_id']} (teaser_job_id={short_ticket['job_id']}).")
                        else:
                            record_ticket_failure(short_ticket, "Long video did not meet teaserDraft criteria (>=300s, 65+ words).", now=ts)
            # Advance SCHEDULED_1H -> MONITORING once publish time passes.
            if ticket.get("state") == "SCHEDULED_1H" and ticket.get("publish_at"):
                pub_dt = datetime.fromisoformat(str(ticket["publish_at"]).replace("Z", "+00:00"))
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                if ts >= pub_dt:
                    transition_ticket(ticket, "MONITORING", note="Scheduled publish window passed; entering organic monitoring", now=ts)
                    notes.append(f"{ticket['ticket_id']}: SCHEDULED_1H -> MONITORING.")

        elif st == "RENDERING_SHORT":
            child_id = ticket.get("child_short_ticket_id")
            child = tickets.get(child_id) if child_id else None
            if child and child.get("state") in {"SCHEDULED_1H", "UPLOADED", "MONITORING"}:
                transition_ticket(ticket, "SCHEDULED_1H", note="Paired teaser Short staged", now=ts)
                notes.append(f"{ticket['ticket_id']}: RENDERING_SHORT -> SCHEDULED_1H (short staged).")

        elif st == "FAILED" and is_retry_due(ticket, ts):
            schedule_ticket_retry(ticket, now=ts)
            notes.append(f"{ticket['ticket_id']}: retry #{ticket['retry_count']} scheduled.")

    return notes


def run_drive_scan(
    state: dict[str, Any],
    course: str,
    *,
    dry_run: bool = False,
) -> tuple[str, list[str]]:
    """Scan Drive read-only for today's course text and flag unmapped files (never guesses)."""
    notes: list[str] = []
    root_folder_id = (os.getenv("JARVIS_DRIVE_FOLDER_ID") or "").strip() or str(state["drive"]["folder_id"])
    if dry_run:
        has_token = bool((os.getenv("GOOGLE_OAUTH_ACCESS_TOKEN") or os.getenv("GDRIVE_ACCESS_TOKEN") or "").strip())
        if not has_token:
            notes.append(f"[dry-run] Would scan Drive folder {root_folder_id} (read-only) for '{course}'.")
            return "", notes
        try:
            token = get_keyless_access_token()
            client = ReadOnlyDriveClient(token, root_folder_id=root_folder_id)
            top_items = client.list_children(root_folder_id)
            mapped, unmapped = client.scan_course_files()
            top_names = [f"{i.get('name')} ({'folder' if i.get('mimeType') == 'application/vnd.google-apps.folder' else 'file'})" for i in top_items[:25]]
            notes.append(
                f"[dry-run] Drive folder {root_folder_id} readable: {len(top_items)} top-level item(s) -> {top_names}"
            )
            counts = {c: len(fs) for c, fs in mapped.items() if fs}
            notes.append(f"[dry-run] Mapped course text-file counts: {counts or 'none'} | Unmapped items: {len(unmapped)}")
            if unmapped:
                notes.append(f"[dry-run] Unmapped sample: {[u.get('path') or u.get('name') for u in unmapped[:15]]}")
        except Exception as exc:
            notes.append(f"[dry-run] Drive read-only probe failed for {root_folder_id}: {exc}")
        return "", notes
    try:
        token = get_keyless_access_token()
    except Exception as exc:
        notes.append(f"Drive keyless auth unavailable ({exc}); skipping Drive text pull this run.")
        return "", notes

    client = ReadOnlyDriveClient(token, root_folder_id=root_folder_id)
    mapped, unmapped = client.scan_course_files()
    state["drive"]["last_scan_at"] = utc_now().isoformat()
    state["drive"]["unmapped_files"] = unmapped[:100]
    if unmapped:
        notes.append(f"Flagged {len(unmapped)} unmapped Drive item(s) for owner review (never guessed).")

    course_files = mapped.get(course) or []
    notes.append(f"Drive scan found {len(course_files)} text-eligible file(s) for '{course}'.")
    processed = state["drive"].setdefault("processed_files", {})

    # Pick unprocessed files first, then reuse oldest if cycling back.
    ordered = sorted(
        course_files,
        key=lambda f: (1 if f["id"] in processed else 0, str(f.get("modifiedTime") or "")),
    )
    collected: list[str] = []
    total = 0
    for meta in ordered:
        if total >= 16000:
            break
        try:
            text = client.download_text(meta)
        except Exception as exc:
            notes.append(f"Skipped unreadable file '{meta['name']}': {exc}")
            continue
        if not text.strip():
            continue
        collected.append(f"### Source: {meta['path']}\n{text}")
        total += len(text)
        processed[meta["id"]] = {
            "name": meta["name"],
            "course": course,
            "modifiedTime": meta.get("modifiedTime"),
            "read_at": utc_now().isoformat(),
        }
    return "\n\n".join(collected), notes


def _queue_missing_daily_slots(
    state: dict[str, Any],
    day: str,
    course: str,
    mcp: LenxiQMcpClient,
    supabase: SupabaseRestClient,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> list[str]:
    """Queue up to 2x 30m course Podcasts + 1x Auto long video (never Custom/AI Cinema)."""
    ts = now or utc_now()
    notes: list[str] = []
    slots = ensure_day_slots(state, day)

    # 1. Podcasts (podcast_1, podcast_2) for today's MB course.
    missing_podcasts = [s for s in ("podcast_1", "podcast_2") if not slots.get(s)]
    if missing_podcasts:
        exam_text, drive_notes = run_drive_scan(state, course, dry_run=dry_run)
        notes.extend(drive_notes)
        assets, thumb_key = _select_verified_podcast_assets(mcp, course) if not dry_run else ([], None)
        for slot in missing_podcasts:
            ep = 1 if slot == "podcast_1" else 2
            if dry_run:
                ticket, created = create_ticket(
                    state,
                    day=day,
                    slot=slot,
                    mode="podcast",
                    course=course,
                    title=f"[DRY-RUN] {course} MB Exam Review — Ep {ep}",
                    thumbnail_mode="brand",
                    thumbnail_asset_key=thumb_key,
                    now=ts,
                )
                if created:
                    notes.append(f"[dry-run] Prepared ticket {ticket['ticket_id']} ({course}, Ep {ep}, 30m).")
                continue
            if not mcp.configured:
                notes.append(f"Skipped {slot} (LENXIQ_MCP_TOKEN not configured).")
                break
            if not exam_text.strip():
                notes.append(f"Skipped {slot} (no extracted Drive text available for '{course}' yet).")
                break
            draft = _synthesize_mb_podcast(course, ep, exam_text, assets)
            script = str(draft.get("script") or "").strip()
            if not script:
                notes.append(f"Skipped {slot}: LLM returned empty podcast script.")
                continue
            # Check Modal safe budget before enabling lip-sync.
            lipsync = True
            try:
                est = mcp.estimate_podcast_cost(script, lipsync_enabled=True, aspect_ratio="16:9")
                if est.get("blocked") or (est.get("ok") is False):
                    lipsync = False
                    notes.append(f"{slot}: falling back to lipsync_enabled=false to stay inside $26.50 Modal cap.")
            except Exception:
                lipsync = False
            ticket, created = create_ticket(
                state,
                day=day,
                slot=slot,
                mode="podcast",
                course=course,
                title=str(draft.get("title") or f"{course} MB Exam Review Ep {ep}")[:120],
                thumbnail_mode="brand",
                thumbnail_asset_key=thumb_key,
                now=ts,
            )
            if not created:
                continue
            res = mcp.create_podcast_job({
                "title": ticket["title"],
                "description": str(draft.get("description") or f"High-yield {course} MB exam review.")[:4800],
                "script": script,
                "tags": list(draft.get("tags") or [course.lower(), "mb exam", "podcast", "lenxiq"])[:20],
                "aspect_ratio": "16:9",
                "cutaway_mode": "verified_and_pixabay",
                "display_style": "showcase_panel",
                "thumbnail_mode": "brand",
                **({"thumbnail_asset_key": thumb_key} if thumb_key else {}),
                "lipsync_enabled": lipsync,
                "jarvis_ticket_id": ticket["ticket_id"],
            })
            if res.get("ok"):
                actual_job_id = str((res.get("data") or {}).get("job_id") or ticket["job_id"])
                ticket["job_id"] = actual_job_id
                notes.append(f"Queued {ticket['ticket_id']} -> job {actual_job_id} ({course}, thumb={thumb_key or 'host_portrait'}).")
            else:
                record_ticket_failure(ticket, str(res.get("error") or "create_podcast_job failed"), now=ts)
                notes.append(f"Failed to queue {ticket['ticket_id']}: {res.get('error')}")

    # 2. Auto Long Video (10–30 min, thumbnail_mode="video_frame"). Paired Short spawns after upload in sweep.
    if not slots.get("auto_long"):
        topic_idx = int((state.get("course_cycle") or {}).get("rotation_index") or 0) % len(AUTO_LONG_TOPICS)
        topic = AUTO_LONG_TOPICS[topic_idx]
        assert_mode_allowed("auto_long")
        if dry_run:
            ticket, created = create_ticket(
                state,
                day=day,
                slot="auto_long",
                mode="auto_long",
                title=f"[DRY-RUN] Auto Long (15m): {topic[:80]}",
                thumbnail_mode="video_frame",
                now=ts,
            )
            if created:
                notes.append(f"[dry-run] Prepared ticket {ticket['ticket_id']} (15m Auto long, video_frame thumb).")
        elif supabase.configured and os.getenv("GEMINI_API_KEY"):
            ticket, created = create_ticket(
                state,
                day=day,
                slot="auto_long",
                mode="auto_long",
                title=topic[:110],
                thumbnail_mode="video_frame",
                now=ts,
            )
            if created:
                try:
                    writer = REPO_ROOT / "src" / "lib" / "studio-daily.ts"
                    proc = subprocess.run(
                        ["node", "--experimental-strip-types", "--no-warnings", str(writer)],
                        input=json.dumps({"brief": topic, "seconds": 900, "ratio": "16:9", "recent": []}),
                        capture_output=True,
                        text=True,
                        timeout=300,
                    )
                    if proc.returncode != 0:
                        raise RuntimeError((proc.stderr or "studio-daily failed")[-300:])
                    draft = json.loads(proc.stdout)
                    scenes = list(draft.get("scenes") or [])
                    if not scenes:
                        raise RuntimeError("Empty auto_long script.")
                    scenes[0]["_studio"] = {
                        "aspect_ratio": "16:9",
                        "format": "16:9",
                        "duration_seconds": int(draft.get("duration_seconds") or 900),
                        "description": str(draft.get("description") or topic)[:4800],
                        "tags": list(draft.get("tags") or ["lenxiq", "medicine"])[:20],
                        "thumbnail_title": str(draft.get("thumbnail_title") or draft.get("title") or topic)[:76],
                        "thumbnail_mode": "video_frame",
                        "sources": draft.get("sources") or [],
                        "custom_creation": False,
                        "podcast_mode": False,
                        "ai_cinema_mode": False,
                        "jarvis_ticket_id": ticket["ticket_id"],
                    }
                    assert_mode_allowed(scenes[0]["_studio"])
                    assert_not_promotions_action(scenes[0]["_studio"])
                    ticket["title"] = str(draft.get("title") or topic)[:120]
                    supabase.insert_video({
                        "id": ticket["job_id"],
                        "title": ticket["title"],
                        "status": "pending",
                        "scenes": scenes,
                    })
                    notes.append(f"Queued {ticket['ticket_id']} -> job {ticket['job_id']} (Auto long 15m, video_frame thumb).")
                except Exception as exc:
                    record_ticket_failure(ticket, str(exc), now=ts)
                    notes.append(f"Failed to queue {ticket['ticket_id']}: {exc}")
        else:
            notes.append("Skipped auto_long (Supabase/GEMINI_API_KEY not configured).")

    return notes


def run_orchestrator(
    *,
    mode: str = "auto",
    force_course: str | None = None,
    state_path: Path = STATE_PATH,
    journal_path: Path = JOURNAL_PATH,
    now: datetime | None = None,
    wakeup_payload: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    ts = now or utc_now()
    dry_run = mode == "dry-run"
    assert_not_promotions_action(mode)
    assert_mode_allowed(mode)

    state = load_state(state_path)
    day = lagos_day(ts)
    course = resolve_course_for_day(state, day, force_course=force_course)
    mcp = LenxiQMcpClient()
    supabase = SupabaseRestClient()

    notes: list[str] = [f"Day (Africa/Lagos): {day} | Active MB course: {course} | Mode: {mode}"]

    # 1. Safety sweep ALWAYS runs first (non-blocking).
    wake = parse_wakeup_payload(wakeup_payload if wakeup_payload is not None else os.getenv("JARVIS_WAKEUP_PAYLOAD"))
    notes.extend(sweep_active_tickets(state, mcp, supabase, dry_run=dry_run, now=ts, wakeup_payload=wake))

    # 2. Decide proactive run allocation based on mode & Lagos hour.
    hour_lagos = ts.astimezone(datetime.fromisoformat(f"{day}T00:00:00+01:00").tzinfo).hour
    do_generate = mode in {"auto", "generate", "dry-run"}
    do_analyze = mode in {"auto", "analyze", "dry-run"} and (mode == "analyze" or hour_lagos in {12, 18})
    do_research = mode in {"auto", "research", "dry-run"} and (mode == "research" or hour_lagos in {0, 18})

    if do_generate:
        notes.extend(_queue_missing_daily_slots(state, day, course, mcp, supabase, dry_run=dry_run, now=ts))
    if do_analyze:
        if dry_run:
            notes.append("[dry-run] Would run 24-48h+ post-publish organic performance analysis.")
        else:
            notes.extend(run_analytics_pass(state, mcp, now=ts))
    if do_research:
        playbook = next_growth_playbook(state)
        notes.append(f"Organic growth focus ({playbook['topic']}): {playbook['action']}")

    # 3. Record run summary and persist memory atomically (skip writing dry-run tickets to prod state).
    summary = {
        "at": ts.isoformat(),
        "day": day,
        "course": course,
        "mode": mode,
        "notes": notes[:20],
    }
    if not dry_run:
        state.setdefault("run_history", []).append(summary)
        save_state(state_path, state, now=ts)
        append_journal(journal_path, f"Run {ts.strftime('%Y-%m-%d %H:%M UTC')} — {course} ({mode})", notes)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Jarvis Autonomous Agent for LenxiQ Studio")
    parser.add_argument(
        "--mode",
        choices=("auto", "sweep", "generate", "analyze", "research", "dry-run"),
        default=os.getenv("JARVIS_MODE", "auto"),
    )
    parser.add_argument("--force-course", default=os.getenv("JARVIS_FORCE_COURSE") or None)
    args = parser.parse_args(argv)
    summary = run_orchestrator(mode=args.mode, force_course=args.force_course)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
