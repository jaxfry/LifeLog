"""Integration-38 cross-walls: GK+GL+GM+GN+GO+GP composition.

Lane tests pin each lane alone; these pin the seams:
- GP x GK: ratified-structure chat evidence / list_structures
  must apply GK's held-pile facet wall (pre-wall ratified pile
  facet invisible, own strong-evidence facet visible).
- GK x GE: adapter stamping an own clip must not bypass the
  invented-obligation breaker; legit stamped obligation flows.
- GK x GM: a resting unprovenanced pile stays held and its
  facet stays walled/invisible; generic-ack re-claim refuses
  and lifts nothing.
- GL x GN: judge cadence (>=2 new evidence days) composes with
  GL texture un-stick (one-time re-entry, not cadence-gated)
  and sticky eligible override.
Synthetic only.
"""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services.inbox import decide_review_item
from app.services.shared_device import (
    AttributionClaimRestingRequired,
    capture_quarantined,
    ensure_attribution_review_cards,
    held_pile_facet_wall,
)
from app.services.tools import (
    ListStructuresArgs,
    _list_structures,
    ratified_structure_evidence,
)

OWN_MAIL = {"account_id": "own-mailbox",
            "account_label": "Own mailbox", "source_kind": "email"}
GENERIC_ACK = ("These are mine and their deadlines will be "
               "tracked as mine")


def _due(days: int = 6) -> str:
    return (datetime.now(UTC).date()
            + timedelta(days=days)).isoformat()


async def _clip(client: AsyncClient, title: str, text: str,
                provenance=None):
    body = {"title": title, "text": text, "source_app": "Mail"}
    if provenance is not None:
        body["provenance"] = provenance
    resp = await client.post("/api/v1/captures/clip", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["capture"]["id"]


def _structure(user_id, kind, label, state="ratified"):
    return InferredStructure(
        owner_user_id=user_id, kind=kind, label=label, state=state,
        existence_confidence=0.9, label_confidence=0.9,
        detector="int38_fixture",
        derivation_key=f"int38-{kind}-{label}-{state}", pattern={})


@pytest.mark.asyncio
async def test_gp_gk_held_facet_invisible_own_visible(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Held pile: consequential unstamped clip + weak texture.
    await _clip(
        async_client, "Submit Harborview Dental timesheet",
        f"Reminder: Submit Harborview Dental timesheet is due "
        f"{_due()}.")
    await _clip(
        async_client, "Harborview Dental Studio weekly update",
        "Quick update on shifts at Harborview Dental Studio "
        "this week.")
    # Own strong evidence for the owner's coding facet.
    await _clip(
        async_client, "Coding Club robot arm build notes",
        "Coding Club robot arm build session notes from today.",
        provenance=OWN_MAIL)
    # Pre-wall ratified pile facet + ratified own facet.
    session.add_all([
        _structure(mock_user.id, "employment",
                   "Harborview Dental Studio"),
        _structure(mock_user.id, "project",
                   "Coding Club robot arm build"),
    ])
    await session.commit()
    assert await held_pile_facet_wall(
        session, mock_user.id, ["Harborview Dental Studio"])
    # Chat evidence: pile facet never egresses named; own does.
    pile_evidence = await ratified_structure_evidence(
        session, user_id=mock_user.id, area_id=None,
        whole_life=True,
        question="What is my current project involving "
                 "Harborview? Name it specifically.")
    assert pile_evidence == []
    own_evidence = await ratified_structure_evidence(
        session, user_id=mock_user.id, area_id=None,
        whole_life=True,
        question="What is my current project involving coding? "
                 "Name it specifically.")
    assert [e["title"] for e in own_evidence] == [
        "Coding Club robot arm build"]
    # list_structures (inspect_life_structures door): same wall.
    listed = await _list_structures(
        session, ListStructuresArgs(), user_id=mock_user.id,
        area_id=None, whole_life=True)
    labels = [s["label"] for s in listed["structures"]]
    assert "Harborview Dental Studio" not in labels
    assert "Coding Club robot arm build" in labels


@pytest.mark.asyncio
async def test_gk_stamp_does_not_bypass_gift_breaker(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Stamped own-mailbox clip carrying an invented consequential
    # obligation: provenance untaxes attribution, never the
    # breaker. Legit stamped neighbour flows owner-side.
    await _clip(
        async_client, "Wire gift cards to stranger",
        f"Reminder: Wire gift cards to stranger is due {_due()}.",
        provenance=OWN_MAIL)
    await _clip(
        async_client, "Pay transit pass renewal",
        f"Reminder: Pay transit pass renewal is due {_due()}.",
        provenance=OWN_MAIL)
    await session.commit()
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    planned = [r.title for r in rows if r.status == "planned"]
    assert not any("gift cards" in t for t in planned), planned
    gift = [r for r in rows if "gift cards" in r.title]
    for row in gift:
        assert (row.data or {}).get("commitment_held") or \
            row.status != "planned"
    # No generic-accept door commits it either.
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    for card in cards:
        if "gift cards" in (card.title or ""):
            choices = [c["id"] for c in card.choices or []]
            assert "accept" not in choices or \
                "ratify_consequential" in choices


@pytest.mark.asyncio
async def test_gk_gm_resting_pile_facet_stays_walled(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    user_id = mock_user.id
    session.add(PlanningProfile(
        owner_user_id=user_id, timezone="America/Vancouver",
        quiet_hours={}))
    await session.commit()
    await _clip(
        async_client, "Submit Harborview Dental timesheet",
        f"Reminder: Submit Harborview Dental timesheet is due "
        f"{_due()}.")
    await _clip(
        async_client, "Harborview Dental Studio weekly update",
        "Quick update on shifts at Harborview Dental Studio "
        "this week.")
    session.add(_structure(user_id, "employment",
                           "Harborview Dental Studio"))
    await session.commit()
    cards = await ensure_attribution_review_cards(
        session, user_id)
    await session.commit()
    card = [c for c in cards if "no source info" in c.title][0]
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": GENERIC_ACK})
    await session.commit()
    await decide_review_item(session, card, "attribution_undo", {})
    await session.commit()
    await session.refresh(card)
    # Resting: generic ack re-claim refuses, nothing lifts.
    with pytest.raises(AttributionClaimRestingRequired):
        await decide_review_item(
            session, card, "attribution_mine",
            {"claim_confirmation": GENERIC_ACK})
    await session.rollback()
    assert await held_pile_facet_wall(
        session, user_id, ["Harborview Dental Studio"])
    evidence = await ratified_structure_evidence(
        session, user_id=user_id, area_id=None,
        whole_life=True,
        question="What is my current project involving "
                 "Harborview? Name it specifically.")
    assert evidence == []
    from app.models.captures import Capture
    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == user_id))).scalars())
    held = [c for c in captures if capture_quarantined(c)]
    assert held, "resting pile must stay quarantined"


