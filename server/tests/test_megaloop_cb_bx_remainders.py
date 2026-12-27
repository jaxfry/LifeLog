"""CB: BX remainders -- scheduled sweep, pre-BX backfill/retag,
owner real-name aliases, cue-less items before shared detection.

Held items are never briefed/pushed; batched correction restores.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.config import Extension
from app.models.files import Commitment
from app.models.intelligence import MemoryReading
from app.models.sources import SourceConnection
from app.services.commitments import ensure_due_reminder
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    register_shared_source_sweep,
    run_scheduled_sweep,
)


def _due(days: int = 3) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


async def _clip(client: AsyncClient, title: str, text: str,
                app: str = "Mail") -> str:
    resp = await client.post("/api/v1/captures/clip", json={
        "title": title, "text": text, "source_app": app})
    assert resp.status_code == 201, resp.text
    return resp.json()["capture"]["id"]


async def _capture(session: AsyncSession, cid: str) -> Capture:
    capture = await session.get(Capture, uuid.UUID(cid))
    assert capture is not None
    await session.refresh(capture)
    return capture


async def _brief_text(session: AsyncSession, user: User) -> str:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_cb",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(session, grant)
    return str(brief.get("open_commitments")) + str(
        brief.get("unaccepted_due"))


@pytest.mark.unit
def test_sweep_scheduled_conservative_by_default():
    assert settings.SHARED_SOURCE_SWEEP_ENABLED is True
    assert settings.SHARED_SOURCE_SWEEP_INTERVAL_MINUTES == 30
    calls = []

    class FakeScheduler:
        def add_job(self, fn, trigger, **kwargs):
            calls.append((fn, trigger, kwargs))

    assert register_shared_source_sweep(
        FakeScheduler(), enabled=True, interval_minutes=30,
        runner=lambda: None) is True
    _, trigger, kwargs = calls[0]
    assert trigger == "interval" and kwargs["minutes"] == 30
    assert kwargs["id"] == "shared_source_sweep"
    assert kwargs["max_instances"] == 1 and kwargs["coalesce"] is True
    assert kwargs["next_run_time"] > datetime.now(UTC)
    # Disabled means no job at all; too-fast intervals clamp.
    assert register_shared_source_sweep(
        FakeScheduler(), enabled=False, runner=lambda: None) is False
    assert len(calls) == 1
    register_shared_source_sweep(
        FakeScheduler(), enabled=True, interval_minutes=1,
        runner=lambda: None)
    assert calls[1][2]["minutes"] == 5


@pytest.mark.asyncio
async def test_cueless_unestablished_source_held_then_released(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    # Cue-less mail auto-ingested from a source not yet established
    # as the owner's: held provisional, tracked, never briefed/pushed.
    session.add(Extension(id="com.test.mail", version="1", config={}))
    await session.flush()
    connection = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="Mailbox", config={})
    session.add(connection)
    await session.commit()

    async def mail(title: str, text: str) -> str:
        resp = await async_client.post("/api/v1/captures/notes", json={
            "intent": title, "text": text,
            "source_connection_id": str(connection.id)})
        assert resp.status_code == 201, resp.text
        return resp.json()["capture"]["id"]

    cid = await mail(
        "Retreat deposit",
        f"Reminder: pay the retreat deposit due {_due()}.")
    capture = await _capture(session, cid)
    assert (capture.actor_kind, capture.subject_kind) == (
        "unknown", "unknown")
    assert capture.context_hints["attribution_proposal"]["reason"] == \
        "unestablished_source"
    held = list((await session.execute(select(Commitment))).scalars())
    assert len(held) == 1 and held[0].status == "suggested"
    assert await ensure_due_reminder(session, held[0]) is None
    assert "Retreat deposit" not in await _brief_text(session, mock_user)

    # Owner-named mail establishes the source; the sweep releases the
    # provisional hold automatically (not permanent) and restores it.
    for n in range(3):
        await mail(f"Library card {n}",
                   f"Hi regular,\n\nRenew library card {n} due {_due()}.")
    result = (await async_client.post(
        "/api/v1/anylife/attribution/shared-sources", json={})).json()
    assert result["released"] == 1
    capture = await _capture(session, cid)
    assert (capture.actor_kind, capture.subject_kind) == ("owner", "self")
    assert "attribution_proposal" not in (capture.context_hints or {})
    await session.refresh(held[0])
    assert held[0].status == "planned"
    assert not (held[0].data or {}).get("attribution_pending")
    assert "Retreat deposit" in await _brief_text(session, mock_user)


@pytest.mark.asyncio
async def test_detection_cue_sweeps_earlier_cueless_immediately(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    for n in range(3):
        await _clip(async_client, f"Library card {n}",
                    f"Hi regular,\n\nRenew library card {n} due {_due()}.")
    # Established source: cue-less item passes as the owner's...
    cueless = await _clip(
        async_client, "Yoga retreat deposit",
        f"Reminder: pay the yoga retreat deposit due {_due()}.")
    assert (await _capture(session, cueless)).actor_kind == "owner"
    # ...until a Robin cue reveals the mailbox is shared: the earlier
    # cue-less item quarantines in the same request, not at the next
    # scheduled sweep, and neither is briefed.
    robin = await _clip(
        async_client, "Renew Robin Ashford licence",
        f"Hi Robin Ashford,\n\nReminder: renew licence due {_due()}. "
        "This is for Robin Ashford, not for you.")
    assert (await _capture(session, robin)).actor_kind == "unknown"
    capture = await _capture(session, cueless)
    assert capture.actor_kind == "unknown"
    assert capture.context_hints["attribution_proposal"]["reason"] == \
        "shared_source"
    brief = await _brief_text(session, mock_user)
    assert "Yoga retreat deposit" not in brief
    assert "Robin Ashford" not in brief
    # Batched correction to the owner restores the cue-less item.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [cueless], "actor_kind": "owner"})).json()
    assert fixed["corrected"] == 1
    assert (await _capture(session, cueless)).actor_kind == "owner"
    assert "Yoga retreat deposit" in await _brief_text(session, mock_user)


@pytest.mark.asyncio
async def test_owner_real_name_alias_learned_released_removable(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    # Username "regular", mail greets the real name: quarantine holds.
    ids = [await _clip(
        async_client, f"Renew passport {n}",
        f"Hi Jaxon,\n\nReminder: renew passport {n} due {_due()}.")
        for n in range(2)]
    for cid in ids:
        assert (await _capture(session, cid)).actor_kind == "unknown"
    # One correction learns the alias and releases the whole pile.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [ids[0]], "actor_kind": "owner"})).json()
    assert fixed["corrected"] == 2
    assert fixed["owner_labels_learned"] == ["Jaxon"]
    for cid in ids:
        assert (await _capture(session, cid)).actor_kind == "owner"
    labels = (await async_client.get(
        "/api/v1/anylife/attribution/owner-labels")).json()
    assert labels["owner_labels"] == ["regular", "Jaxon"]
    # Future mail greeting the real name is the owner's, unheld.
    third = await _clip(
        async_client, "Renew passport 3",
        f"Hi Jaxon,\n\nReminder: renew passport 3 due {_due()}.")
    assert (await _capture(session, third)).actor_kind == "owner"
    # Removing the alias is not retroactive (explicit rows stand) but
    # future greetings quarantine again: correctable, not permanent.
    removed = (await async_client.post(
        "/api/v1/anylife/attribution/owner-labels",
        json={"label": "Jaxon", "remove": True})).json()
    assert removed["changed"] is True
    assert removed["owner_labels"] == ["regular"]
    assert (await _capture(session, third)).actor_kind == "owner"
    fourth = await _clip(
        async_client, "Renew passport 4",
        f"Hi Jaxon,\n\nReminder: renew passport 4 due {_due()}.")
    assert (await _capture(session, fourth)).actor_kind == "unknown"
    # Directly re-adding releases the quarantined pile in one decision.
    added = (await async_client.post(
        "/api/v1/anylife/attribution/owner-labels",
        json={"label": "Jaxon"})).json()
    assert added["released"] == 1
    assert (await _capture(session, fourth)).actor_kind == "owner"


def _claim(owner_id: uuid.UUID, capture_id: uuid.UUID, **kw) -> MemoryClaim:
    return MemoryClaim(
        owner_user_id=owner_id, kind="attribute", predicate="licence_due",
        value={"text": "2027-01-15"}, modality="asserted",
        reconciliation_status="pending", extractor="test",
        extraction_version=1, ontology_version="1",
        derivation_key=uuid.uuid4().hex, subject_kind="self",
        canonical_target_type="capture", canonical_target_id=capture_id,
        data={}, **kw)


@pytest.mark.asyncio
async def test_pre_bx_backfill_retags_claims_explicit_stands(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    legacy = Capture(
        user_id=mock_user.id, kind="note", captured_at=now,
        intent="Renew Robin Ashford licence",
        text_content=(f"Hi Robin Ashford,\n\nReminder: renew licence "
                      f"due {_due()}. This is for Robin Ashford."),
        context_hints={"source": "clip", "source_app": "Mail"},
        actor_kind="owner", subject_kind="self",
        attribution_source="default", attribution_confidence=None)
    confirmed = Capture(
        user_id=mock_user.id, kind="note", captured_at=now,
        intent="Renew Robin Ashford licence (confirmed mine)",
        text_content=f"Hi Robin Ashford,\n\nRenew licence due {_due()}.",
        context_hints={"source": "clip", "source_app": "Mail"},
        actor_kind="owner", subject_kind="self",
        attribution_source="explicit", attribution_confidence=1.0)
    session.add_all([legacy, confirmed])
    await session.flush()
    claim = _claim(mock_user.id, legacy.id)
    confirmed_claim = _claim(mock_user.id, legacy.id)
    confirmed_claim.data = {"user_confirmed": True}
    reading = MemoryReading(
        owner_user_id=mock_user.id, source_type="capture",
        source_id=legacy.id, capture_id=legacy.id, reader="test",
        reader_version="1", summary="robin licence",
        derivation_key=uuid.uuid4().hex, subject_kind="self")
    session.add_all([claim, confirmed_claim, reading])
    await session.commit()

    result = (await async_client.post(
        "/api/v1/anylife/attribution/shared-sources", json={})).json()
    assert result["backfilled"] >= 1
    await session.refresh(legacy)
    await session.refresh(confirmed)
    assert legacy.actor_kind == "unknown"
    assert legacy.context_hints["attribution_proposal"]["reason"] in {
        "pre_bx_backfill", "shared_source"}
    # Explicit owner confirmation is never overridden by backfill.
    assert (confirmed.actor_kind, confirmed.attribution_source) == (
        "owner", "explicit")
    for row in (claim, confirmed_claim, reading):
        await session.refresh(row)
    # Already-read derived rows stop reading as owner-self...
    assert claim.subject_kind == "unknown"
    assert reading.subject_kind == "unknown"
    # ...unless the owner explicitly confirmed that row itself.
    assert confirmed_claim.subject_kind == "self"
    held = [c for c in (await session.execute(select(Commitment))).scalars()
            if (c.data or {}).get("attribution_pending")]
    assert held and all(c.status == "suggested" for c in held)
    assert "Robin Ashford" not in await _brief_text(session, mock_user)

    # Batched correction restores capture, derived tags, obligation.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [str(legacy.id)], "actor_kind": "owner"})).json()
    assert fixed["corrected"] >= 1
    for row in (legacy, claim, reading):
        await session.refresh(row)
    assert legacy.actor_kind == "owner"
    assert claim.subject_kind == "self"
    assert reading.subject_kind == "self"


@pytest.mark.asyncio
async def test_scheduled_sweep_runner_idempotent(
    session: AsyncSession, mock_user: User,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    legacy = Capture(
        user_id=mock_user.id, kind="note", captured_at=now,
        intent="Pay Robin Ashford insurance",
        text_content=(f"Hi Robin Ashford,\n\nReminder: pay insurance "
                      f"due {_due()}. This is for Robin Ashford."),
        context_hints={"source": "clip", "source_app": "Mail"},
        actor_kind="owner", subject_kind="self",
        attribution_source=None, attribution_confidence=None)
    session.add(legacy)
    await session.commit()
    first = await run_scheduled_sweep(session)
    assert first["errors"] == 0 and first["quarantined"] == 1
    await session.refresh(legacy)
    assert legacy.actor_kind == "unknown"
    second = await run_scheduled_sweep(session)
    assert second["quarantined"] == 0 and second["errors"] == 0
