"""BX: default-self hole -- Robin-shaped shared mailbox/calendar fixtures.

Sim c6 headline 2: housemate obligations absorbed wholesale, brief
contaminated 20-24/30d. Text stated whose it was; account-alone
attribution absorbed it anyway. Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.commitments import ensure_due_reminder
from app.services.escalation import pending_escalations
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    detect_shared_sources,
    needs_attribution_check,
    textual_cues,
)

ROBIN_TITLES = [
    "Renew Robin Ashford dental hygienist licence",
    "Pay Robin Ashford car insurance premium",
    "Submit Robin Ashford Harborview Dental timesheet",
    "Book Robin Ashford Sunrise Yoga retreat",
]


def _robin_email(title: str, due: str) -> str:
    return (f"From: reminders@example.org\nSubject: {title}\n\n"
            f"Hi Robin Ashford,\n\nReminder: {title} is due {due}. "
            f"This is for Robin Ashford, not for you.\n\nThanks.")


@pytest.mark.unit
def test_textual_cues_name_the_other_person():
    due = "2027-01-15"
    for title in ROBIN_TITLES:
        cues = textual_cues(_robin_email(title, due),
                            owner_labels=["regular"], external=True)
        assert [n for n, _ in cues["other"]] == ["Robin Ashford"], title
        # DH: a title prefix tags the subject (about), it does not
        # make the actor someone else -- no quarantine from it.
        cal = textual_cues(f"Robin Ashford: {title}\n{due} 09:00 - 10:00",
                           owner_labels=["regular"], external=True)
        assert cal["other"] == []
        assert cal["about"] and cal["about"][0][0] == "Robin Ashford"
    workplace = textual_cues(
        "From: Robin Ashford <robin@example.org>\nSubject: Harborview "
        "Dental Studio — weekly update\n\nHi, quick update on my shifts "
        "at Harborview Dental Studio this week. — Robin Ashford",
        owner_labels=["regular"], external=True)
    assert workplace["other"][0][0] == "Robin Ashford"
    # Self-identification defeats default-self on any channel.
    assert textual_cues("Robin here, renew my licence",
                        owner_labels=["regular"], external=False)["other"]
    # Owner-addressed mail and the owner's own note about someone else
    # are not other-person cues; a sender header alone is not either.
    assert not textual_cues("Hi regular,\n\nYour licence is due 2027-01-15.",
                            owner_labels=["regular"], external=True)["other"]
    assert not textual_cues("Remind Maya about Friday, for Maya",
                            owner_labels=["regular"], external=False)["other"]
    assert not textual_cues("From: Maya Chen <maya@example.org>\n\n"
                            "Reminder: submit the form by Friday.",
                            owner_labels=["regular"], external=True)["other"]


@pytest.mark.unit
def test_attribution_source_and_confidence_required():
    class Row:
        def __init__(self, actor, subject, source, confidence):
            self.actor_kind, self.subject_kind = actor, subject
            self.attribution_source = source
            self.attribution_confidence = confidence

    assert needs_attribution_check(Row("owner", "self", None, None))
    assert needs_attribution_check(Row("owner", "self", "default", None))
    assert needs_attribution_check(Row("owner", "self", "clip", None))
    assert needs_attribution_check(Row("owner", "self", "inferred", 0.9))
    assert not needs_attribution_check(Row("owner", "self", "owner_authored", 1.0))
    assert not needs_attribution_check(Row("owner", "self", "clip", 0.65))


async def _grant(session: AsyncSession, user: User) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_bx",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


@pytest.mark.asyncio
async def test_robin_clips_quarantined_held_not_briefed_or_pushed(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    due = (datetime.now(UTC).date() + timedelta(days=3)).isoformat()
    ids = []
    for title in ROBIN_TITLES:
        resp = await async_client.post("/api/v1/captures/clip", json={
            "title": title, "text": _robin_email(title, due),
            "source_app": "Mail"})
        assert resp.status_code == 201, resp.text
        ids.append(resp.json()["capture"]["id"])
    # Owner's own obligation in the same mailbox stays the owner's.
    mine = await async_client.post("/api/v1/captures/clip", json={
        "title": "Renew library card",
        "text": f"Hi regular,\n\nReminder: renew library card is due {due}.",
        "source_app": "Mail"})
    assert mine.status_code == 201, mine.text
    # Direct owner note records its attribution source+confidence.
    note = await async_client.post("/api/v1/captures/notes", json={
        "text": "Water the plants on Friday"})
    assert note.status_code == 201, note.text

    captures = {str(c.id): c for c in
                (await session.execute(select(Capture))).scalars()}
    for cid in ids:
        cap = captures[cid]
        assert (cap.actor_kind, cap.subject_kind) == ("unknown", "unknown")
        assert cap.attribution_source == "inferred"
        assert cap.attribution_confidence <= 0.55
        proposal = cap.context_hints["attribution_proposal"]
        assert proposal["quarantined"] is True
        assert proposal["guessed_label"] == "Robin Ashford"
    assert captures[mine.json()["capture"]["id"]].actor_kind == "owner"
    assert captures[mine.json()["capture"]["id"]].attribution_source == "clip"
    assert captures[note.json()["capture"]["id"]].attribution_source == "owner_authored"
    assert captures[note.json()["capture"]["id"]].attribution_confidence == 1.0

    # Obligations held-tracked (not lost, not absorbed as planned).
    held = [c for c in (await session.execute(select(Commitment))).scalars()
            if (c.data or {}).get("attribution_pending")]
    assert len(held) == 4
    assert all(c.status == "suggested" for c in held)
    # No push for held work, even if a status flip planned it.
    held[0].status = "planned"
    held[0].due_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1)
    session.add(held[0])
    await session.commit()
    assert await ensure_due_reminder(session, held[0]) is None
    held[0].status = "suggested"
    session.add(held[0])
    await session.commit()

    # Brief names none of Robin; attribution queue names the proposal.
    brief = await compile_context_brief(
        session, await _grant(session, mock_user))
    assert "Robin Ashford" not in str(brief.get("open_commitments"))
    assert "Robin Ashford" not in str(brief.get("unaccepted_due"))
    surface = (await async_client.get("/api/v1/anylife/surface")).json()
    queued = {q["capture_id"]: q for q in surface["attribution_queue"]}
    assert all(cid in queued for cid in ids)
    assert queued[ids[0]]["proposal"]["guessed_label"] == "Robin Ashford"

    # One batched correction to Robin: still tracked, still unbriefed.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": ids, "actor_kind": "other",
            "actor_label": "Robin Ashford"})).json()
    assert fixed["corrected"] == 4
    assert fixed["obligations_kept_tracked"] == 4
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len([c for c in rows if (c.data or {}).get("quarantined")]) == 4
    brief = await compile_context_brief(
        session, await _grant(session, mock_user))
    assert "Robin Ashford" not in str(brief.get("open_commitments"))


@pytest.mark.asyncio
async def test_owner_obligation_caught_in_quarantine_promotes(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    # Greeting name need not match the username: quarantined, held --
    # then one correction promotes it to planned and briefed.
    due = (datetime.now(UTC).date() + timedelta(days=2)).isoformat()
    resp = await async_client.post("/api/v1/captures/clip", json={
        "title": "Renew passport",
        "text": f"Hi Jaxon,\n\nReminder: renew passport is due {due}.",
        "source_app": "Mail"})
    assert resp.status_code == 201, resp.text
    cap = await session.get(Capture, uuid.UUID(resp.json()["capture"]["id"]))
    assert cap.actor_kind == "unknown"
    held = list((await session.execute(select(Commitment))).scalars())
    assert len(held) == 1 and held[0].status == "suggested"

    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [str(cap.id)], "actor_kind": "owner",
            "claim_confirmation": "Jaxon"})).json()  # FJ typed name
    assert fixed["obligations_promoted"] == 1
    await session.refresh(held[0])
    assert held[0].status == "planned"
    assert not (held[0].data or {}).get("attribution_pending")
    brief = await compile_context_brief(
        session, await _grant(session, mock_user))
    assert "Renew passport" in str(brief.get("open_commitments"))


@pytest.mark.asyncio
async def test_shared_source_detection_and_sweep(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    due = (now.date() + timedelta(days=4)).isoformat()
    # Legacy default-self rows in one mailbox naming two actors.
    rows = [
        Capture(user_id=mock_user.id, kind="note", captured_at=now,
                intent="Renew library card",
                text_content=f"Hi regular,\n\nRenew library card due {due}.",
                context_hints={"source": "clip", "source_app": "Mail"}),
        Capture(user_id=mock_user.id, kind="note", captured_at=now,
                intent=ROBIN_TITLES[0],
                text_content=_robin_email(ROBIN_TITLES[0], due),
                context_hints={"source": "clip", "source_app": "Mail"}),
        Capture(user_id=mock_user.id, kind="note", captured_at=now,
                intent="Yoga retreat deposit",
                text_content=f"Reminder: pay the retreat deposit due {due}.",
                context_hints={"source": "clip", "source_app": "Mail"}),
    ]
    session.add_all(rows)
    await session.commit()
    shared = detect_shared_sources(rows, owner_labels=["regular"])
    assert "app:mail" in shared
    assert "__owner__" in shared["app:mail"]["actors"]

    result = (await async_client.post(
        "/api/v1/anylife/attribution/shared-sources", json={})).json()
    # DH: only Robin's belonging-cue row quarantines. The cue-less
    # row from the owner's mailbox is the owner's, tagged weak
    # (inference ceiling), not held.
    assert result["quarantined"] == 1
    for row in rows:
        await session.refresh(row)
    assert rows[0].actor_kind == "owner"
    assert rows[1].actor_kind == "unknown"
    assert rows[2].actor_kind == "owner"
    assert rows[2].context_hints["attribution_weak"]["reason"] == \
        "shared_source"
    assert "attribution_proposal" not in rows[2].context_hints
    held = [c for c in (await session.execute(select(Commitment))).scalars()
            if (c.data or {}).get("attribution_pending")]
    assert len(held) == 1


@pytest.mark.asyncio
async def test_provisional_push_excludes_quarantined(
    session: AsyncSession, mock_user: User,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    due = (now.date() + timedelta(days=1)).isoformat()
    commitment = Commitment(
        owner_user_id=mock_user.id, title=ROBIN_TITLES[1],
        status="suggested", confidence=0.9,
        due_at=now + timedelta(days=1),
        data={"attribution_pending": True, "quarantined": True,
              "due_date": due})
    session.add(commitment)
    await session.flush()
    item = ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        title=f"Confirm this obligation: {ROBIN_TITLES[1]}",
        status="pending", confidence=0.9, consequential=True,
        source_type="commitment", source_id=commitment.id,
        payload={"commitment_id": str(commitment.id), "due_date": due})
    session.add(item)
    await session.commit()
    entries = await pending_escalations(session, mock_user.id, now=now)
    assert entries == []
    # Control: same item, attribution resolved -> it escalates.
    commitment.data = {"due_date": due}
    session.add(commitment)
    await session.commit()
    entries = await pending_escalations(session, mock_user.id, now=now)
    assert [e["title"] for e in entries] == [ROBIN_TITLES[1]]
