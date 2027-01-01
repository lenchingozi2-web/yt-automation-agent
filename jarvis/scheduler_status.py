"""Persist GitHub Actions scheduled-run status in Jarvis state and journal."""
from __future__ import annotations

import os
from datetime import datetime, time, timedelta
from typing import Any

from .state_machine import LAGOS_TZ, append_journal, load_state, save_state, utc_now
from .orchestrator import JOURNAL_PATH, STATE_PATH

SLOT_HOURS_WAT = (1, 5, 9, 13, 17, 21)
CRON_UTC = "0 0,4,8,12,16,20 * * *"


def next_slot(now: datetime) -> datetime:
    """Return the next fixed scheduled run instant in Africa/Lagos."""
    local = now.astimezone(LAGOS_TZ)
    for hour in SLOT_HOURS_WAT:
        candidate = datetime.combine(local.date(), time(hour=hour), tzinfo=LAGOS_TZ)
        if candidate > local:
            return candidate
    tomorrow = local.date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(hour=SLOT_HOURS_WAT[0]), tzinfo=LAGOS_TZ)


def current_slot(now: datetime) -> datetime:
    """Map a delayed scheduled trigger to the latest daily slot boundary."""
    local = now.astimezone(LAGOS_TZ)
    previous = [
        datetime.combine(local.date(), time(hour=hour), tzinfo=LAGOS_TZ)
        for hour in SLOT_HOURS_WAT
        if hour <= local.hour
    ]
    if previous:
        return previous[-1]
    yesterday = local.date() - timedelta(days=1)
    return datetime.combine(yesterday, time(hour=SLOT_HOURS_WAT[-1]), tzinfo=LAGOS_TZ)


def record_completion(
    status: str,
    *,
    run_id: str | None = None,
    now: datetime | None = None,
    state_path=STATE_PATH,
    journal_path=JOURNAL_PATH,
) -> dict[str, Any]:
    normalized = status.strip().lower()
    if normalized not in {"success", "failure", "cancelled", "skipped"}:
        normalized = "failure"
    finished = now or utc_now()
    slot = current_slot(finished)
    upcoming = next_slot(finished)
    slot_key = slot.strftime("%Y-%m-%dT%H:%M%z")

    state = load_state(state_path)
    scheduler = state.setdefault("scheduler", {})
    scheduler.update({
        "enabled": True,
        "mechanism": "GitHub Actions",
        "worker": "jarvis.orchestrator (Python/Gemini)",
        "studio_access": "LenxiQ MCP",
        "drive_access": "keyless WIF read-only",
        "jarvis_mcp_access": False,
        "cron_utc": CRON_UTC,
        "timezone": "Africa/Lagos",
        "slots_wat": [f"{hour:02d}:00" for hour in SLOT_HOURS_WAT],
        "last_run_at": finished.astimezone(LAGOS_TZ).isoformat(),
        "next_run_at": upcoming.isoformat(),
        "last_slot": slot_key,
        "last_status": normalized,
        "last_run_id": str(run_id or os.getenv("JARVIS_SCHEDULE_RUN_ID") or "") or None,
    })
    slots = scheduler.setdefault("slots", {})
    slots[slot_key] = {
        "status": "completed" if normalized == "success" else normalized,
        "finished_at": finished.astimezone(LAGOS_TZ).isoformat(),
        "run_id": scheduler["last_run_id"],
    }
    # Keep one week of slot history.
    if len(slots) > 42:
        for old_key in sorted(slots)[: len(slots) - 42]:
            slots.pop(old_key, None)
    save_state(state_path, state, now=finished)
    append_journal(
        journal_path,
        f"Scheduled run {slot_key} — {normalized}",
        [
            f"GitHub Actions scheduled slot finished with status `{normalized}`.",
            f"Last run: {finished.astimezone(LAGOS_TZ).isoformat()} | Next run: {upcoming.isoformat()}.",
            f"Run id: {scheduler['last_run_id'] or 'not supplied'}.",
        ],
    )
    return scheduler


def main() -> int:
    scheduler = record_completion(
        os.getenv("JARVIS_SCHEDULE_STATUS", "failure"),
        run_id=os.getenv("JARVIS_SCHEDULE_RUN_ID"),
    )
    print(
        "Jarvis schedule status recorded: "
        f"{scheduler['last_status']} | next {scheduler['next_run_at']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
