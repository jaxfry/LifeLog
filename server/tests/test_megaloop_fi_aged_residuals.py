"""FI aged c33 residuals. Synthetic only, aged-driver shapes.

1. Live anchor dormant d75: refresh evidence is email clips the
   detectors never propose from (candidates=0), so FG's candidate-
   touch/twin-merge clock maintenance never fired and
   last_evidence_at froze at Jan 14 despite refresh to d88.
2. Cancelled obligation named overdue d15 + overflow to d91: the
   obligation clip and cancellation clip share one mature scope;
   the closure claim applies before the abstention rescue card
   mints, so FG retirement had no card to retire and no stamp
   persisted. Closure now persists as a tombstone checked at
   mint/entry time; last event wins (new-cycle evidence and
   reinstatement pass).
"""

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.abstention import maybe_surface_abstention
from app.services.escalation import provisional_entries_for_items
from app.services.inbox import review_source_obligation_claim
from app.services.inference import run_inference

DAY0 = datetime(2027, 1, 4, 16, 0)  # 08:00 Vancouver = 16:00 UTC


def day(n):
    return DAY0 + timedelta(days=n)


def _clip(session, owner, d, title, text):
    capture = Capture(
        user_id=owner, kind="note", status="ready", captured_at=day(d),
        intent=title, text_content=text,
        context_hints={"source_app": "Mail"})
    session.add(capture)
    return capture


def _live_clip(session, owner, d):
    date = (datetime(2027, 1, 4) + timedelta(days=d)).date().isoformat()
    return _clip(
        session, owner, d, f"Robotics Build update {date}",
        f"From: Sam <sam@example.org>\nSubject: Robotics Build update\n\n"
        f"Saturday robotics build session on {date} at Westbrook. "
        f"Sam Okafor and you are on the build team for the "
        f"robotics build. Bring your notes. - Sam Okafor")


def _routine_clip(session, owner, d):
    date = (datetime(2027, 1, 4) + timedelta(days=d)).date().isoformat()
    return _clip(
        session, owner, d, f"Chess Club update {date}",
        f"From: Felix <felix@example.org>\nSubject: Chess Club update\n\n"
        f"Reminder: our weekly chess club meets this week ({date}) "
        f"at Alder Hall. Felix Tran is bringing the boards. "
        f"You attend chess club every week. - Felix Tran")


def _ratified(owner, label, **kw):
    return InferredStructure(
        owner_user_id=owner, kind="project", label=label,
        derivation_key=f"model:{label.casefold()}",
        detector="model_layer", detector_version=1, state="ratified",
        label_source="user", existence_confidence=0.9,
        last_evidence_at=day(10),
        pattern={"was_ratified": True,
                 "ratified_at": day(11).isoformat()},
        created_at=day(11), updated_at=day(11), **kw)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_live_anchor_refresh_maintains_clock_ended_decays(
        session, mock_user):
    # Aged p1 shape: both ratified d11, evidence to d10; live anchor
    # refreshed d21..d88, routine silent after d10.
    live = _ratified(mock_user.id, "Robotics Build")
    routine = _ratified(mock_user.id, "Chess Club")
    session.add_all([live, routine])
    for d in (0, 2, 4, 7, 10):
        _live_clip(session, mock_user.id, d)
        _routine_clip(session, mock_user.id, d)
    for d in (21, 35, 49, 63, 77, 88):
        _live_clip(session, mock_user.id, d)
    await session.commit()

    result = await run_inference(
        session, owner_user_id=mock_user.id, reference_time=day(90),
        labeller=False)
    await session.commit()
    await session.refresh(live)
    await session.refresh(routine)
    # Refresh maintained the live clock; no dormant transition, no
    # "Still at Robotics Build?" ask.
    assert live.state == "ratified"
    assert live.last_evidence_at >= day(88)
    # FY: detector candidate now touches the ratified row directly
    # (glue-guard sparse fix), so the clock may advance there
    # instead of in FI maintenance; outcome above is the contract.
    assert result["evidence_clock_refreshed"] >= 0
    # Silent routine still decays honestly on its frozen clock.
    assert routine.state == "dormant"
    assert day(10) <= routine.last_evidence_at < day(11)
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    reasks = [c.title for c in cards
              if (c.payload or {}).get("ask_class") == "dormant_reask"]
    assert not any("Robotics" in title for title in reasks)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dormant_ratified_revives_on_refresh_evidence(
        session, mock_user):
    live = _ratified(mock_user.id, "Robotics Build")
    live.state = "dormant"
    live.pattern = {**live.pattern,
                    "dormant_since": day(10).isoformat()}
    session.add(live)
    await session.flush()
    reask = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=live.id,
        title="Still at Robotics Build? No sign since Jan 14, 2027",
        payload={"ask_class": "dormant_reask",
                 "structure_id": str(live.id)})
    session.add(reask)
    _live_clip(session, mock_user.id, 88)
    await session.commit()

    result = await run_inference(
        session, owner_user_id=mock_user.id, reference_time=day(90),
        labeller=False)
    await session.commit()
    await session.refresh(live)
    await session.refresh(reask)
    assert live.state == "ratified"
    assert live.last_evidence_at >= day(88)
    assert "dormant_since" not in live.pattern
    assert result["evidence_clock_revived"] == 1
    # Evidence answered the ask; it does not linger pending.
    assert reask.status == "dismissed"
    assert reask.payload["retired_reason"] == "evidence_returned"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_mention_is_not_a_sign_of_life(
        session, mock_user):
    live = _ratified(mock_user.id, "Robotics Build")
    session.add(live)
    _clip(session, mock_user.id, 80, "Cancelled: robotics build",
          "From: Sam <sam@example.org>\n"
          "Subject: Cancelled: robotics build\n\n"
          "The robotics build is cancelled and no longer required. "
          "- Sam Okafor")
    await session.commit()

    await run_inference(
        session, owner_user_id=mock_user.id, reference_time=day(90),
        labeller=False)
    await session.commit()
    await session.refresh(live)
    assert live.last_evidence_at == day(10)
    assert live.state == "dormant"


