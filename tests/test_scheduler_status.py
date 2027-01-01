from datetime import datetime, timezone

from jarvis.scheduler_status import current_slot, next_slot, record_completion


def test_fixed_wat_schedule_converts_to_utc_slots():
    now = datetime(2027, 1, 1, 3, 25, tzinfo=timezone.utc)  # 04:25 WAT
    upcoming = next_slot(now)
    assert upcoming.isoformat() == "2027-01-01T05:00:00+01:00"
    assert upcoming.astimezone(timezone.utc).isoformat() == "2027-01-01T04:00:00+00:00"


def test_next_slot_rolls_over_to_next_wat_day():
    now = datetime(2027, 1, 1, 20, 1, tzinfo=timezone.utc)  # 21:01 WAT
    assert next_slot(now).isoformat() == "2027-01-02T01:00:00+01:00"


def test_current_slot_uses_latest_due_boundary():
    now = datetime(2027, 1, 1, 8, 10, tzinfo=timezone.utc)  # 09:10 WAT
    assert current_slot(now).isoformat() == "2027-01-01T09:00:00+01:00"


def test_completion_record_is_persisted_with_next_slot(tmp_path):
    now = datetime(2027, 1, 1, 4, 10, tzinfo=timezone.utc)  # 05:10 WAT
    state_path = tmp_path / "state.json"
    journal_path = tmp_path / "journal.md"
    scheduler = record_completion(
        "success",
        run_id="dry-run-test",
        now=now,
        state_path=state_path,
        journal_path=journal_path,
    )
    assert scheduler["last_status"] == "success"
    assert scheduler["worker"] == "jarvis.orchestrator (Python/Gemini)"
    assert scheduler["jarvis_mcp_access"] is False
    assert scheduler["last_slot"] == "2027-01-01T05:00+0100"
    assert scheduler["next_run_at"] == "2027-01-01T09:00:00+01:00"
    assert scheduler["slots"][scheduler["last_slot"]]["status"] == "completed"
    assert "Scheduled run" in journal_path.read_text()
