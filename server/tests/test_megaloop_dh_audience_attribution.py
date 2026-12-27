"""DH: audience-tier held naming + attribution narrowing (D1/D2).

Owner-authenticated brief/inbox may name held items hedged
("might be yours: X, due Y -- tap to decide"); broadcast/APNs,
scoped grants/MCP and remote model packets stay count-only /
no-title. Silence ratifies nothing; hedged naming asserts no
ownership. Quarantine manufacture narrows: about-cues tag subject
not actor, cue-less items from the owner's source are the owner's
(shared-looking or unestablished), establishment is not defeated
by other-named items, and the retroactive sweep never retracts
already-surfaced obligations on a regex. Synthetic only.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.config import Extension
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.models.sources import SourceConnection
from app.services.anylife_surface import anylife_surface
from app.services.apns import build_payload
from app.services.escalation import sweep_inbox_escalations
from app.services.mcp_server import compile_context_brief
from app.services.model_layer import EvidenceItem, build_evidence_packet
from app.services.shared_device import (
    ensure_attribution_review_cards,
    held_due_signal,
    held_naming_allowed,
    source_established,
    sweep_shared_sources,
    textual_cues,
)

TITLE = "Submit Physics lab report"


def _due(days: int = 1) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


def _held(user: User, title: str = TITLE, due: date | None = None,
          **data) -> Commitment:
    due = due or (datetime.now(UTC).date() + timedelta(days=1))
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        confidence=0.55,
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "date_status": "resolved",
              "attribution_pending": True, "quarantined": True, **data})


@pytest.mark.unit
def test_about_cues_tag_subject_belonging_cues_defeat():
    for text in ("Call Maya Chen about Friday",
                 "Dentist for Maya Chen tomorrow",
                 "Maya Chen: bring the forms",
                 "Maya Chen's appointment is Tuesday",
                 "Renew Maya Chen parking permit"):
        cues = textual_cues(text, owner_labels=["regular"], external=True)
        assert cues["other"] == [], text
        assert cues["about"], text
    for text in ("Hi Maya Chen,\n\nYour form is due Friday.",
                 "Maya Chen here, renew my licence",
                 "This is Maya Chen, my shift moved",
                 "This is for Maya Chen, not for you."):
        cues = textual_cues(text, owner_labels=["regular"], external=True)
        assert cues["other"], text
    # Owner-addressed and owner-about-someone stay clean.
    cues = textual_cues("Hi regular,\n\nCall Maya Chen Friday.",
                        owner_labels=["regular"], external=True)
    assert cues["owner_named"] and cues["other"] == []
    assert held_naming_allowed("owner")
    for tier in ("broadcast", "grant", "model", None, "bogus"):
        assert not held_naming_allowed(tier)


@pytest.mark.asyncio
async def test_owner_tier_names_hedged_other_tiers_count_only(
        session: AsyncSession, mock_user: User):
    row = _held(mock_user)
    session.add(row)
    await session.commit()
    today = datetime.now(UTC).date()

    owner = await held_due_signal(
        session, mock_user.id, today=today, audience="owner")
    assert owner["count"] == 1
    assert owner["items"][0]["title"] == TITLE
    assert owner["items"][0]["hedged_line"].startswith(
        f"might be yours: {TITLE}, due ")
    assert "tap to decide" in owner["owner_message"]

    for tier in ("broadcast", "grant", "model", "bogus"):
        signal = await held_due_signal(
            session, mock_user.id, today=today, audience=tier)
        assert signal["count"] == 1, tier
        assert "items" not in signal and "owner_message" not in signal
        assert TITLE not in json.dumps(signal), tier
    # Default is the count-only tier.
    default = await held_due_signal(session, mock_user.id, today=today)
    assert TITLE not in json.dumps(default)

    # Silence ratifies nothing: naming changed no state.
    await session.refresh(row)
    assert row.status == "suggested"
    assert (row.data or {}).get("attribution_pending") is True


@pytest.mark.asyncio
async def test_grant_brief_and_anylife_owner_surface_tiers(
        session: AsyncSession, mock_user: User):
    session.add(_held(mock_user))
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_dh",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()

    # Whole-life MCP/grant brief: count only, never the title.
    brief = await compile_context_brief(session, grant, max_chars=6000)
    assert brief.get("held_due", {}).get("count") == 1, brief.get("held_due")
    assert TITLE not in json.dumps(brief)
    compact = await compile_context_brief(
        session, grant, moment="wake", max_chars=4000)
    assert TITLE not in json.dumps(compact)

    # Authenticated-owner surface: hedged naming.
    surface = await anylife_surface(session, mock_user.id)
    assert surface["held_due"]["items"][0]["title"] == TITLE
    assert "might be yours" in surface["held_due"]["owner_message"]


@pytest.mark.asyncio
async def test_push_and_apns_payload_count_only(
        session: AsyncSession, mock_user: User):
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        quiet_hours={}))
    session.add(_held(mock_user))
    await session.commit()
    now = datetime.now(UTC).replace(tzinfo=None)
    result = await sweep_inbox_escalations(session, mock_user.id, now=now)
    await session.commit()
    assert result["held_due"]["count"] == 1
    notices = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    assert notices
    for notice in notices:
        blob = json.dumps({"t": notice.title, "b": notice.body,
                           "p": notice.payload})
        assert TITLE not in blob
        assert TITLE not in json.dumps(build_payload(notice))


@pytest.mark.unit
def test_model_packet_never_carries_held_unknown():
    packet = build_evidence_packet([
        EvidenceItem(source_ref="held-1", text=TITLE,
                     subject_kind="unknown"),
        EvidenceItem(source_ref="mine-1", text="Water the plants",
                     subject_kind="self"),
    ], remote=True)
    blob = json.dumps(packet.__dict__, default=str)
    assert TITLE not in blob
    assert packet.excluded.get("unknown_lineage") == 1


async def _clip(client: AsyncClient, title: str, text: str) -> str:
    resp = await client.post("/api/v1/captures/clip", json={
        "title": title, "text": text, "source_app": "Mail"})
    assert resp.status_code == 201, resp.text
    return resp.json()["capture"]["id"]


async def _capture(session: AsyncSession, cid: str) -> Capture:
    capture = await session.get(Capture, uuid.UUID(cid))
    assert capture is not None
    await session.refresh(capture)
    return capture


@pytest.mark.asyncio
async def test_ingest_about_and_cueless_shared_stay_owner(
        async_client: AsyncClient, session: AsyncSession, mock_user: User):
    # GD supersedes DH on a shared-unknown channel: an
    # about-named consequential clip with zero provenance holds
    # (absence of provenance is not ownership, panel c36).
    # About on an asserted channel stays DH-owner (GD tests).
    about = await _clip(async_client, "Call Maya Chen",
                        f"Call Maya Chen about forms due {_due(3)}.")
    capture = await _capture(session, about)
    assert capture.actor_kind == "unknown"
    assert capture.context_hints["attribution_proposal"][
        "reason"] == "unprovenanced_external"
    assert capture.context_hints["attribution_proposal"][
        "guessed_label"] is None

    # Mailbox naming >=2 belonging actors (owner + Robin greeting):
    # Robin's item holds; the cue-less zero-provenance item now
    # holds too (GD) instead of absorbing as the owner's.
    robin = await _clip(
        async_client, "Renew licence",
        f"Hi Robin Ashford,\n\nRenew licence due {_due(3)}. "
        "This is for Robin Ashford, not for you.")
    assert (await _capture(session, robin)).actor_kind == "unknown"
    mine = await _clip(async_client, "Library card",
                       f"Hi regular,\n\nRenew library card due {_due(3)}.")
    assert (await _capture(session, mine)).actor_kind == "owner"
    cueless = await _clip(async_client, "Retreat deposit",
                          f"Reminder: pay retreat deposit due {_due(3)}.")
    capture = await _capture(session, cueless)
    assert capture.actor_kind == "unknown"
    assert capture.context_hints["attribution_proposal"][
        "reason"] == "unprovenanced_external"


@pytest.mark.asyncio
async def test_ingest_cueless_unestablished_source_stays_owner(
        async_client: AsyncClient, session: AsyncSession, mock_user: User):
    session.add(Extension(id="com.test.mail", version="1", config={}))
    await session.flush()
    connection = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="Mailbox", config={})
    session.add(connection)
    await session.commit()
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Retreat deposit",
        "text": f"Reminder: pay the retreat deposit due {_due(3)}.",
        "source_connection_id": str(connection.id)})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert (capture.actor_kind, capture.subject_kind) == ("owner", "self")
    assert "attribution_proposal" not in (capture.context_hints or {})


def _legacy(user: User, text: str, *, hints: dict | None = None) -> Capture:
    return Capture(
        user_id=user.id, kind="note",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        intent=text[:60], text_content=text,
        context_hints={"source_app": "Mail", **(hints or {})},
        actor_kind="owner", subject_kind="self",
        attribution_source=None, attribution_confidence=None)


@pytest.mark.asyncio
async def test_sweep_releases_manufactured_and_never_retracts_surfaced(
        session: AsyncSession, mock_user: User):
    # Pre-DH manufactured cue-less hold releases on sweep.
    manufactured = _legacy(
        mock_user, f"Reminder: pay retreat deposit due {_due(3)}.",
        hints={"attribution_proposal": {
            "reason": "shared_source", "guessed_label": None,
            "quarantined": True}})
    manufactured.actor_kind = "unknown"
    manufactured.subject_kind = "unknown"
    manufactured.attribution_source = "inferred"
    manufactured.attribution_confidence = 0.55
    # Legacy belonging cue, never surfaced: still quarantines.
    robin = _legacy(
        mock_user,
        f"Hi Robin Ashford,\n\nRenew licence due {_due(3)}. "
        "This is for Robin Ashford, not for you.")
    # Legacy belonging cue already surfaced as a planned
    # commitment: the sweep tags weak, never retracts.
    surfaced = _legacy(
        mock_user,
        f"Hi Robin Ashford,\n\nRenew passport due {_due(3)}.")
    session.add_all([manufactured, robin, surfaced])
    await session.flush()
    planned = Commitment(
        owner_user_id=mock_user.id, title="Renew passport",
        status="planned",
        data={"source_capture_id": str(surfaced.id),
              "due_date": _due(3), "due_local_date": _due(3)})
    session.add(planned)
    await session.commit()

    result = await sweep_shared_sources(
        session, mock_user.id, owner_labels=["regular"])
    assert result["released"] == 1, result
    assert result["not_retracted"] == 1, result
    for capture, actor in ((manufactured, "owner"), (robin, "unknown"),
                           (surfaced, "owner")):
        await session.refresh(capture)
        assert capture.actor_kind == actor, capture.text_content
    await session.refresh(planned)
    assert planned.status == "planned"
    assert not (planned.data or {}).get("quarantined")
    assert surfaced.context_hints["attribution_weak"]["reason"] == \
        "belonging_cue_after_surfacing"


@pytest.mark.unit
def test_establishment_not_defeated_by_other_named():
    def cap(text: str, actor: str = "owner") -> Capture:
        return Capture(
            user_id=uuid.uuid4(), kind="note",
            captured_at=datetime.now(UTC).replace(tzinfo=None),
            text_content=text, context_hints={"source_app": "Mail"},
            actor_kind=actor, subject_kind="self",
            attribution_source="clip", attribution_confidence=0.65)

    owner = [cap(f"Hi regular,\n\nItem {n} due Friday.") for n in range(3)]
    about = [cap("Call Maya Chen Friday"), cap("Dentist for Maya Chen")]
    robin = cap("Hi Robin Ashford,\n\nRenew licence.", actor="unknown")
    key = "app:mail"
    # About-names never defeat; one belonging-other does not either.
    assert source_established(owner + about, key, owner_labels=["regular"])
    assert source_established(
        owner + about + [robin], key, owner_labels=["regular"])
    # A genuinely shared source (comparable evidence) never establishes.
    robins = [cap(f"Hi Robin Ashford,\n\nItem {n}.", actor="unknown")
              for n in range(3)]
    assert not source_established(
        owner + robins, key, owner_labels=["regular"])


@pytest.mark.asyncio
async def test_inbox_card_names_hedged_silence_ratifies_nothing(
        async_client: AsyncClient, session: AsyncSession, mock_user: User):
    robin = await _clip(
        async_client, TITLE,
        f"Hi Robin Ashford,\n\nReminder: {TITLE} is due {_due(1)}. "
        "This is for Robin Ashford, not for you.")
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    card = cards[0]
    # ER: title leads held/addressed-to; summary is evidence,
    # never a "might be yours" hedge about another person's pile.
    assert TITLE not in card.title
    assert f"addressed to Robin Ashford: {TITLE}" in card.summary
    assert "might be yours" not in card.summary
    assert card.payload["owner_held_items"][0]["title"] == TITLE
    assert card.payload["audience"] == "owner"

    # Ignoring the card (re-ensuring, time passing) decides
    # nothing: capture stays unknown, obligation stays held.
    again = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(again) == 1 and again[0].id == card.id
    capture = await _capture(session, robin)
    assert capture.actor_kind == "unknown"
    held = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert held and all(
        (c.data or {}).get("attribution_pending") for c in held)
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    assert len(pending) == 1
