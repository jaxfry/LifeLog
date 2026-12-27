"""FL ignorer pile + shared p2 (c33, base 39119fa).

c33 ignorer p3 pending 50/waiting 31 (c32 46/27): cards/member_rows
fell under EY but pending rose. Composition: det inferred 23 +
model_layer 11 (now live, EY sweep fix) + missed 5 + source 4 +
ask_pipeline 4 + merge 3. Root causes: (1) FF held-duplicate
routines (proposal_holds=duplicate_of_live_structure, keeper+merge
own the question) still carded by the ask_pipeline lane, which
never read the hold; (2) det cards minted before a twin marking
never retired when the marking landed; (3) model "likely" 1-ref
containment twins of already-asked subjects carded (EY demote was
possible-only) and same-batch variants carded beside each other;
(4) planner label batching was exact-label only, so a routine
label with a schedule descriptor never batched with its project.
Fix is convergence/retirement/admission -- never a cap, silence
ratifies nothing. Synthetic only.
"""

import json
import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.ask_quality import plan_asks

NOW = datetime(2027, 1, 20, 12, 0)


def _item(kind, title, *, confidence=None, payload=None,
          source_type="test", source_id=None):
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, title=title, payload=payload or {},
        confidence=confidence, priority="normal", consequential=False,
        source_type=source_type, source_id=source_id or uuid.uuid4(),
        expires_at=None, created_at=NOW, status="pending")


