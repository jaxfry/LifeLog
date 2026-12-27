"""INTEGRATION-35 cross-walls: FO+FP+FQ+FR+FS on 5ee7382.

Each test crosses at least two lanes; lane-local behaviour is
pinned by the lane files. Walls that must not weaken: privacy
never weakens (held/sensitive count-only, zero naming), silence
ratifies nothing, push daily cap strict, Inbox uncapped,
gate 0/20. Synthetic only.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services.brief_quality import render_compact
from app.services.escalation import provisional_entries_for_items
from app.services.inbox import closure_tombstone_matches, closure_tombstones
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    AttributionClaimConfirmationRequired,
    batch_correct,
    capture_quarantined,
    held_due_signal,
    load_shared_context_trust,
)

MAIL_PROV = {"account_id": "household-mailbox",
             "account_label": "Household mailbox",
             "shared_account": True, "source_kind": "email"}
ACK = ("These are mine and their deadlines will be "
       "tracked as mine")
ROBOT_1 = "Bring robot arm parts to Coding Club 1"
ROBOT_2 = "Bring robot arm parts to Coding Club 2"


def _capture(session, user, title, *, proposal, provenance=None,
             text=None, captured_at=None):
    hints = {"attribution_proposal": proposal}
    if provenance is not None:
        hints["source_provenance"] = provenance
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=captured_at or datetime(2027, 1, 5, 15, 0),
        intent=title,
        text_content=text or f"Reminder: {title} is due 2027-01-12.",
        context_hints=hints, actor_kind="unknown",
        subject_kind="unknown")
    session.add(capture)
    return capture


# ---------------------------------------------------------- FO x FJ
@pytest.mark.asyncio
@pytest.mark.integration
async def test_mixed_named_and_cueless_claim_needs_both_frictions(
        session, mock_user):
    # A mixed pile (named-other + cue-less shared-context) claimed
    # together: neither friction alone suffices, the weaker never
    # wins; a per-pile dict confirmation satisfying both lands.
    named = _capture(
        session, mock_user, "Renew Robin Ashford licence",
        proposal={"reason": "textual_cue",
                  "guessed_label": "Robin Ashford"})
    cueless = _capture(
        session, mock_user, "Pay car insurance premium",
        proposal={"reason": "cueless_shared_context",
                  "guessed_label": None,
                  "attribution_uncertainty": "high"},
        provenance=MAIL_PROV)
    await session.commit()
    user_id = mock_user.id
    ids = [named.id, cueless.id]

    for confirmation in ("Robin Ashford", ACK, "yes", None):
        with pytest.raises(AttributionClaimConfirmationRequired):
            await batch_correct(
                session, user_id, ids, actor_kind="owner",
                claim_confirmation=confirmation)
        await session.rollback()
        for capture in (named, cueless):
            await session.refresh(capture)
            assert capture_quarantined(capture)
        assert await load_shared_context_trust(
            session, user_id) == []

    result = await batch_correct(
        session, user_id, ids, actor_kind="owner",
        claim_confirmation={"Robin Ashford": "Robin Ashford",
                            "shared_context": ACK})
    await session.commit()
    assert result["friction_required"] is True
    for capture in (named, cueless):
        await session.refresh(capture)
        assert (capture.actor_kind, capture.subject_kind) == \
            ("owner", "self")
    trust = await load_shared_context_trust(session, user_id)
    assert [r["context_key"] for r in trust] == \
        ["account_id:household-mailbox"]


# ---------------------------------------------------------- FP x FQ
@pytest.mark.asyncio
@pytest.mark.integration
async def test_verbatim_closure_instance1_never_suppresses_instance2(
        session, mock_user):
    # FQ verbatim tombstone (no model claim) + FP instance identity:
    # cancelling instance 1 suppresses instance 1 only; reinstating
    # instance 2 does not revive instance 1.
    session.add(Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 8, 15, 0),
        intent=f"Cancelled: {ROBOT_1}",
        text_content=f"Cancelled: {ROBOT_1}. No longer required.",
        context_hints={"source_app": "Mail"}))
    await session.commit()
    tombstones = await closure_tombstones(session, mock_user.id)
    assert tombstones
    evidence = datetime(2027, 1, 6, 9, 0)  # batch-announced series
    assert closure_tombstone_matches(tombstones, ROBOT_1, evidence)
    assert not closure_tombstone_matches(tombstones, ROBOT_2, evidence)

    # Provisional entries: instance 2 still surfaces, instance 1
    # does not (aged cancelled shape, numbered series).
    cards = []
    for title, due in ((ROBOT_1, "2027-01-11"), (ROBOT_2, "2027-01-15")):
        card = ReviewItem(
            user_id=mock_user.id, kind="reader_abstention",
            source_type="capture", source_id=uuid.uuid4(),
            title=f"Track this obligation? {title}",
            payload={"rescue_obligations": [
                {"title": title, "due_date": due}]},
            status="pending")
        session.add(card)
        cards.append(card)
    await session.commit()
    entries = await provisional_entries_for_items(
        session, cards, now=datetime(2027, 1, 14, 15, 0),
        today=datetime(2027, 1, 14).date())
    assert [e["title"] for e in entries] == [ROBOT_2]

    # Reinstatement of instance 2 (later) must not supersede the
    # closure of instance 1.
    session.add(Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 10, 15, 0),
        intent=f"{ROBOT_2} back on",
        text_content=f"Back on: {ROBOT_2}.",
        context_hints={"source_app": "Mail"}))
    await session.commit()
    tombstones = await closure_tombstones(session, mock_user.id)
    assert closure_tombstone_matches(tombstones, ROBOT_1, evidence)
    assert not closure_tombstone_matches(tombstones, ROBOT_2, evidence)


# ---------------------------------------------------------- FS x FP
@pytest.mark.asyncio
@pytest.mark.integration
async def test_sensitive_completed_instance_not_counted_next_counts(
        session, mock_user):
    # Cold counted-surfaced honesty (FS) x completed-recurrence
    # cleanliness (FP): a sensitive suggested resurfacing of the
    # completed instance neither names nor counts; the sensitive
    # next recurrence counts count-only in every shape.
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Toronto",
        quiet_hours={}))
    session.add(Commitment(
        owner_user_id=mock_user.id,
        title="Prepare union bargaining notes 1", status="completed",
        due_at=datetime(2027, 1, 6, 23, 59),
        data={"due_date": "2027-01-06"}))
    for title in ("Prepare union bargaining notes 1",
                  "Prepare union bargaining notes 2"):
        session.add(Commitment(
            owner_user_id=mock_user.id, title=title,
            status="suggested", confidence=0.66,
            due_at=datetime(2027, 1, 9, 23, 59),
            data={"due_date": "2027-01-09",
                  "source": "local_protection", "owner_only": True,
                  "broadcast_safe": False,
                  "sensitive_category": "politics_union",
                  "audience": "owner", "surface_privacy_tier": 2}))
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace",
        token_prefix="llg_x", token_hash=uuid.uuid4().hex,
        capabilities=["read"], scope_all_areas=True, area_ids=[])
    session.add(grant)
    await session.commit()

    for kwargs in ({"moment": "general", "mode": "full",
                    "max_chars": 6000},
                   {"moment": "wake", "mode": "compact",
                    "max_chars": 900}):
        brief = await compile_context_brief(
            session, grant, now=datetime(2027, 1, 8, 14, 0), **kwargs)
        overflow = brief.get("overflow") or {}
        assert overflow.get("sensitive_due_count") == 1, (kwargs, brief)
        assert overflow.get("unaccepted_due", 0) >= 1, (kwargs, brief)
        assert "union bargaining" not in \
            json.dumps(brief).casefold(), kwargs


# ---------------------------------------------------------- FO x FS
@pytest.mark.asyncio
@pytest.mark.integration
async def test_cueless_held_counts_count_only_in_compact(
        session, mock_user):
    # Cue-less held item due tomorrow: compact/grant surface gets
    # the count, never the title; silence ratifies nothing.
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    session.add(Commitment(
        owner_user_id=mock_user.id,
        title="Renew dental hygienist licence", status="suggested",
        confidence=0.55,
        data={"due_date": tomorrow.isoformat(),
              "due_local_date": tomorrow.isoformat(),
              "date_status": "resolved",
              "attribution_pending": True, "quarantined": True,
              "attribution_reason": "cueless_shared_context"}))
    await session.commit()
    today = datetime.now(UTC).date()
    signal = await held_due_signal(
        session, mock_user.id, today=today, audience="grant")
    assert signal["count"] == 1
    assert "dental" not in json.dumps(signal).casefold()

    brief = render_compact(
        moment="wake", due=[], needs_review=[],
        unreadable_captures=0, pending_inbox_count=1, max_chars=900,
        overflow={}, today=today, held_due=signal)
    assert brief["overflow"]["unaccepted_due"] == 1
    assert "dental" not in json.dumps(brief).casefold()
    row = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars().one()
    assert row.status == "suggested"  # silence ratified nothing


# ---------------------------------------------------------- FR x FP
@pytest.mark.asyncio
@pytest.mark.integration
async def test_wrong_kind_keeper_card_survives_brief_scrub(
        session, mock_user):
    # FR keeper identity x FP brief scrub in one compile: the
    # completed instance is scrubbed and the next recurrence names
    # disambiguated, while a routine held only by a wrong-kind
    # label twin keeps its decidable card (not retired by either).
    from app.models.inference import InferredStructure
    from app.services.inference import surface_proposals

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        quiet_hours={}))
    session.add_all([
        Commitment(owner_user_id=mock_user.id, title=ROBOT_1,
                   status="completed",
                   due_at=datetime(2027, 1, 8, 23, 59),
                   data={"due_date": "2027-01-08"}),
        Commitment(owner_user_id=mock_user.id, title=ROBOT_2,
                   status="planned",
                   due_at=datetime(2027, 1, 15, 23, 59),
                   data={"due_date": "2027-01-15"}),
    ])
    place = InferredStructure(
        owner_user_id=mock_user.id, kind="place", label="Kumon centre",
        derivation_key=f"int35:{uuid.uuid4()}", detector="place",
        state="ratified", pattern={"place_key": "place:kumon centre"},
        existence_confidence=0.9, label_confidence=0.72,
        evidence_day_count=9, source_kinds=["calendar", "email"])
    weaker = InferredStructure(
        owner_user_id=mock_user.id, kind="routine",
        label="Kumon Centre weekdays",
        derivation_key=f"int35:{uuid.uuid4()}", detector="routine",
        state="proposed",
        pattern={"proposal_holds": ["duplicate_of_live_structure"],
                 "merge_candidate": {
                     "with_identity_key":
                         "project:project:kumon centre",
                     "with_label": "Kumon Centre",
                     "with_detector": "project",
                     "reason": "routine_contained_in_structure"}},
        existence_confidence=0.8, label_confidence=0.72,
        evidence_day_count=5, source_kinds=["calendar", "email"])
    session.add_all([place, weaker])
    await session.flush()
    card = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=weaker.id,
        title="routine: Kumon Centre weekdays", status="pending",
        payload={"kind": "routine", "label": weaker.label,
                 "structure_id": str(weaker.id)})
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="int35",
        token_prefix="llg_x", token_hash=uuid.uuid4().hex,
        capabilities=["read"], scope_all_areas=True, area_ids=[])
    session.add_all([card, grant])
    await session.commit()

    await surface_proposals(session, mock_user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    assert card.status == "pending"

    brief = await compile_context_brief(
        session, grant, moment="morning", max_chars=8000,
        now=datetime(2027, 1, 14, 15, 0))
    blob = json.dumps(brief, default=str)
    assert ROBOT_1 not in blob and ROBOT_2 not in blob
    assert "Bring robot arm [2] parts to Coding Club" in blob


# ---------------------------------------------------------- FS x FP push
def test_cold_density_plan_names_next_recurrence_count_only_union():
    # Push-plan density (FS) x series identity (FP) at plan level:
    # a named consequential provisional for the next recurrence
    # waives the weekly ceiling on a silent day (daily strict); a
    # sensitive count-only digest earns no waiver and names nothing.
    from datetime import date, time

    from app.services.stakes_gate import PushCandidate, plan_pushes

    due = date(2027, 1, 17)
    allocated = {date(2027, 1, d): 1 for d in (9, 10, 11, 12, 13)}
    plan = plan_pushes(
        [PushCandidate(
            "robot-2", "Bring robot arm [2] parts to Coding Club",
            due, tier=None, provisional=True, kind="provisional",
            consequential=True, confidence=0.67,
            lead_days_before=3, fire_time=time(9, 0))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        already_allocated=dict(allocated))
    assert len(plan.plans) == 1
    assert plan.plans[0]["budget_waiver"] == \
        "weekly_consequential_provisional"
    assert plan.allocated[date(2027, 1, 14)] == 1
    assert plan.plans[0]["id"] == "robot-2"

    plan = plan_pushes(
        [PushCandidate(
            "digest:s", "1 possible private deadline", due,
            kind="digest", fire_date=date(2027, 1, 14),
            count_only=True, member_ids=("union-2",))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        already_allocated=dict(allocated))
    assert plan.plans == []
    assert "union" not in json.dumps(
        {"plans": plan.plans, "deferred": plan.deferred},
        default=str).casefold().replace("union-2", "")
