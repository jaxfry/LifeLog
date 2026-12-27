"""FU: precision/escalation -- standing-pile judge transfer repair.

EZ pack judge (.559->.754) verdict-ed only new nightly proposals;
the asked/scored set is the cumulative deterministic pile (c35:
routine det 5/73 matched, place 0/34, project 20/74, candidate
1/61). These tests pin: standing verdict application (drop
withdraws + retires card, merge merges, uncertain abstains then
escalates, no-verdict untouched, ratified/user never touched),
tier-0 label-shape holds, and the judge-gated carding hold.
Synthetic only, fake model, no network.
"""

import json
import uuid
from datetime import datetime

import pytest

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.inference import proposal_quality_holds
from app.services.model_layer import (
    EvidenceItem,
    FakeModelClient,
    ValidationResult,
    apply_standing_judge_verdicts,
    build_escalation_prompt,
    build_evidence_packet,
    build_judge_prompt,
    candidates_from_deterministic,
    run_nightly,
    standing_judge_items,
)

NOW = datetime(2027, 1, 10, 3, 0)


async def _user(session):
    user = User(id=uuid.uuid4(), username="fu", is_superuser=False,
                is_active=True, hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    return user


def _structure(owner_id, kind, label, state="proposed",
               label_source="mechanical", pattern=None):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label,
        derivation_key=f"fu:{kind}:{label.casefold()}",
        detector="routine" if kind == "routine" else "project",
        state=state, label_source=label_source,
        existence_confidence=0.85, label_confidence=0.8,
        evidence_day_count=6, pattern=pattern or {})


def _packet_with_standing(rows):
    items = [EvidenceItem(
        "src-1", "Alpha Robotics meeting Tuesdays with Priya",
        source_kind="calendar", subject_kind="self")]
    candidates = candidates_from_deterministic([{
        "id": str(r.id), "kind": r.kind, "label": r.label,
        "evidence_refs": ["src-1"], "count": 6,
        "source_kinds": ["calendar"], "state": r.state,
        "label_source": r.label_source, "detector": r.detector,
        "descriptive": (r.pattern or {}).get("descriptive"),
        "evidence_holds": (r.pattern or {}).get("evidence_holds") or [],
    } for r in rows])
    return build_evidence_packet(items, candidates=candidates)


@pytest.mark.unit
def test_standing_items_exclude_ratified_and_user():
    rows = [
        _structure(uuid.uuid4(), "project", "Alpha Robotics"),
        _structure(uuid.uuid4(), "project", "Ratified Thing",
                   state="ratified"),
        _structure(uuid.uuid4(), "routine", "User Named",
                   label_source="user"),
        _structure(uuid.uuid4(), "place", "Place DC52",
                   state="candidate"),
    ]
    for row in rows:
        row.id = uuid.uuid4()
    packet = _packet_with_standing(rows)
    labels = [i["label"] for i in standing_judge_items(packet)]
    assert labels == ["Alpha Robotics", "Place DC52"]
    prompt = build_judge_prompt(ValidationResult(), packet,
                                standing_judge_items(packet))
    assert '"source": "standing"' in prompt
    assert "Ratified Thing" not in prompt
    assert "uncertain" in prompt


