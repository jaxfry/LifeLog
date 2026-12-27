"""INTEGRATION-13 cross walls: BU wiring x BV proving pack.

Defaults off = zero egress even with a key configured; each lane
opts in separately (brief phrasing must not require stakes); the
stale banner is per-purpose -- a lane that queued stays paused until
that same lane completes, and template/stub fallbacks never record
a fake success that clears another lane's (or its own) queue.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.ownership import AgentAuditEvent
from app.models.sources import SourceConnection
from app.services.ask_generation import run_ask_generation_for_owner
from app.services.audit import record_audit
from app.services.connector_boundary_wiring import boundary_source_for
from app.services.model_layer import (
    FakeModelClient,
    ModelUnavailable,
    StubModelClient,
    interpretation_status,
)
from app.services.model_wiring import (
    run_brief_phrasing_for_owner,
    run_capture_extraction,
    run_extraction_sweep,
    run_model_nightly_lanes,
    run_nightly_stakes_brief_for_owner,
)
from app.services.nightly_adjudication import run_model_nightly_for_owner
from app.services.stakes_gate import FakeStakesClient

NOW = datetime(2027, 1, 4, 12, 0)
FLAGS = (
    "MODEL_NIGHTLY_ENABLED", "MODEL_EXTRACTION_ENABLED",
    "MODEL_STAKES_ENABLED", "MODEL_BRIEF_PHRASING_ENABLED",
    "MODEL_ASK_PIPELINE_ENABLED",
)


async def _user(session) -> User:
    user = User(username=f"i13-{uuid.uuid4().hex[:8]}",
                hashed_password="x")
    session.add(user)
    await session.flush()
    return user


async def _audits(session, user) -> list[AgentAuditEvent]:
    return list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == user.id))).scalars())


async def _structure(session, user, label="Harbour Robotics"):
    row = InferredStructure(
        owner_user_id=user.id, kind="project", label=label,
        state="proposed", existence_confidence=0.8,
        label_confidence=0.8,
        derivation_key=f"i13:{uuid.uuid4().hex[:8]}",
        detector="test", evidence_day_count=5,
        source_kinds=["calendar", "note"])
    session.add(row)
    await session.flush()
    return row


@pytest.mark.asyncio
async def test_defaults_off_zero_egress_even_with_key(session, monkeypatch):
    for flag in FLAGS:
        monkeypatch.setattr(settings, flag, False)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "test-key")
    user = await _user(session)
    capture = Capture(
        user_id=user.id, kind="note", captured_at=NOW,
        timezone="America/Vancouver", text_content="Essay due Jan 13",
        subject_kind="self", status="ready")
    session.add(capture)
    session.add(Commitment(
        owner_user_id=user.id, title="Pay lab fee", status="planned",
        data={"due_date": "2027-01-05"}))
    await _structure(session, user)
    await session.flush()

    assert (await run_extraction_sweep(session))["enabled"] is False
    assert (await run_capture_extraction(
        session, capture))["status"] == "disabled"
    lanes = await run_model_nightly_lanes(session, now=NOW)
    # Integration-36 pin update: FV ask-decay sweep is
    # deterministic/egress-free and runs model-lanes-off by
    # design (warehoused pending debt must not depend on egress
    # ratification); it is not a model lane and makes no call.
    assert set(lanes) == {"enabled", "ask_decay"}
    assert lanes["enabled"]["model_configured"] is True
    assert (await run_ask_generation_for_owner(
        session, user.id, now=NOW))["status"] == "disabled"
    assert await run_nightly_stakes_brief_for_owner(
        session, user.id, now=NOW) == {}
    assert (await run_brief_phrasing_for_owner(
        session, user.id, now=NOW))["status"] == "disabled"
    await session.commit()
    # Zero egress means zero egress-ledger rows, not just no call.
    # GB pin update: FA local protection (int33) deliberately serves
    # the defaults-off owner deterministically on-machine and leaves
    # one content-free local_protection audit row (egress none,
    # model_calls 0). That row is not egress; anything else is.
    audits = await _audits(session, user)
    assert [a for a in audits if a.action in (
        "model_egress", "model_withheld", "model_queue")] == []
    for audit in audits:
        assert audit.action == "local_protection", audit
        assert audit.detail.get("egress") == "none", audit.detail
        assert audit.detail.get("model_calls") == 0, audit.detail
    # Connector boundary is opt-in per connection, default legacy.
    legacy = SourceConnection(
        user_id=user.id, extension_id="com.lifelog.spotify",
        name="Spotify", config={})
    assert boundary_source_for(legacy) is None


@pytest.mark.asyncio
async def test_raw_boundary_opt_in_unsupported_fails_closed(session):
    user = await _user(session)
    connection = SourceConnection(
        user_id=user.id, extension_id="com.lifelog.canvas",
        name="Canvas", config={"raw_boundary": True})
    with pytest.raises(ValueError, match="no raw-shape adapter"):
        boundary_source_for(connection)


@pytest.mark.asyncio
async def test_brief_phrasing_runs_without_stakes(session):
    user = await _user(session)
    commitment = Commitment(
        owner_user_id=user.id, title="Pay lab fee", status="planned",
        data={"due_date": "2027-01-05"})
    session.add(commitment)
    await session.flush()
    phrase = FakeStakesClient(json.dumps({"lines": [
        {"id": str(commitment.id),
         "text": "Pay lab fee — due 2027-01-05"}]}))
    out = await run_nightly_stakes_brief_for_owner(
        session, user.id, phrase_client=phrase, now=NOW)
    await session.commit()
    assert "stakes" not in out
    assert out["brief_phrasing"]["status"] == "complete"
    purposes = {(a.action, (a.detail or {}).get("purpose"))
                for a in await _audits(session, user)}
    assert purposes == {("model_egress", "brief_phrasing"),
                        ("model_run_complete", "brief_phrasing")}


@pytest.mark.asyncio
async def test_ask_checker_unavailable_queues_and_stays_paused(session):
    user = await _user(session)
    await _structure(session, user)

    async def down(summary, candidates):
        raise RuntimeError("provider down")

    result = await run_ask_generation_for_owner(
        session, user.id, checker=down, now=NOW)
    await session.commit()
    assert result["status"] == "queued" and result["created"] == 0
    status = await interpretation_status(session, user.id, now=NOW)
    assert status["by_purpose"]["ask_pipeline"]["pending"] == 1
    assert "ask pipeline" in status["banner"]
    # Another lane completing must not clear the ask queue.
    await record_audit(
        session, owner_user_id=user.id, actor_type="system",
        action="model_run_complete", target_type="capture",
        detail={"purpose": "obligation_extraction"})
    await session.commit()
    status = await interpretation_status(session, user.id, now=NOW)
    assert status["by_purpose"]["ask_pipeline"]["pending"] == 1
    assert status["pending"] == 1


@pytest.mark.asyncio
async def test_brief_model_down_queues_until_brief_responds(session):
    user = await _user(session)
    commitment = Commitment(
        owner_user_id=user.id, title="Pay lab fee", status="planned",
        data={"due_date": "2027-01-05"})
    session.add(commitment)
    await session.flush()
    down = FakeStakesClient(ModelUnavailable("provider down"))
    result = await run_brief_phrasing_for_owner(
        session, user.id, client=down, now=NOW)
    await session.commit()
    # Template line still cached; the lane is paused, not complete.
    assert result["status"] == "queued"
    assert result["source"] == "template"
    status = await interpretation_status(session, user.id, now=NOW)
    assert status["by_purpose"]["brief_phrasing"]["pending"] == 1
    assert "brief phrasing" in status["banner"]
    up = FakeStakesClient(json.dumps({"lines": [
        {"id": str(commitment.id),
         "text": "Pay lab fee — due 2027-01-05"}]}))
    result = await run_brief_phrasing_for_owner(
        session, user.id, client=up, now=NOW)
    await session.commit()
    assert result["status"] == "complete"
    status = await interpretation_status(session, user.id, now=NOW)
    assert status["pending"] == 0 and status["banner"] is None


@pytest.mark.asyncio
async def test_extraction_queue_stale_despite_nightly_success(session):
    user = await _user(session)
    capture = Capture(
        user_id=user.id, kind="note", captured_at=NOW,
        timezone="America/Vancouver", text_content="Essay due Jan 13",
        subject_kind="self", status="ready")
    session.add(capture)
    await session.flush()
    down = FakeModelClient(ModelUnavailable("provider down"))
    result = await run_capture_extraction(
        session, capture, client=down, now=NOW)
    assert result["status"] == "queued"
    # Legacy nightly rows carry no purpose; they are their own lane.
    await record_audit(
        session, owner_user_id=user.id, actor_type="system",
        action="model_run_complete", target_type="nightly",
        detail={"cards": 0})
    await session.commit()
    later = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=49)
    status = await interpretation_status(session, user.id, now=later)
    lane = status["by_purpose"]["obligation_extraction"]
    assert lane["pending"] == 1 and lane["stale"] is True
    assert status["by_purpose"]["nightly_inference"]["pending"] == 0
    assert status["stale"] is True
    assert "obligation extraction" in status["banner"]
    assert "nightly" not in status["banner"]


@pytest.mark.asyncio
async def test_stub_adjudication_no_fake_egress_or_success(session):
    user = await _user(session)
    result = await run_model_nightly_for_owner(
        session, user.id, client=StubModelClient(), now=NOW)
    await session.commit()
    assert result["status"] == "no_model_configured"
    assert await _audits(session, user) == []


@pytest.mark.asyncio
async def test_ask_egress_ledger_only_on_actual_checker_call(
        session, monkeypatch):
    """Suppressed candidates never reach the checker: no egress row."""
    import app.services.ask_pipeline as ask_pipeline

    calls = []

    def fake_checker_factory(session_, *, owner_user_id=None):
        async def check(summary, candidates):
            calls.append(candidates)
            return {c.id: False for c in candidates}
        return check

    monkeypatch.setattr(
        ask_pipeline, "make_llm_answered_checker", fake_checker_factory)
    monkeypatch.setattr(settings, "MODEL_ASK_PIPELINE_ENABLED", True)
    user = await _user(session)
    await _structure(session, user, label="Secret Club")
    session.add(SuppressedTopic(
        owner_user_id=user.id, pattern="secret club"))
    await session.flush()
    result = await run_ask_generation_for_owner(
        session, user.id, now=NOW)
    await session.commit()
    assert calls == []
    assert result["selected"] == 0
    egress = [a for a in await _audits(session, user)
              if a.action == "model_egress"]
    assert egress == []