async def _user(session):
    user = User(id=uuid.uuid4(), username="fl", is_superuser=False,
                is_active=True, hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    return user


def _structure(user, *, label, kind="routine", state="proposed",
               detector="routine", pattern=None, existence=0.7,
               days=5):
    return InferredStructure(
        owner_user_id=user.id, kind=kind, label=label,
        derivation_key=f"fl:{uuid.uuid4()}", detector=detector,
        state=state, pattern=pattern or {},
        existence_confidence=existence, label_confidence=0.72,
        evidence_day_count=days, source_kinds=["calendar", "email"])


# ---------------------------------------------------------------- planner

def test_head_label_and_containment_batching():
    # c33 p3 shape: project card + routine ask whose label carries
    # a schedule descriptor + model containment twin of a det
    # project. One card per subject, members decidable; a distinct
    # same-head-token subject (Nova Foods) stands alone.
    pile = [
        _item("inferred_structure", "project: Acme Brand Guidelines",
              confidence=0.83, source_type="inferred_structure",
              payload={"kind": "project",
                       "label": "Acme Brand Guidelines"}),
        _item("ask_pipeline",
              "Acme Brand Guidelines · Weekdays 11:49-17:00 · "
              "Place B94E is a real routine in your life",
              payload={"label": "Acme Brand Guidelines · Weekdays "
                                "11:49-17:00 · Place B94E",
                       "structure_kind": "routine"}),
        _item("inferred_structure", "project: Nova Packaging",
              confidence=0.69, source_type="inferred_structure",
              payload={"kind": "project", "label": "Nova Packaging"}),
        _item("inferred_structure", "Nova packaging mockups",
              source_type="model_layer",
              payload={"structure_kind": "project",
                       "label": "Nova packaging mockups",
                       "confidence_word": "likely",
                       "evidence_refs": ["e1"]}),
        _item("inferred_structure", "project: Nova Foods",
              confidence=0.8, source_type="inferred_structure",
              payload={"kind": "project", "label": "Nova Foods"}),
    ]
    plan = plan_asks(pile, now=NOW)
    cards = plan.cards + plan.waiting
    assert plan.accounting()["accounted_rows"] == 5
    assert plan.accounting()["suppressed_rows"] == 0
    assert sorted(card.member_count for card in cards) == [1, 2, 2]


def test_uncapped_distinct_subjects_still_all_ask():
    pile = [
        _item("inferred_structure", f"Subject {i} alpha{i}",
              confidence=0.6,
              payload={"kind": "project",
                       "label": f"Subject {i} alpha{i}"})
        for i in range(30)]
    plan = plan_asks(pile, now=NOW)
    acct = plan.accounting()
    assert acct["pending_rows"] == acct["accounted_rows"] == 30
    assert acct["front_cards"] + acct["waiting_cards"] == 30
    assert acct["suppressed_rows"] == 0


# ------------------------------------------------------- ask lane admission

@pytest.mark.asyncio
async def test_ask_lane_abstains_on_held_duplicate(session):
    from app.services.ask_generation import generate_ask_candidates

    user = await _user(session)
    keeper = _structure(user, label="Acme Brand Guidelines",
                        kind="project", detector="project",
                        existence=0.83)
    held = _structure(
        user, label="Acme Brand Guidelines · Weekdays 11:49-17:00",
        existence=0.89,
        pattern={"proposal_holds": ["duplicate_of_live_structure"],
                 "merge_candidate": {
                     "with_label": "Acme Brand Guidelines",
                     "reason": "routine_contained_in_structure"}})
    distinct = _structure(user, label="Evening gym session",
                          existence=0.75)
    session.add_all([keeper, held, distinct])
    await session.commit()
    candidates, abstained = await generate_ask_candidates(
        session, user.id, now=NOW)
    subjects = {c.subject_id for c in candidates}
    # Keeper + distinct still generate; the held weaker twin does
    # not get a second ask surface (keeper/merge own it).
    assert str(held.id) not in subjects
    assert abstained.get("structure_duplicate_of_live") == 1
    assert str(distinct.id) in subjects


@pytest.mark.asyncio
async def test_ask_lane_withdraws_held_duplicate_card(session):
    from app.services.ask_generation import _withdraw_stale_asks

    user = await _user(session)
    keeper = _structure(user, label="Nova Team", kind="project",
                        detector="project", existence=0.78)
    held = _structure(
        user, label="Nova Team Meeting", existence=0.54,
        pattern={"proposal_holds": ["duplicate_of_live_structure"],
                 "merge_candidate": {
                     "with_label": "Nova Team",
                     "reason": "routine_contained_in_structure"}})
    card = ReviewItem(
        user_id=user.id, kind="ask_pipeline",
        source_type="ask_pipeline", source_id=uuid.uuid4(),
        title="Nova Team Meeting is a real routine in your life",
        status="pending",
        payload={"candidate_id": f"structure:{held.id}",
                 "subject_type": "inferred_structure",
                 "subject_id": str(held.id),
                 "structure_id": str(held.id),
                 "label": "Nova Team Meeting",
                 "structure_kind": "routine"})
    live = _structure(user, label="Evening gym session",
                      existence=0.75)
    live_card = ReviewItem(
        user_id=user.id, kind="ask_pipeline",
        source_type="ask_pipeline", source_id=uuid.uuid4(),
        title="Evening gym session is a real routine in your life",
        status="pending",
        payload={"candidate_id": f"structure:{live.id}",
                 "subject_type": "inferred_structure",
                 "subject_id": str(live.id),
                 "structure_id": str(live.id),
                 "label": "Evening gym session",
                 "structure_kind": "routine"})
    session.add_all([keeper, held, card, live, live_card])
    await session.commit()
    withdrawn = await _withdraw_stale_asks(session, user.id, now=NOW)
    await session.commit()
    await session.refresh(card)
    await session.refresh(live_card)
    await session.refresh(held)
    assert withdrawn == 1
    assert card.status == "dismissed"
    assert (card.payload or {}).get("withdrawn", {}).get(
        "reason") == "duplicate_of_live_structure"
    # System withdrawal decides nothing: structure stays proposed,
    # the distinct live ask stays pending.
    assert held.state == "proposed"
    assert live_card.status == "pending"


# ------------------------------------------------------ det card retirement

@pytest.mark.asyncio
async def test_surface_retires_weaker_twin_det_card(session):
    from app.services.inference import surface_proposals

    user = await _user(session)
    keeper = _structure(user, label="Portfolio Site Rebuild",
                        kind="project", detector="project",
                        existence=0.83, days=12)
    weaker = _structure(
        user, label="Portfolio Site Rebuild · Weekdays 19:45-23:45",
        existence=0.8, days=11,
        pattern={"merge_candidate": {
            "with_structure_id": None,  # filled below
            "with_label": "Portfolio Site Rebuild",
            "reason": "routine_contained_in_structure",
            "keeper_state": "proposed"}})
    session.add_all([keeper, weaker])
    await session.commit()
    weaker.pattern = {"merge_candidate": {
        "with_structure_id": str(keeper.id),
        "with_label": "Portfolio Site Rebuild",
        "reason": "routine_contained_in_structure",
        "keeper_state": "proposed"}}
    session.add(weaker)
    weaker_card = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=weaker.id,
        title="routine: Portfolio Site Rebuild · Weekdays",
        status="pending",
        payload={"kind": "routine", "label": weaker.label,
                 "structure_id": str(weaker.id)})
    session.add(weaker_card)
    await session.commit()
    await surface_proposals(session, user.id, labeller=False)
    await session.commit()
    await session.refresh(weaker_card)
    await session.refresh(weaker)
    # Card minted before the marking retires accounted; the
    # structure itself is not decided by silence.
    assert weaker_card.status == "dismissed"
    assert (weaker_card.payload or {}).get(
        "superseded_reason") == "duplicate_of_live_structure"
    assert weaker.state == "proposed"
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.status == "pending"))).scalars())
    # Keeper still asks (its own card), weaker does not re-card.
    assert any(r.source_id == keeper.id for r in pending)
    assert not any(r.source_id == weaker.id for r in pending)


