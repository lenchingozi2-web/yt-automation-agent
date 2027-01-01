"""Persistent state machine, 5-day MB course rotation, idempotency, and hard safety guards."""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    LAGOS_TZ: ZoneInfo | timezone = ZoneInfo("Africa/Lagos")
except Exception:
    # Termux/minimal Python builds may omit tzdata; Africa/Lagos (WAT) is permanently UTC+1 (no DST).
    LAGOS_TZ = timezone(timedelta(hours=1), name="Africa/Lagos")

COURSES: tuple[str, ...] = (
    "Anatomical Pathology",
    "Pharmacology",
    "Medical Microbiology",
    "Chemical Pathology",
    "Haematology & Immunology",
)

DRIVE_FOLDER_ID = os.getenv("JARVIS_DRIVE_FOLDER_ID", "").strip() or "1zeqZMXAzpxP4hes2khmrY4-__SCbfG-B"
DRIVE_FOLDER_NAME = "LenxiQ_MB_Courses"
SERVICE_ACCOUNT_EMAIL = "lenxiq-drive-reader@project-8d606356-f1fd-48ec-96c.iam.gserviceaccount.com"
GCP_PROJECT_ID = "project-8d606356-f1fd-48ec-96c"

DAILY_SLOTS: tuple[str, ...] = ("podcast_1", "podcast_2", "auto_long", "auto_short")
WAT_PRODUCTION_SLOTS: tuple[str, ...] = ("01:00", "05:00", "09:00", "13:00", "17:00", "21:00")
SLOT_CRON_TO_WAT = {"0 0 * * *":"01:00","0 4 * * *":"05:00","0 8 * * *":"09:00","0 12 * * *":"13:00","0 16 * * *":"17:00","0 20 * * *":"21:00"}
MIN_SCHEDULE_MINUTES = 60
MAX_RETRIES = 2
PODCAST_RENDER_TIMEOUT_MINUTES = 120
SHORT_RENDER_TIMEOUT_MINUTES = 60
LONG_RENDER_TIMEOUT_MINUTES = 120

STATES: frozenset[str] = frozenset({
    "QUEUED",
    "RENDERING",
    "READY",
    "RENDERING_SHORT",
    "UPLOADED",
    "SCHEDULED_1H",
    "MONITORING",
    "FAILED",
})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "QUEUED": frozenset({"QUEUED", "RENDERING", "READY", "FAILED"}),
    "RENDERING": frozenset({"RENDERING", "READY", "FAILED"}),
    "READY": frozenset({"READY", "RENDERING_SHORT", "UPLOADED", "SCHEDULED_1H", "FAILED"}),
    "RENDERING_SHORT": frozenset({"RENDERING_SHORT", "UPLOADED", "SCHEDULED_1H", "READY", "FAILED"}),
    "UPLOADED": frozenset({"UPLOADED", "RENDERING_SHORT", "SCHEDULED_1H", "MONITORING", "FAILED"}),
    "SCHEDULED_1H": frozenset({"SCHEDULED_1H", "RENDERING_SHORT", "MONITORING", "FAILED"}),
    "MONITORING": frozenset({"MONITORING"}),
    "FAILED": frozenset({"FAILED", "QUEUED"}),
}

BLOCKED_MODES: frozenset[str] = frozenset({
    "custom",
    "custom_video",
    "custom_creation",
    "ai_cinema",
    "ai_cinema_mode",
})

PROMOTION_KEYWORDS: tuple[str, ...] = (
    "promotion_package",
    "youtube_promotion",
    "paid_promotion",
    "google_ads",
    "boost_video",
    "start_promotion",
    "/api/promotion",
    "api/promotion",
)


class SafetyViolation(RuntimeError):
    """Raised when an action violates a non-negotiable Jarvis safety rule."""


