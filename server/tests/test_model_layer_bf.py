"""BF: LLM nightly inference layer. Synthetic only, fake model, no network."""

import json
import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.context import ReviewItem
from app.models.ownership import AgentAuditEvent
from app.services.model_layer import (
    DeepSeekConfig,
    DeepSeekModelClient,
    EvidenceItem,
    FakeModelClient,
    ModelUnavailable,
    StubModelClient,
    build_evidence_packet,
    candidates_from_deterministic,
    collect_corrections,
    interpretation_status,
    parse_proposals,
    run_nightly,
    validate_proposals,
)

NOW = datetime(2027, 1, 10, 3, 0)


def _items():
    return [
        EvidenceItem("src-1", "Alpha Robotics meeting Tuesdays with Priya",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-2", "Alpha Robotics build log, Priya reviewed",
                     source_kind="email", subject_kind="self"),
        EvidenceItem("src-sealed", "SEALEDCANARY private partition note",
                     partition_state="sealed", subject_kind="other"),
        EvidenceItem("src-other", "OTHERCANARY other subject note",
                     subject_id="subject-b", subject_kind="other"),
        EvidenceItem("src-health", "clinic appointment and diagnosis review",
                     sensitive_category="health", subject_kind="self"),
        EvidenceItem("src-pii", "mail priya@example.com or 604-555-1234 re Alpha",
                     subject_kind="self"),
    ]


def _packet(**kw):
    return build_evidence_packet(_items(), **kw)


@pytest.mark.unit
def test_packet_walls_sensitive_and_redaction_before_egress():
    packet = _packet()
    rendered = packet.render()
    assert "SEALEDCANARY" not in rendered
    assert "OTHERCANARY" not in rendered
    assert "diagnosis" not in rendered
    assert "priya@example.com" not in rendered
    assert "604-555-1234" not in rendered
    assert packet.excluded["sealed_partition"] == 1
    assert packet.excluded["out_of_scope_subject"] == 1
    assert packet.excluded["sensitive_health"] == 1
    # Scoped to the other subject: self items are walled out instead.
    scoped = build_evidence_packet(_items(), scope_subject_id="subject-b")
    assert "OTHERCANARY" in scoped.render()
    assert "Alpha Robotics" not in scoped.render()


@pytest.mark.unit
def test_packet_second_signal_categories_blocked_before_egress():
    # CP row 20: union/job-search/immigration labels screened by the
    # local second signal must not egress; the old blocklist named
    # categories the screen never returns, so they leaked as evidence.
    items = [
        EvidenceItem("src-union", "Union organizing meeting Thursday",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-visa", "Visa renewal appointment downtown",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-job", "Job hunt notes and applications",
                     source_kind="note", subject_kind="self"),
        EvidenceItem("src-ok", "Alpha Robotics build log",
                     source_kind="note", subject_kind="self"),
    ]
    packet = build_evidence_packet(items)  # remote=True default
    rendered = packet.render()
    assert "Union organizing" not in rendered
    assert "Visa renewal" not in rendered
    assert "Job hunt" not in rendered
    assert "Alpha Robotics" in rendered
    assert packet.excluded["sensitive_politics_union"] == 1
    assert packet.excluded["sensitive_immigration"] == 1
    assert packet.excluded["sensitive_job_search"] == 1


@pytest.mark.unit
def test_validator_hallucinated_refs_rejected_quote_or_demote():
    packet = _packet()
    data = {"structures": [
        {"kind": "project", "label": "Alpha Robotics", "status": "current",
         "confidence": "likely", "evidence": ["e0001", "e0002"]},
        {"kind": "project", "label": "Ghost Project", "confidence": "certain",
         "evidence": ["e9999"]},
        {"kind": "place", "label": "Zanzibar Observatory",
         "confidence": "likely", "evidence": ["e0001"]},
        {"kind": "role", "label": "Alpha lead", "confidence": 0.9,
         "evidence": ["e0001"]},
        {"kind": "people", "label": "Priya", "confidence": "possible",
         "evidence": ["e0001"], "merge_of": ["Priya A", "Priya B"]},
        {"kind": "other", "label": "Alpha deadline", "confidence": "likely",
         "evidence": ["e0002"], "severity": "S1"},
    ], "abstentions": [{"topic": "job", "why": "no evidence"}]}
    result = validate_proposals(data, packet)
    labels = {p.label: p for p in result.accepted}
    assert set(labels) == {"Alpha Robotics", "Priya", "Alpha deadline"}
    assert labels["Priya"].user_only
    assert labels["Priya"].user_only_reason.startswith("person_merge")
    assert labels["Alpha deadline"].user_only_reason.startswith("s1")
    assert labels["Alpha Robotics"].source_refs == ["src-1", "src-2"]
    assert {r["reason"] for r in result.rejected} == {"hallucinated_refs"}
    assert {d["reason"] for d in result.demoted} == {
        "label_not_in_evidence", "confidence_not_a_word"}
    assert result.abstentions[0]["topic"] == "job"


