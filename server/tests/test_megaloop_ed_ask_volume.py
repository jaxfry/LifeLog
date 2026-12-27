"""ED ask volume/admin/http409: one subject one ask, decidable cards.

c28 typical ask cards 61/33 (c24 34/24), p1 admin median 2.12
FAIL>2, errors 19/8 http_409 already-decided/unsupported
ask_pipeline (c24 0). Root: the model-on ask lane minted a second
card per structure the det surface already asked, with yes/no
choice ids and NO decide handler -- undecidable, re-asked daily,
409 on every tap, occupying the ranked front. Synthetic only.
"""

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.services.ask_generation import run_ask_generation_for_owner
from app.services.ask_quality import plan_asks
from app.services.inbox import decide_review_item

NOW = datetime(2027, 1, 20, 12, 0)


async def _user(session):
    user = User(id=uuid.uuid4(), username=f"ed{uuid.uuid4().hex[:8]}",
                is_superuser=False, is_active=True, hashed_password="x")
    session.add(user)
    await session.flush()
    return user


def _structure(user, label="Harbour Robotics", state="proposed"):
    return InferredStructure(
        owner_user_id=user.id, kind="project", label=label, state=state,
        existence_confidence=0.8, label_confidence=0.8,
        derivation_key=f"ed:{uuid.uuid4().hex[:8]}", detector="test",
        evidence_day_count=5, source_kinds=["calendar", "note"])


async def _checker(summary, candidates):
    return {c.id: False for c in candidates}


def _ask_card(user, structure, *, legacy=False):
    payload = {"ask_text": "?", "options": ["Yes", "Not quite", "No"],
               "auto_apply": False}
    if not legacy:
        payload.update({
            "subject_type": "inferred_structure",
            "subject_id": str(structure.id),
            "structure_id": str(structure.id),
            "label": structure.label, "structure_kind": structure.kind})
    return ReviewItem(
        user_id=user.id, kind="ask_pipeline", source_type="ask_pipeline",
        source_id=uuid.uuid4(),
        title=f"{structure.label} is a real {structure.kind} in your life",
        payload=payload,
        choices=[{"id": "yes", "label": "Yes"},
                 {"id": "not_quite", "label": "Not quite"},
                 {"id": "no", "label": "No"}])


@pytest.mark.asyncio
async def test_generation_skips_subject_already_asked(session):
    user = await _user(session)
    asked = _structure(user, "Harbour Robotics")
    unasked = _structure(user, "North Pier Choir")
    session.add_all([asked, unasked])
    await session.flush()
    session.add(ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=asked.id,
        title="Looks like a project: Harbour Robotics",
        payload={"kind": "project", "label": "Harbour Robotics"},
        choices=[{"id": "accept"}, {"id": "reject"}]))
    await session.flush()

    result = await run_ask_generation_for_owner(
        session, user.id, checker=_checker, now=NOW)
    await session.commit()
    # I29 (EC x ED): the EC quality gate now reads the same subject
    # identity (legacy det card source_id) and abstains upstream, so
    # the duplicate is never generated for ED to skip. Same
    # one-subject outcome, earlier accounting.
    assert result["abstained"]["structure_already_carded"] == 1
    assert result["skipped_duplicate_subject"] == 0
    assert result["created"] == 1
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.kind == "ask_pipeline"))).scalars())
    assert len(cards) == 1
    card = cards[0]
    assert card.payload["subject_id"] == str(unasked.id)
    assert card.payload["structure_id"] == str(unasked.id)
    assert [c["id"] for c in card.choices] == [
        "accept", "not_quite", "reject"]


@pytest.mark.asyncio
async def test_generation_retires_card_whose_subject_decided(session):
    user = await _user(session)
    structure = _structure(user, state="ratified")
    session.add(structure)
    await session.flush()
    stale = _ask_card(user, structure)
    session.add(stale)
    await session.flush()

    result = await run_ask_generation_for_owner(
        session, user.id, checker=_checker, now=NOW)
    await session.commit()
    assert result["retired_stale"] == 1
    await session.refresh(stale)
    assert stale.status == "dismissed"
    assert stale.payload["resolved_by"] == "subject_already_ratified"


