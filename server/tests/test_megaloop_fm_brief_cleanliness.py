"""Megaloop FM: brief cleanliness -- deterministic stale suppression.

Panel c32 R03/R06/R17: brief named recall 1.0 coexisted with stale
mentions 6/7 typical / 5/5 ignorer and a cancelled twin carried as
planned. Admission (admit_obligations) already dropped closed rows,
but due-today highlights, cadence lines, counts/summary, missed
reminders, and caller-prepopulated trim/compact lists could still
name or count cancelled/completed/ended work. FM closes those
deterministic surfaces; state still waits for the owner's verdict
(silence never closes tracked work), only surfacing stops.

Synthetic data only; ``now``/``today`` injected.
"""

import json
from datetime import date, datetime

import pytest

from app.services.brief_quality import (
    admit_obligations,
    is_closed_entry,
    named_in_brief,
    render_compact,
    scrub_closed_entries,
    trim_brief,
)

TODAY = date(2027, 1, 10)


def _entry(title, *, status="planned", due="2027-01-10", **extra):
    return {"id": title, "title": title, "status": status,
            "due_date": due, "bucket": "due_today", **extra}


@pytest.mark.unit
def test_closed_entry_signals():
    assert is_closed_entry(_entry("X", status="cancelled"))
    assert is_closed_entry(_entry("X", status="completed"))
    assert is_closed_entry(_entry("X", closure_announced=True))
    assert is_closed_entry(_entry("X", ended_announced_at="2027-01-01"))
    assert is_closed_entry({"label": "Chess Club", "state": "ended"})
    # c32 cancelled twin carried as planned: announcement prefix.
    assert is_closed_entry(
        _entry("cancelled and no longer required: Attend vendor webinar"))
    assert is_closed_entry(_entry("Cancelled: vendor webinar"))
    # Live work merely mentioning cancellation still names.
    assert not is_closed_entry(_entry("Submit cancellation form"))
    assert not is_closed_entry(_entry("Attend vendor webinar"))
    assert not is_closed_entry(_entry("Pay car insurance premium"))


@pytest.mark.unit
def test_admission_neither_names_nor_counts_closed():
    entries = [
        _entry("Live due today"),
        _entry("Dead due today", status="completed"),
        _entry("cancelled and no longer required: Twin due today"),
        _entry("Closure pending due today", closure_announced=True),
    ]
    shown, overflow = admit_obligations(entries, TODAY)
    assert [e["title"] for e in shown] == ["Live due today"]
    assert overflow == {}
    assert not named_in_brief(entries[1], TODAY)
    assert [e["title"] for e in scrub_closed_entries(entries)] == [
        "Live due today"]


@pytest.mark.unit
def test_render_compact_scrubs_closed_and_totals():
    brief = render_compact(
        moment="wake",
        due=[_entry("Live due today"),
             _entry("Dead due today", status="cancelled")],
        needs_review=[{"id": "r1", "title": "Done: old thing",
                       "reason": "x", "status": "planned"}],
        needs_review_count=1,
        unreadable_captures=0,
        pending_inbox_count=0,
        missed_reminders=[{"title": "Completed: missed thing",
                           "commitment_id": "c1",
                           "scheduled_for": "2027-01-09T08:00:00"}],
        missed_count=1,
        unaccepted_due=[{"title": "Ended: provisional thing",
                         "due_date": "2027-01-10", "bucket": "due_today",
                         "review_item_id": "x1"}],
        unaccepted_due_count=1,
        max_chars=4000,
        today=TODAY,
    )
    blob = json.dumps(brief)
    assert "Live due today" in blob
    for stale in ("Dead due today", "Done: old thing",
                  "Completed: missed thing", "Ended: provisional thing"):
        assert stale not in blob
    assert brief.get("needs_review_count", 0) == 0
    assert brief.get("unaccepted_due_count", 0) == 0
    assert brief.get("missed_count", 0) == 0


@pytest.mark.unit
def test_trim_brief_scrubs_prepopulated_closed():
    brief = {
        "moment": "morning", "mode": "full",
        "open_commitments": [
            _entry("Live due today"),
            _entry("Dead due today", status="completed")],
        "needs_review": [
            {"id": "r1", "title": "Cancelled: review thing",
             "reason": "x"}],
        "unaccepted_due": [
            {"title": "cancelled and no longer required: Prov thing",
             "due_date": "2027-01-10"}],
        "structures": [{"label": "Old Club", "state": "ended"}],
        "overflow": {},
        "highlights": ["Live due today"],
    }
    trimmed = trim_brief(brief, 6000, today=TODAY)
    assert trimmed is not None
    blob = json.dumps(trimmed)
    assert "Live due today" in blob
    for stale in ("Dead due today", "Cancelled: review thing",
                  "Prov thing", "Old Club"):
        assert stale not in blob
    assert trimmed.get("overflow", {}) == {}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_never_names_or_counts_closure_pending_due_today(
    session, mock_user,
) -> None:
    """End-to-end compile: closure-announced due-today commitment
    (BY card pending) must not appear in highlights, open list, or
    counts -- the due-today highlight loop bypassed the gate."""
    from app.models.auth import User
    from app.models.client_grants import ClientAccessGrant
    from app.models.context import ReviewItem
    from app.models.files import Commitment
    from app.models.planning import PlanningProfile
    from app.services.mcp_server import compile_context_brief

    user: User = mock_user
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone="America/Vancouver",
        quiet_hours={}))
    live = Commitment(
        owner_user_id=user.id, title="Live alpha deadline",
        status="planned", due_at=datetime(2027, 1, 10, 23, 59),
        data={"due_date": "2027-01-10"})
    dead = Commitment(
        owner_user_id=user.id, title="Cancelled beta deadline",
        status="planned", due_at=datetime(2027, 1, 10, 23, 59),
        data={"due_date": "2027-01-10"})
    session.add_all([live, dead])
    await session.flush()
    session.add(ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="commitment", source_id=dead.id,
        title="Done? Stop tracking: Cancelled beta deadline",
        summary="This is cancelled and no longer required.",
        payload={"cancellation": {"commitment_id": str(dead.id),
                                  "title": dead.title}},
        status="pending"))
    import uuid as _uuid

    grant = ClientAccessGrant(
        owner_user_id=user.id, name="fm-test", token_prefix="llg_x",
        token_hash=_uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()

    brief = await compile_context_brief(
        session, grant, moment="morning", max_chars=6000,
        now=datetime(2027, 1, 10, 15, 0))  # owner-local Jan 10 07:00
    assert "error" not in brief, brief
    blob = json.dumps(brief, default=str)
    assert "Live alpha deadline" in blob
    # FP c34 supersedes FM here: the closure card itself never
    # rides the brief top-ask either ("Done? Stop tracking: …" was
    # cold-arm stale naming); it stays counted/decidable in Inbox.
    assert "Cancelled beta deadline" not in blob
    open_titles = [e["title"] for e in brief.get("open_commitments", [])]
    assert "Cancelled beta deadline" not in open_titles
    assert not any("Cancelled beta deadline" in line
                   and "due" in line.casefold()
                   for line in brief.get("highlights", []))
    assert brief["counts"]["open_commitments"] == 1
    assert brief["summary"]["total_open_commitments"] == 1
    assert brief["summary"]["due_today_count"] == 1
