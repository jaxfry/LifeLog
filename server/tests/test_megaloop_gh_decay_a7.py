"""GH decay firing + A7 judge-drop override (c36).

Decay: aged waiting_by_reason={} every checkpoint, p1 A5 FAIL
(decayed+suppressed d60=0) while pile converged 5->1 by
withdrawal. Trace: suppression partitioned before decay at the
identical tiers (stale_low_value = 45d/<0.70 decay tier; det
expiry mint+14d = weak decay opening), and withdrawal stamps /
age buckets / stale-weak were absent from aged evidence.
A7 p2: St Mary structured d14, evidence to Apr 2, existence
.740->.839, withdrawn every checkpoint. Trace: kind=project,
FU standing judge drops it as org-echo, no keeper to merge
into, card retired before triage, refresh re-adjudicates and
re-drops. Label preserved rules out sensitive screen.
Synthetic only; silence ratifies nothing, privacy never weakens.
"""

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.ask_quality import ask_load_gate, plan_asks
from app.services.inference import (
    judge_drop_overridden_by_evidence,
    proposal_quality_holds,
    run_inference,
)
from app.services.model_layer import (
    EvidenceItem,
    apply_standing_judge_verdicts,
    build_evidence_packet,
    candidates_from_deterministic,
    standing_judge_items,
)

NOW = datetime(2027, 4, 2, 12, 0)
DAY0 = datetime(2027, 1, 4, 13, 0)


def _item(kind, title, *, age_days=0, confidence=None, payload=None,
          expires_at=None, priority="normal"):
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, title=title, payload=payload or {},
        confidence=confidence, priority=priority, consequential=False,
        source_type="test", source_id=uuid.uuid4(),
        expires_at=expires_at,
        created_at=NOW - timedelta(days=age_days), status="pending")


def test_decay_bucket_fires_for_stale_and_expired_weak_rows():
    # Aged p2 Kiln shape: non-consequential, 60d, conf<0.70 was
    # suppressed stale_low_value, never waiting-decayed.
    kiln = _item("inferred_structure", "Kiln House", age_days=60,
                 confidence=0.6,
                 payload={"kind": "place", "label": "Kiln House"})
    # Det weak card: expires mint+14d exactly when weak decay
    # opens; expired suppression preempted the bucket.
    weak = _item("inferred_structure", "Maybe a routine",
                 age_days=20, confidence=0.35,
                 payload={"kind": "routine", "label": "Maybe"},
                 expires_at=NOW - timedelta(days=6))
    # Answered is moot, not decay: suppression still wins.
    answered = _item("claim_confirmation", "Answered", age_days=60,
                     confidence=0.3,
                     payload={"answered_by_data": True})
    # Exempt attribution never decays at any age.
    attribution = _item("attribution_correction", "Yours?",
                        age_days=200, confidence=0.2,
                        payload={"held_count": 2})
    plan = plan_asks([kiln, weak, answered, attribution], now=NOW)
    buckets = {c.representative.title: c.bucket_reason
               for c in plan.cards + plan.waiting}
    assert buckets["Kiln House"] == "decayed"
    assert buckets["Maybe a routine"] == "decayed"
    assert buckets["Yours?"] == "front"
    assert plan.suppressed_reasons == {
        str(answered.id): "answered_by_data"}
    acct = plan.accounting()
    assert acct["waiting_by_reason"] == {"decayed": 2}
    assert acct["decay_fired_rows"] == 2
    assert acct["stale_weak_pending"] == 0
    assert acct["accounted_rows"] == acct["pending_rows"] == 4


def test_ask_load_decay_measured_at_30d_steady_span():
    # 14d: age gate cannot cross, honestly unmeasured.
    ok14 = ask_load_gate(pending_rows=21, days_span=14,
                         decayed_cards=0, withdrawn_decay_rows=0,
                         stale_weak_pending=0)
    assert ok14["status"] == "PASS"
    assert ok14["decay_measured"] is False
    # 30d steady: weak tier crossed; never-fired is a FAIL.
    dead30 = ask_load_gate(pending_rows=20, days_span=30,
                           decayed_cards=0, withdrawn_decay_rows=0,
                           stale_weak_pending=0)
    assert dead30["status"] == "FAIL"
    assert dead30["decay_measured"] is True
    assert dead30["pending_bound"] == 25
    # Fired at 30d; weak forgiveness (45d) not yet judged.
    live30 = ask_load_gate(pending_rows=20, days_span=30,
                           decayed_cards=3, withdrawn_decay_rows=2,
                           stale_weak_pending=1)
    assert live30["status"] == "PASS"
    # At 90d stale-weak past forgiveness still fails.
    stale90 = ask_load_gate(pending_rows=3, days_span=90,
                            decayed_cards=1, withdrawn_decay_rows=4,
                            stale_weak_pending=1)
    assert stale90["status"] == "FAIL"


def test_judge_drop_override_thresholds():
    assert judge_drop_overridden_by_evidence(0.74, 5, 2)
    assert not judge_drop_overridden_by_evidence(0.69, 5, 2)
    assert not judge_drop_overridden_by_evidence(0.9, 3, 2)
    assert not judge_drop_overridden_by_evidence(0.9, 6, 30)
    assert not judge_drop_overridden_by_evidence(0.9, 6, None)


