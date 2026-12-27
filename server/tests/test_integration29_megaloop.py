"""INTEGRATION-29 cross-walls: EC+ED+EE+EF+EG+EH+EJ seams.

EC duplicate-surface x ED subject identity x EE suppression (one
subject one ask, suppressed accounted); EF known-label backstop x EC
stale withdrawal; EG egress export x EH media withheld round-trip;
EJ MCP conformance x EE brief plan. Synthetic only.
"""

import json
import uuid
from datetime import datetime

import pytest
from sqlmodel import col, select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.models.ownership import AgentAuditEvent
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.ask_generation import run_ask_generation_for_owner
from app.services.ask_quality import plan_asks
from app.services.ask_suppression import live_decided_reasons
from app.services.brief_quality import trim_brief
from app.services.egress_ledger import (
    EGRESS_LEDGER_ACTIONS,
    egress_summary,
    media_blocked_categories,
    media_egress_reason,
    media_withheld_reason,
    record_model_egress,
    record_model_withheld,
)
from app.services.mcp_server import _tool_definitions
from app.services.model_layer import (
    EvidenceItem,
    FakeModelClient,
    build_evidence_packet,
    collect_corrections,
    run_nightly,
)

NOW = datetime(2027, 1, 20, 12, 0)


async def _user(session, name="i29"):
    user = User(id=uuid.uuid4(), username=f"{name}{uuid.uuid4().hex[:8]}",
                is_superuser=False, is_active=True,
                hashed_password="x")
    session.add(user)
    await session.flush()
    return user


def _structure(user, label, state="proposed", kind="project"):
    return InferredStructure(
        owner_user_id=user.id, kind=kind, label=label, state=state,
        existence_confidence=0.8, label_confidence=0.8,
        derivation_key=f"i29:{uuid.uuid4().hex[:8]}", detector="test",
        evidence_day_count=5, source_kinds=["calendar", "note"])


def _det_card(user, structure, *, legacy=False, payload_extra=None):
    payload = {"kind": structure.kind, "label": structure.label}
    if not legacy:
        payload["structure_id"] = str(structure.id)
    payload.update(payload_extra or {})
    return ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=structure.id,
        title=f"Looks like a {structure.kind}: {structure.label}",
        payload=payload,
        choices=[{"id": "accept"}, {"id": "reject"}])


def _ask_card(user, structure, *, status="pending", payload_extra=None):
    payload = {
        "subject_type": "inferred_structure",
        "subject_id": str(structure.id),
        "structure_id": str(structure.id),
        "label": structure.label, "structure_kind": structure.kind,
        "candidate_id": f"structure:{structure.id}",
        "auto_apply": False,
    }
    payload.update(payload_extra or {})
    return ReviewItem(
        user_id=user.id, kind="ask_pipeline",
        source_type="ask_pipeline", source_id=uuid.uuid4(),
        title=f"{structure.label} is a real {structure.kind} in your life",
        payload=payload, status=status,
        choices=[{"id": "accept"}, {"id": "reject"}])


async def _checker(summary, candidates):
    return {c.id: False for c in candidates}


