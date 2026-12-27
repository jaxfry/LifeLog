"""BU scheduler/poller wiring: synthetic day-in-life, fake model only.

Capture -> BN extraction (egress ledger per call), connector poller
-> BP ingest_raw (persisted dedup/quarantine/monitor), nightly
stakes+brief phrasing, ask generation with honest metadata/abstain,
per-purpose stale banner, defaults fail-closed/off.
"""

import importlib.util
import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.config import Extension
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.ownership import AgentAuditEvent
from app.models.sources import SourceConnection
from app.services.ask_generation import run_ask_generation_for_owner
from app.services.connector_boundary_wiring import (
    boundary_state_summary,
    ingest_raw_for_connection,
)
from app.services.model_layer import (
    FakeModelClient,
    ModelUnavailable,
    interpretation_status,
)
from app.services.model_wiring import (
    model_enablement,
    run_capture_extraction,
    run_extraction_sweep,
    run_model_nightly_lanes,
    run_nightly_stakes_brief_for_owner,
)
from app.services.stakes_gate import FakeStakesClient

NOW = datetime(2027, 1, 4, 12, 0)  # Monday
BOARD = (
    "Essay due Jan 13\n"
    "Course selection Jan 18 or Jan 20\n"
    "Party cancelled Jan 15\n"
)
EXTRACTION_JSON = json.dumps({"obligations": [
    {"title": "Essay", "status": "active", "date_phrase": "Jan 13",
     "date_candidates": ["2027-01-13"], "uncertain": False,
     "quote": "Essay due Jan 13", "responsible_party": "self",
     "confidence": "certain"},
    {"title": "Course selection", "status": "uncertain",
     "date_phrase": "Jan 18",
     "date_candidates": ["2027-01-18", "2027-01-20"],
     "uncertain": True, "flag_reason": "two sources disagree",
     "quote": "Course selection Jan 18 or Jan 20",
     "responsible_party": "self", "confidence": "possible"},
    {"title": "Party", "status": "cancelled", "date_phrase": "Jan 15",
     "quote": "Party cancelled Jan 15", "responsible_party": "self",
     "confidence": "certain"},
]})


async def _user(session) -> User:
    user = User(username=f"bu-{uuid.uuid4().hex[:8]}",
                hashed_password="x")
    session.add(user)
    await session.flush()
    return user


async def _capture(session, user, **kwargs) -> Capture:
    fields = {
        "user_id": user.id, "kind": "note", "captured_at": NOW,
        "timezone": "America/Vancouver", "text_content": BOARD,
        "subject_kind": "self", "status": "ready", **kwargs}
    capture = Capture(**fields)
    session.add(capture)
    await session.flush()
    return capture


async def _audits(session, user) -> list[AgentAuditEvent]:
    return list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == user.id))).scalars())


@pytest.mark.asyncio
async def test_defaults_fail_closed_off(session):
    enablement = model_enablement()
    assert enablement["nightly_adjudication"] is False
    assert enablement["capture_extraction"] is False
    assert enablement["nightly_stakes"] is False
    assert enablement["brief_phrasing"] is False
    assert enablement["ask_pipeline"] is False
    assert (await run_extraction_sweep(session))["enabled"] is False
    lanes = await run_model_nightly_lanes(session, now=NOW)
    # FV: no model lane ran; deterministic ask decay always runs
    # (egress-free forgiveness must not warehouse pending debt
    # behind model ratification).
    assert set(lanes) == {"enabled", "ask_decay"}
    assert lanes["ask_decay"]["owners"] == 0
    user = await _user(session)
    capture = await _capture(session, user)
    assert (await run_capture_extraction(
        session, capture))["status"] == "disabled"


