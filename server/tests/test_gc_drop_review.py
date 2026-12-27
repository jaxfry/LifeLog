"""GC: confident-drop over-drop repair (panel c36 top).

c36 in-product p2 F1 .114-.257 every arm (role/project 0/0
held-out) vs replay .631: replay's true facets were already
ratified (judge-excluded) and summary-cited; in-product the
carding gate exposes them pre-ratification to nightly re-judging
where drop is absorbing but keep was not sticky, merge_into could
name a nightly-only survivor that never persists, and screened-out
evidence read as "no cited evidence" (208/398 judge-drops).
These tests pin: sticky keep + stamp hysteresis, second-opinion
adjudication of named/thin confident drops (texture drops stay
one-verdict), live-survivor merge guard, and uncertain->ask gate
softening. Synthetic only, fake model, no network.
"""

import json
import uuid
from datetime import datetime

import pytest

from app.models.auth import User
from app.models.inference import InferredStructure
from app.services.inference import proposal_quality_holds
from app.services.model_layer import (
    EvidenceItem,
    FakeModelClient,
    apply_standing_judge_verdicts,
    build_evidence_packet,
    candidates_from_deterministic,
    drop_needs_second_opinion,
    run_nightly,
    standing_judge_items,
)

NOW = datetime(2027, 1, 10, 3, 0)


async def _user(session):
    user = User(id=uuid.uuid4(), username="gc", is_superuser=False,
                is_active=True, hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    return user


def _structure(owner_id, kind, label, state="proposed",
               label_source="llm", pattern=None, days=6):
    row = InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label,
        derivation_key=f"gc:{kind}:{label.casefold()}",
        detector="project", state=state, label_source=label_source,
        existence_confidence=0.85, label_confidence=0.8,
        evidence_day_count=days, pattern=pattern or {})
    row.id = uuid.uuid4()
    return row


def _packet(rows):
    items = [EvidenceItem(
        "src-1", "Sunshine Daycare drop-off for Noah",
        source_kind="calendar", subject_kind="self")]
    candidates = candidates_from_deterministic([{
        "id": str(r.id), "kind": r.kind, "label": r.label,
        "evidence_refs": ["src-1"], "count": r.evidence_day_count,
        "source_kinds": ["calendar"], "state": r.state,
        "label_source": r.label_source, "detector": r.detector,
        "evidence_holds": (r.pattern or {}).get("evidence_holds") or [],
        "judge_verdict": ((r.pattern or {}).get("judge") or {}).get(
            "verdict"),
        "judge_evidence_days": ((r.pattern or {}).get("judge")
                                or {}).get("evidence_days"),
    } for r in rows])
    return build_evidence_packet(items, candidates=candidates)


@pytest.mark.unit
def test_sticky_keep_and_stamp_hysteresis():
    owner = uuid.uuid4()
    kept = _structure(owner, "project", "Alpha Robotics", pattern={
        "judge": {"verdict": "keep", "evidence_days": 3}})
    unc_same = _structure(owner, "project", "Nova Packaging", days=4,
                          pattern={"judge": {
                              "verdict": "uncertain",
                              "evidence_days": 4}})
    unc_grown = _structure(owner, "project", "Bargaining Committee", days=7,
                           pattern={"judge": {
                               "verdict": "uncertain",
                               "evidence_days": 4}})
    review = _structure(owner, "employment", "Sunshine Daycare",
                        pattern={"judge": {
                            "verdict": "drop_review",
                            "evidence_days": 6}})
    fresh = _structure(owner, "person", "J. Whitfield")
    labels = [i["label"] for i in standing_judge_items(_packet(
        [kept, unc_same, unc_grown, review, fresh]))]
    # Keep is sticky; uncertain re-judges only on new evidence
    # days; a pending drop review retries.
    assert labels == ["Bargaining Committee", "Sunshine Daycare",
                      "J. Whitfield"]


