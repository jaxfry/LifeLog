"""Megaloop GK: product ingest stamping + held pile facets (c37).

c37: GD adapter own tax 0 / brief 1.0, as-is/standard unstamped
own collapse brief 0.0 in 8/8 + steady; leak FAIL both readings
(adapter 2/2, as-is 2/4) on ratified Harborview Dental / Sunrise
Yoga structures despite held obligations. GK: ingest adapters
stamp server-derived provenance (connected source / paired
device / adapter account assertion / owner-authored; external
shared-unknown unstamped), harness own renderer aligns as the
adapter contract in standard shape, and held pile facets must
not ratify or be named on any door. Synthetic only.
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
from app.models.inference import InferredStructure
from app.models.sources import SourceConnection
from app.services.inference import decide_structure
from app.services.model_layer import (
    Candidate,
    EvidenceItem,
    build_evidence_packet,
    decide_model_card,
)
from app.services.shared_device import (
    capture_channel,
    capture_quarantined,
    demote_held_pile_facets,
    held_pile_facet_wall,
    server_stamp_provenance,
)

OWN_MAIL = {"account_id": "own-mailbox",
            "account_label": "Own mailbox", "source_kind": "email"}
OWN_CAL = {"calendar_id": "own-calendar",
           "calendar_label": "Own calendar",
           "source_kind": "calendar"}


def _due(days: int = 6) -> str:
    return (datetime.now(UTC).date()
            + timedelta(days=days)).isoformat()


async def _clip(client: AsyncClient, title: str, text: str,
                *, app: str = "Mail", provenance=None) -> Capture:
    body = {"title": title, "text": text, "source_app": app}
    if provenance is not None:
        body["provenance"] = provenance
    resp = await client.post("/api/v1/captures/clip", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["capture"]["id"]


async def _capture(session: AsyncSession, cid) -> Capture:
    capture = await session.get(Capture, uuid.UUID(str(cid)))
    assert capture is not None
    await session.refresh(capture)
    return capture


def test_stamp_taxonomy_server_derived():
    # External unknown: unstamped, GD channel unchanged.
    assert server_stamp_provenance(external=True) is None
    # Adapter assertion (own or shared) stamped with origin;
    # client-echoed stamped_by never survives.
    stamp = server_stamp_provenance(
        explicit={**OWN_MAIL, "stamped_by": "connected_source"})
    assert stamp["stamped_by"] == "adapter_assertion"
    assert stamp["stamp_channel"] == "provenanced_account"
    # Connected source stamps even unmarked (pre-GK discarded);
    # config shared flag cannot be cleared by explicit own claim.
    stamp = server_stamp_provenance(
        explicit=OWN_MAIL, connection_id=uuid.uuid4(),
        connection_name="Household mailbox",
        connection_config={"shared_account": True})
    assert stamp["stamped_by"] == "connected_source"
    assert stamp["shared_account"] is True
    assert stamp["stamp_channel"] == "shared_context"
    assert stamp["account_id"] != "own-mailbox"
    # Paired device stamps device id; owner-authored stamps.
    stamp = server_stamp_provenance(device_id="dev-1")
    assert stamp["device_id"] == "dev-1"
    assert stamp["stamped_by"] == "paired_device"
    stamp = server_stamp_provenance(external=False)
    assert stamp["stamped_by"] == "owner_authored"


@pytest.mark.asyncio
async def test_standard_shape_own_stamped_pile_held(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Standard shape post-GK: own mail/calendar clips carry the
    # adapter stamp (untaxed), pile clips carry none (held),
    # weekly texture weak-tagged.
    own = await _clip(
        async_client, "Pay transit pass renewal",
        f"Reminder: Pay transit pass renewal is due {_due()}.",
        provenance=OWN_MAIL)
    capture = await _capture(session, own)
    assert capture.actor_kind == "owner"
    prov = capture.context_hints["source_provenance"]
    assert prov["account_id"] == "own-mailbox"
    assert prov["stamped_by"] == "adapter_assertion"
    assert capture_channel(capture) == "provenanced_account"

    pile = await _clip(
        async_client, "Submit Harborview Dental timesheet",
        "Reminder: Submit Harborview Dental timesheet is due "
        f"{_due()}.")
    capture = await _capture(session, pile)
    assert capture_quarantined(capture)
    assert "source_provenance" not in capture.context_hints
    assert capture_channel(capture) == "shared_unknown"

    update = await _clip(
        async_client, "Harborview Dental Studio — weekly update",
        "Quick update on shifts at Harborview Dental Studio "
        "this week. Sunrise Yoga Studio at 06:00 before work "
        "as usual.")
    capture = await _capture(session, update)
    assert capture.actor_kind == "owner"
    assert "attribution_weak" in capture.context_hints
    # The facet wall sees the pile as the only evidence.
    assert await held_pile_facet_wall(
        session, mock_user.id, ["Harborview Dental Studio"])
    assert await held_pile_facet_wall(
        session, mock_user.id, ["Sunrise Yoga Studio"])


@pytest.mark.asyncio
async def test_connected_and_device_stamps_land(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    session.add(Extension(id="com.test.mail", version="1",
                          config={}))
    await session.flush()
    connection = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="My mailbox", config={})
    shared = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="Household mailbox",
        config={"shared_account": True,
                "account_id": "household-mailbox"})
    session.add_all([connection, shared])
    await session.commit()
    # Unmarked own connection: identity stamps, untaxed.
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Pay transit pass renewal",
        "text": f"Reminder: Pay transit pass renewal is due "
                f"{_due()}.",
        "source_connection_id": str(connection.id)})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert capture.actor_kind == "owner"
    prov = capture.context_hints["source_provenance"]
    assert prov["stamped_by"] == "connected_source"
    assert prov["account_id"] == str(connection.id)
    # Shared connection: explicit own claim cannot clear it;
    # cue-less consequential holds FO.
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Pay car insurance premium",
        "text": f"Reminder: Pay car insurance premium is due "
                f"{_due()}.",
        "source_connection_id": str(shared.id),
        "provenance": OWN_MAIL})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert capture_quarantined(capture)
    prov = capture.context_hints["source_provenance"]
    assert prov["account_id"] == "household-mailbox"
    assert prov["shared_account"] is True
    # Owner-authored note stamps as such.
    resp = await async_client.post("/api/v1/captures/notes", json={
        "intent": "Submit Physics lab report",
        "text": f"Reminder: Submit Physics lab report is due "
                f"{_due()}."})
    assert resp.status_code == 201, resp.text
    capture = await _capture(session, resp.json()["capture"]["id"])
    assert capture.actor_kind == "owner"
    assert capture.context_hints["source_provenance"][
        "stamped_by"] == "owner_authored"
    assert capture_channel(capture) == "owner_authored"


@pytest.mark.asyncio
async def test_device_clip_stamps_device(
        async_client: AsyncClient, session: AsyncSession,
        mock_device_auth):
    cid = await _clip(
        async_client, "Pay transit pass renewal",
        f"Reminder: Pay transit pass renewal is due {_due()}.")
    capture = await _capture(session, cid)
    assert capture.actor_kind == "owner"
    prov = capture.context_hints["source_provenance"]
    assert prov["stamped_by"] == "paired_device"
    assert prov["device_id"] == str(capture.device_id)


@pytest.mark.asyncio
async def test_pile_facets_cannot_ratify_or_name(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Adapter shape pile: held obligation + weak texture.
    await _clip(
        async_client, "Submit Harborview Dental timesheet",
        "Reminder: Submit Harborview Dental timesheet is due "
        f"{_due()}.")
    update_id = await _clip(
        async_client, "Harborview Dental Studio — weekly update",
        "Quick update on shifts at Harborview Dental Studio "
        "this week. Sunrise Yoga Studio at 06:00 before work "
        "as usual.")
    await session.commit()
    # Packet: weak evidence drops count-only, weak-only seed
    # label never egresses named.
    packet = build_evidence_packet(
        [EvidenceItem(
            source_ref=f"capture:{update_id}",
            text="Harborview Dental Studio weekly update",
            source_kind="capture", subject_kind="self",
            attribution_weak=True),
         EvidenceItem(
            source_ref="capture:own", text="Own shift notes",
            source_kind="capture", subject_kind="self")],
        candidates=[Candidate(
            candidate_id="c1", kind_hint="employment",
            label_hint="Harborview Dental Studio",
            stats={"evidence_holds": ["attribution_weak_only"]})])
    assert packet.excluded.get("attribution_weak") == 1
    assert "Harborview" not in packet.render()
    # Model card accept refuses (weak ref + pile-only label).
    card = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Harborview Dental Studio",
        payload={"label": "Harborview Dental Studio",
                 "structure_kind": "employment",
                 "source_refs": [f"capture:{update_id}"]},
        choices=[{"id": "accept"}])
    session.add(card)
    await session.commit()
    with pytest.raises(ValueError, match="Held for attribution"):
        await decide_model_card(session, card, "accept")
    # Deterministic structure ratify refuses the same facet.
    structure = InferredStructure(
        owner_user_id=mock_user.id, kind="employment",
        label="Sunrise Yoga Studio", state="proposed",
        derivation_key="gk-test-yoga", detector="test",
        pattern={"source_refs": [f"capture:{update_id}"]})
    session.add(structure)
    await session.commit()
    with pytest.raises(ValueError, match="Held for attribution"):
        await decide_structure(
            session, owner_user_id=mock_user.id,
            structure_id=structure.id, decision="ratify")
    # Pre-wall ratified pile facet demotes + card retires;
    # own strong-evidence facet is untouched.
    structure.state = "ratified"
    structure.pattern = {"was_ratified": True}
    named_card = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Sunrise Yoga Studio", status="pending",
        payload={"label": "Sunrise Yoga Studio"},
        choices=[{"id": "accept"}])
    session.add_all([structure, named_card])
    await session.commit()
    assert await demote_held_pile_facets(
        session, mock_user.id) == 1
    await session.refresh(structure)
    await session.refresh(named_card)
    assert structure.state == "candidate"
    assert structure.pattern["attribution_weak_only"] is True
    assert named_card.status == "dismissed"
    await session.commit()
    # Strong own evidence lifts the wall for the owner's facet.
    await _clip(
        async_client, "Sunrise Yoga Studio membership",
        "My Sunrise Yoga Studio membership renews soon.",
        provenance=OWN_MAIL)
    await session.commit()
    assert await held_pile_facet_wall(
        session, mock_user.id, ["Sunrise Yoga Studio"]) is None
    rows = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == mock_user.id,
            InferredStructure.state == "ratified"))).scalars())
    assert rows == []
