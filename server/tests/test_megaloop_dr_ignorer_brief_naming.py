"""Megaloop lane DR: ignorer brief named 10/12, counted 2.

Smoke candidate 935a1f0, p3-freelancer, ignorer: the two counted
occurrences are one item -- "Update portfolio case study 1", due
2027-01-13 -- unnamed on brief days 8 (due tomorrow) and 9 (due
today) while "Deliver Nova packaging mockups 1" (same due date) was
named and the portfolio item fell into overflow.unaccepted_due=1.

Diagnosis: the item passed the DK naming predicate and DH audience
filtering (unaccepted_due_count=2, no held_due in the brief -- it was
a provisional entry, not a held one). Brief admission then undid it:
render_compact's trim popped every unaccepted title beyond the first
before ambient metadata (inbox_review, missed detail) yielded, and
the adaptive wake cap counted only ONE provisional line toward
raising the 900-char cap toward the 1200-char / 300-token gate, so a
morning with two due-soon provisionals never spent the headroom.

Fix contract: due-soon (overdue/today/tomorrow) provisional items are
protected naming load, hedged (provisional=True; silence ratifies
nothing). Ambient fields yield first; the adaptive cap rises (<=1200)
before a due-soon provisional name is counted away. Held items stay
count-only on this grant/broadcast shape even if handed an
owner-tier signal (DH). Synthetic data only.
"""

import json
import uuid
from datetime import date, timedelta

from app.services.brief_quality import render_compact, trim_brief

TODAY = date(2027, 1, 12)  # brief day 8; portfolio due tomorrow


def _open(title: str, due: date) -> dict:
    return {
        "id": str(uuid.uuid4()), "title": title, "status": "planned",
        "due_date": due.isoformat(), "due_at": None,
        "source_ref": str(uuid.uuid4()), "protected": True,
        "bucket": ("overdue" if due < TODAY else
                   "due_today" if due == TODAY else "due_tomorrow"),
    }


def _provisional(title: str, due: date) -> dict:
    return {
        "title": title, "due_date": due.isoformat(),
        "bucket": ("overdue" if due < TODAY else
                   "due_today" if due == TODAY else "due_tomorrow"),
        "review_item_id": str(uuid.uuid4()),
    }


def _day8_brief(**overrides) -> dict:
    kwargs = dict(
        moment="wake",
        due=[_open("Invoice client retainer payment 1",
                   TODAY - timedelta(days=1))],
        needs_review=[], unreadable_captures=0,
        pending_inbox_count=27, max_chars=900, today=TODAY,
        adaptive=True,
        missed_reminders=[{
            "title": "Invoice client retainer payment 1",
            "scheduled_for": "2027-01-11T14:00:00",
            "commitment_id": str(uuid.uuid4()),
        }],
        missed_count=2, awaiting_phone_sync_count=3,
        overflow={"overdue": 1},
        unaccepted_due=[
            _provisional("Deliver Nova packaging mockups 1",
                         TODAY + timedelta(days=1)),
            _provisional("Update portfolio case study 1",
                         TODAY + timedelta(days=1)),
        ],
        unaccepted_due_count=2,
        inbox_review={"count": 27, "top": None},
    )
    kwargs.update(overrides)
    return render_compact(**kwargs)


def test_second_due_tomorrow_provisional_named_hedged_not_counted():
    brief = _day8_brief()
    named = {e["title"]: e for e in brief.get("unaccepted_due") or []}
    assert "Deliver Nova packaging mockups 1" in named, brief
    assert "Update portfolio case study 1" in named, brief
    # Hedged: provisional, never asserted as a tracked commitment.
    assert all(e["provisional"] for e in named.values())
    assert brief["unaccepted_due_count"] == 2
    assert not (brief.get("overflow") or {}).get("unaccepted_due"), brief
    assert brief["budget"]["approx_tokens"] <= 300, brief["budget"]
    assert len(json.dumps(brief)) <= 1200


def test_due_today_provisionals_named_on_day9_shape():
    brief = _day8_brief(
        due=[_open("Invoice client retainer payment 1",
                   TODAY - timedelta(days=1)),
             _open("Send Acme logo revision pack 2",
                   TODAY + timedelta(days=2))],
        missed_reminders=[], missed_count=2,
        awaiting_phone_sync_count=4, pending_inbox_count=28,
        inbox_review={"count": 28, "top": None},
        unaccepted_due=[
            _provisional("Deliver Nova packaging mockups 1", TODAY),
            _provisional("Update portfolio case study 1", TODAY),
        ],
    )
    titles = [e["title"] for e in brief.get("unaccepted_due") or []]
    assert "Update portfolio case study 1" in titles, brief
    assert "Deliver Nova packaging mockups 1" in titles, brief
    assert not (brief.get("overflow") or {}).get("unaccepted_due"), brief
    assert brief["budget"]["approx_tokens"] <= 300, brief["budget"]


def test_held_items_stay_count_only_on_compact_grant_shape():
    """DH wall: even an owner-tier held signal handed to the compact
    (grant/broadcast) renderer names nothing."""
    brief = _day8_brief(held_due={
        "count": 1, "window": "due_tomorrow",
        "message": "1 held item due soon",
        "items": [{"title": "Held housemate obligation",
                   "due": "2027-01-13"}],
        "owner_message": "might be yours: Held housemate obligation",
    })
    assert "Held housemate obligation" not in json.dumps(brief), brief
    assert brief["held_due"]["count"] == 1
    # The owner's own due-soon provisionals are still named hedged.
    titles = [e["title"] for e in brief.get("unaccepted_due") or []]
    assert "Update portfolio case study 1" in titles, brief


def test_full_brief_trim_does_not_count_away_due_soon_provisional():
    """trim_brief (full shape): ambient sections yield / compact
    fallback (None) before a due-tomorrow provisional is counted."""
    brief = {
        "moment": "wake", "mode": "full",
        # Untrimmable skeleton filler sized so base trim_brief fit
        # the budget only by popping the second provisional title.
        "summary": "s" * 150,
        "open_commitments": [{
            "title": "Invoice client retainer payment 1",
            "due_date": (TODAY - timedelta(days=1)).isoformat(),
            "protected": True, "id": str(uuid.uuid4()),
        }],
        "needs_review": [],
        "pending_inbox_count": 27,
        "inbox_review": {"count": 27, "top": None},
        "unaccepted_due": [
            {**_provisional("Deliver Nova packaging mockups 1",
                            TODAY + timedelta(days=1)),
             "provisional": True,
             "review_item_id": str(uuid.uuid4())},
            {**_provisional("Update portfolio case study 1",
                            TODAY + timedelta(days=1)),
             "provisional": True,
             "review_item_id": str(uuid.uuid4())},
        ],
        "unaccepted_due_count": 2,
        "overflow": {"overdue": 1},
    }
    trimmed = trim_brief(brief, 900, today=TODAY)
    if trimmed is not None:
        titles = [e["title"] for e in trimmed.get("unaccepted_due") or []]
        assert "Update portfolio case study 1" in titles, trimmed
        assert not (trimmed.get("overflow") or {}).get(
            "unaccepted_due"), trimmed