@pytest.mark.asyncio
async def test_ec_ed_ee_one_subject_one_ask_suppressed_accounted(session):
    user = await _user(session)
    # A: legacy det card (source_id identity only, no payload
    # structure_id) -- EC gate must see it via ED/EE identity, not
    # generate a candidate ED then has to skip.
    a = _structure(user, "Harbour Robotics")
    b = _structure(user, "North Pier Choir")  # unasked: ask lane owns it
    c = _structure(user, "Old Job Cluster", state="ratified")
    d = _structure(user, "Tuesday Climbing Gym", kind="routine")
    session.add_all([a, b, c, d])
    await session.flush()
    det_a = _det_card(user, a, legacy=True)
    det_d = _det_card(user, d, payload_extra={
        "answered_check": {"verdict": True,
                           "checked_at": NOW.isoformat(),
                           "checker": "br_answered_check"}})
    stale_c = _ask_card(user, c)  # ED subject decided: retire owns it
    session.add_all([det_a, det_d, stale_c])
    await session.flush()

    result = await run_ask_generation_for_owner(
        session, user.id, checker=_checker, now=NOW)
    await session.commit()

    assert result["created"] == 1
    assert result["retired_stale"] == 1
    # EC withdrawal must not pre-empt ED retire accounting for a
    # subject-stamped card: one owner per stale card.
    assert result["withdrawn_stale"] == 0
    assert result["abstained"].get("structure_already_carded") == 2
    await session.refresh(stale_c)
    assert stale_c.status == "dismissed"
    assert stale_c.payload["resolved_by"] == "subject_already_ratified"

    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.status == "pending"))).scalars())
    asks = [i for i in pending if i.kind == "ask_pipeline"]
    assert len(asks) == 1
    card = asks[0]
    # ED subject identity + EE answered stamp ride the same payload.
    assert card.payload["subject_id"] == str(b.id)
    assert card.payload["structure_id"] == str(b.id)
    assert card.payload["answered_check"]["verdict"] is False
    assert [ch["id"] for ch in card.choices] == [
        "accept", "not_quite", "reject"]

    plan = plan_asks(
        pending, now=NOW,
        decided_reasons=await live_decided_reasons(
            session, user.id, pending, now=NOW))
    accounting = plan.accounting()
    assert accounting["pending_rows"] == 3
    assert accounting["accounted_rows"] == 3
    assert accounting["suppressed_rows"] == 1
    assert accounting["suppressed_by_reason"] == {"answered_by_data": 1}
    # D checked-answered + B checked-unanswered: 0-suppressed could
    # never be confused with never-checked here.
    assert accounting["answered_checked_rows"] == 2


