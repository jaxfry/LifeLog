"""Megaloop INTEGRATION 10 walls: impl-an x impl-ap (+ AL residue).

AN and AP branched from the integration-9 tip and touch disjoint
files, so the merges are clean. These pin the seams integration had
to decide:

- AN makes clipped email headers inference evidence (Captures, not
  Events). A person derived only from clips must still be forgettable
  through AL's cascade: erasing the clips forgets the structure, it
  does not leave a name behind with no lineage.
- AP spends brief gate headroom only on the adaptive (default wake)
  budget. An explicit small caller cap is not inflated toward 1200;
  due-tomorrow lines that cannot fit are counted in overflow, never
  silently dropped.

Synthetic data only.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.inference import InferredStructure
from app.services.brief_quality import render_compact
from app.services.forget_cascade import cascade_forget_derived
from app.services.inference import run_inference

BASE = datetime(2026, 1, 5, 9, 0)
TODAY = date(2027, 1, 20)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_clip_derived_person_forgotten_with_clips(
        session, mock_user) -> None:
    capture_ids = []
    for index in range(6):
        capture = Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=BASE + timedelta(days=index * 3),
            intent="Harbour choir — weekly update",
            text_content=(
                "From: Ruth Calder <ruth@example.org>\n"
                "Subject: Harbour choir — weekly update\n\n"
                "Everything is on track this week. — Ruth Calder"),
            context_hints={"source": "clip", "source_app": "Mail"},
            privacy={},
        )
        session.add(capture)
        await session.flush()
        capture_ids.append(capture.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()

    people = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == mock_user.id,
            InferredStructure.kind == "person")
    )).scalars().all())
    assert any("Ruth Calder" in s.label for s in people), [
        s.label for s in people]

    counts = await cascade_forget_derived(
        session, mock_user.id, erased_ids=set(capture_ids))
    await session.commit()
    assert counts["structures_forgotten"] >= 1, counts

    remaining = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == mock_user.id)
    )).scalars().all())
    assert not any("Ruth Calder" in s.label for s in remaining), [
        (s.kind, s.label, s.state) for s in remaining]


def _entry(title: str, due: date) -> dict:
    return {
        "id": str(uuid.uuid4()), "title": title, "status": "planned",
        "due_date": due.isoformat(), "due_at": None,
        "source_ref": str(uuid.uuid4()), "salience": 1.0,
        "protected": True,
        "bucket": ("overdue" if due < TODAY else
                   "due_today" if due == TODAY else "due_tomorrow"),
    }


def test_explicit_small_cap_not_inflated_by_ap_headroom() -> None:
    due = [
        _entry("Pay daycare invoice 3", TODAY - timedelta(days=3)),
        _entry("Submit overtime claim form 3", TODAY - timedelta(days=2)),
        _entry("Prepare union bargaining notes 3", TODAY),
        _entry("Renew nursing licence payment 2",
               TODAY + timedelta(days=1)),
        _entry("Pay daycare invoice 4", TODAY + timedelta(days=1)),
        _entry("Submit signed consent form bundle",
               TODAY + timedelta(days=1)),
    ]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=2, max_chars=500, today=TODAY, adaptive=True,
        missed_count=9, awaiting_phone_sync_count=3,
        overflow={"overdue": 5},
    )
    # The explicit cap is the caller's contract (e.g. a small voice
    # budget); AP headroom applies to the default wake budget only.
    assert brief["budget"]["max_chars"] == 500, brief["budget"]
    assert brief["budget"]["bytes"] <= 500, brief["budget"]
    # Whatever tomorrow lines could not be named are counted.
    named_tomorrow = sum(
        1 for e in brief["open_commitments"]
        if e["due"] == (TODAY + timedelta(days=1)).isoformat())
    overflow_tomorrow = brief.get("overflow", {}).get("due_tomorrow", 0)
    assert named_tomorrow + overflow_tomorrow == 3, brief