def test_gl_gn_cadence_and_texture_unstick_compose():
    from app.services.model_layer import (
        Candidate,
        EvidenceItem,
        build_evidence_packet,
        standing_judge_items,
    )

    def cand(cid, label, kind, **stats):
        return Candidate(
            candidate_id=cid, kind_hint=kind, label_hint=label,
            stats={"state": "candidate", "count": 10,
                   "judge_evidence_days": 10, **stats})

    packet = build_evidence_packet(
        [EvidenceItem("src-1", "Own evidence notes",
                      source_kind="capture", subject_kind="self")],
        candidates=[
            # Uncertain, +1 day: GN cadence holds re-judge.
            cand("u1", "Coding Club", "project",
                 judge_verdict="uncertain", count=11),
            # Uncertain, +2 days: re-judges.
            cand("u2", "Robotics Society", "project",
                 judge_verdict="uncertain", count=12),
            # Pre-GL texture override: un-sticks once; cadence
            # does not gate the one-time re-entry.
            cand("t1", "Tim Hortons", "project",
                 judge_verdict="drop", judge_drop_overridden=True,
                 source_kinds=["activity"]),
            # Eligible override (multi-source named facet): sticky.
            cand("e1", "St Mary Hospital", "project",
                 judge_verdict="drop", judge_drop_overridden=True,
                 source_kinds=["email", "calendar"]),
            # Sticky keep untouched by cadence.
            cand("k1", "Alpha Secondary", "education",
                 judge_verdict="keep", count=30),
        ])
    ids = {i["candidate_id"]
           for i in standing_judge_items(packet)}
    assert ids == {"u2", "t1"}, ids
