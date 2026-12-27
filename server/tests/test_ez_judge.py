"""EZ: judge/abstention layer between cheap propose and ask.

Measured on packs-c24 p1-p4 (pinned cheap model): propPrec
.559 -> .754, meanF1 .777 -> .774, asks 4.5 -> 2.25, wrong
merges 3 -> 0. These tests pin the deterministic application:
the judge verdicts, code decides; silence/invention never cards.
Synthetic only, fake model, no network.
"""

import json
import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.ownership import AgentAuditEvent
from app.services.model_layer import (
    EvidenceItem,
    FakeModelClient,
    ValidatedProposal,
    ValidationResult,
    apply_judge_verdicts,
    build_evidence_packet,
    build_judge_prompt,
    run_nightly,
)

NOW = datetime(2027, 1, 10, 3, 0)


def _prop(kind, label, user_only=False):
    return ValidatedProposal(
        kind=kind, label=label, status="current", confidence="likely",
        evidence_refs=["e0001"], source_refs=["src-1"], note="",
        user_only=user_only,
        user_only_reason="s1_never_model_decided" if user_only else None)


@pytest.mark.unit
def test_apply_judge_verdicts_fail_closed():
    validated = ValidationResult(
        accepted=[_prop("project", "Alpha Robotics"),
                  _prop("project", "Alpha Robotics Club"),
                  _prop("place", "Tim Hortons"),
                  _prop("routine", "Checking inbox"),
                  _prop("people", "Priya", user_only=True)],
        asks=[{"question": f"q{i}?", "why": ""} for i in range(5)])
    counts = apply_judge_verdicts(validated, {
        "verdicts": [
            {"kind": "project", "label": "Alpha Robotics",
             "verdict": "keep"},
            {"kind": "project", "label": "Alpha Robotics Club",
             "verdict": "merge_into", "merge_into": "Alpha Robotics"},
            {"kind": "place", "label": "Tim Hortons",
             "verdict": "drop", "reason": "shop texture"},
            # "Checking inbox" gets no verdict: silence is not a keep.
            {"kind": "people", "label": "Priya", "verdict": "drop"},
            {"kind": "project", "label": "Invented Thing",
             "verdict": "keep"},
        ],
        "asks": [{"question": f"ask{i}?", "why": "w"} for i in range(5)],
        "abstentions": [{"topic": "job", "why": "thin"}]})
    assert [p.label for p in validated.accepted] == [
        "Alpha Robotics", "Priya"]  # user-only never judge-dropped
    assert counts == {"keep": 1, "merge_into": 1, "drop": 1,
                      "no_verdict": 1, "uncertain": 0}  # FU
    reasons = {d["label"]: d["reason"] for d in validated.demoted}
    assert reasons["Alpha Robotics Club"] == "judge_merge_into"
    assert reasons["Tim Hortons"] == "judge_drop"
    assert reasons["Checking inbox"] == "judge_no_verdict"
    assert len(validated.asks) == 3  # batched
    assert validated.abstentions[-1]["topic"] == "job"


@pytest.mark.unit
def test_apply_judge_merge_into_non_survivor_drops():
    validated = ValidationResult(accepted=[
        _prop("project", "Alpha"), _prop("project", "Alpha Two")])
    apply_judge_verdicts(validated, {"verdicts": [
        {"kind": "project", "label": "Alpha", "verdict": "drop"},
        {"kind": "project", "label": "Alpha Two",
         "verdict": "merge_into", "merge_into": "Alpha"}]})
    assert validated.accepted == []


@pytest.mark.unit
def test_judge_prompt_carries_cited_evidence_only():
    packet = build_evidence_packet([
        EvidenceItem("src-1", "Alpha Robotics meeting Tuesdays",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-2", "UNRELATEDCANARY grocery list",
                     source_kind="note", subject_kind="self")])
    validated = ValidationResult(accepted=[_prop("project",
                                                 "Alpha Robotics")])
    prompt = build_judge_prompt(validated, packet)
    assert "Alpha Robotics meeting" in prompt
    assert "UNRELATEDCANARY" not in prompt


def _packet():
    return build_evidence_packet([
        EvidenceItem("src-1", "Alpha Robotics meeting Tuesdays with Priya",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-2", "Alpha Robotics build log, Priya reviewed",
                     source_kind="email", subject_kind="self"),
        EvidenceItem("src-3", "Tim Hortons coffee purchase",
                     source_kind="banking", subject_kind="self")])


async def _user(session):
    user = User(id=uuid.uuid4(), username="ez", is_superuser=False,
                is_active=True, hashed_password="x")
    session.add(user)
    await session.commit()
    return user


_PROPOSE = json.dumps({"structures": [
    {"kind": "project", "label": "Alpha Robotics", "status": "current",
     "confidence": "likely", "evidence": ["e0001", "e0002"],
     "note": "weekly"},
    {"kind": "place", "label": "Tim Hortons", "status": "current",
     "confidence": "likely", "evidence": ["e0003"], "note": "coffee"}],
    "asks": [{"question": "What is your job?", "why": "unknown"}]})


@pytest.mark.asyncio
async def test_run_nightly_judge_drops_texture_before_card(session):
    user = await _user(session)
    judge = json.dumps({"verdicts": [
        {"kind": "project", "label": "Alpha Robotics",
         "verdict": "keep", "merge_into": None, "reason": "recurring"},
        {"kind": "place", "label": "Tim Hortons", "verdict": "drop",
         "merge_into": None, "reason": "shop texture"}],
        "asks": [], "abstentions": []})
    client = FakeModelClient([_PROPOSE, judge])
    result = await run_nightly(session, user.id, _packet(), client,
                               now=NOW)
    await session.commit()
    assert result["status"] == "complete" and result["cards"] == 1
    # FU: counts gain uncertain + standing sub-counts.
    assert result["judge"]["keep"] == 1
    assert result["judge"]["drop"] == 1
    assert result["judge"]["standing"]["no_verdict"] == 0
    assert client.purposes == ["nightly_inference", "nightly_judge"]
    cards = list((await session.execute(select(ReviewItem))).scalars())
    assert [c.title for c in cards] == ["Alpha Robotics"]
    audits = list((await session.execute(
        select(AgentAuditEvent))).scalars())
    judge_egress = [a for a in audits if a.action == "model_egress"
                    and a.detail.get("purpose") == "nightly_judge"]
    assert len(judge_egress) == 1
    assert "Alpha" not in json.dumps(judge_egress[0].detail)


@pytest.mark.asyncio
async def test_run_nightly_judge_invalid_queues_no_cards(session):
    user = await _user(session)
    client = FakeModelClient([_PROPOSE, "not json at all"])
    result = await run_nightly(session, user.id, _packet(), client,
                               now=NOW)
    await session.commit()
    assert result["status"] == "queued" and result["cards"] == 0
    assert list((await session.execute(
        select(ReviewItem))).scalars()) == []