@pytest.mark.asyncio
async def test_ask_pipeline_decide_routes_to_subject(session):
    user = await _user(session)
    structure = _structure(user)
    session.add(structure)
    await session.flush()
    card = _ask_card(user, structure)  # legacy yes/no choice ids
    session.add(card)
    await session.flush()

    # accept-style triage on a legacy yes/no card: was 409 twice over.
    await decide_review_item(session, card, "accept")
    await session.commit()
    assert card.status == "accepted"
    await session.refresh(structure)
    assert structure.state == "ratified"


@pytest.mark.asyncio
async def test_ask_pipeline_decide_already_decided_subject(session):
    user = await _user(session)
    structure = _structure(user, state="ratified")
    session.add(structure)
    await session.flush()
    card = _ask_card(user, structure)
    session.add(card)
    await session.flush()

    await decide_review_item(session, card, "yes")  # no 409
    await session.commit()
    assert card.status == "accepted"
    assert card.payload["resolved_by"] == "subject_already_ratified"


@pytest.mark.asyncio
async def test_ask_pipeline_commitment_date_yes(session):
    user = await _user(session)
    commitment = Commitment(
        owner_user_id=user.id, title="Course selection", status="planned",
        data={"extraction": {"uncertain": True,
                             "date_candidates": ["2027-01-18", "2027-01-20"]}})
    session.add(commitment)
    await session.flush()
    card = ReviewItem(
        user_id=user.id, kind="ask_pipeline", source_type="ask_pipeline",
        source_id=uuid.uuid4(), title="Course selection is due 2027-01-18",
        payload={"subject_type": "commitment",
                 "subject_id": str(commitment.id),
                 "commitment_id": str(commitment.id),
                 "claimed_date": "2027-01-18"},
        choices=[{"id": "accept"}, {"id": "not_quite"}, {"id": "reject"}])
    session.add(card)
    await session.flush()

    await decide_review_item(session, card, "accept")
    await session.commit()
    assert card.status == "accepted"
    await session.refresh(commitment)
    assert commitment.data["due_date"] == "2027-01-18"
    assert commitment.data["extraction"]["uncertain"] is False


@pytest.mark.asyncio
async def test_deciding_det_card_settles_ask_twin_and_repost_idempotent(
        session):
    user = await _user(session)
    structure = _structure(user)
    session.add(structure)
    await session.flush()
    det = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=structure.id,
        title="Looks like a project: Harbour Robotics",
        payload={"kind": "project", "label": "Harbour Robotics"},
        choices=[{"id": "accept"}, {"id": "reject"}, {"id": "dismiss"}])
    twin = _ask_card(user, structure)
    session.add_all([det, twin])
    await session.flush()

    await decide_review_item(session, det, "accept")
    await session.commit()
    await session.refresh(twin)
    assert twin.status == "dismissed"
    assert twin.payload["resolved_by"] == "duplicate_of_decided"

    # Stale triage snapshot re-posts both: same outcome and
    # auto-retired twin are no-op successes, not 409s.
    await decide_review_item(session, det, "accept")
    await decide_review_item(session, twin, "yes")
    await session.commit()
    assert det.status == "accepted" and twin.status == "dismissed"

    # A conflicting owner verdict still refuses.
    with pytest.raises(ValueError, match="already been decided"):
        await decide_review_item(session, det, "reject")


def test_legacy_ask_card_groups_with_det_card():
    now = NOW
    det = SimpleNamespace(
        id=uuid.uuid4(), kind="inferred_structure",
        title="Looks like a project: Harbour Robotics",
        payload={"kind": "project", "label": "Harbour Robotics"},
        confidence=0.8, priority="normal", consequential=False,
        source_type="inferred_structure", source_id=uuid.uuid4(),
        expires_at=None, created_at=now - timedelta(days=1),
        status="pending")
    legacy = SimpleNamespace(
        id=uuid.uuid4(), kind="ask_pipeline",
        title="Harbour Robotics is a real project in your life",
        payload={}, confidence=None, priority="normal",
        consequential=False, source_type="ask_pipeline",
        source_id=uuid.uuid4(), expires_at=None, created_at=now,
        status="pending")
    plan = plan_asks([det, legacy], now=now)
    assert plan.total_cards == 1
    assert plan.cards[0].member_count == 2
    assert plan.accounting()["accounted_rows"] == 2
