"""EF: arm-B packet shape in-product. Synthetic, fake/no network."""

import pytest

import json
import uuid
from datetime import datetime

from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.services.model_layer import (
    MAX_ASKS_PER_RUN,
    MAX_STRUCTURES_PER_RUN,
    EvidenceItem,
    FakeModelClient,
    build_evidence_packet,
    build_prompt,
    candidates_from_deterministic,
    collect_corrections,
    run_nightly,
    validate_proposals,
)


def _items():
    rows = []
    for day in ("2027-01-04", "2027-01-05", "2027-01-06"):
        rows.append(EvidenceItem(
            f"gym-{day}", "Gym before school", source_kind="calendar",
            subject_kind="self", occurred_at=f"{day}T06:45"))
        rows.append(EvidenceItem(
            f"robot-{day}", "Alpha Robotics build session with Priya Nair",
            source_kind="calendar", subject_kind="self",
            occurred_at=f"{day}T16:00"))
    rows.append(EvidenceItem(
        "sealed-1", "SEALEDCANARY Gym before school", source_kind="calendar",
        subject_kind="other", partition_state="sealed",
        occurred_at="2027-01-04T06:45"))
    rows.append(EvidenceItem(
        "health-1", "clinic diagnosis review Gym before school",
        source_kind="calendar", subject_kind="self",
        sensitive_category="health", occurred_at="2027-01-04T09:00"))
    return rows


@pytest.mark.unit
def test_packet_l1_clusters_window_time_and_walls():
    packet = build_evidence_packet(_items(), candidates=candidates_from_deterministic(
        [{"id": "uuid-noise", "kind": "person", "label": "Priya Nair",
          "evidence_refs": ["robot-2027-01-04"], "count": 3,
          "state": "candidate"}]))
    rendered = packet.render()
    assert "window=2027-01-04..2027-01-06" in rendered
    assert "2027-01-04 Mon 06:45" in rendered  # weekday + time
    assert "<l1_clusters" in rendered
    assert "calendar x3 days=3" in rendered
    assert "refs=e0001,e0003,e0005" in rendered
    # Walls/sensitive screen run before clusters: canaries nowhere,
    # and cluster counts do not include them (x3, not x5).
    assert "SEALEDCANARY" not in rendered
    assert "diagnosis" not in rendered
    # Compact seed: no UUID noise, internal kind explained in prompt.
    assert "uuid-noise" not in rendered
    assert "kind_hint=person label=Priya Nair" in rendered
    prompt = build_prompt(packet)
    assert "completeness over" in prompt
    assert f"at most {MAX_STRUCTURES_PER_RUN} structures" in prompt
    assert f"at most {MAX_ASKS_PER_RUN} questions" in prompt
    assert "certain = evidence is unambiguous" in prompt
    assert "Cite " in prompt and "2-5 evidence refs" in prompt


@pytest.mark.unit
def test_possible_needs_support_guessing_never_cards():
    packet = build_evidence_packet(_items())
    result = validate_proposals({"structures": [
        # possible + 2 refs across 2 days: honest thin facet cards
        {"kind": "routine", "label": "Gym before school",
         "confidence": "possible", "evidence": ["e0001", "e0003"]},
        # possible + single ref: filtered as before
        {"kind": "project", "label": "Alpha Robotics",
         "confidence": "possible", "evidence": ["e0002"]},
        # guessing never cards even with support
        {"kind": "people", "label": "Priya Nair",
         "confidence": "guessing", "evidence": ["e0002", "e0004"]},
        # possible other never cards
        {"kind": "other", "label": "Gym texture",
         "confidence": "possible", "evidence": ["e0001", "e0003"]},
    ]}, packet)
    assert [p.label for p in result.accepted] == ["Gym before school"]
    assert [d["reason"] for d in result.demoted] == ["low_confidence_word"] * 3