@pytest.mark.asyncio
async def test_surface_mutual_marks_keep_stronger_card(session):
    from app.services.inference import surface_proposals

    user = await _user(session)
    strong = _structure(user, label="Acme Client · Weekdays",
                        existence=0.81, days=12)
    weak = _structure(user, label="Portfolio Rebuild · Weekdays",
                      existence=0.8, days=11)
    session.add_all([strong, weak])
    await session.commit()
    strong.pattern = {"merge_candidate": {
        "with_structure_id": str(weak.id),
        "with_label": weak.label, "reason": "same_routine_phrase",
        "keeper_state": "proposed"}}
    weak.pattern = {"merge_candidate": {
        "with_structure_id": str(strong.id),
        "with_label": strong.label, "reason": "same_routine_phrase",
        "keeper_state": "proposed"}}
    cards = []
    for row in (strong, weak):
        session.add(row)
        card = ReviewItem(
            user_id=user.id, kind="inferred_structure",
            source_type="inferred_structure", source_id=row.id,
            title=f"routine: {row.label}", status="pending",
            payload={"kind": "routine", "label": row.label,
                     "structure_id": str(row.id)})
        cards.append(card)
        session.add(card)
    await session.commit()
    await surface_proposals(session, user.id, labeller=False)
    await session.commit()
    for card in cards:
        await session.refresh(card)
    # Mutual marks must not retire both asks: weaker retires,
    # stronger keeps asking.
    assert cards[0].status == "pending"
    assert cards[1].status == "dismissed"


# -------------------------------------------------------- model admission

@pytest.mark.asyncio
async def test_model_likely_one_ref_twin_demoted(session):
    from app.services.model_layer import (
        EvidenceItem,
        FakeModelClient,
        build_evidence_packet,
        run_nightly,
    )

    user = await _user(session)
    session.add(ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=uuid.uuid4(),
        title="project: Nova Packaging", status="pending",
        payload={"kind": "project", "label": "Nova Packaging"}))
    await session.commit()
    packet = build_evidence_packet([
        EvidenceItem("src-1", "Nova packaging mockups due Friday",
                     source_kind="email", subject_kind="self"),
        EvidenceItem("src-2", "Gym session after work",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-3", "Evening gym session again",
                     source_kind="calendar", subject_kind="self"),
    ], corrections=[{"kind": "project", "label": "Nova Packaging",
                     "verdict": "pending"}])
    raw = json.dumps({"structures": [
        {"kind": "project", "label": "Nova packaging mockups",
         "status": "current", "confidence": "likely",
         "evidence": ["e0001"]},
        {"kind": "routine", "label": "Evening gym session",
         "status": "current", "confidence": "likely",
         "evidence": ["e0002", "e0003"]},
    ]})
    result = await run_nightly(
        session, user.id, packet, FakeModelClient(raw), now=NOW)
    await session.commit()
    titles = [r.title for r in (await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == user.id,
            ReviewItem.status == "pending"))).scalars()]
    # Likely but single-ref containment twin of an asked subject:
    # demoted accounted, not a second card. Distinct likely with
    # two refs still cards.
    assert "Nova packaging mockups" not in titles
    assert any(d.get("reason") == "already_known_subject"
               for d in result["demoted"])
    assert "Evening gym session" in titles


