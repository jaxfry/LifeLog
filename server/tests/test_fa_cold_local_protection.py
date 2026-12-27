"""FA cold/never-ratified graded local protection.

Panel c32 R14/R20: protected ignorer was harness-ratified; real
cold_ignorer (lanes 0) brief .824 push S1 5/6 recall .727/.600.
These tests pin the graded middle: deterministic local extraction
mints suggested (never planned) obligations for owners the remote
lane is not serving, admitted to brief/push without structure
ratification, zero model egress, silence ratifies nothing, walls
(other subject, sensitive, cancelled, terminal twin, card-owned)
hold, ratified+configured path untouched, consent ask leads with
local evidence and honest what-changes.
"""

import json
import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.local_protection import local_protection_sweep
from app.services.mcp_server import compile_context_brief
from app.services.model_lanes import resolve_lanes, set_ratification
from app.services.model_status import model_status
from app.services.model_wiring import run_extraction_sweep
from app.services.push_plan_scheduler import run_push_plan_sweep

ZONE = "America/Vancouver"
NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; owner-local Jan 4


async def _capture(session, user, text, *, days_ago=1, **kw):
    capture = Capture(
        user_id=user.id, kind=kw.pop("kind", "note"), status="ready",
        captured_at=NOW - timedelta(days=days_ago), timezone=ZONE,
        text_content=text, **kw)
    session.add(capture)
    await session.commit()
    return capture


async def _commitments(session, user):
    return list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())