class InvalidTransition(ValueError):
    """Raised when a ticket attempts an illegal state-machine transition."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def lagos_day(now: datetime | None = None) -> str:
    return (now or utc_now()).astimezone(LAGOS_TZ).date().isoformat()


def slot_key(day: str, slot: str) -> str:
    if slot not in DAILY_SLOTS:
        raise ValueError(f"Unknown daily slot: {slot}")
    return f"{day}:{slot}"


def deterministic_ticket_id(day: str, slot: str) -> str:
    return f"jrv-{day}-{slot}"


def deterministic_job_uuid(ticket_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"lenxiq-jarvis-job:{ticket_id}"))


def render_timeout_for_slot(slot: str) -> timedelta:
    if slot in {"podcast_1", "podcast_2"}:
        return timedelta(minutes=PODCAST_RENDER_TIMEOUT_MINUTES)
    if slot == "auto_short":
        return timedelta(minutes=SHORT_RENDER_TIMEOUT_MINUTES)
    return timedelta(minutes=LONG_RENDER_TIMEOUT_MINUTES)


# ---------------------------------------------------------------------------
# Hard safety guards (fail closed)
# ---------------------------------------------------------------------------

def assert_not_promotions_action(action: str | dict[str, Any]) -> None:
    text = action if isinstance(action, str) else json.dumps(action)
    lowered = text.lower()
    for token in PROMOTION_KEYWORDS:
        if token in lowered:
            raise SafetyViolation(
                f"Blocked by Monetization Safety Rule: YouTube Promotions package ('{token}') "
                "is strictly forbidden because it disqualifies monetization eligibility."
            )
    if "promotion" in lowered and any(w in lowered for w in ("youtube", "package", "paid", "ad ", "ads", "boost", "buy")):
        raise SafetyViolation(
            "Blocked by Monetization Safety Rule: YouTube Promotions package is strictly forbidden."
        )


def assert_mode_allowed(mode: str | dict[str, Any], *, explicit_owner_command: bool = False) -> None:
    if isinstance(mode, dict):
        if explicit_owner_command or mode.get("explicit_owner_command") is True:
            return
        if mode.get("ai_cinema_mode") is True:
            raise SafetyViolation(
                "Blocked by Mandate Rule: 'ai_cinema_mode' can NEVER be auto-generated. "
                "Pass explicit_owner_command=True only on explicit owner command."
            )
        if mode.get("custom_creation") is True and mode.get("podcast_mode") is not True:
            raise SafetyViolation(
                "Blocked by Mandate Rule: 'custom_creation' can NEVER be auto-generated. "
                "Pass explicit_owner_command=True only on explicit owner command."
            )
        nested_mode = str(mode.get("mode") or "").strip().lower()
        if nested_mode in BLOCKED_MODES:
            raise SafetyViolation(
                f"Blocked by Mandate Rule: '{nested_mode}' can NEVER be auto-generated. "
                "Trigger it only on explicit owner command."
            )
        return
    normalized = str(mode).strip().lower()
    if normalized in BLOCKED_MODES and not explicit_owner_command:
        raise SafetyViolation(
            f"Blocked by Mandate Rule: '{mode}' can NEVER be auto-generated. "
            "Trigger it only on explicit owner command."
        )


def assert_schedule_safe(privacy_status: str, publish_at_iso: str, now: datetime | None = None) -> None:
    if privacy_status.strip().lower() != "private":
        raise SafetyViolation(
            f"Blocked by Zero-Tap Safe Publishing Rule: privacy_status must be 'private', got '{privacy_status}'."
        )
    ref = now or utc_now()
    target = datetime.fromisoformat(publish_at_iso.replace("Z", "+00:00"))
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    if target < ref + timedelta(minutes=MIN_SCHEDULE_MINUTES - 1):
        raise SafetyViolation(
            f"Blocked by Zero-Tap Safe Publishing Rule: publish_at ({publish_at_iso}) must be at least "
            f"{MIN_SCHEDULE_MINUTES} minutes in the future."
        )


def can_update_thumbnail(ticket: dict[str, Any]) -> bool:
    """Protect manually swapped YouTube Studio thumbnails from ever being overwritten."""
    if ticket.get("thumbnail_locked") is True:
        return False
    if ticket.get("manual_thumbnail_override") is True:
        return False
    return True


def assert_drive_read_only(method: str) -> None:
    if method.strip().upper() not in {"GET", "HEAD"}:
        raise SafetyViolation(
            f"Blocked by Drive Safety Rule: '{method}' is forbidden. Google Drive access is strictly read-only."
        )


# ---------------------------------------------------------------------------
# Default state & atomic persistence
# ---------------------------------------------------------------------------

def default_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "updated_at": None,
        "timezone": "Africa/Lagos",
        "safety": {
            "allow_promotions": False,
            "auto_custom_video": False,
            "auto_ai_cinema": False,
            "drive_read_only": True,
            "min_schedule_minutes": MIN_SCHEDULE_MINUTES,
            "respect_manual_thumbnail_overrides": True,
        },
        "course_cycle": {
            "courses": list(COURSES),
            "rotation_index": 0,
            "current_day_lagos": None,
            "last_course_completed": None,
            "course_history": [],
        },
        "drive": {
            "folder_id": DRIVE_FOLDER_ID,
            "folder_name": DRIVE_FOLDER_NAME,
            "service_account": SERVICE_ACCOUNT_EMAIL,
            "gcp_project": GCP_PROJECT_ID,
            "processed_files": {},
            "unmapped_files": [],
            "last_scan_at": None,
        },
        "daily_slots": {},
        "tickets": {},
        "metrics_snapshots": {},
        "scheduler": {
            "enabled": False,
            "mechanism": None,
            "worker": None,
            "studio_access": None,
            "drive_access": None,
            "jarvis_mcp_access": False,
            "cron_utc": None,
            "timezone": "Africa/Lagos",
            "slots_wat": [],
            "last_run_at": None,
            "next_run_at": None,
            "last_slot": None,
            "last_status": "not_run",
            "last_run_id": None,
            "slots": {},
        },
        "growth_research": {
            "focus_index": 0,
            "notes": [],
        },
        "run_history": [],
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return default_state()
    data = json.loads(path.read_text(encoding="utf-8"))
    base = default_state()
    base.update(data)
    # Migrate the persisted course order without advancing the current Lagos day.
    cycle = {**default_state()["course_cycle"], **(base.get("course_cycle") or {})}
    old_courses = list(cycle.get("courses") or COURSES)
    old_index = int(cycle.get("rotation_index") or 0) % max(1, len(old_courses))
    current = old_courses[old_index] if cycle.get("current_day_lagos") and old_courses else None
    aliases = {"Microbiology":"Medical Microbiology", "Haematology/Immuno":"Haematology & Immunology"}
    current = aliases.get(str(current), current)
    cycle["courses"] = list(COURSES)
    cycle["rotation_index"] = COURSES.index(current) if current in COURSES else old_index % len(COURSES)
    cycle["course_history"] = [{**x,"course":aliases.get(str(x.get("course")),x.get("course"))} for x in cycle.get("course_history",[]) if isinstance(x,dict)][-30:]
    if cycle.get("last_course_completed"): cycle["last_course_completed"] = aliases.get(str(cycle["last_course_completed"]), cycle["last_course_completed"])
    base["course_cycle"] = cycle
    # Enforce hard safety flags even if state file was edited carelessly.
    base["safety"] = {
        **base.get("safety", {}),
        "allow_promotions": False,
        "auto_custom_video": False,
        "auto_ai_cinema": False,
        "drive_read_only": True,
        "min_schedule_minutes": MIN_SCHEDULE_MINUTES,
        "respect_manual_thumbnail_overrides": True,
    }
    return base


def save_state(path: Path, state: dict[str, Any], now: datetime | None = None) -> None:
    state["updated_at"] = (now or utc_now()).isoformat()
    # Keep run_history bounded to the last 60 runs.
    if isinstance(state.get("run_history"), list) and len(state["run_history"]) > 60:
        state["run_history"] = state["run_history"][-60:]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".jarvis_state.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def append_journal(path: Path, heading: str, bullets: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_text("# Jarvis Operational Journal\n\n", encoding="utf-8")
    body = f"\n## {heading}\n" + "\n".join(f"- {line}" for line in bullets) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(body)


# ---------------------------------------------------------------------------
# 5-day MB course rotation (idempotent per Africa/Lagos day)
# ---------------------------------------------------------------------------

def resolve_course_for_day(state: dict[str, Any], day: str, *, force_course: str | None = None) -> str:
    """Return today's MB course, advancing the 5-day cycle strictly once per new Lagos day."""
    cycle = state.setdefault("course_cycle", default_state()["course_cycle"])
    courses = list(cycle.get("courses") or COURSES)
    if force_course:
        if force_course not in courses:
            raise ValueError(f"force_course must be one of: {', '.join(courses)}")
        return force_course

    current_day = cycle.get("current_day_lagos")
    idx = int(cycle.get("rotation_index") or 0) % len(courses)
    if current_day is None:
        cycle["current_day_lagos"] = day
        cycle["rotation_index"] = idx
    elif day > current_day:
        prev_course = courses[idx]
        cycle["last_course_completed"] = prev_course
        idx = (idx + 1) % len(courses)
        cycle["rotation_index"] = idx
        cycle["current_day_lagos"] = day
        history = list(cycle.get("course_history") or [])
        history.append({"day": day, "course": courses[idx]})
        cycle["course_history"] = history[-30:]
    # If day == current_day or day < current_day (clock skew), keep the same course.
    return courses[idx]