def _structure(owner_id, label, *, existence=0.85, days=6,
               last_evidence=None, pattern=None):
    return InferredStructure(
        owner_user_id=owner_id, kind="project", label=label,
        derivation_key=f"gh:project:{label.casefold()}",
        detector="project", state="proposed",
        label_source="mechanical",
        existence_confidence=existence, label_confidence=0.8,
        evidence_day_count=days, pattern=pattern or {},
        last_evidence_at=last_evidence)


def _standing(rows):
    items = [EvidenceItem(
        "src-1", "Night shift rotation", source_kind="calendar",
        subject_kind="self")]
    candidates = candidates_from_deterministic([{
        "id": str(r.id), "kind": r.kind, "label": r.label,
        "evidence_refs": ["src-1"], "count": r.evidence_day_count,
        "source_kinds": ["calendar"], "state": r.state,
        "label_source": r.label_source, "detector": r.detector,
    } for r in rows])
    packet = build_evidence_packet(items, candidates=candidates)
    return standing_judge_items(packet)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_standing_drop_overridden_by_fresh_evidence(session):
    user = User(id=uuid.uuid4(), username="gh", is_superuser=False,
                is_active=True, hashed_password="x")
    session.add(user)
    await session.commit()
    live = _structure(user.id, "St Mary Hospital", existence=0.8,
                      days=6, last_evidence=NOW - timedelta(days=2))
    junk = _structure(user.id, "Anime Lounge", existence=0.85,
                      days=6, last_evidence=None)
    session.add_all([live, junk])
    await session.flush()
    card = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=live.id,
        title="St Mary Hospital is a real project", status="pending")
    session.add(card)
    await session.commit()
    counts = await apply_standing_judge_verdicts(
        session, user.id, _standing([live, junk]), {"verdicts": [
            {"kind": "project", "label": "St Mary Hospital",
             "verdict": "drop", "reason": "org echo"},
            {"kind": "project", "label": "Anime Lounge",
             "verdict": "drop", "reason": "texture"},
        ]}, kept_labels=set(), now=NOW)
    await session.commit()
    assert counts["drop_overridden_evidence"] == 1
    assert counts["drop"] == 1
    assert counts["cards_retired"] == 0
    await session.refresh(live)
    await session.refresh(junk)
    await session.refresh(card)
    # Live anchor: proposed for owner decision, never ratified
    # by silence, card survives for triage to accept/reject.
    assert live.state == "proposed"
    assert live.pattern["judge_drop_overridden"]["reason"] == \
        "strong_fresh_structured_evidence"
    assert card.status == "pending"
    assert junk.state == "withdrawn"
    assert junk.pattern["withdrawn_reason"] == "judge_drop"
    # Overridden row cards despite judge gate; plain drop holds.
    assert "awaiting_judge" not in proposal_quality_holds(
        live, judge_gate=True)


def _clip(session, owner, d, title, text):
    session.add(Capture(
        user_id=owner, kind="note", status="ready",
        captured_at=DAY0 + timedelta(days=d), intent=title,
        text_content=text, context_hints={"source_app": "Mail"}))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a7_judge_dropped_live_anchor_revives_on_refresh(
        session, mock_user):
    # Aged p2 sparse shape + judge drop stamp + refresh clip:
    # inference must not keep it withdrawn (c36 every checkpoint).
    for d in (0, 2, 4, 7, 10):
        date_s = (DAY0 + timedelta(days=d)).date().isoformat()
        _clip(session, mock_user.id, d,
              f"St Mary Hospital update {date_s}",
              "From: Fatima Noor <fatima@example.org>\n"
              "Subject: St Mary Hospital update\n\n"
              f"Your night shift at St Mary Hospital on {date_s}. "
              "Fatima Noor is on the same rotation at St Mary "
              "Hospital with you. - Fatima Noor")
        _clip(session, mock_user.id, d,
              f"Pottery Class update {date_s}",
              "From: Jonas Weber <jonas@example.org>\n"
              "Subject: Pottery Class update\n\n"
              f"Reminder: our weekly pottery class meets ({date_s}) "
              "at Kiln House. Jonas Weber is bringing the clay. "
              "You attend pottery class every week. - Jonas Weber")
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=DAY0 + timedelta(days=14),
                        labeller=False)
    await session.commit()
    rows = list((await session.execute(
        select(InferredStructure))).scalars())
    live = next(r for r in rows
                if "st mary hospital" in r.label.casefold())
    assert live.existence_confidence >= 0.70, live.existence_confidence
    assert live.evidence_day_count >= 4
    # Simulate FU standing judge drop at d14 + card retirement.
    live.state = "withdrawn"
    live.pattern = {**(live.pattern or {}),
                    "judge": {"verdict": "drop",
                              "evidence_days":
                                  live.evidence_day_count},
                    "withdrawn_reason": "judge_drop"}
    session.add(live)
    await session.commit()
    # Refresh evidence d21, checkpoint inference d22.
    _clip(session, mock_user.id, 21, "St Mary Hospital update",
          "From: Fatima Noor <fatima@example.org>\n"
          "Subject: St Mary Hospital update\n\n"
          "Your night shift at St Mary Hospital. Fatima Noor is "
          "on the same rotation at St Mary Hospital with you. "
          "- Fatima Noor")
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=DAY0 + timedelta(days=22),
                        labeller=False)
    await session.commit()
    await session.refresh(live)
    assert live.state in {"proposed", "candidate"}, live.state
    assert live.pattern.get("judge_drop_overridden")
    assert "withdrawn_reason" not in (live.pattern or {})