@pytest.mark.asyncio
async def test_standing_verdicts_withdraw_merge_keep_uncertain(session):
    user = await _user(session)
    keep = _structure(user.id, "project", "Alpha Robotics")
    junk = _structure(user.id, "routine",
                      "Anime Lounge · Mon/Thu 5:00-6:00")
    twin = _structure(user.id, "routine", "Alpha Robotics Club")
    amb = _structure(user.id, "project", "Nova Packaging")
    silent = _structure(user.id, "project", "Unjudged Thing")
    session.add_all([keep, junk, twin, amb, silent])
    await session.flush()
    card = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=junk.id,
        title="Anime Lounge is a real routine", status="pending")
    session.add(card)
    await session.commit()
    rows = [keep, junk, twin, amb, silent]
    packet = _packet_with_standing(rows)
    standing = standing_judge_items(packet)
    counts = await apply_standing_judge_verdicts(
        session, user.id, standing, {"verdicts": [
            {"kind": "project", "label": "Alpha Robotics",
             "verdict": "keep", "reason": "recurring"},
            {"kind": "routine",
             "label": "Anime Lounge · Mon/Thu 5:00-6:00",
             "verdict": "drop", "reason": "texture"},
            {"kind": "routine", "label": "Alpha Robotics Club",
             "verdict": "merge_into", "merge_into": "Alpha Robotics"},
            {"kind": "project", "label": "Nova Packaging",
             "verdict": "uncertain", "reason": "thin"},
            # Unjudged Thing: no verdict, untouched.
        ]}, kept_labels={"alpha robotics"}, now=NOW)
    await session.commit()
    assert counts["keep"] == counts["drop"] == 1
    assert counts["merge_into"] == counts["uncertain"] == 1
    assert counts["no_verdict"] == 1
    assert counts["cards_retired"] == 1
    assert [i["label"] for i in counts["uncertain_items"]] == [
        "Nova Packaging"]
    for row in rows:
        await session.refresh(row)
    assert keep.state == "proposed"
    assert keep.pattern["judge"]["verdict"] == "keep"
    assert junk.state == "withdrawn"
    assert junk.pattern["withdrawn_reason"] == "judge_drop"
    assert twin.state == "merged"
    assert amb.state == "candidate"  # abstain unasked, not withdrawn
    assert silent.state == "proposed"
    await session.refresh(card)
    assert card.status == "dismissed"
    assert card.payload["retired_reason"] == "judge_drop"


@pytest.mark.asyncio
async def test_run_nightly_escalates_uncertain_standing(session):
    user = await _user(session)
    amb = _structure(user.id, "project", "Nova Packaging")
    session.add(amb)
    await session.flush()
    packet = _packet_with_standing([amb])
    propose = json.dumps({"structures": [], "asks": []})
    judge = json.dumps({"verdicts": [
        {"kind": "project", "label": "Nova Packaging",
         "verdict": "uncertain", "reason": "thin"}],
        "asks": [], "abstentions": []})
    escalation = json.dumps({"verdicts": [
        {"kind": "project", "label": "Nova Packaging",
         "verdict": "keep", "reason": "full packet supports"}],
        "asks": [], "abstentions": []})
    client = FakeModelClient([propose, judge, escalation])
    result = await run_nightly(session, user.id, packet, client,
                               now=NOW)
    await session.commit()
    assert result["status"] == "complete"
    assert client.purposes == [
        "nightly_inference", "nightly_judge",
        "nightly_judge_escalation"]
    assert result["judge"]["standing"]["uncertain"] == 1
    assert result["judge"]["escalation"]["keep"] == 1
    await session.refresh(amb)
    assert amb.pattern["judge"]["verdict"] == "keep"
    # Escalation prompt carries the full screened packet.
    esc_prompt = build_escalation_prompt(
        [{"kind": "project", "label": "Nova Packaging"}], packet)
    assert "Alpha Robotics meeting" in esc_prompt


@pytest.mark.unit
def test_tier0_and_judge_gate_holds():
    owner = uuid.uuid4()
    hash_place = _structure(owner, "place", "Place DC52")
    assert "unnamed_place" in proposal_quality_holds(hash_place)
    named_place = _structure(owner, "place", "Kumon Centre",
                             label_source="llm")
    assert "unnamed_place" not in proposal_quality_holds(named_place)
    circle = _structure(owner, "person_circle",
                        "Circle: lurker42, samp",
                        pattern={"evidence_holds": ["weak_label"]})
    assert "weak_circle_label" in proposal_quality_holds(circle)
    # Judge gate: gated kinds need a keep stamp when lane enabled;
    # lane off (cold) and person/org kinds are not held.
    project = _structure(owner, "project", "Anime Lounge")
    assert "awaiting_judge" in proposal_quality_holds(
        project, judge_gate=True)
    assert "awaiting_judge" not in proposal_quality_holds(project)
    kept = _structure(owner, "project", "Alpha Robotics",
                      pattern={"judge": {"verdict": "keep"}})
    assert "awaiting_judge" not in proposal_quality_holds(
        kept, judge_gate=True)
    person = _structure(owner, "person", "Priya N")
    assert "awaiting_judge" not in proposal_quality_holds(
        person, judge_gate=True)
    llm_project = _structure(owner, "project", "Physics Lab",
                             label_source="llm")
    assert "awaiting_judge" in proposal_quality_holds(
        llm_project, judge_gate=True)  # labelling is not judging