async def _egress_rows(session, user):
    return list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cold_owner_mints_suggested_zero_egress(session, mock_user):
    await _capture(
        session, mock_user,
        "Physics problem set 7 due January 6, 2027\n"
        "History essay due January 9, 2027\n"
        "Movie night on Friday\n"
        "Old quiz due January 2, 2026")
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 2
    rows = await _commitments(session, mock_user)
    assert {row.title for row in rows} == {
        "Physics problem set 7", "History essay"}
    # Suggested, never planned: silence ratifies nothing.
    assert all(row.status == "suggested" for row in rows)
    assert all((row.data or {})["source"] == "local_protection"
               for row in rows)
    # Zero model egress; one honest local audit row, counts only.
    assert await _egress_rows(session, mock_user) == []
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "local_protection"))).scalars())
    assert len(audits) == 1
    assert audits[0].detail["egress"] == "none"
    assert audits[0].detail["model_calls"] == 0
    # Idempotent re-sweep: no twins.
    again = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert again["minted"] == 0
    assert len(await _commitments(session, mock_user)) == 2
    # Still never ratified anything.
    resolved = await resolve_lanes(session, mock_user.id)
    assert resolved["ratified"] is False
    assert not any(lane["enabled"]
                   for lane in resolved["lanes"].values())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cold_suggested_named_in_brief_and_push_planned(
        session, mock_user):
    session.add(PlanningProfile(owner_user_id=mock_user.id,
                                timezone=ZONE))
    await _capture(session, mock_user,
                   "Physics problem set 7 due January 6, 2027")
    await local_protection_sweep(session, now=NOW)
    await session.commit()
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace",
        token_prefix="llg_x", token_hash=uuid.uuid4().hex,
        capabilities=["read"], scope_all_areas=True, area_ids=[])
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=NOW)
    assert "Physics problem set 7" in json.dumps(brief)
    # Push admission without structure ratification (CZ2 suggested).
    sweep = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id])
    assert sweep["errors"] == 0
    notes = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    assert any("Physics problem set 7" in (n.title or "")
               or "Physics problem set 7" in (n.body or "")
               for n in notes), [n.title for n in notes]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_extraction_sweep_runs_local_when_no_lane_enabled(
        session, mock_user):
    await _capture(session, mock_user,
                   "Rent payment due January 7, 2027")
    result = await run_extraction_sweep(session, now=NOW)
    assert result["enabled"] is False  # no remote lane for anyone
    assert result["local_protection"]["minted"] == 1
    assert await _egress_rows(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_walls_other_subject_cancelled_sensitive_terminal(
        session, mock_user):
    await _capture(session, mock_user,
                   "Robin homework due January 6, 2027",
                   subject_kind="other")
    await _capture(
        session, mock_user,
        "Cancelled lab due January 6, 2027\n"
        "Therapy appointment form due January 6, 2027\n"
        "Maya's portfolio due January 6, 2027")
    # Terminal twin: completed work never resurrects.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="History essay",
        status="completed",
        due_at=datetime(2027, 1, 9),
        data={"due_date": "2027-01-09"}))
    await _capture(session, mock_user,
                   "History essay due January 9, 2027")
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    rows = await _commitments(session, mock_user)
    # FH supersedes FA sensitive-withhold: the therapy line mints
    # owner-only annotated (DL; grant/push count-only, FH tests),
    # while other-subject/cancelled/possessive/terminal mint none.
    by_title = {row.title: row for row in rows}
    assert set(by_title) == {"History essay", "Therapy appointment form"}
    assert by_title["History essay"].status == "completed"
    therapy = by_title["Therapy appointment form"]
    assert therapy.status == "suggested"
    assert (therapy.data or {})["owner_only"] is True
    assert result["minted"] == 1
    assert result["sensitive_owner_only"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ratified_configured_owner_untouched(
        session, mock_user, monkeypatch):
    await set_ratification(session, mock_user.id, ratified=True)
    await session.commit()
    monkeypatch.setattr(
        "app.services.local_protection.extraction_lane_serving",
        _serving_true)
    await _capture(session, mock_user,
                   "Physics problem set 7 due January 6, 2027")
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 0
    assert result["skipped_lane_serving"] == 1
    assert await _commitments(session, mock_user) == []


async def _serving_true(session, owner_id):
    return True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ratified_no_key_still_locally_protected(
        session, mock_user, monkeypatch):
    await set_ratification(session, mock_user.id, ratified=True)
    await session.commit()
    monkeypatch.setattr(
        "app.services.model_lanes.key_configured", lambda: False)
    monkeypatch.setattr(
        "app.services.fireworks_client.fireworks_configured",
        lambda: False)
    await _capture(session, mock_user,
                   "Physics problem set 7 due January 6, 2027")
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 1
    assert await _egress_rows(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_consent_ask_evidence_first_one_tap(session, mock_user):
    await _capture(
        session, mock_user,
        "Physics problem set 7 due January 6, 2027\n"
        "History essay due January 20, 2027")
    await local_protection_sweep(session, now=NOW)
    await session.commit()
    status = await model_status(session, mock_user.id, now=NOW)
    ask = status["consent_ask"]
    assert ask is not None and ask["evidence_first"] is True
    assert ask["evidence"]["local_obligations_tracked"] == 2
    assert ask["evidence"]["local_due_within_7d"] == 1
    assert ask["evidence"]["egress"] == "none"
    assert "already found 2" in ask["headline"]
    assert "Nothing left this machine" in ask["headline"]
    assert any("leave this machine" in line
               for line in ask["what_changes_if_yes"])
    assert any("Revoking" in line
               for line in ask["what_changes_if_yes"])
    assert "silence" in ask["what_happens_if_nothing"]
    assert ask["one_tap"]["endpoint"] == "/api/v1/model/ratification"
    assert ask["one_tap"]["body"] == {"ratified": True}
    assert status["local_protection"]["active"] is True
    # Reading the ask ratifies nothing.
    resolved = await resolve_lanes(session, mock_user.id)
    assert resolved["ratified"] is False
    # After ratification the ask is gone.
    await set_ratification(session, mock_user.id, ratified=True)
    await session.commit()
    status = await model_status(session, mock_user.id, now=NOW)
    assert status["consent_ask"] is None
