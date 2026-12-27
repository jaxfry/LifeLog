"""Integration-32 cross-walls: ES x ET x EU x EV seams.

ET (recall/brief/workload/planning/DayStory/search wall) and EV
(workload/Dashboard, commitments API + siblings, plan/
notifications, anylife shaped, search, experience, school) were
built from the same base with two bulk held-set helpers. These
pin the union no single lane owned:

1. One consistent held set: a plain post-not_mine row naming the
   decided-other person (ET's decided_other_labels wall) is held
   on EV surfaces too (GET /commitments + header + detail 404,
   workload count), while an explicitly owner-confirmed row
   naming the same person and an own suggested row surface
   everywhere. Held count is counted pre-filter, never 0-by-
   removal.
2. Post-mine returns: attribution_mine clears the wall on every
   surface and the count surfaces read an honest 0.
3. EV's identity-twin wall applies on ET surfaces: a plain copy
   of a held obligation (no flags, no pending label) never names
   in recall deadlines.
4. Push budget unchanged: proactive_daily_cap default stays 1
   (EP floor / EQ retire seams stay pinned by integration-31).

Anylife owner-tier hedged held naming (DH) is a designed
decision surface, like the attribution card; EV's shaped-list
exclusion + count rides beside it, neither replaces the other.
Synthetic only.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.attention import AttentionPolicyBody
from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment
from app.services.shared_device import batch_correct
from app.services.tools import execute_tool
from app.services.workload import current_workload

HELD_TITLE = "Renew Robin Ashford dental hygienist licence"
TWIN_TITLE = "Book Robin Ashford physio assessment"
EXPLICIT_TITLE = "Call Robin Ashford about the ladder"
OWN_TITLE = "Renew my library card"
DUE = datetime(2027, 1, 15, 23, 59)


def _held(user: User, **over) -> Commitment:
    data = {"quarantined": True, "attribution_pending": True,
            "held_reason": "shared-device attribution unconfirmed",
            "subject": {"kind": "other", "label": "Robin Ashford"}}
    data.update(over.pop("data", {}))
    return Commitment(owner_user_id=user.id, title=HELD_TITLE,
                      status="suggested", due_at=DUE, data=data, **over)


async def _pile(session: AsyncSession, user: User):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        text_content=f"Hi Robin Ashford, {HELD_TITLE} by 2027-01-15",
        actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.55,
        context_hints={"attribution_proposal": {
            "guessed_label": "Robin Ashford", "reason": "textual_cue"}})
    session.add(capture)
    await session.flush()
    held = _held(user, data={"source_capture_id": str(capture.id)})
    session.add(held)
    await session.commit()
    return capture, held


async def _deadline_titles(session, user):
    result = await execute_tool(
        session, user_id=user.id, area_id=None,
        name="list_deadlines", arguments={}, whole_life=True)
    return [d["title"] for d in result["deadlines"]]


def test_push_budget_default_unchanged():
    assert AttentionPolicyBody(level="digest").proactive_daily_cap == 1


@pytest.mark.asyncio
async def test_post_not_mine_one_held_set_every_surface(
    async_client, session: AsyncSession, mock_user: User,
):
    capture, _held_row = await _pile(session, mock_user)
    await batch_correct(session, mock_user.id, [capture.id],
                        actor_kind="other", actor_label="Robin Ashford",
                        subject_kind="other",
                        subject_label="Robin Ashford")
    # Plain post-decision row naming the decided-other person, no
    # held flags, different obligation (not an identity twin).
    twin = Commitment(owner_user_id=mock_user.id, title=TWIN_TITLE,
                      status="planned", due_at=DUE, data={})
    explicit = Commitment(
        owner_user_id=mock_user.id, title=EXPLICIT_TITLE,
        status="planned", due_at=DUE, data={"user_confirmed": True})
    own = Commitment(owner_user_id=mock_user.id, title=OWN_TITLE,
                     status="suggested", due_at=DUE, data={})
    session.add_all([twin, explicit, own])
    await session.commit()

    result = await current_workload(session, owner_user_id=mock_user.id)
    titles = [i["title"] for i in result["items"]]
    assert HELD_TITLE not in titles and TWIN_TITLE not in titles
    assert EXPLICIT_TITLE in titles and OWN_TITLE in titles
    # Counted pre-filter: 2 held, none still pending a decision.
    assert result["held_commitments_count"] == 2
    assert result["attribution_pending_count"] == 0

    listed = await async_client.get("/api/v1/commitments?limit=1000")
    listed_titles = [row["title"] for row in listed.json()]
    assert HELD_TITLE not in listed_titles
    assert TWIN_TITLE not in listed_titles
    assert EXPLICIT_TITLE in listed_titles and OWN_TITLE in listed_titles
    assert listed.headers["x-held-commitments-count"] == "2"
    # Siblings 404 for the decided-other twin too; explicit is fine.
    assert (await async_client.get(
        f"/api/v1/commitments/{twin.id}")).status_code == 404
    assert (await async_client.get(
        f"/api/v1/commitments/{explicit.id}")).status_code == 200

    deadlines = await _deadline_titles(session, mock_user)
    assert HELD_TITLE not in deadlines and TWIN_TITLE not in deadlines
    assert EXPLICIT_TITLE in deadlines and OWN_TITLE in deadlines


@pytest.mark.asyncio
async def test_post_mine_returns_everywhere_counts_honest_zero(
    async_client, session: AsyncSession, mock_user: User,
):
    capture, _held_row = await _pile(session, mock_user)
    own = Commitment(owner_user_id=mock_user.id, title=OWN_TITLE,
                     status="suggested", due_at=DUE, data={})
    session.add(own)
    await session.commit()
    await batch_correct(session, mock_user.id, [capture.id],
                        actor_kind="owner",
                        claim_confirmation="Robin Ashford")  # FJ
    result = await current_workload(session, owner_user_id=mock_user.id)
    titles = [i["title"] for i in result["items"]]
    assert HELD_TITLE in titles and OWN_TITLE in titles
    assert result["held_commitments_count"] == 0
    listed = await async_client.get("/api/v1/commitments?limit=1000")
    assert HELD_TITLE in [row["title"] for row in listed.json()]
    assert listed.headers["x-held-commitments-count"] == "0"
    assert HELD_TITLE in await _deadline_titles(session, mock_user)


@pytest.mark.asyncio
async def test_identity_twin_held_on_recall_surface_too(
    session: AsyncSession, mock_user: User,
):
    # No capture, no pending label: ET's link wall alone would
    # name the plain copy; EV's identity-twin wall must union in.
    session.add_all([
        _held(mock_user),
        Commitment(owner_user_id=mock_user.id, title=HELD_TITLE,
                   status="planned", due_at=DUE, data={}),
        Commitment(owner_user_id=mock_user.id, title=OWN_TITLE,
                   status="suggested", due_at=DUE, data={}),
    ])
    await session.commit()
    deadlines = await _deadline_titles(session, mock_user)
    assert HELD_TITLE not in deadlines and OWN_TITLE in deadlines
    result = await current_workload(session, owner_user_id=mock_user.id)
    assert result["held_commitments_count"] == 2
