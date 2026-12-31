"""Organic YouTube performance analysis, proposal creation, and growth research module."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .state_machine import (
    assert_not_promotions_action,
    can_update_thumbnail,
    utc_now,
)
from .studio_client import LenxiQMcpClient

ORGANIC_GROWTH_PLAYBOOKS: tuple[dict[str, str], ...] = (
    {
        "topic": "First-30-second exam hook retention",
        "hypothesis": "Opening podcasts with a rapid MB MCQ stem before naming the topic cuts 0:30 drop-off compared to overview intros.",
        "action": "Open the next 2 course podcasts with an immediate clinical vignette / MCQ stem inside the first 12 seconds.",
    },
    {
        "topic": "Packaging alignment (Title + Thumbnail curiosity gap)",
        "hypothesis": "High-yield exam framing ('Top 15 Traps' / 'Don't Confuse X vs Y') outperforms textbook chapter titles organically.",
        "action": "Draft 2-3 alternate organic titles on every staged upload and monitor CTR/views after 48h without altering locked thumbnails.",
    },
    {
        "topic": "Teaser-Short funnel to Long Auto Video",
        "hypothesis": "Pinning a clear spoken CTA at the end of the 9:16 teaser Short pointing to the full 10-30m video lifts session watch time.",
        "action": "Keep teaser Shorts strictly 65-155 words from the strongest hook chapter of the same day's long video.",
    },
    {
        "topic": "Chapter pacing & midpoint retention",
        "hypothesis": "Resetting attention every 4-5 minutes with a rapid 'Exam Trap!' check-in flattens the 30-min podcast retention curve.",
        "action": "Insert explicit Host B rapid-fire trap checks between MCQ, theory, and practical segments.",
    },
    {
        "topic": "Organic search & MB exam intent keywords",
        "hypothesis": "Descriptions listing exact exam topics, pathology comparisons, and timestamps earn long-tail browse & search impressions.",
        "action": "Include structured chapters and 5-8 specific medical course keywords naturally in descriptions — zero clickbait, zero paid Promotions.",
    },
)


def next_growth_playbook(state: dict[str, Any]) -> dict[str, str]:
    gr = state.setdefault("growth_research", {"focus_index": 0, "notes": []})
    idx = int(gr.get("focus_index") or 0) % len(ORGANIC_GROWTH_PLAYBOOKS)
    playbook = dict(ORGANIC_GROWTH_PLAYBOOKS[idx])
    gr["focus_index"] = (idx + 1) % len(ORGANIC_GROWTH_PLAYBOOKS)
    note = {
        **playbook,
        "recorded_at": utc_now().isoformat(),
        "monetization_safe": True,
        "promotions_used": False,
    }
    assert_not_promotions_action(note)
    notes = list(gr.get("notes") or [])
    notes.append(note)
    gr["notes"] = notes[-20:]
    return note


def diagnose_performance(report: dict[str, Any], *, ticket: dict[str, Any] | None = None) -> dict[str, Any]:
    """Produce concise, strictly organic diagnostics from get_video_performance()."""
    status = str(report.get("analytics_status") or "unknown")
    video_id = str(report.get("video_id") or "")
    hook_30 = report.get("hook_30s_retention_pct")
    midpoint = report.get("midpoint_retention_pct")
    avg_pct = report.get("average_view_percentage")
    views = report.get("views")
    findings: list[str] = []
    proposals: list[dict[str, Any]] = []

    if status == "scope_missing":
        findings.append("Analytics scope missing — reconnect YouTube OAuth with yt-analytics.readonly.")
        return {"video_id": video_id, "status": status, "findings": findings, "proposals": proposals}
    if status == "processing_lag":
        findings.append("YouTube Analytics still processing (check again after 48h).")
        return {"video_id": video_id, "status": status, "findings": findings, "proposals": proposals}

    if isinstance(hook_30, (int, float)):
        findings.append(f"0:30 hook retention: {hook_30:.1f}%")
        if hook_30 < 55:
            proposals.append({
                "video_id": video_id,
                "proposal_type": "hook_improvement",
                "title": f"Tighten first-30s hook after {hook_30:.1f}% retention",
                "summary": f"Video {video_id} held {hook_30:.1f}% at 30s. Lead with an immediate exam stem or counterintuitive fact.",
                "hook_diagnosis": f"Drop-off of {100 - hook_30:.1f}% before 0:30.",
                "suggested_changes": {"target_hook_30s_pct": 65, "rule": "Start with MCQ/vignette inside first 12 seconds."},
                "expected_impact": "Higher early retention and organic browse impressions.",
            })
    if isinstance(midpoint, (int, float)):
        findings.append(f"Midpoint retention: {midpoint:.1f}%")
    if isinstance(avg_pct, (int, float)):
        findings.append(f"Average view percentage: {avg_pct:.1f}%")
        if avg_pct < 32 and (ticket is None or can_update_thumbnail(ticket)):
            proposals.append({
                "video_id": video_id,
                "proposal_type": "title_swap",
                "title": f"Test sharper organic packaging for {video_id}",
                "summary": f"Average view % is {avg_pct:.1f}% ({views or 0} views). Review title promise vs opening payoff (organic only — no Promotions).",
                "hook_diagnosis": "Possible expectation mismatch between title and opening segment.",
                "suggested_changes": {"note": "Propose tighter exam-focused title matching first 30 seconds."},
                "expected_impact": "Better organic click-to-watch alignment.",
            })
        elif avg_pct < 32 and ticket is not None and not can_update_thumbnail(ticket):
            findings.append("Manual thumbnail override locked — skipping thumbnail optimization proposal.")

    if not findings:
        findings.append(f"Metrics checked (views={views}, status={status}).")

    for p in proposals:
        assert_not_promotions_action(p)
    return {"video_id": video_id, "status": status, "findings": findings, "proposals": proposals}


def run_analytics_pass(
    state: dict[str, Any],
    mcp: LenxiQMcpClient,
    *,
    now: datetime | None = None,
    max_videos: int = 5,
    create_proposals: bool = True,
) -> list[str]:
    """Check published/monitoring videos and record organic insights + pending proposals."""
    ts = now or utc_now()
    notes: list[str] = []
    if not mcp.configured:
        notes.append("Analytics pass skipped (LENXIQ_MCP_TOKEN not configured).")
        return notes

    existing_by_vid = state.setdefault("metrics_snapshots", {})
    channel_videos = mcp.list_channel_videos(limit=15)
    existing_proposals: set[tuple[str, str]] = set()
    try:
        for prop in mcp.list_optimization_proposals(limit=40):
            existing_proposals.add((str(prop.get("video_id") or ""), str(prop.get("proposal_type") or "")))
    except Exception:
        pass

    # Map YouTube video_id -> Jarvis ticket (for thumbnail_locked checks).
    ticket_by_yt = {
        str(t["youtube_id"]): t
        for t in (state.get("tickets") or {}).values()
        if t.get("youtube_id")
    }

    checked = 0
    for item in channel_videos:
        if checked >= max_videos:
            break
        vid = str(item.get("video_id") or item.get("id") or "").strip()
        if not vid or len(vid) != 11:
            continue
        published_raw = item.get("published_at")
        if published_raw:
            try:
                pub_dt = datetime.fromisoformat(str(published_raw).replace("Z", "+00:00"))
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                if (ts - pub_dt).total_seconds() < 24 * 3600:
                    continue
            except ValueError:
                pass
        checked += 1
        report = mcp.get_video_performance(vid, days=28)
        diag = diagnose_performance(report, ticket=ticket_by_yt.get(vid))
        existing_by_vid[vid] = {
            "checked_at": ts.isoformat(),
            "analytics_status": diag["status"],
            "views": report.get("views"),
            "hook_30s_retention_pct": report.get("hook_30s_retention_pct"),
            "midpoint_retention_pct": report.get("midpoint_retention_pct"),
            "average_view_percentage": report.get("average_view_percentage"),
            "findings": diag["findings"],
        }
        notes.append(f"Analyzed {vid}: {'; '.join(diag['findings'])}")
        if create_proposals:
            for prop in diag["proposals"]:
                key = (prop["video_id"], prop["proposal_type"])
                if key in existing_proposals:
                    continue
                if prop["proposal_type"] == "thumbnail_swap" and vid in ticket_by_yt and not can_update_thumbnail(ticket_by_yt[vid]):
                    continue
                mcp.propose_channel_optimization(prop)
                existing_proposals.add(key)
                notes.append(f"Filed organic proposal ({prop['proposal_type']}) for {vid}.")

    if checked == 0:
        notes.append("No published videos older than 24h needed analytics review this run.")
    return notes