# ---------------------------------------------------------------------------
# Ticket creation, transitions, retries & timeouts
# ---------------------------------------------------------------------------

def ensure_day_slots(state: dict[str, Any], day: str) -> dict[str, str | None]:
    daily = state.setdefault("daily_slots", {})
    if day not in daily:
        daily[day] = {slot: None for slot in DAILY_SLOTS}
    else:
        for slot in DAILY_SLOTS:
            daily[day].setdefault(slot, None)
    return daily[day]


def create_ticket(
    state: dict[str, Any],
    *,
    day: str,
    slot: str,
    mode: str,
    title: str,
    course: str | None = None,
    job_id: str | None = None,
    source_ticket_id: str | None = None,
    thumbnail_mode: str = "video_frame",
    thumbnail_asset_key: str | None = None,
    explicit_owner_command: bool = False,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Idempotently create (or return existing) ticket for a daily slot.

    Returns (ticket, created).
    """
    assert_mode_allowed(mode, explicit_owner_command=explicit_owner_command)
    slots = ensure_day_slots(state, day)
    ticket_id = deterministic_ticket_id(day, slot)
    tickets = state.setdefault("tickets", {})
    if ticket_id in tickets:
        return tickets[ticket_id], False

    ts = (now or utc_now())
    ticket: dict[str, Any] = {
        "ticket_id": ticket_id,
        "slot_key": slot_key(day, slot),
        "day": day,
        "slot": slot,
        "mode": mode,
        "course": course,
        "title": title,
        "state": "QUEUED",
        "job_id": job_id or deterministic_job_uuid(ticket_id),
        "source_ticket_id": source_ticket_id,
        "child_short_ticket_id": None,
        "youtube_id": None,
        "youtube_url": None,
        "publish_at": None,
        "thumbnail_mode": thumbnail_mode,
        "thumbnail_asset_key": thumbnail_asset_key,
        "thumbnail_locked": False,
        "manual_thumbnail_override": False,
        "retry_count": 0,
        "max_retries": MAX_RETRIES,
        "last_error": None,
        "next_retry_at": None,
        "created_at": ts.isoformat(),
        "updated_at": ts.isoformat(),
        "target_duration_min": 30 if slot in {"podcast_1", "podcast_2"} else 2 if slot == "auto_short" else 20,
        "timeout_at": (ts + render_timeout_for_slot(slot)).isoformat(),
        "history": [{"state": "QUEUED", "at": ts.isoformat(), "note": "Ticket created"}],
    }
    tickets[ticket_id] = ticket
    slots[slot] = ticket_id
    return ticket, True


def transition_ticket(
    ticket: dict[str, Any],
    new_state: str,
    *,
    note: str = "",
    error: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if new_state not in STATES:
        raise InvalidTransition(f"Unknown ticket state: {new_state}")
    current = ticket["state"]
    if new_state not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise InvalidTransition(f"Illegal transition {current} -> {new_state} for {ticket['ticket_id']}")
    ts = now or utc_now()
    ticket["state"] = new_state
    ticket["updated_at"] = ts.isoformat()
    if error is not None:
        ticket["last_error"] = error[:500]
    if new_state == "QUEUED":
        ticket["timeout_at"] = (ts + render_timeout_for_slot(str(ticket.get("slot") or "auto_long"))).isoformat()
    history = ticket.setdefault("history", [])
    history.append({"state": new_state, "at": ts.isoformat(), "note": note[:300]})
    if len(history) > 40:
        ticket["history"] = history[-40:]
    return ticket


def record_ticket_failure(ticket: dict[str, Any], error: str, now: datetime | None = None) -> bool:
    """Mark a ticket FAILED with bounded exponential retry backoff.

    Returns True if eligible for automatic retry, False if retries exhausted.
    """
    ts = now or utc_now()
    retries = int(ticket.get("retry_count") or 0)
    max_retries = int(ticket.get("max_retries") or MAX_RETRIES)
    if ticket["state"] != "FAILED":
        transition_ticket(ticket, "FAILED", note="Failure recorded", error=error, now=ts)
    else:
        ticket["last_error"] = error[:500]
        ticket["updated_at"] = ts.isoformat()
    if retries < max_retries:
        backoff_minutes = 15 * (2 ** retries)
        ticket["next_retry_at"] = (ts + timedelta(minutes=backoff_minutes)).isoformat()
        return True
    ticket["next_retry_at"] = None
    return False


def is_render_timed_out(ticket: dict[str, Any], now: datetime | None = None) -> bool:
    if ticket.get("state") not in {"QUEUED", "RENDERING"}:
        return False
    timeout_raw = ticket.get("timeout_at")
    if not timeout_raw:
        return False
    timeout_dt = datetime.fromisoformat(str(timeout_raw).replace("Z", "+00:00"))
    if timeout_dt.tzinfo is None:
        timeout_dt = timeout_dt.replace(tzinfo=timezone.utc)
    return (now or utc_now()) >= timeout_dt


def is_retry_due(ticket: dict[str, Any], now: datetime | None = None) -> bool:
    if ticket.get("state") != "FAILED":
        return False
    if int(ticket.get("retry_count") or 0) >= int(ticket.get("max_retries") or MAX_RETRIES):
        return False
    next_raw = ticket.get("next_retry_at")
    if not next_raw:
        return True
    next_dt = datetime.fromisoformat(str(next_raw).replace("Z", "+00:00"))
    if next_dt.tzinfo is None:
        next_dt = next_dt.replace(tzinfo=timezone.utc)
    return (now or utc_now()) >= next_dt


def schedule_ticket_retry(ticket: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    if ticket["state"] != "FAILED":
        raise InvalidTransition("Only FAILED tickets can be retried.")
    ticket["retry_count"] = int(ticket.get("retry_count") or 0) + 1
    ticket["next_retry_at"] = None
    return transition_ticket(
        ticket,
        "QUEUED",
        note=f"Retry #{ticket['retry_count']} queued",
        now=now,
    )