@pytest.mark.asyncio
async def test_capture_extraction_ledgered_suggested_and_card(session):
    user = await _user(session)
    capture = await _capture(session, user)
    client = FakeModelClient(EXTRACTION_JSON)
    result = await run_capture_extraction(
        session, capture, client=client, now=NOW)
    await session.commit()
    assert result["status"] == "complete"
    assert result["dispositions"] == {
        "commit": 1, "card_uncertain": 1, "cancelled": 1, "exclude": 0}
    assert len(client.calls) == 1
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())
    assert len(commitments) == 1
    # Gate commits the date reading; owner still ratifies (suggested).
    assert commitments[0].status == "suggested"
    assert commitments[0].data["due_date"] == "2027-01-13"
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.kind == "obligation_extraction_uncertain"))).scalars())
    assert len(cards) == 1
    assert cards[0].payload["committed_due_date"] is None
    assert cards[0].payload["auto_apply"] is False
    audits = await _audits(session, user)
    egress = [a for a in audits if a.action == "model_egress"]
    complete = [a for a in audits if a.action == "model_run_complete"]
    assert len(egress) == 1 and len(complete) == 1
    assert egress[0].detail["purpose"] == "obligation_extraction"
    assert egress[0].detail["prompt_hash"]
    # Ledger is content-free: no board text anywhere in audit detail.
    assert "Essay due" not in repr([a.detail for a in audits])
    # Idempotent: same capture+text never re-egresses.
    again = await run_capture_extraction(
        session, capture, client=client, now=NOW)
    assert again["status"] == "already_extracted"
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_capture_extraction_walls_and_model_down_queue(session):
    user = await _user(session)
    unknown = await _capture(session, user, subject_kind="unknown")
    client = FakeModelClient(EXTRACTION_JSON)
    result = await run_capture_extraction(
        session, unknown, client=client, now=NOW)
    assert result["status"] == "withheld"
    assert client.calls == []  # zero egress for unknown lineage

    capture = await _capture(session, user)
    down = FakeModelClient(ModelUnavailable("provider down"))
    result = await run_capture_extraction(
        session, capture, client=down, now=NOW)
    await session.commit()
    assert result["status"] == "queued"
    status = await interpretation_status(session, user.id, now=NOW)
    assert status["pending"] == 1
    assert status["by_purpose"]["obligation_extraction"]["pending"] == 1
    assert "obligation extraction" in status["banner"]
    assert status["enablement"]["capture_extraction"] is False


@pytest.mark.asyncio
async def test_connector_boundary_persisted_dedup_quarantine_alarm(session):
    user = await _user(session)
    session.add(Extension(id="com.lifelog.spotify", version="1"))
    connection = SourceConnection(
        user_id=user.id, extension_id="com.lifelog.spotify",
        name="Spotify", config={
            "raw_boundary": True,
            "boundary_ctx": {"self_ids": {"spotify": "self123"}}})
    session.add(connection)
    await session.flush()
    good = {"played_at": "2027-01-04T07:30:00Z",
            "track": {"id": "trk1", "name": "Midnight City",
                      "artists": [{"name": "M83"}]}}
    bad = {"played_at": "2027-01-04T08:00:00Z", "track": None}
    first = await ingest_raw_for_connection(
        session, connection, [good, bad, good], now=NOW)
    await session.commit()
    assert len(first["events"]) == 1
    assert first["quarantined"] == 1 and first["duplicates"] == 1
    # Re-poll: persisted dedup across batches, no fresh event.
    second = await ingest_raw_for_connection(
        session, connection, [good], now=NOW)
    await session.commit()
    assert second["events"] == [] and second["duplicates"] == 1
    summary = await boundary_state_summary(session, connection.id)
    assert summary["seen_keys"] == 1 and summary["quarantined"] == 1
    assert summary["totals"] == {
        "received": 4, "events": 1, "duplicates": 2, "quarantined": 1,
        # CQ repair disposition counters.
        "replayed": 0, "dismissed": 0, "quarantine_dropped": 0}
    # Drift batch: quarantine spike alarms, persists, audits.
    drift = await ingest_raw_for_connection(
        session, connection, [bad] * 5, now=NOW)
    await session.commit()
    assert drift["alarm"] is not None
    summary = await boundary_state_summary(session, connection.id)
    assert summary["alarms"] == 1 and summary["quarantined"] == 6
    audits = await _audits(session, user)
    assert any(a.action == "connector_drift_alarm" for a in audits)
    # Processor passes boundary events through unchanged.
    path = (Path(__file__).parents[1]
            / "extensions/com.lifelog.spotify/processor.py")
    spec = importlib.util.spec_from_file_location("bu_spotify_proc", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    event = first["events"][0]
    assert module.normalize({"boundary_event": event}) == [event]


@pytest.mark.asyncio
async def test_nightly_stakes_and_brief_phrasing(session):
    user = await _user(session)
    commitment = Commitment(
        owner_user_id=user.id, title="Pay lab fee", status="planned",
        data={"due_date": "2027-01-05"})
    session.add(commitment)
    await session.flush()
    stakes_json = json.dumps({"stakes": {
        str(commitment.id): {"tier": "A", "push": True}}})
    phrase_json = json.dumps({"lines": [
        {"id": str(commitment.id),
         "text": "Pay lab fee — due 2027-01-05"}]})
    client = FakeStakesClient([stakes_json, phrase_json])
    result = await run_nightly_stakes_brief_for_owner(
        session, user.id, stakes_client=client,
        phrase_client=client, now=NOW)
    await session.commit()
    assert result["stakes"]["classified"] == 1
    assert result["brief_phrasing"]["source"] == "model"
    await session.refresh(commitment)
    assert commitment.data["stakes"]["tier"] == "A"
    assert commitment.data["brief_line"]["text"] == (
        "Pay lab fee — due 2027-01-05")
    audits = await _audits(session, user)
    purposes = {(a.action, (a.detail or {}).get("purpose"))
                for a in audits}
    assert ("model_egress", "stakes_tier") in purposes
    assert ("model_egress", "brief_phrasing") in purposes
    assert ("model_run_complete", "stakes_tier") in purposes
    assert ("model_run_complete", "brief_phrasing") in purposes


@pytest.mark.asyncio
async def test_ask_generation_honest_metadata_or_abstain(session):
    user = await _user(session)
    session.add_all([
        InferredStructure(
            owner_user_id=user.id, kind="project",
            label="Harbour Robotics", state="proposed",
            existence_confidence=0.8, label_confidence=0.8,
            derivation_key=f"bu:{uuid.uuid4().hex[:8]}",
            detector="test", evidence_day_count=5,
            source_kinds=["calendar", "note"]),
        InferredStructure(  # P=1 is not a rankable probability
            owner_user_id=user.id, kind="project", label="Certain Thing",
            state="proposed", existence_confidence=1.0,
            label_confidence=1.0,
            derivation_key=f"bu:{uuid.uuid4().hex[:8]}",
            detector="test", evidence_day_count=5,
            source_kinds=["calendar"]),
        InferredStructure(  # single evidence day
            owner_user_id=user.id, kind="routine", label="One-off",
            state="candidate", existence_confidence=0.7,
            label_confidence=0.7,
            derivation_key=f"bu:{uuid.uuid4().hex[:8]}",
            detector="test", evidence_day_count=1,
            source_kinds=["note"]),
        Commitment(  # uncertain date, no stakes tier -> abstain
            owner_user_id=user.id, title="Course selection",
            status="suggested",
            data={"extraction": {
                "uncertain": True,
                "date_candidates": ["2027-01-18", "2027-01-20"],
                "confidence": "possible"}}),
    ])
    await session.flush()

    async def checker(summary, candidates):
        return {c.id: False for c in candidates}

    result = await run_ask_generation_for_owner(
        session, user.id, checker=checker, now=NOW)
    await session.commit()
    assert result["generated"] == 1
    assert result["abstained"] == {
        "structure_p_not_a_probability": 1,
        "structure_single_evidence_day": 1,
        "commitment_no_stakes_tier": 1,
    }
    assert result["selected"] == 1 and result["created"] == 1
    items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.kind == "ask_pipeline"))).scalars())
    assert len(items) == 1
    metadata = items[0].payload["metadata"]
    assert metadata["p"] == 0.8 and metadata["unlocks"] == 2.0
    assert metadata["provenance"]["p"].endswith("existence_confidence")
    assert items[0].payload["auto_apply"] is False