@pytest.mark.unit
def test_drop_review_eligibility_floors():
    named = {"kind": "employment", "label": "Sunshine Daycare",
             "evidence_days": 6, "evidence_holds": []}
    assert drop_needs_second_opinion(named)
    assert drop_needs_second_opinion(
        {"kind": "person", "label": "J. Whitfield",
         "evidence_days": 3, "evidence_holds": []})
    # Texture shapes drop on one verdict, as before.
    assert not drop_needs_second_opinion(
        {"kind": "routine", "label": "Nurses Lounge · Mon/Thu 2:00",
         "evidence_days": 7, "evidence_holds": []})
    assert not drop_needs_second_opinion(
        {"kind": "place", "label": "Place 39EB",
         "evidence_days": 14, "evidence_holds": []})
    assert not drop_needs_second_opinion(
        {"kind": "person", "label": "Lurker42",
         "evidence_days": 14, "evidence_holds": ["weak_label"]})
    assert not drop_needs_second_opinion(
        {"kind": "person_circle", "label": "Circle: samp, lurker42",
         "evidence_days": 5, "evidence_holds": ["weak_label"]})
    # One-day mention: thin without recurrence drops freely.
    assert not drop_needs_second_opinion(
        {"kind": "project", "label": "Kids Songs",
         "evidence_days": 1, "evidence_holds": [],
         "source_kinds": ["sim.spotify", "capture"]})
    # Single-source named project = merchant/playlist texture;
    # multi-source named project gets the second opinion.
    assert not drop_needs_second_opinion(
        {"kind": "project", "label": "Tim Hortons",
         "evidence_days": 7, "evidence_holds": [],
         "source_kinds": ["sim.banking"]})
    assert drop_needs_second_opinion(
        {"kind": "project", "label": "Coding Club",
         "evidence_days": 3, "evidence_holds": [],
         "source_kinds": ["capture", "sim.discord"]})


@pytest.mark.asyncio
async def test_named_drop_deferred_then_second_opinion_rescues(session):
    user = await _user(session)
    daycare = _structure(user.id, "employment", "Sunshine Daycare")
    texture = _structure(
        user.id, "routine", "Anime Lounge · Mon/Thu 5:00-6:00",
        label_source="mechanical")
    session.add_all([daycare, texture])
    await session.commit()
    standing = standing_judge_items(_packet([daycare, texture]))
    counts = await apply_standing_judge_verdicts(
        session, user.id, standing, {"verdicts": [
            {"kind": "employment", "label": "Sunshine Daycare",
             "verdict": "drop", "reason": "only drop-off evidence"},
            {"kind": "routine",
             "label": "Anime Lounge · Mon/Thu 5:00-6:00",
             "verdict": "drop", "reason": "texture"},
        ]}, kept_labels=set(), now=NOW)
    await session.commit()
    assert counts["drop"] == 1 and counts["drop_deferred"] == 1
    await session.refresh(daycare)
    await session.refresh(texture)
    assert daycare.state == "candidate"  # not withdrawn yet
    assert daycare.pattern["judge"]["verdict"] == "drop_review"
    assert texture.state == "withdrawn"
    # Second opinion (final pass) overturns to uncertain -> ask.
    review = counts["drop_review_items"]
    assert review[0]["first_verdict"] == "drop"
    esc = await apply_standing_judge_verdicts(
        session, user.id, review, {"verdicts": [
            {"kind": "employment", "label": "Sunshine Daycare",
             "verdict": "uncertain", "reason": "named, recurring"},
        ]}, kept_labels=set(), now=NOW, final=True)
    await session.commit()
    assert esc["uncertain"] == 1 and esc["drop"] == 0
    await session.refresh(daycare)
    assert daycare.state == "candidate"
    assert daycare.pattern["judge"]["verdict"] == "uncertain"
    # Confirmed drop on the final pass does withdraw.
    esc2 = await apply_standing_judge_verdicts(
        session, user.id, review, {"verdicts": [
            {"kind": "employment", "label": "Sunshine Daycare",
             "verdict": "drop", "reason": "confirmed texture"},
        ]}, kept_labels=set(), now=NOW, final=True)
    await session.commit()
    assert esc2["drop"] == 1
    await session.refresh(daycare)
    assert daycare.state == "withdrawn"


