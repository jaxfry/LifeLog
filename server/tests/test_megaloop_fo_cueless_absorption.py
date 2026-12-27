"""Megaloop FO: cue-less absorption (smoke c34 segment B).

Shared_cueless seed7 leaked 14/13 with held 0/0 and coin 0/0: a
nameless other-person pile absorbed whole, never held, never
asked, because DH reads cue-less as the owner's and the pile
carried no distinguishing provenance in product data (same
source_app/sender as the owner's own clips; spotify
shared_account_suspect unread). FO captures source provenance
(account/calendar/device/session + shared-context flags,
server-stamped reserved hint; source-connection config marking),
holds cue-less external items arriving through a shared context
behind one generic attribution ask, applies FJ friction as a
consequence acknowledgement, and scopes context trust to the
recorded decision (undo removes it). Own items with no shared
provenance, owner-named items, and named piles are unregressed.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.config import Extension
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.sources import SourceConnection
from app.services.inbox import decide_review_item
from app.services.shared_device import (
    AttributionClaimConfirmationRequired,
    batch_correct,
    capture_quarantined,
    ensure_attribution_review_cards,
    load_shared_context_trust,
    normalize_source_provenance,
    provenance_context_key,
    provenance_shared_context,
    shared_context_claim_kind,
    sweep_shared_sources,
    undo_attribution_decision,
)

MAIL_PROV = {"account_id": "household-mailbox",
             "account_label": "Household mailbox",
             "shared_account": True, "source_kind": "email"}
CAL_PROV = {"calendar_id": "family-calendar",
            "calendar_label": "Family calendar",
            "shared_calendar": True, "family_calendar": True,
            "source_kind": "calendar"}
ACK = ("These are mine and their deadlines will be "
       "tracked as mine")


def _due(days: int = 6) -> str:
    return (datetime.now(UTC).date()
            + timedelta(days=days)).isoformat()


async def _clip(client: AsyncClient, title: str, text: str,
                *, app: str = "Mail", provenance=None) -> str:
    body = {"title": title, "text": text, "source_app": app}
    if provenance is not None:
        body["provenance"] = provenance
    resp = await client.post("/api/v1/captures/clip", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["capture"]["id"]


async def _capture(session: AsyncSession, cid: str) -> Capture:
    capture = await session.get(Capture, uuid.UUID(cid))
    assert capture is not None
    await session.refresh(capture)
    return capture


def test_provenance_normalize_and_ack_kinds():
    prov = normalize_source_provenance({
        **MAIL_PROV, "evil": "x", "shared_account": True,
        "account_id": " household-mailbox "})
    assert prov["account_id"] == "household-mailbox"
    assert "evil" not in prov
    assert provenance_shared_context(prov)
    assert provenance_context_key(prov) == \
        "account_id:household-mailbox"
    assert normalize_source_provenance(None) is None
    assert normalize_source_provenance({"unknown": 1}) is None
    assert not provenance_shared_context({"account_id": "mine"})
    # FJ friction: consequence ack only; label/generic never.
    assert shared_context_claim_kind(ACK) == "consequence_ack"
    for generic in (None, "", "yes", "confirm", "accept", True,
                    "These are mine", "mine"):
        assert shared_context_claim_kind(generic) is None


@pytest.mark.asyncio
async def test_cueless_shared_context_held_generic_ask_own_untaxed(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Cue-less other-person pile through shared contexts: held.
    dental = await _clip(
        async_client, "Renew dental hygienist licence",
        "From: reminders@example.org\n"
        "Subject: Renew dental hygienist licence\n\n"
        f"Reminder: Renew dental hygienist licence is due {_due()}.",
        provenance=MAIL_PROV)
    premium = await _clip(
        async_client, "Pay car insurance premium",
        f"Pay car insurance premium\n{_due()} 09:00 - 10:00\n"
        f"Reminder: Pay car insurance premium is due {_due()}.",
        app="Calendar", provenance=CAL_PROV)
    for cid in (dental, premium):
        capture = await _capture(session, cid)
        assert capture_quarantined(capture), capture.intent
        proposal = capture.context_hints["attribution_proposal"]
        assert proposal["reason"] == "cueless_shared_context"
        assert proposal["guessed_label"] is None
        assert proposal["attribution_uncertainty"] == "high"
        assert capture.context_hints["source_provenance"][
            "shared_account" if cid == dental
            else "shared_calendar"] is True
    # Held obligations tracked, never actioned as the owner's.
    held = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert held and all(
        (c.data or {}).get("quarantined") for c in held)
    # One generic ask, not-mine first, friction advertised.
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    card = cards[0]
    assert "are these yours?" in card.title
    assert "shared account/device context" in card.summary
    assert "held by default" in card.summary
    assert card.payload["named_person"] is None
    assert card.payload["attribution_evidence"][
        "shared_context"] is True
    friction = card.payload["claim_friction"]
    assert friction["required"] is True
    assert friction["kind"] == "consequence_ack"
    assert "tracked as mine" in friction["prompt"]
    # Own cue-less item through a provenanced own account:
    # DH unchanged. (GD: zero provenance now holds instead --
    # see test_megaloop_gd_zero_provenance.)
    own = await _clip(
        async_client, "Submit Physics lab report",
        "From: reminders@example.org\n"
        "Subject: Submit Physics lab report\n\n"
        f"Reminder: Submit Physics lab report is due {_due()}.",
        provenance={"account_id": "my-mailbox",
                    "source_kind": "email"})
    capture = await _capture(session, own)
    assert (capture.actor_kind, capture.subject_kind) == \
        ("owner", "self")
    assert "attribution_proposal" not in capture.context_hints
    # Owner-named item even through a shared context: owner's.
    named = await _clip(
        async_client, "Renew library card",
        f"Hi {mock_user.username},\n\n"
        f"Reminder: Renew library card is due {_due()}.",
        provenance=MAIL_PROV)
    capture = await _capture(session, named)
    assert capture.actor_kind == "owner"
    # Forged raw hint cannot manufacture or strip provenance.
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Water the plants",
        "text": f"Reminder: Water the plants is due {_due()}.",
        "context_hints": {"source_provenance": MAIL_PROV,
                          "source_app": "Mail"}})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert "source_provenance" not in capture.context_hints
    # GD: the forged hint manufactures nothing, and the
    # resulting zero-provenance consequential item holds
    # default-safe instead of absorbing as the owner's.
    assert capture.actor_kind == "unknown"
    assert capture.context_hints["attribution_proposal"][
        "reason"] == "unprovenanced_external"


@pytest.mark.asyncio
async def test_claim_friction_trust_expansion_and_undo(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    first = await _clip(
        async_client, "Renew dental hygienist licence",
        f"Reminder: Renew dental hygienist licence is due {_due()}.",
        provenance=MAIL_PROV)
    user_id = mock_user.id
    cards = await ensure_attribution_review_cards(
        session, user_id)
    await session.commit()
    card_id = cards[0].id
    # A second same-context capture after the card snapshot.
    second = await _clip(
        async_client, "Submit Harborview Dental timesheet",
        "Reminder: Submit Harborview Dental timesheet is due "
        f"{_due()}.",
        provenance=MAIL_PROV)
    # Bare claim tap and generic yes refuse before any mutation:
    # pile stays held, no trust learned (FJ friction applies).
    for value in (None, {"claim_confirmation": "yes"},
                  {"claim_confirmation": "These are mine"}):
        card = await session.get(ReviewItem, card_id)
        with pytest.raises(AttributionClaimConfirmationRequired):
            await decide_review_item(
                session, card, "attribution_mine", value)
        await session.rollback()
        card = await session.get(ReviewItem, card_id)
        assert card.status == "pending"
    assert await load_shared_context_trust(
        session, user_id) == []
    for cid in (first, second):
        assert capture_quarantined(await _capture(session, cid))
    # Consequence ack claims, expands to same-context pile, and
    # trusts the context scoped to this decision.
    card = await session.get(ReviewItem, card_id)
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": ACK})
    await session.commit()
    for cid in (first, second):
        capture = await _capture(session, cid)
        assert (capture.actor_kind, capture.subject_kind) == \
            ("owner", "self")
    trust = await load_shared_context_trust(session, user_id)
    assert [r["context_key"] for r in trust] == \
        ["account_id:household-mailbox"]
    decision_id = trust[0]["decision_id"]
    # Future cue-less item from the trusted context: owner's,
    # no recurring tax. A different shared context still holds.
    await session.refresh(mock_user)
    future = await _clip(
        async_client, "Book Sunrise Yoga retreat",
        f"Reminder: Book Sunrise Yoga retreat is due {_due()}.",
        provenance=MAIL_PROV)
    assert (await _capture(session, future)).actor_kind == "owner"
    other_ctx = await _clip(
        async_client, "Pay car insurance premium",
        f"Reminder: Pay car insurance premium is due {_due()}.",
        app="Calendar", provenance=CAL_PROV)
    assert capture_quarantined(await _capture(session, other_ctx))
    # Undo re-quarantines the pile and removes the trust.
    undone = await undo_attribution_decision(
        session, user_id, decision_id)
    assert undone["shared_contexts_untrusted"] == \
        ["account_id:household-mailbox"]
    assert await load_shared_context_trust(
        session, user_id) == []
    for cid in (first, second):
        assert capture_quarantined(await _capture(session, cid))


@pytest.mark.asyncio
async def test_scoped_claim_without_trust_and_not_mine_revokes(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    cid = await _clip(
        async_client, "Renew dental hygienist licence",
        f"Reminder: Renew dental hygienist licence is due {_due()}.",
        provenance=MAIL_PROV)
    capture = await _capture(session, cid)
    # learn_alias=False: pile-only claim, no context trust, so
    # the next cue-less item from that context asks again.
    result = await batch_correct(
        session, mock_user.id, [capture.id], actor_kind="owner",
        claim_confirmation=ACK, learn_alias=False)
    assert result["friction_required"] is True
    assert result["trusted_shared_contexts"] == []
    nxt = await _clip(
        async_client, "Pay car insurance premium",
        f"Reminder: Pay car insurance premium is due {_due()}.",
        provenance=MAIL_PROV)
    nxt_capture = await _capture(session, nxt)
    assert capture_quarantined(nxt_capture)
    # Not-mine keeps it held forever from owner surfaces.
    await batch_correct(
        session, mock_user.id, [nxt_capture.id],
        actor_kind="other", subject_kind="other")
    nxt_capture = await _capture(session, nxt)
    assert nxt_capture.actor_kind == "other"
    assert capture_quarantined(nxt_capture)


@pytest.mark.asyncio
async def test_source_connection_shared_config_and_sweep(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    session.add(Extension(id="com.test.mail", version="1", config={}))
    await session.flush()
    shared_conn = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="Household mailbox",
        config={"shared_account": True,
                "account_id": "household-mailbox"})
    plain_conn = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="My mailbox", config={})
    session.add_all([shared_conn, plain_conn])
    await session.commit()
    # Cue-less via a connection marked shared: held.
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Renew dental hygienist licence",
        "text": "Reminder: Renew dental hygienist licence is due "
                f"{_due()}.",
        "source_connection_id": str(shared_conn.id)})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert capture_quarantined(capture)
    assert capture.context_hints["attribution_proposal"][
        "reason"] == "cueless_shared_context"
    # Cue-less via an unmarked connection: DH owner's (unregressed).
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Submit Physics lab report",
        "text": f"Reminder: Submit Physics lab report is due {_due()}.",
        "source_connection_id": str(plain_conn.id)})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert capture.actor_kind == "owner"
    # Sweep: pre-FO absorbed cue-less shared-context capture with
    # provenance stamped but already owner/absorbed quarantines;
    # already-surfaced work is tagged weak, never retracted.
    absorbed = Capture(
        user_id=mock_user.id, kind="note",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        intent="Pay car insurance premium",
        text_content=f"Reminder: Pay car insurance premium is due "
                     f"{_due()}.",
        context_hints={"source": "clip", "source_app": "Mail",
                       "source_provenance": MAIL_PROV},
        actor_kind="owner", subject_kind="self",
        attribution_source="clip", attribution_confidence=0.65)
    surfaced = Capture(
        user_id=mock_user.id, kind="note",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        intent="Renew passport",
        text_content=f"Reminder: Renew passport is due {_due()}.",
        context_hints={"source": "clip", "source_app": "Mail",
                       "source_provenance": MAIL_PROV},
        actor_kind="owner", subject_kind="self",
        attribution_source="clip", attribution_confidence=0.65)
    session.add_all([absorbed, surfaced])
    await session.flush()
    planned = Commitment(
        owner_user_id=mock_user.id, title="Renew passport",
        status="planned",
        data={"source_capture_id": str(surfaced.id),
              "due_date": _due(), "due_local_date": _due()})
    session.add(planned)
    await session.commit()
    result = await sweep_shared_sources(
        session, mock_user.id, owner_labels=[mock_user.username])
    assert result["quarantined"] >= 1, result
    assert result["not_retracted"] >= 1, result
    await session.refresh(absorbed)
    assert capture_quarantined(absorbed)
    assert absorbed.context_hints["attribution_proposal"][
        "reason"] == "cueless_shared_context"
    await session.refresh(surfaced)
    assert surfaced.actor_kind == "owner"
    assert surfaced.context_hints["attribution_weak"][
        "reason"] == "cueless_shared_context"
    await session.refresh(planned)
    assert planned.status == "planned"
    assert not (planned.data or {}).get("quarantined")


@pytest.mark.unit
def test_suspect_media_shared_attribution():
    """Playlist context: shared_account_suspect now caps inference."""
    from types import SimpleNamespace

    from app.services.inference_signals import facets_for_event

    event = SimpleNamespace(
        id=uuid.uuid4(), start_time=datetime(2027, 1, 9, 18, 0),
        end_time=datetime(2027, 1, 9, 18, 45),
        event_type="media.session", extension_id="sim.spotify",
        data={"playlist": "Deep House Mix", "play_count": 14,
              "shared_account_suspect": True})
    facets = facets_for_event(event)
    assert facets.shared_attribution is True
    event.data = {"playlist": "Focus Mix",
                  "shared_account_suspect": False}
    assert facets_for_event(event).shared_attribution is False