@pytest.mark.unit
def test_parse_and_deterministic_candidates_demoted_to_hints():
    with pytest.raises(ValueError):
        parse_proposals("not json")
    cands = candidates_from_deterministic(
        [{"id": "s1", "kind": "project", "label": "Alpha Robotics",
          "evidence_refs": ["src-1", "src-sealed"], "count": 9}])
    packet = build_evidence_packet(_items(), candidates=cands)
    # Sealed evidence ref cannot ride in via a candidate either.
    assert packet.candidates[0]["evidence"] == ["e0001"]
    assert packet.candidates[0]["label_hint"] == "Alpha Robotics"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_deepseek_without_key_is_unavailable_not_network():
    client = DeepSeekModelClient(DeepSeekConfig(api_key=None))
    with pytest.raises(ModelUnavailable):
        await client.complete(_packet())


async def _user(session):
    user = User(id=uuid.uuid4(), username="bf", is_superuser=False,
                is_active=True, hashed_password="x")
    session.add(user)
    await session.commit()
    return user


@pytest.mark.asyncio
async def test_run_nightly_cards_ledger_egress_and_corrections(session):
    user = await _user(session)
    raw = json.dumps({"structures": [
        {"kind": "project", "label": "Alpha Robotics", "status": "current",
         "confidence": "likely", "evidence": ["e0001", "e0002"],
         "note": "weekly"}],
        "abstentions": [{"topic": "job", "why": "unknown"}]})
    result = await run_nightly(session, user.id, _packet(),
                               FakeModelClient(raw), now=NOW)
    await session.commit()
    assert result["status"] == "complete" and result["cards"] == 1
    card = (await session.execute(select(ReviewItem))).scalars().one()
    assert card.status == "pending" and card.kind == "inferred_structure"
    assert card.payload["auto_apply"] is False
    assert card.payload["confidence_word"] == "likely"
    assert card.payload["model_snapshot"]["model"] == "fake-1"
    ledger = list((await session.execute(select(AskLedgerEntry))).scalars())
    assert len(ledger) == 1 and ledger[0].ask_class == "structure"
    audits = list((await session.execute(select(AgentAuditEvent))).scalars())
    egress = [a for a in audits if a.action == "model_egress"][0]
    assert egress.detail["packet_hash"]
    assert "Alpha" not in json.dumps(egress.detail)  # content-free
    # Idempotent re-run: no duplicate card or charge.
    again = await run_nightly(session, user.id, _packet(),
                              FakeModelClient(raw), now=NOW)
    await session.commit()
    assert again["cards"] == 0
    # Correction ledger feeds the next packet.
    card.status = "rejected"
    card.decided_at = NOW
    session.add(card)
    await session.commit()
    corrections = await collect_corrections(session, user.id)
    assert corrections[0]["verdict"] == "rejected"
    nxt = build_evidence_packet(_items(), corrections=corrections)
    assert "rejected" in nxt.render()


@pytest.mark.asyncio
async def test_model_down_queues_and_stale_banner(session):
    user = await _user(session)
    down = FakeModelClient(ModelUnavailable("provider down"))
    result = await run_nightly(session, user.id, _packet(), down, now=NOW)
    await session.commit()
    assert result["status"] == "queued" and result["cards"] == 0
    status = await interpretation_status(
        session, user.id, now=NOW + timedelta(hours=49))
    assert status["pending"] == 1 and status["stale"] is True
    assert "Interpretation paused" in status["banner"]


@pytest.mark.asyncio
async def test_stub_abstains_first_class(session):
    user = await _user(session)
    result = await run_nightly(session, user.id, _packet(),
                               StubModelClient(), now=NOW)
    await session.commit()
    assert result["cards"] == 0 and len(result["abstentions"]) == 1
