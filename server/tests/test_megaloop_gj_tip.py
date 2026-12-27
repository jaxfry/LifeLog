"""GJ tip verification at 8100a1f: FY attribution must not eat names.

Full suite at frozen 8100a1f (2396 passed, 6 failed) exposed the
FY overflow-attribution reserve popping due-today names, calendar
lines, and the inbox top, and busting a tiny explicit cap. These
pins hold the repaired contract: attribution yields at budget
reconciliation, never during trim; a sole counted item stays
attributable when the budget can carry it.
"""

import uuid
from datetime import date, timedelta

import pytest

from app.services.brief_quality import render_compact

TODAY = date(2027, 1, 15)


def _due(title: str, due: date) -> dict:
    return {"id": str(uuid.uuid4()), "title": title,
            "due_date": due.isoformat(), "protected": True,
            "source_ref": str(uuid.uuid4())}


@pytest.mark.unit
def test_attribution_never_pops_due_today_names():
    titles = [
        "AP practice FRQ",
        "Confirm scholarship nomination interest with counselling",
        "Equilibrium worksheet", "Lab report: centripetal force",
        "PCB design draft", "Reload Compass card",
        "Submit UBC admission application", "UBC admission deadline",
    ]
    due = [_due(t, TODAY) for t in titles]
    due += [_due("Problem set 6.4", TODAY + timedelta(days=1)),
            _due("Reading pp.120-126", TODAY + timedelta(days=1))]
    brief = render_compact(
        moment="wake", due=due, needs_review=[],
        unreadable_captures=0, pending_inbox_count=3,
        max_chars=900, today=TODAY, adaptive=True)
    named = [e["title"] for e in brief["open_commitments"]
             if e["due"] == TODAY.isoformat()]
    assert len(named) == 8, brief
    assert not (brief.get("overflow") or {}).get("due_today"), brief


@pytest.mark.unit
def test_tiny_explicit_cap_attribution_yields_not_cap():
    due = [
        _due("Pay daycare invoice 3", TODAY - timedelta(days=3)),
        _due("Submit overtime claim form 3", TODAY - timedelta(days=2)),
        _due("Prepare union bargaining notes 3", TODAY),
        _due("Renew nursing licence payment 2", TODAY + timedelta(days=1)),
        _due("Pay daycare invoice 4", TODAY + timedelta(days=1)),
        _due("Submit signed consent form bundle", TODAY + timedelta(days=1)),
    ]
    brief = render_compact(
        moment="wake", due=due, needs_review=[],
        unreadable_captures=0, pending_inbox_count=2,
        max_chars=500, today=TODAY, adaptive=True,
        missed_count=9, awaiting_phone_sync_count=3,
        overflow={"overdue": 5})
    assert brief["budget"]["bytes"] <= 500, brief["budget"]
    named_tomorrow = sum(
        1 for e in brief["open_commitments"]
        if e["due"] == (TODAY + timedelta(days=1)).isoformat())
    assert named_tomorrow + brief.get("overflow", {}).get(
        "due_tomorrow", 0) == 3, brief


@pytest.mark.unit
def test_sole_counted_item_stays_attributable():
    brief = render_compact(
        moment="wake", due=[], needs_review=[],
        unreadable_captures=0, pending_inbox_count=7, max_chars=900,
        overflow={"overdue": 1},
        overflow_items=[{"bucket": "overdue", "ref": "commitment-1",
                         "due": "2027-01-09"}],
        today=TODAY, adaptive=True)
    assert {"bucket": "overdue", "ref": "commitment-1",
            "due": "2027-01-09"} in brief["overflow_items"]
    assert brief["budget"]["bytes"] <= 900


@pytest.mark.unit
def test_calendar_refs_do_not_trim_calendar_lines():
    calendar = [
        {"title": f"Meeting {i}", "ref": str(uuid.uuid4()),
         "time": f"{i + 1}:00 PM"}
        for i in range(5)
    ]
    due = [_due(f"Due today task {i}", TODAY) for i in range(3)]
    due += [_due(f"Overdue task {i}", TODAY - timedelta(days=1))
            for i in range(2)]
    brief = render_compact(
        moment="wake", due=due, needs_review=[],
        unreadable_captures=0, pending_inbox_count=3,
        max_chars=900, today=TODAY, adaptive=True,
        calendar_today=calendar)
    assert len(brief.get("calendar_today") or []) == 5, brief
    # Surviving named events do not ship trim-time refs.
    assert all("ref" not in e for e in brief["calendar_today"])
