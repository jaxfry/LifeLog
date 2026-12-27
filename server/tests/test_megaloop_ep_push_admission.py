"""Megaloop lane EP: c30 push collapse (7f2d517).

Typical push total 20/14 -> 2/7, S1 named 1/2 + 2/4 FAIL,
ignorer p4 S1 1/2, warranted precision 1.0 throughout. Every
S1 miss (transit pass, daycare invoice 2, overtime claim 2,
consent bundle p4) was a planned, brief-named commitment the
cheap stakes model tiered B ("real but recoverable") with
push=false; EL's re-ensure sweep then cancelled its lead+main.
EM title wall / EO corroboration state are not the cause: the
rows are planned and named in briefs. Tier B is a code floor
(HYBRID2 lead+main, tier B included); only C/none push=false
silences. Synthetic only.
"""

import json
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.files import Commitment, Notification
from app.services.commitments import ensure_due_reminder
from app.services.stakes_gate import (
    FakeStakesClient,
    PushCandidate,
    plan_pushes,
    push_admitted,
    run_nightly_stakes,
)


def test_push_admission_matrix():
    # Floors the model cannot veto: explicit, tier A, tier B.
    assert push_admitted("A", False)
    assert push_admitted("B", False)
    assert push_admitted("C", False, explicit=True)
    # Model-decided only at C; none never; unknown keeps legacy floor.
    assert not push_admitted("C", False)
    assert push_admitted("C", True)
    assert not push_admitted("none", True)
    assert push_admitted(None, None)


def test_plan_pushes_tier_b_no_push_still_lead_main():
    due = date(2027, 3, 15)
    plan = plan_pushes(
        [PushCandidate("b", "Pay transit pass renewal 1", due,
                       tier="B", push=False),
         PushCandidate("c", "Buy lemon juice for cleaning", due,
                        tier="C", push=False),
         PushCandidate("n", "Attend cancelled vendor webinar", due,
                        tier="none", push=False)],
        wake=time(7, 0), daily_cap=10)
    kinds = {(p["id"], p["kind"]) for p in plan.plans}
    assert ("b", "lead") in kinds and ("b", "main") in kinds
    assert sorted(plan.no_push) == ["c", "n"]


async def _row(session, user, title, due):
    row = Commitment(
        owner_user_id=user.id, title=title, status="planned",
        data={"due_date": due, "deadline_timezone": "UTC",
              "date_status": "resolved", "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "reminder_default": "standard"})
    session.add(row)
    await session.commit()
    return row


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nightly_b_no_push_keeps_lead_main_c_none_cancel(
    session: AsyncSession, mock_user: User,
) -> None:
    due = (datetime.now(UTC).replace(tzinfo=None).date()
           + timedelta(days=5)).isoformat()
    rows = {}
    for title in ("Submit signed consent form bundle",
                  "Buy lemon juice for cleaning",
                  "Attend cancelled vendor webinar"):
        row = await _row(session, mock_user, title, due)
        assert await ensure_due_reminder(session, row) is not None
        rows[title] = row
    await session.commit()

    fake = FakeStakesClient(json.dumps({"stakes": {
        str(rows["Submit signed consent form bundle"].id):
            {"tier": "B", "push": False},
        str(rows["Buy lemon juice for cleaning"].id):
            {"tier": "C", "push": False},
        str(rows["Attend cancelled vendor webinar"].id):
            {"tier": "none", "push": False}}}))
    await run_nightly_stakes(session, mock_user.id, fake)
    await session.commit()

    async def pending_kinds(title):
        notes = list((await session.execute(select(Notification).where(
            Notification.commitment_id == rows[title].id,
            Notification.status == "pending"))).scalars())
        return sorted(
            (n.payload or {}).get("push_metadata", {}).get("push_kind")
            for n in notes)

    # B/push=false: lead+main survive EL's re-ensure sweep.
    assert await pending_kinds(
        "Submit signed consent form bundle") == ["lead", "main"]
    # Warranted wall intact: C and none no-push still cancel.
    assert await pending_kinds("Buy lemon juice for cleaning") == []
    assert await pending_kinds("Attend cancelled vendor webinar") == []
    # Cached verdict normalized toward recall for tier B.
    await session.refresh(rows["Submit signed consent form bundle"])
    stakes = rows["Submit signed consent form bundle"].data["stakes"]
    assert stakes["tier"] == "B" and stakes["push"] is True