@pytest.mark.asyncio
async def test_ef_known_backstop_sees_ask_lane_verdicts_not_withdrawals(
        session):
    user = await _user(session)
    gym = _structure(user, "Gym before school", kind="routine")
    alpha = _structure(user, "Alpha Robotics")
    choir = _structure(user, "North Pier Choir")
    session.add_all([gym, alpha, choir])
    await session.flush()
    session.add_all([
        _ask_card(user, gym),                              # pending ask
        _ask_card(user, alpha, status="rejected"),         # user said no
        # EC system withdrawal is not a user verdict: must not block
        # a later nightly proposal forever.
        _ask_card(user, choir, status="dismissed", payload_extra={
            "withdrawn": {"reason": "structure_decided_or_carded",
                          "by": "system_not_user"}}),
    ])
    await session.commit()

    corrections = await collect_corrections(session, user.id)
    by_label = {c["label"]: c["verdict"] for c in corrections}
    assert by_label.get("Gym before school") == "pending"
    assert by_label.get("Alpha Robotics") == "rejected"
    assert "North Pier Choir" not in by_label

    items = []
    for day in ("2027-01-04", "2027-01-05"):
        items.append(EvidenceItem(
            f"gym-{day}", "Gym before school", source_kind="calendar",
            subject_kind="self", occurred_at=f"{day}T06:45"))
        items.append(EvidenceItem(
            f"robot-{day}", "Alpha Robotics build session",
            source_kind="calendar", subject_kind="self",
            occurred_at=f"{day}T16:00"))
        items.append(EvidenceItem(
            f"choir-{day}", "North Pier Choir rehearsal",
            source_kind="calendar", subject_kind="self",
            occurred_at=f"{day}T19:00"))
    raw = json.dumps({"structures": [
        {"kind": "routine", "label": "Gym before school",
         "confidence": "likely", "evidence": ["e0001", "e0004"]},
        {"kind": "project", "label": "Alpha Robotics",
         "confidence": "likely", "evidence": ["e0002", "e0005"]},
        {"kind": "project", "label": "North Pier Choir",
         "confidence": "likely", "evidence": ["e0003", "e0006"]},
    ]})
    packet = build_evidence_packet(items, corrections=corrections)
    result = await run_nightly(
        session, user.id, packet, FakeModelClient(raw),
        now=datetime(2027, 1, 7, 3))
    await session.commit()
    assert result["cards"] == 1  # only the withdrawn-ask label re-cards
    demoted = {d["label"]: d["reason"] for d in result["demoted"]}
    assert demoted["Gym before school"] == "already_known_pending"
    assert demoted["Alpha Robotics"] == "already_known_rejected"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_eg_export_round_trips_eh_media_withheld_rows(session):
    owner = await _user(session, "i29eg")
    blocked = media_blocked_categories(None)
    await record_model_withheld(
        session, owner.id, purpose="transcription",
        provider="remote-provider", model="remote-model", remote=True,
        sensitive_categories=list(blocked), fallback="local_or_none",
        screening="unscreenable_media_blocked", media_kind="audio",
        reason=media_withheld_reason("audio", blocked))
    await record_model_egress(
        session, owner.id, purpose="vision", provider="local-provider",
        model="local-model", remote=False, payload=b"image-bytes",
        evidence_items=1, sensitive_screening="unscreenable_media_local",
        media_kind="image",
        egress_reason=media_egress_reason("image", remote=False))
    await session.commit()

    async def rows(owner_id):
        found = list((await session.execute(
            select(AgentAuditEvent).where(
                AgentAuditEvent.owner_user_id == owner_id,
                col(AgentAuditEvent.action).in_(
                    list(EGRESS_LEDGER_ACTIONS))))).scalars())
        return sorted(
            (r.action, json.dumps(r.detail, sort_keys=True))
            for r in found)

    before = await rows(owner.id)
    assert len(before) == 2
    archive = await build_account_export_zip(session, owner)
    target = await _user(session, "i29target")
    summary = await import_account_export(session, target, archive)
    await session.commit()
    assert summary["egress_ledger_entries"] == 2
    # Exact detail equality: the EH owner-visible withheld reason
    # (all 12 categories named) survives exit/restore untruncated.
    assert await rows(target.id) == before
    ledger = await egress_summary(session, target.id)
    assert ledger["withheld_media_calls"] == 1
    assert ledger["media_local_calls"] == 1
    assert ledger["media_remote_calls"] == 0


def test_ej_brief_schema_declares_ee_plan_and_trim_keeps_suppressed():
    brief_tool = next(
        t for t in _tool_definitions()
        if t["name"] == "lifelog_context_brief")
    schema = brief_tool["outputSchema"]
    assert "required" not in schema  # EJ: error results must validate
    inbox = schema["properties"]["inbox_review"]
    assert inbox["type"] == "object"
    for key in ("count", "waiting", "suppressed", "plan", "line"):
        assert key in inbox["properties"], key
    plan_props = inbox["properties"]["plan"]["properties"]
    for key in ("suppressed_by_reason", "answered_checked_rows",
                "accounted_rows"):
        assert key in plan_props, key

    brief = {
        "mode": "full", "truncated": False, "highlights": ["hi"],
        "open_commitments": [], "needs_review": [],
        "recent_captures": [{"text": "x" * 400} for _ in range(6)],
        "inbox_review": {
            "count": 3, "waiting": 2, "suppressed": 4,
            "plan": {"pending_rows": 9, "accounted_rows": 9,
                     "suppressed_by_reason": {"answered_by_data": 4},
                     "answered_checked_rows": 5},
            "top": None, "line": "3 to review in your Inbox"},
    }
    trimmed = trim_brief(brief, 1200)
    assert trimmed is not None
    # EG trim: plan detail yields before content, but the EE
    # suppressed headline count is never silently dropped.
    assert trimmed["inbox_review"]["suppressed"] == 4
    assert trimmed["inbox_review"]["count"] == 3
    assert "plan" not in trimmed["inbox_review"]
    assert trimmed["truncated"] is True
