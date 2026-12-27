"""DV model-on latency/call-count: mock-only tests.

Live probe evidence (synthetic, pinned model, 2026-12-27) is in
megaloop/impl/DV.md; nothing here egresses.
"""

import json
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.ownership import AgentAuditEvent
from app.services.fireworks_client import (
    PINNED_MODEL,
    FireworksConfig,
    FireworksHelperModelClient,
)
from app.services.model_layer import (
    EvidenceItem,
    EvidencePacket,
    FakeModelClient,
    ModelUnavailable,
    build_evidence_packet,
    purpose_max_tokens,
    run_nightly,
)
from app.services.model_wiring import (
    run_brief_phrasing_for_owner,
    run_extraction_sweep,
)
from app.services.obligation_extraction import parse_extraction_batch
from app.services.stakes_gate import FakeStakesClient
from app.services.structure_labelling import (
    LabellingResult,
    labelling_request,
    run_labelling_batch,
)

NOW = datetime(2027, 1, 4, 12, 0)


def _helper(tmp_path, payload):
    argv_file = tmp_path / "argv.json"
    script = tmp_path / "chat.py"
    script.write_text(
        "import json, sys\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        f"print(json.dumps({payload!r}))\n")
    return script, argv_file


def _payload(content='{"ok": true}'):
    return {"served_model": "deepseek-v4p1-flash-1214",
            "model": "deepseek-v4p1-flash-1214", "content": content,
            "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                      "cost": 0.0001}}


def _packet():
    return EvidencePacket(scope_subject_id=None, items=[],
                          candidates=[], corrections=[], excluded={})


@pytest.mark.asyncio
async def test_reasoning_off_and_purpose_budget_reach_helper(tmp_path):
    script, argv_file = _helper(tmp_path, _payload())
    client = FireworksHelperModelClient(
        FireworksConfig(helper_path=str(script)))
    await client.complete(_packet(), prompt="x", purpose="stakes_tier")
    argv = json.loads(argv_file.read_text())
    assert argv[0] == PINNED_MODEL
    assert argv[2] == str(purpose_max_tokens("stakes_tier")) == "768"
    assert argv[3] == "none"  # reasoning off by default (DV probe)
    assert client.calls[0]["purpose"] == "stakes_tier"
    assert client.calls[0]["reasoning_effort"] == "none"

    await client.complete(
        _packet(), prompt="x", purpose="nightly_inference")
    argv = json.loads(argv_file.read_text())
    assert argv[2] == "4096"  # not the old flat 8192


@pytest.mark.asyncio
async def test_reasoning_on_restores_floor_and_bad_effort_refused(tmp_path):
    script, argv_file = _helper(tmp_path, _payload())
    client = FireworksHelperModelClient(FireworksConfig(
        helper_path=str(script), reasoning_effort="low"))
    await client.complete(_packet(), prompt="x", purpose="stakes_tier")
    argv = json.loads(argv_file.read_text())
    assert argv[2] == "2000" and argv[3] == "low"  # floor while reasoning
    with pytest.raises(ModelUnavailable, match="reasoning_effort"):
        FireworksHelperModelClient(FireworksConfig(
            helper_path=str(script), reasoning_effort="turbo"))


@pytest.mark.asyncio
async def test_identical_nightly_packet_cached(session, mock_user):
    packet = build_evidence_packet(
        [EvidenceItem(source_ref="event:1", text="CS201 lecture",
                      source_kind="calendar", subject_kind="self")],
        remote=False)
    client = FakeModelClient(json.dumps(
        {"structures": [], "merge_verdicts": [], "abstentions": []}))
    first = await run_nightly(session, mock_user.id, packet, client,
                              now=NOW)
    await session.commit()
    assert first["status"] == "complete" and len(client.calls) == 1
    assert client.purposes == ["nightly_inference"]
    second = await run_nightly(session, mock_user.id, packet, client,
                               now=NOW)
    assert second["status"] == "cached"
    assert len(client.calls) == 1  # zero extra model calls
    egress = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())
    assert len(egress) == 1  # cached run ledgers no egress


def _structure(owner, label, **kw):
    return InferredStructure(
        owner_user_id=owner, kind=kw.pop("kind", "project"), label=label,
        state="proposed", label_source=kw.pop("label_source", "detector"),
        label_confidence=0.4, existence_confidence=0.8,
        evidence_day_count=5, source_kinds=["capture"],
        pattern=kw.pop("pattern", {}), **kw)


@pytest.mark.asyncio
async def test_labeller_batch_one_call_and_already_labelled_skipped(
        mock_user):
    structures = [_structure(mock_user.id, f"Cluster {i}")
                  for i in range(5)]
    calls = []

    async def batch(requests):
        calls.append(len(requests))
        return {r.structure_id: LabellingResult(
            kind="project", label=f"Named {r.label}",
            label_confidence=0.9) for r in requests}

    async def single(request):  # must not be used when batch exists
        raise AssertionError("per-item labeller call")

    single.batch = batch
    applied = await run_labelling_batch(structures, single)
    assert applied == 5 and calls == [5]  # one call, not five
    assert all(s.label.startswith("Named") for s in structures)
    # Already model-labelled: no request, no call.
    assert all(labelling_request(s) is None for s in structures)
    assert await run_labelling_batch(structures, single) == 0
    assert calls == [5]


@pytest.mark.asyncio
async def test_labeller_injected_single_bounded_concurrency(mock_user):
    import asyncio

    structures = [_structure(mock_user.id, f"C{i}") for i in range(8)]
    in_flight = peak = 0

    async def single(request):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return LabellingResult(kind="project", label="Named",
                               label_confidence=0.9)

    assert await run_labelling_batch(structures, single) == 8
    assert 1 < peak <= 4  # parallel, bounded


def test_batch_extraction_grounding_per_capture():
    items = [
        {"source_text": "Essay due Jan 13", "observed_at": NOW,
         "timezone_name": "UTC"},
        {"source_text": "Rent due Feb 1", "observed_at": NOW,
         "timezone_name": "UTC"},
    ]
    raw = json.dumps({"captures": [
        {"index": 0, "obligations": [{
            "title": "Essay", "status": "active",
            "date_phrase": "Jan 13", "date_candidates": ["2027-01-13"],
            "uncertain": False, "quote": "Essay due Jan 13",
            "responsible_party": "self", "confidence": "certain"}]},
        # Cross-capture bleed: quote lives in capture 0, not 1.
        {"index": 1, "obligations": [{
            "title": "Essay", "status": "active",
            "date_phrase": "Jan 13", "date_candidates": ["2027-01-13"],
            "uncertain": False, "quote": "Essay due Jan 13",
            "responsible_party": "self", "confidence": "certain"}]},
    ]})
    out = parse_extraction_batch(raw, items)
    assert out[0]["gated"][0].disposition == "commit"
    assert out[1]["gated"][0].disposition == "card_uncertain"
    # Dropped index queues instead of completing empty.
    out = parse_extraction_batch(
        json.dumps({"captures": [{"index": 0, "obligations": []}]}),
        items)
    assert out[1]["status"] == "queued"


@pytest.mark.asyncio
async def test_extraction_sweep_batches_captures(session, mock_user):
    for i in range(3):
        session.add(Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=NOW, timezone="UTC", subject_kind="self",
            text_content=f"Homework {i} due Jan 1{i}"))
    await session.commit()
    client = FakeModelClient(json.dumps({"captures": [
        {"index": i, "obligations": []} for i in range(3)]}))
    swept = await run_extraction_sweep(session, client=client, now=NOW)
    assert swept["captures"] == 3 and swept["failed"] == 0
    assert len(client.calls) == 1  # one batch call, was three
    assert client.purposes == ["obligation_extraction_batch"]
    egress = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())
    assert len(egress) == 3  # ledger row per capture, before the call
    assert all((r.detail or {}).get("batch_size") == 3 for r in egress)
    assert len({(r.detail or {}).get("prompt_hash") for r in egress}) == 1


@pytest.mark.asyncio
async def test_brief_phrasing_identical_set_cached(session, mock_user):
    row = Commitment(owner_user_id=mock_user.id, title="Pay lab fee",
                     status="planned", data={"due_date": "2027-01-05"})
    session.add(row)
    await session.commit()
    client = FakeStakesClient(json.dumps({"lines": [
        {"id": str(row.id), "text": "Pay the lab fee soon."}]}))
    first = await run_brief_phrasing_for_owner(
        session, mock_user.id, client=client, now=NOW)
    await session.commit()
    assert first["status"] == "complete" and len(client.calls) == 1
    assert client.purposes == ["brief_phrasing"]
    second = await run_brief_phrasing_for_owner(
        session, mock_user.id, client=client, now=NOW)
    assert second["source"] == "model_cached"
    assert len(client.calls) == 1  # same admitted set: no re-phrase