@pytest.mark.unit
def test_rank_near_duplicate_cap_and_asks():
    items = [EvidenceItem(f"s{i}", f"Project{i} Alpha{i} build notes",
                          source_kind="note", subject_kind="self",
                          occurred_at="2027-01-04T10:00")
             for i in range(40)]
    packet = build_evidence_packet(items)
    structures = [
        {"kind": "project", "label": f"Project{i} Alpha{i}",
         "confidence": "likely", "evidence": [f"e{i + 1:04d}"]}
        for i in range(40)]
    structures.append(
        {"kind": "project", "label": "Project0",
         "confidence": "possible", "evidence": ["e0001", "e0002"]})
    result = validate_proposals(
        {"structures": structures,
         "asks": [{"question": f"Q{i}?", "why": "x"} for i in range(9)]
         + [{"question": "Q0?", "why": "dup"}]}, packet)
    assert len(result.accepted) == MAX_STRUCTURES_PER_RUN
    reasons = [d["reason"] for d in result.demoted]
    assert reasons.count("over_structure_cap") == 40 - MAX_STRUCTURES_PER_RUN
    assert len(result.asks) == MAX_ASKS_PER_RUN


@pytest.mark.unit
def test_near_duplicate_keeps_stronger_people_exempt():
    packet = build_evidence_packet(_items())
    result = validate_proposals({"structures": [
        {"kind": "project", "label": "Robotics",
         "confidence": "possible", "evidence": ["e0002", "e0004"]},
        {"kind": "project", "label": "Alpha Robotics",
         "confidence": "certain", "evidence": ["e0002", "e0004", "e0006"]},
        {"kind": "people", "label": "Priya",
         "confidence": "likely", "evidence": ["e0002"]},
        {"kind": "people", "label": "Priya Nair",
         "confidence": "likely", "evidence": ["e0004"]},
    ]}, packet)
    labels = [p.label for p in result.accepted]
    assert "Alpha Robotics" in labels and "Robotics" not in labels
    assert "Priya" in labels and "Priya Nair" in labels
    assert any(d["reason"] == "near_duplicate_proposal"
               for d in result.demoted)


@pytest.mark.asyncio
async def test_pending_and_accepted_never_recard(session):
    # Ignorer pile mechanism: packet-hash source_ids meant each new
    # packet re-carded pending/accepted labels; only rejected was
    # backstopped. Now known labels demote, new labels still card.
    user = User(id=uuid.uuid4(), username="ef", is_superuser=False,
                is_active=True, hashed_password="x")
    session.add(user)
    await session.commit()
    raw = json.dumps({"structures": [
        {"kind": "routine", "label": "Gym before school",
         "confidence": "likely", "evidence": ["e0001", "e0003"]},
        {"kind": "project", "label": "Alpha Robotics",
         "confidence": "likely", "evidence": ["e0002", "e0004"]}],
        "asks": [{"question": "Is Priya on the team?", "why": "people"}]})
    packet = build_evidence_packet(_items())
    first = await run_nightly(session, user.id, packet,
                              FakeModelClient(raw), now=datetime(2027, 1, 7, 3))
    await session.commit()
    assert first["cards"] == 2 and len(first["asks"]) == 1
    # Next night: different packet (extra item), same proposals.
    items = _items() + [EvidenceItem(
        "extra", "Alpha Robotics demo day", source_kind="calendar",
        subject_kind="self", occurred_at="2027-01-07T10:00")]
    corrections = await collect_corrections(session, user.id)
    assert {c["verdict"] for c in corrections} == {"pending"}
    packet2 = build_evidence_packet(items, corrections=corrections)
    second = await run_nightly(session, user.id, packet2,
                               FakeModelClient(raw),
                               now=datetime(2027, 1, 8, 3))
    await session.commit()
    assert second["cards"] == 0
    assert {d["reason"] for d in second["demoted"]} == {"already_known_pending"}
    cards = list((await session.execute(select(ReviewItem))).scalars())
    assert len(cards) == 2
