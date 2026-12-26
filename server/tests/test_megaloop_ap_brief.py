"""Megaloop CYCLE10 impl AP: brief due recall to gate.

Sim c4 (RESULTS-c4.md): brief due recall 0.71-0.95 vs the 0.98 gate
at 197-222 token medians (gate <=300). Diagnosis from the c4 brief
evidence: admission named today/tomorrow first, then trim undid it —
the adaptive cap trigger counted only overdue+today, so mornings
loaded with due-tomorrow lines stayed at 900 chars and tomorrow was
popped whole (overflow due_tomorrow 1-3) while recent-overdue and
later provisional lines stayed named. The brief had gate headroom
it never spent.

Fix: tomorrow (and one provisional line) count toward the adaptive
cap raise toward 1200 chars; trim yields later/dateless, then
provisional-not-due-soon, then oldest recent-overdue before any
due-tomorrow name. Synthetic data only.
"""

import json
import uuid
from datetime import date, timedelta

from app.services.brief_quality import render_compact

TODAY = date(2027, 1, 20)


def _entry(title: str, due: date, *, protected: bool = True) -> dict:
    return {
        "id": str(uuid.uuid4()), "title": title, "status": "planned",
        "due_date": due.isoformat(), "due_at": None,
        "source_ref": str(uuid.uuid4()), "salience": 1.0,
        "protected": protected,
        "bucket": ("overdue" if due < TODAY else
                   "due_today" if due == TODAY else
                   "due_tomorrow" if due == TODAY + timedelta(days=1)
                   else "later"),
    }


def _titles(brief: dict) -> list[str]:
    return [e["title"] for e in brief["open_commitments"]]


def test_c4_student_shape_tomorrow_named_not_overflowed() -> None:
    """c4 p1 day-11 shape: recent overdue + today + tomorrow +
    a later provisional line displaced the committed tomorrow."""
    due = [
        _entry("Bring robot arm parts to Coding Club 1",
               TODAY - timedelta(days=7)),
        _entry("Submit Physics lab report 1", TODAY - timedelta(days=6)),
        _entry("Bring robot arm parts to Coding Club 2", TODAY),
        _entry("Submit Physics lab report 2", TODAY + timedelta(days=1)),
    ]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=3, max_chars=900, today=TODAY, adaptive=True,
        missed_count=5, awaiting_phone_sync_count=3,
        overflow={"overdue": 4},
        unaccepted_due=[{
            "title": "Finish Calculus problem set 3",
            "due_date": (TODAY + timedelta(days=2)).isoformat(),
            "bucket": "due_within_48h",
            "review_item_id": str(uuid.uuid4()),
        }],
        unaccepted_due_count=1,
    )
    assert "Submit Physics lab report 2" in _titles(brief), brief
    assert not brief.get("overflow", {}).get("due_tomorrow"), brief
    # Provisional honesty survives whichever way it trimmed.
    assert brief["unaccepted_due_count"] == 1
    assert brief["budget"]["approx_tokens"] <= 300, brief["budget"]
    assert len(json.dumps(brief)) <= 1200


def test_c4_tomorrow_heavy_morning_spends_gate_headroom() -> None:
    """c4 p2/p3 shape: 3 recent overdue + today + 2-3 tomorrow."""
    due = [
        _entry("Pay daycare invoice 3", TODAY - timedelta(days=3)),
        _entry("Submit overtime claim form 3", TODAY - timedelta(days=2)),
        _entry("Book Noah dentist appointment 2", TODAY - timedelta(days=1)),
        _entry("Prepare union bargaining notes 3", TODAY),
        _entry("Renew nursing licence payment 2", TODAY + timedelta(days=1)),
        _entry("Pay daycare invoice 4", TODAY + timedelta(days=1)),
    ]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=2, max_chars=900, today=TODAY, adaptive=True,
        missed_count=9, awaiting_phone_sync_count=3,
        overflow={"overdue": 5},
    )
    titles = _titles(brief)
    assert "Renew nursing licence payment 2" in titles, brief
    assert "Pay daycare invoice 4" in titles, brief
    assert "Prepare union bargaining notes 3" in titles, brief
    assert not brief.get("overflow", {}).get("due_tomorrow"), brief
    assert brief["budget"]["approx_tokens"] <= 300, brief["budget"]


def test_trim_yields_recent_overdue_before_tomorrow() -> None:
    """Explicit (non-adaptive) cap: admission rank survives trim."""
    due = [
        _entry("Return library book bundle 1", TODAY - timedelta(days=6)),
        _entry("Pay transit pass renewal 1", TODAY - timedelta(days=5)),
        _entry("Finish Calculus problem set 2", TODAY - timedelta(days=4)),
        _entry("Submit Physics lab report 2", TODAY),
        _entry("Bring robot arm parts to Coding Club 3",
               TODAY + timedelta(days=1)),
        _entry("Submit signed consent form bundle",
               TODAY + timedelta(days=1)),
    ]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=1, max_chars=900, today=TODAY, adaptive=False,
        missed_count=7, awaiting_phone_sync_count=2,
    )
    titles = _titles(brief)
    assert "Bring robot arm parts to Coding Club 3" in titles, brief
    assert "Submit signed consent form bundle" in titles, brief
    assert "Submit Physics lab report 2" in titles, brief
    # Whatever yielded is counted, never silent.
    named = len(titles)
    counted = sum(brief.get("overflow", {}).values())
    assert named + counted >= len(due), brief


def test_light_morning_keeps_speakable_cap() -> None:
    due = [
        _entry("Submit Physics lab report 3", TODAY),
        _entry("Finish Calculus problem set 5", TODAY + timedelta(days=1)),
    ]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=0, max_chars=900, today=TODAY, adaptive=True,
    )
    assert brief["budget"]["max_chars"] == 900, brief["budget"]
    assert len(_titles(brief)) == 2


def test_ceiling_still_counts_overflow_never_silent() -> None:
    due = [_entry(f"Due tomorrow obligation number {i} with a long title",
                  TODAY + timedelta(days=1)) for i in range(12)]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=0, max_chars=900, today=TODAY, adaptive=True,
    )
    assert brief["budget"]["bytes"] <= 1200, brief["budget"]
    assert brief["budget"]["approx_tokens"] <= 300, brief["budget"]
    named = len(_titles(brief))
    assert named + brief["overflow"]["due_tomorrow"] == 12, brief
    assert named >= 6, brief