@pytest.mark.asyncio
async def test_model_same_batch_variant_demoted(session):
    from app.services.model_layer import (
        EvidenceItem,
        FakeModelClient,
        build_evidence_packet,
        run_nightly,
    )

    user = await _user(session)
    packet = build_evidence_packet([
        EvidenceItem("src-1", "Coworking studio desk booked",
                     source_kind="email", subject_kind="self"),
        EvidenceItem("src-2", "Coworking studio work block mornings",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-3", "Coworking studio invoice paid",
                     source_kind="banking", subject_kind="self"),
    ], corrections=[])
    raw = json.dumps({"structures": [
        {"kind": "place", "label": "Coworking studio",
         "status": "current", "confidence": "likely",
         "evidence": ["e0001", "e0003"]},
        {"kind": "routine", "label": "Coworking studio work block",
         "status": "current", "confidence": "likely",
         "evidence": ["e0002"]},
    ]})
    result = await run_nightly(
        session, user.id, packet, FakeModelClient(raw), now=NOW)
    await session.commit()
    titles = [r.title for r in (await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == user.id,
            ReviewItem.status == "pending"))).scalars()]
    assert "Coworking studio" in titles
    assert "Coworking studio work block" not in titles
    assert any(d.get("reason") == "already_known_subject"
               for d in result["demoted"])


# ------------------------------------------------- shared p2 push catch-up

@pytest.mark.asyncio
async def test_provisional_lead_catchup_inside_window(session):
    # c33 shared p2: overtime claim 2 card created Jan 13 17:30
    # Toronto, due Jan 16 -- every lead rung (due-3/4/5d 09:00)
    # was already past, so the brief named it provisional but no
    # push ever fired (S1 named 5/6). A provisional obligation
    # surfacing inside the lead window gets a catch-up lead,
    # quiet/night clamped and budget-allocated like any lead.
    from datetime import date

    from app.models.captures import Capture
    from app.models.claims import MemoryClaim
    from app.models.files import Notification
    from app.models.planning import PlanningProfile
    from app.services.escalation import (
        LEAD_KIND,
        schedule_provisional_leads,
    )

    user = await _user(session)
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone="America/Toronto",
        quiet_hours={}))
    title = "Submit overtime claim form 2"
    due = date(2027, 1, 16)
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 13, 22, 30),
        timezone="America/Toronto",
        text_content=f"{title} due {due.isoformat()}")
    session.add(capture)
    await session.flush()
    quote = f"{title} due January 16, 2027."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment",
        predicate="obligation", extractor="test",
        extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex,
        conclusion_confidence=0.81, interpretation_confidence=0.81,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": "2027-01-13T22:30:00",
              "timezone": "America/Toronto",
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track",
                  "due_expression": "due January 16",
                  "deadline_quote": quote}})
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        capture_id=capture.id, title=f"Track this obligation? {title}",
        summary=quote, payload={"claim_id": str(claim.id)},
        consequential=True, confidence=0.81)
    session.add(item)
    await session.commit()
    # Jan 13 22:30 UTC = 17:30 Toronto; due-3d 09:00 rung past.
    scheduled = await schedule_provisional_leads(
        session, user.id, now=datetime(2027, 1, 13, 22, 30))
    await session.commit()
    assert len(scheduled) == 1
    leads = list((await session.execute(select(Notification).where(
        Notification.kind == LEAD_KIND))).scalars())
    assert len(leads) == 1
    assert title in leads[0].title
    assert leads[0].scheduled_for > datetime(2027, 1, 13, 22, 30)
    assert leads[0].scheduled_for < datetime(2027, 1, 16, 5, 0)
    await session.refresh(item)
    assert item.status == "pending"  # silence ratifies nothing