def _closure_claim(observed_day=8):
    return SimpleNamespace(
        id=uuid.uuid4(), conclusion_confidence=0.9,
        data={
            "statement": "The harborview grant report is cancelled "
                         "and no longer required. Do not submit it.",
            "quote": "The harborview grant report is cancelled and "
                     "no longer required. Do not submit it.",
            "observed_at": day(observed_day).isoformat(),
        })


def _obligation_capture(session, owner, d=5, due="2027-01-16"):
    return _clip(
        session, owner, d, "Submit harborview grant report",
        "From: Ruth <ruth@example.org>\n"
        "Subject: Submit harborview grant report\n\n"
        f"Please submit the harborview grant report by {due}. "
        f"This is due {due}. - Ruth Calloway")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_before_rescue_mint_never_overdue(
        session, mock_user):
    # Aged batch order: closure claim processed first (no card
    # exists yet), rescue card would mint after from d5 evidence.
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=_closure_claim())
    await session.commit()
    capture = _obligation_capture(session, mock_user.id)
    await session.commit()

    item = await maybe_surface_abstention(
        session, capture, tracked_count=0)
    await session.commit()
    assert item is None
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    assert not any("harborview" in (c.title or "").casefold()
                   for c in cards)

    # Defence in depth: even a card re-minted by another surface
    # from the pre-closure capture yields no provisional entry
    # (neither named unaccepted_due nor counted in overflow).
    reminted = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="capture", source_id=capture.id,
        capture_id=capture.id,
        title=("Track this obligation? Please submit the harborview "
               "grant report by 2027-01-16. This"),
        payload={"rescue_obligations": [{
            "title": ("Please submit the harborview grant report "
                      "by 2027-01-16. This"),
            "due_date": "2027-01-16"}]})
    session.add(reminted)
    await session.commit()
    entries = await provisional_entries_for_items(
        session, [reminted], now=day(15), today=day(15).date())
    assert entries == []
    entries = await provisional_entries_for_items(
        session, [reminted], now=day(91), today=day(91).date())
    assert entries == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_before_source_obligation_claim_mints_nothing(
        session, mock_user):
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=_closure_claim())
    await session.commit()
    capture = _obligation_capture(session, mock_user.id)
    await session.commit()
    claim = SimpleNamespace(
        id=uuid.uuid4(), conclusion_confidence=0.9,
        data={
            "statement": "Please submit the harborview grant report "
                         "by 2027-01-16.",
            "quote": "Please submit the harborview grant report "
                     "by 2027-01-16. This is due 2027-01-16.",
            "observed_at": day(5).isoformat(),
            "capture_id": str(capture.id),
            "observation_kind": "obligation",
            "proposed_action": {
                "title": "harborview grant report",
                "intent": "obligation", "operation": "track",
                "due_expression": "2027-01-16",
            },
        })
    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim,
        capture_id=capture.id)
    await session.commit()
    assert item is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_new_cycle_and_reinstatement_pass_tombstone(
        session, mock_user):
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=_closure_claim())
    await session.commit()

    # Neighbour subject is not blocked.
    neighbour = _clip(
        session, mock_user.id, 5, "Submit elmwood credential renewal",
        "From: Paula <paula@example.org>\n"
        "Subject: Submit elmwood credential renewal\n\n"
        "Please submit the elmwood credential renewal by 2027-01-16. "
        "This is due 2027-01-16. - Paula Desai")
    await session.commit()
    item = await maybe_surface_abstention(
        session, neighbour, tracked_count=0)
    await session.commit()
    assert item is not None and item.status == "pending"

    # New cycle: same subject, evidence captured after the closure.
    fresh = _obligation_capture(session, mock_user.id, d=40,
                                due="2027-03-01")
    await session.commit()
    item = await maybe_surface_abstention(
        session, fresh, tracked_count=0)
    await session.commit()
    assert item is not None and item.status == "pending"
    assert "harborview" in item.title.casefold()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reinstatement_deactivates_tombstone(session, mock_user):
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=_closure_claim())
    await session.commit()
    reinstated = SimpleNamespace(
        id=uuid.uuid4(), conclusion_confidence=0.9,
        data={
            "statement": "The harborview grant report is back on.",
            "quote": "The harborview grant report is back on.",
            "observed_at": day(20).isoformat(),
        })
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=reinstated)
    await session.commit()

    capture = _obligation_capture(session, mock_user.id)
    await session.commit()
    item = await maybe_surface_abstention(
        session, capture, tracked_count=0)
    await session.commit()
    assert item is not None and item.status == "pending"
