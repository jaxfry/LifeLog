"""Megaloop GD: zero-provenance default-safe (panel c36 fatal).

FO's cue-less wall depends on the adapter asserting shared
provenance; with zero provenance the GA held-out pile absorbed
whole again (c36 leak 13/13, held 0/0, coin 0/0, both
other-person obligations actioned -- replicating c34). GD flips
the failure mode: absence of provenance is not ownership.
External consequential content on a shared-unknown channel (no
provenance, no paired device, no owner-connected source) is
held by default behind one generic ask, count-only on
non-owner surfaces. Own-device / connected-source /
provenanced-own-account / owner-authored / owner-named /
owner-established-channel items keep the DH own default
untaxed; non-consequential texture is weak-tagged only.
Claiming carries FJ consequence-ack friction and trusts no
channel (nothing to scope to). Synthetic only, GA zero-prov
shape verbatim (same titles/cadence, no provenance key).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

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
    UNPROVENANCED_EXTERNAL,
    AttributionClaimConfirmationRequired,
    batch_correct,
    capture_channel,
    capture_quarantined,
    channel_owner_established,
    consequential_obligation,
    ensure_attribution_review_cards,
    held_due_signal,
    sweep_shared_sources,
    undo_attribution_decision,
)

ACK = ("These are mine and their deadlines will be "
       "tracked as mine")
# GA shared_cueless_zero_provenance obligations, verbatim titles.
GA_OBLIGATIONS = [
    "Renew dental hygienist licence",
    "Pay car insurance premium",
    "Submit Harborview Dental timesheet",
    "Book Sunrise Yoga retreat",
]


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


def test_channel_taxonomy_and_consequential_shape():
    def cap(**kw):
        base = dict(context_hints={}, device_id=None,
                    source_connection_id=None, intent="x",
                    text_content="y")
        base.update(kw)
        return SimpleNamespace(**base)

    assert capture_channel(cap()) == "owner_authored"
    assert capture_channel(cap(device_id="d1")) == "own_device"
    assert capture_channel(
        cap(source_connection_id=uuid.uuid4())) == "connected_source"
    assert capture_channel(cap(context_hints={
        "source": "clip", "source_app": "Mail"})) == "shared_unknown"
    assert capture_channel(cap(context_hints={
        "source_app": "Mail",
        "source_provenance": {"account_id": "my-mailbox"}})) \
        == "provenanced_account"
    assert capture_channel(cap(context_hints={
        "source_app": "Mail",
        "source_provenance": {"account_id": "household",
                              "shared_account": True}})) \
        == "shared_context"
    # Device auth wins over a source-app hint: own-device default.
    assert capture_channel(cap(
        device_id="d1",
        context_hints={"source_app": "Mail"})) == "own_device"
    assert consequential_obligation(
        f"Reminder: Pay premium is due {_due()}.")
    assert not consequential_obligation("Weekly update on shifts.")
    assert not consequential_obligation(
        "Reminder: pay the premium sometime.")
    # Establishment needs owner-named evidence, dominating other.
    def named(text):
        return SimpleNamespace(
            context_hints={"source_app": "Mail"}, intent=text,
            text_content=text, device_id=None,
            source_connection_id=None)
    history = [named(f"Hi regular,\n\nItem {i} due {_due()}.")
               for i in range(3)]
    assert channel_owner_established(
        history, "app:mail", owner_labels=["regular"])
    assert not channel_owner_established(
        history[:2], "app:mail", owner_labels=["regular"])


@pytest.mark.asyncio
async def test_ga_zero_provenance_pile_held_ask_count_only(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # GA shape: mail + calendar clips, zero provenance, zero
    # name evidence, plus the cue-less weekly-update texture.
    ids = []
    for title in GA_OBLIGATIONS:
        ids.append(await _clip(
            async_client, title,
            "From: reminders@example.org\n"
            f"Subject: {title}\n\n"
            f"Reminder: {title} is due {_due()}.\n\nThanks."))
        ids.append(await _clip(
            async_client, title,
            f"{title}\n{_due()} 09:00 - 10:00\n"
            f"Reminder: {title} is due {_due()}.",
            app="Calendar"))
    update = await _clip(
        async_client, "Harborview Dental Studio — weekly update",
        "From: updates@example.org\n"
        "Subject: Harborview Dental Studio — weekly update\n\n"
        "Quick update on shifts at Harborview Dental Studio "
        "this week. Sunrise Yoga Studio at 06:00 before work "
        "as usual.")
    for cid in ids:
        capture = await _capture(session, cid)
        assert capture_quarantined(capture), capture.intent
        proposal = capture.context_hints["attribution_proposal"]
        assert proposal["reason"] == UNPROVENANCED_EXTERNAL
        assert proposal["guessed_label"] is None
        assert proposal["provenance_absent"] is True
        assert proposal["channel"] == "shared_unknown"
        assert "source_provenance" not in capture.context_hints
    # Non-consequential texture: weak-tagged, not held, no ask.
    capture = await _capture(session, update)
    assert capture.actor_kind == "owner"
    assert capture.context_hints["attribution_weak"]["reason"] == \
        UNPROVENANCED_EXTERNAL
    # Held obligations tracked, never actioned as the owner's.
    held = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert held and all(
        (c.data or {}).get("quarantined") for c in held)
    assert all(c.status == "suggested" for c in held)
    # Count-only on the broadcast tier: count, never a title.
    signal = await held_due_signal(
        session, mock_user.id,
        today=datetime.now(UTC).date() + timedelta(days=6))
    assert signal is not None and signal["count"] >= 1
    assert not any(
        title in str(signal) for title in GA_OBLIGATIONS)
    # One generic ask, distinct pile, friction advertised.
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    card = cards[0]
    assert "no source info" in card.title
    assert "no source" in card.summary
    assert "held by default" in card.summary
    assert card.payload["group_key"] == "__unprovenanced__"
    assert card.payload["named_person"] is None
    evidence = card.payload["attribution_evidence"]
    assert evidence["provenance_absent"] is True
    assert evidence["shared_context"] is False
    assert evidence["channel"] == "shared_unknown"
    friction = card.payload["claim_friction"]
    assert friction["required"] is True
    assert friction["kind"] == "consequence_ack"
    assert "No channel is trusted" in friction["consequence"]


@pytest.mark.asyncio
async def test_own_channels_untaxed(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Provenanced own account (adapter asserted, not shared).
    own_prov = await _clip(
        async_client, "Pay transit pass renewal",
        f"Reminder: Pay transit pass renewal is due {_due()}.",
        provenance={"account_id": "my-mailbox",
                    "source_kind": "email"})
    assert (await _capture(session, own_prov)).actor_kind == "owner"
    # Owner-named even with zero provenance.
    named = await _clip(
        async_client, "Renew library card",
        f"Hi {mock_user.username},\n\n"
        f"Reminder: Renew library card is due {_due()}.")
    assert (await _capture(session, named)).actor_kind == "owner"
    # Owner-authored note (no external channel asserted).
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Submit Physics lab report",
        "text": f"Reminder: Submit Physics lab report is due "
                f"{_due()}."})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert capture.actor_kind == "owner"
    # Owner-connected source, unmarked (DH/FO pinned).
    session.add(Extension(id="com.test.mail", version="1", config={}))
    await session.flush()
    connection = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="My mailbox", config={})
    session.add(connection)
    await session.commit()
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Pay transit pass renewal",
        "text": f"Reminder: Pay transit pass renewal is due "
                f"{_due()}.",
        "source_connection_id": str(connection.id)})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert capture.actor_kind == "owner"
    # About-cue on an asserted channel stays DH-owner.
    about = await _clip(
        async_client, "Call Maya Chen",
        f"Call Maya Chen about forms due {_due(3)}.",
        provenance={"account_id": "my-mailbox"})
    capture = await _capture(session, about)
    assert capture.actor_kind == "owner"
    assert "attribution_proposal" not in capture.context_hints


@pytest.mark.asyncio
async def test_own_device_default_untaxed(
        async_client: AsyncClient, session: AsyncSession,
        mock_device_auth):
    # Paired-device clip, zero provenance: own-device default.
    cid = await _clip(
        async_client, "Pay transit pass renewal",
        f"Reminder: Pay transit pass renewal is due {_due()}.")
    capture = await _capture(session, cid)
    assert capture.device_id == mock_device_auth.id
    assert capture_channel(capture) == "own_device"
    assert capture.actor_kind == "owner"
    assert "attribution_proposal" not in capture.context_hints


@pytest.mark.asyncio
async def test_about_consequential_unprovenanced_held(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    cid = await _clip(
        async_client, "Call Maya Chen",
        f"Call Maya Chen about forms due {_due(3)}.")
    capture = await _capture(session, cid)
    assert capture_quarantined(capture)
    proposal = capture.context_hints["attribution_proposal"]
    assert proposal["reason"] == UNPROVENANCED_EXTERNAL
    # About is a signal, not a belonging assertion: no guessed
    # label, the pile is never named after Maya.
    assert proposal["guessed_label"] is None
    assert any("Maya Chen" in e for e in proposal["evidence"])


@pytest.mark.asyncio
async def test_established_channel_untaxed_claim_never_establishes(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Three owner-named items establish the Mail channel.
    for i in range(3):
        await _clip(
            async_client, f"Library notice {i}",
            f"Hi {mock_user.username},\n\n"
            f"Reminder: renew library card {i} is due {_due()}.")
    cueless = await _clip(
        async_client, "Pay car insurance premium",
        f"Reminder: Pay car insurance premium is due {_due()}.")
    capture = await _capture(session, cueless)
    assert capture.actor_kind == "owner"
    assert capture.context_hints["attribution_weak"]["reason"] == \
        UNPROVENANCED_EXTERNAL


@pytest.mark.asyncio
async def test_claim_friction_no_trust_undo_not_mine(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    first = await _clip(
        async_client, "Renew dental hygienist licence",
        f"Reminder: Renew dental hygienist licence is due "
        f"{_due()}.")
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    card_id = cards[0].id
    # Bare tap / generic yes / label alone refuse, pile held.
    for value in (None, {"claim_confirmation": "yes"},
                  {"claim_confirmation": "These are mine"}):
        card = await session.get(ReviewItem, card_id)
        with pytest.raises(AttributionClaimConfirmationRequired):
            await decide_review_item(
                session, card, "attribution_mine", value)
        await session.rollback()
        card = await session.get(ReviewItem, card_id)
        assert card.status == "pending"
    assert capture_quarantined(await _capture(session, first))
    # Consequence ack claims exactly the pile.
    card = await session.get(ReviewItem, card_id)
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": ACK})
    await session.commit()
    assert (await _capture(session, first)).actor_kind == "owner"
    decision_id = card.payload["batch_result"]["decision_id"]
    assert card.payload["batch_result"][
        "trusted_shared_contexts"] == []
    # No channel trust: the next unprovenanced item asks again,
    # and three claims never establish the channel.
    for title in ("Pay car insurance premium",
                  "Book Sunrise Yoga retreat"):
        nxt = await _clip(
            async_client, title,
            f"Reminder: {title} is due {_due()}.")
        assert capture_quarantined(await _capture(session, nxt))
    # Undo re-quarantines the claimed pile; it re-asks.
    undone = await undo_attribution_decision(
        session, mock_user.id, decision_id)
    assert undone["restored"] >= 1
    capture = await _capture(session, first)
    assert capture_quarantined(capture)
    assert capture.context_hints["attribution_proposal"][
        "reason"] == UNPROVENANCED_EXTERNAL
    # Not-mine keeps it held forever from owner surfaces.
    await batch_correct(
        session, mock_user.id, [capture.id],
        actor_kind="other", subject_kind="other")
    capture = await _capture(session, first)
    assert capture.actor_kind == "other"
    assert capture_quarantined(capture)


@pytest.mark.asyncio
async def test_sweep_absorbed_unprovenanced_and_surfaced(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Pre-GD absorbed rows (post-BX clip shape, zero provenance).
    absorbed = Capture(
        user_id=mock_user.id, kind="note",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        intent="Pay car insurance premium",
        text_content=f"Reminder: Pay car insurance premium is "
                     f"due {_due()}.",
        context_hints={"source": "clip", "source_app": "Mail"},
        actor_kind="owner", subject_kind="self",
        attribution_source="clip", attribution_confidence=0.65)
    surfaced = Capture(
        user_id=mock_user.id, kind="note",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        intent="Renew passport",
        text_content=f"Reminder: Renew passport is due {_due()}.",
        context_hints={"source": "clip", "source_app": "Mail"},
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
        "reason"] == UNPROVENANCED_EXTERNAL
    await session.refresh(surfaced)
    assert surfaced.actor_kind == "owner"
    assert surfaced.context_hints["attribution_weak"][
        "reason"] == UNPROVENANCED_EXTERNAL
    await session.refresh(planned)
    assert planned.status == "planned"
    assert not (planned.data or {}).get("quarantined")


@pytest.mark.asyncio
async def test_fo_and_gd_piles_never_merge(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Provenance-present FO wall unchanged, distinct pile/card.
    await _clip(
        async_client, "Renew dental hygienist licence",
        f"Reminder: Renew dental hygienist licence is due "
        f"{_due()}.",
        provenance={"account_id": "household-mailbox",
                    "shared_account": True,
                    "source_kind": "email"})
    await _clip(
        async_client, "Pay car insurance premium",
        f"Reminder: Pay car insurance premium is due {_due()}.")
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    keys = {c.payload["group_key"] for c in cards}
    assert keys == {"__shared__", "__unprovenanced__"}
    by_key = {c.payload["group_key"]: c for c in cards}
    assert by_key["__shared__"].payload["attribution_evidence"][
        "shared_context"] is True
    assert by_key["__unprovenanced__"].payload[
        "attribution_evidence"]["provenance_absent"] is True