@pytest.mark.asyncio
async def test_merge_survivor_must_be_live_row(session):
    user = await _user(session)
    daycare = _structure(user.id, "project", "Sunshine Daycare")
    twin = _structure(user.id, "person", "Fatima H")
    session.add_all([daycare, twin])
    await session.commit()
    standing = standing_judge_items(_packet([daycare, twin]))
    counts = await apply_standing_judge_verdicts(
        session, user.id, standing, {"verdicts": [
            # Survivor "Daycare" is a nightly-only proposal label:
            # merging into it made the facet vanish in c36.
            {"kind": "project", "label": "Sunshine Daycare",
             "verdict": "merge_into", "merge_into": "Daycare"},
            # Survivor is a live (ratified) row label: merges.
            {"kind": "person", "label": "Fatima H",
             "verdict": "merge_into", "merge_into": "Fatima Hassan"},
        ]}, kept_labels={"daycare", "fatima hassan"}, now=NOW,
        live_labels={"sunshine daycare", "fatima h", "fatima hassan"})
    await session.commit()
    assert counts["merge_into"] == 1 and counts["uncertain"] == 1
    await session.refresh(daycare)
    await session.refresh(twin)
    assert daycare.state == "candidate"
    assert daycare.pattern["judge"]["verdict"] == "uncertain"
    assert twin.state == "merged"


@pytest.mark.unit
def test_uncertain_asks_drop_review_held():
    owner = uuid.uuid4()
    unc = _structure(owner, "project", "Bargaining Committee", pattern={
        "judge": {"verdict": "uncertain", "evidence_days": 4}})
    assert "awaiting_judge" not in proposal_quality_holds(
        unc, judge_gate=True)
    pending = _structure(owner, "project", "Sunshine Daycare",
                         pattern={"judge": {
                             "verdict": "drop_review",
                             "evidence_days": 6}})
    assert "awaiting_judge" in proposal_quality_holds(
        pending, judge_gate=True)
    unjudged = _structure(owner, "project", "Hydro One")
    assert "awaiting_judge" in proposal_quality_holds(
        unjudged, judge_gate=True)


@pytest.mark.asyncio
async def test_run_nightly_second_opinion_overturns_drop(session):
    user = await _user(session)
    daycare = _structure(user.id, "employment", "Sunshine Daycare")
    session.add(daycare)
    await session.commit()
    packet = _packet([daycare])
    propose = json.dumps({"structures": [], "asks": []})
    judge = json.dumps({"verdicts": [
        {"kind": "employment", "label": "Sunshine Daycare",
         "verdict": "drop", "reason": "kind mismatch"}],
        "asks": [], "abstentions": []})
    review = json.dumps({"verdicts": [
        {"kind": "employment", "label": "Sunshine Daycare",
         "verdict": "keep", "reason": "named place, recurring"}],
        "asks": [], "abstentions": []})
    client = FakeModelClient([propose, judge, review])
    result = await run_nightly(session, user.id, packet, client,
                               now=NOW)
    await session.commit()
    assert result["status"] == "complete"
    assert client.purposes == [
        "nightly_inference", "nightly_judge",
        "nightly_judge_escalation"]
    assert result["judge"]["standing"]["drop_deferred"] == 1
    assert result["judge"]["standing"]["drop"] == 0
    assert result["judge"]["escalation"]["keep"] == 1
    await session.refresh(daycare)
    assert daycare.state == "candidate"
    assert daycare.pattern["judge"]["verdict"] == "keep"
    # The review prompt carries the first verdict + reason.
    assert "first_verdict" in client.prompts[2]
    assert "kind mismatch" in client.prompts[2]