@pytest.mark.asyncio
async def test_synthetic_day_in_life_end_to_end(session):
    """Morning capture + poll, nightly lanes, banner clear."""
    user = await _user(session)
    capture = await _capture(session, user)
    extraction = FakeModelClient(EXTRACTION_JSON)
    swept = await run_extraction_sweep(
        session, client=extraction, now=NOW)
    assert swept["captures"] == 1 and swept["failed"] == 0

    session.add(Extension(id="com.lifelog.spotify", version="1"))
    connection = SourceConnection(
        user_id=user.id, extension_id="com.lifelog.spotify",
        name="Spotify", config={
            "raw_boundary": True,
            "boundary_ctx": {"self_ids": {"spotify": "self123"}}})
    session.add(connection)
    await session.flush()
    boundary = await ingest_raw_for_connection(session, connection, [
        {"played_at": "2027-01-04T07:30:00Z",
         "track": {"id": "trk1", "name": "Midnight City",
                   "artists": [{"name": "M83"}]}},
    ], now=NOW)
    assert len(boundary["events"]) == 1
    await session.commit()

    planned = Commitment(
        owner_user_id=user.id, title="Pay lab fee", status="planned",
        data={"due_date": "2027-01-05"})
    session.add(planned)
    await session.flush()
    stakes = FakeStakesClient([
        json.dumps({"stakes": {
            str(planned.id): {"tier": "B", "push": True}}}),
        json.dumps({"lines": []}),  # template fallback lines
    ])

    async def checker(summary, candidates):
        return {c.id: False for c in candidates}

    adjudication = FakeModelClient(json.dumps(
        {"structures": [], "merge_verdicts": [], "abstentions": []}))
    lanes = await run_model_nightly_lanes(
        session, adjudication_client=adjudication,
        stakes_client=stakes, phrase_client=stakes,
        ask_checker=checker, now=NOW)
    assert lanes["adjudication"]["failed"] == 0
    assert lanes["stakes_brief"]["failed"] == 0
    assert lanes["ask_pipeline"]["failed"] == 0
    await session.refresh(planned)
    assert planned.data["stakes"]["tier"] == "B"
    assert planned.data["brief_line"]["text"]
    status = await interpretation_status(session, user.id, now=NOW)
    assert status["pending"] == 0 and status["banner"] is None
    assert status["by_purpose"]["obligation_extraction"][
        "last_success_at"] is not None
