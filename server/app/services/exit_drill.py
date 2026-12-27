"""Exit proof drill: export -> destroy -> restore -> continue + forget.

EG extension: consent (DI ratification/lane switch, DL sensitive
consent), the ask ledger and the egress ledger are seeded, snapshotted,
and must come back *equivalent* after the original account is
destroyed and the archive restored into a fresh one; a grant revoked
before export must stay dead, and no grant may resurrect.

Cycle-2 extension: inferred structures/evidence/memberships/constraints,
open loops and forget tombstones round-trip the restore; forget cascades
into derived structures and open-loop quotes; disconnect-and-erase a
source leaves a verified receipt and an export with no trace of it.

The anti-lock-in claim is only real if it is exercised end to end. This
drill seeds a throwaway life (area, capture, commitment, scoped grant),
exports it, restores it into a fresh account, proves the restored life
*continues* (originals readable, commitments listed over MCP under a
freshly issued grant, new capture accepted), then proves forget erases
the restored commitment and revocation kills the original grant
immediately. Any failed step raises AssertionError naming the step --
a drill that cannot fail proves nothing.

Run it standalone (ephemeral SQLite, no production data):
    uv run python scripts/exit_drill.py
or from tests via run_exit_drill(session).
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.auth import User
from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.files import Commitment
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.client_grants import authenticate_grant, issue_grant, revoke_grant
from app.services.commitment_forget import forget_commitment
from app.services.mcp_server import handle_mcp_rpc


def _check(step: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"exit drill failed at {step}: {detail}")


async def _mcp_call(session: AsyncSession, grant: Any, name: str,
                    arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    body, code = await handle_mcp_rpc(session, grant, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    _check("mcp_rpc", code == 200 and body is not None, f"code={code}")
    result = (body or {}).get("result") or {}
    return result.get("structuredContent") or {}, bool(result.get("isError"))


async def _consent_ledger_snapshot(
        session: AsyncSession, owner_id: uuid.UUID) -> dict[str, Any]:
    """Consent + ledger surfaces, keyed by stable names not row ids."""
    from app.models.ask_ledger import AskLedgerEntry
    from app.models.ownership import AgentAuditEvent
    from app.services.amendments import sensitive_consent
    from app.services.egress_ledger import EGRESS_LEDGER_ACTIONS, egress_kind_of
    from app.services.model_lanes import resolve_lanes

    lanes = await resolve_lanes(session, owner_id)
    ask_rows = list((await session.execute(
        select(AskLedgerEntry)
        .where(AskLedgerEntry.owner_user_id == owner_id)
        .order_by(col(AskLedgerEntry.surfaced_at)))).scalars())
    egress_rows = list((await session.execute(
        select(AgentAuditEvent)
        .where(
            AgentAuditEvent.owner_user_id == owner_id,
            col(AgentAuditEvent.action).in_(list(EGRESS_LEDGER_ACTIONS)),
        )
        .order_by(col(AgentAuditEvent.created_at)))).scalars())
    return {
        "ratified": lanes["ratified"],
        "ratified_lanes": sorted(lanes["ratified_lanes"]),
        "switches": {lane: state["switch"]
                     for lane, state in lanes["lanes"].items()
                     if state["switch"] is not None},
        "sensitive_consent": await sensitive_consent(session, owner_id),
        "ask_ledger": sorted(
            (r.ask_class, r.surface, r.budget_phase, r.verdict)
            for r in ask_rows),
        "egress_ledger": sorted(
            (r.action, str((r.detail or {}).get("purpose")),
             str((r.detail or {}).get("packet_hash")),
             int((r.detail or {}).get("payload_bytes") or 0),
             tuple(sorted((r.detail or {}).get(
                 "sensitive_categories") or [])),
             int((r.detail or {}).get("aggregated_count") or 0),
             egress_kind_of(r.detail),
             str((r.detail or {}).get("provider")),
             str((r.detail or {}).get("remote")))
            for r in egress_rows),
    }


async def _destroy_account(
        session: AsyncSession, owner_id: uuid.UUID) -> int:
    """Delete every row the account owns, then the account itself.

    FK-closure over the metadata: seed with owner-scoped rows, then
    repeatedly absorb child rows (evidence, artifacts, turns...)
    whose foreign keys point at already-doomed rows, and delete
    children-first. Plus the owner-labels config row. This is the
    drill's stand-in for deleting the original deployment: restore
    afterwards can only be leaning on the archive.
    """
    from sqlalchemy import delete as sa_delete
    from sqlalchemy import select as sa_select
    from sqlmodel import SQLModel

    from app.models.config import SystemConfig

    tables = [t for t in SQLModel.metadata.sorted_tables
              if "id" in t.c and t.name != "users"]
    doomed: dict[str, set[Any]] = {}
    for table in tables:
        for column_name in ("owner_user_id", "user_id"):
            if column_name in table.c:
                ids = set((await session.execute(
                    sa_select(table.c.id).where(
                        table.c[column_name] == owner_id))).scalars())
                if ids:
                    doomed[table.name] = ids
                break
    changed = True
    while changed:
        changed = False
        for table in tables:
            for column in table.c:
                for fk in column.foreign_keys:
                    target_ids = doomed.get(fk.column.table.name)
                    if not target_ids:
                        continue
                    ids = set((await session.execute(
                        sa_select(table.c.id).where(
                            column.in_(target_ids)))).scalars())
                    fresh = ids - doomed.get(table.name, set())
                    if fresh:
                        doomed.setdefault(table.name, set()).update(fresh)
                        changed = True
    deleted = 0
    for table in reversed(tables):
        ids = doomed.get(table.name)
        if ids:
            result = await session.execute(
                sa_delete(table).where(table.c.id.in_(ids)))
            deleted += int(result.rowcount or 0)
    labels = await session.get(SystemConfig, f"owner_labels:{owner_id}")
    if labels is not None:
        await session.delete(labels)
        deleted += 1
    owner = await session.get(User, owner_id)
    _check("destroy_owner_present", owner is not None)
    await session.delete(owner)
    await session.commit()
    session.expire_all()
    return deleted


async def run_exit_drill(session: AsyncSession) -> dict[str, Any]:
    """Execute the full drill in ``session``; returns a step verdict."""
    suffix = uuid.uuid4().hex[:8]
    marker = f"exit-drill-{suffix}"
    now = datetime.now(UTC).replace(tzinfo=None)
    steps: dict[str, Any] = {}

    # 1. Seed a small life + a scoped grant.
    owner = User(username=f"drill-owner-{suffix}", hashed_password="x", is_active=True)
    session.add(owner)
    await session.flush()
    area = LifeArea(user_id=owner.id, slug=f"drill-{suffix}", name="Drill Area")
    session.add(area)
    await session.flush()
    capture = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=now,
        timezone="UTC", intent=marker,
        text_content=f"{marker}: borrowed the blue recorder, return Friday.",
    )
    commitment = Commitment(
        owner_user_id=owner.id, title=f"{marker} return recorder",
        status="planned", due_at=now + timedelta(days=3), data={},
    )
    # FD/EV: decided not-mine held row -- export retains it by design
    # (whole-archive portability); the tombstone must survive restore
    # and stay excluded from owner surfaces afterwards.
    held_commitment = Commitment(
        owner_user_id=owner.id, title=f"{marker} held other-person item",
        status="suggested", due_at=now + timedelta(days=2),
        data={"quarantined": True, "attribution_pending": False,
              "held_reason": "shared-device attribution decided not-mine",
              "subject": {"kind": "other", "label": "Drill Other"}},
    )
    session.add_all([capture, commitment, held_commitment])
    await session.flush()
    from app.models.inference import (
        InferredStructure,
        MembershipAssignment,
        StructureEvidence,
        UserConstraint,
    )
    from app.models.open_loops import OpenLoop
    from app.services.forget_tombstones import record_tombstones

    structure = InferredStructure(
        owner_user_id=owner.id, kind="routine", label=f"{marker} studio",
        state="ratified", existence_confidence=0.9, label_confidence=0.8,
        pattern={"seed_features": [marker]}, life_area_id=area.id,
        evidence_day_count=3, source_kinds=["note"],
        derivation_key=f"inference:drill:{suffix}", detector="drill",
    )
    session.add(structure)
    await session.flush()
    session.add_all([
        StructureEvidence(
            structure_id=structure.id, target_type="capture",
            target_id=capture.id, role="support", signal_group="drill",
            weight=1.0, detail={"quote": marker}, occurred_at=now),
        MembershipAssignment(
            owner_user_id=owner.id, structure_id=structure.id,
            target_type="capture", target_id=capture.id,
            start_time=now, end_time=now + timedelta(hours=1),
            p=0.9, band="certain",
            derivation_key=f"inference:membership:drill:{suffix}"),
        UserConstraint(
            owner_user_id=owner.id, constraint_type="rename",
            structure_id=structure.id, payload={"label": f"{marker} studio"},
            fingerprint=f"drill-{suffix}", active=True),
        OpenLoop(
            owner_user_id=owner.id, kind="owe_reply", state="ratified",
            origin="deterministic", dedupe_key=f"drill-loop:{suffix}",
            counterparty_key="drill-person", counterparty_label="Drill Person",
            title=f"{marker} reply about recorder",
            evidence=[{"stream": "note", "quote": f"{marker} recorder quote",
                       "source_ref": str(capture.id)}],
            topic_tokens=["recorder"], confidence=0.9, opened_at=now,
            draft_text=f"{marker} draft", draft_state="staged",
            draft_staged_at=now,
        ),
    ])
    await record_tombstones(
        session, owner.id, "structure_derivation", [f"inference:forgotten:{suffix}"])
    await session.commit()
    grant, token = await issue_grant(
        session, owner_user_id=owner.id, name="drill-client",
        scope_all_areas=True, capabilities=["read", "propose"],
        stream_types=["brief", "commitments", "evidence"],
        purpose="exit-drill", mode="propose", expires_in_days=7,
    )
    steps["seed"] = {"owner": str(owner.id), "grant_id": str(grant.id)}

    # Grant works before exit, purpose-bound.
    data, is_error = await _mcp_call(
        session, grant, "lifelog_commitments", {"purpose": "exit-drill"})
    _check("pre_exit_mcp", not is_error and any(
        marker in row["title"] for row in data.get("deadlines", [])), str(data)[:300])
    steps["pre_exit_mcp"] = True

    # 1b. Consent + ledgers (EG): ratify the bundle, switch one lane
    # off, consent one sensitive category on and one explicitly off,
    # and leave ask + egress ledger history behind. A second grant is
    # revoked before export: revocation must survive the round trip
    # by never resurrecting.
    from app.models.ask_ledger import AskLedgerEntry
    from app.services.amendments import set_sensitive_consent
    from app.services.egress_ledger import (
        record_model_egress,
        record_model_withheld,
    )
    from app.services.model_lanes import set_lane_switch, set_ratification

    await set_ratification(session, owner.id, ratified=True)
    await set_lane_switch(session, owner.id, lane="brief_phrasing",
                          enabled=False)
    await set_sensitive_consent(
        session, owner.id, {"health": True, "finances": False})
    session.add(AskLedgerEntry(
        owner_user_id=owner.id, ask_class="structure",
        subject_type="structure", subject_id=structure.id,
        surface="inbox", budget_phase="steady", value_score=0.5,
        surfaced_at=now, verdict="ratified", verdict_at=now,
        snapshot={"drill": True}))
    await session.commit()
    await record_model_egress(
        session, owner.id, purpose="nightly_inference",
        provider="drill-provider", model="drill-model", remote=True,
        payload=f"{marker} packet".encode(), evidence_items=1,
        sensitive_screening="consent_checked",
        sensitive_categories=["health"],
        target_type="capture", target_id=capture.id)
    await record_model_egress(
        session, owner.id, purpose="incremental_interpretation",
        provider="test", model="standin-reader", remote=False,
        payload=f"{marker} local packet".encode(), evidence_items=1)
    await record_model_withheld(
        session, owner.id, purpose="nightly_inference",
        provider="drill-provider", model="drill-model", remote=True,
        sensitive_categories=["finances"], fallback="local",
        aggregate_window_hours=24)
    await session.commit()
    revoked_grant, revoked_token = await issue_grant(
        session, owner_user_id=owner.id, name="drill-revoked-client",
        scope_all_areas=True, capabilities=["read"], mode="read",
        expires_in_days=7)
    await revoke_grant(session, owner.id, revoked_grant.id)
    _check("pre_exit_revoke",
           await authenticate_grant(session, revoked_token) is None)
    before = await _consent_ledger_snapshot(session, owner.id)
    _check("seed_consent_ledger",
           before["ratified"] is True
           and before["switches"].get("brief_phrasing") is False
           and before["sensitive_consent"]["health"] is True
           and before["sensitive_consent"]["finances"] is False
           and len(before["ask_ledger"]) == 1
           and sorted(row[6] for row in before["egress_ledger"])
               == ["remote", "remote", "standin"]
           and len(before["egress_ledger"]) == 3, str(before))
    steps["consent_ledger_seeded"] = True

    # 2. Export.
    archive = await build_account_export_zip(session, owner)
    _check("export", len(archive) > 0 and token.encode() not in archive
           and revoked_token.encode() not in archive,
           "archive empty or leaked grant token")
    steps["export_bytes"] = len(archive)

    # 2b. Destroy the original account entirely. From here the
    # archive is the only copy of the life; both grant tokens must
    # be dead and the marker capture gone.
    owner_id = owner.id
    steps["destroyed_rows"] = await _destroy_account(session, owner_id)
    _check("destroy_owner_gone",
           await session.get(User, owner_id) is None)
    _check("destroy_capture_gone", await session.scalar(
        select(Capture).where(Capture.intent == marker)) is None)
    _check("destroy_grant_dead",
           await authenticate_grant(session, token) is None)
    _check("destroy_revoked_grant_dead",
           await authenticate_grant(session, revoked_token) is None)
    steps["destroy"] = True

    # 3. Restore into a fresh account. Grants must NOT come back.
    restored = User(username=f"drill-restored-{suffix}", hashed_password="x",
                    is_active=True)
    session.add(restored)
    await session.commit()
    summary = await import_account_export(session, restored, archive)
    await session.commit()
    _check("restore", summary["captures"] >= 1 and summary["commitments"] >= 1,
           str(summary))
    _check("grants_not_restored", summary["grants_not_restored"] >= 2, str(summary))
    steps["restore"] = {k: v for k, v in summary.items() if isinstance(v, int)}

    # 3b. Consent/ledger equivalence: restored surfaces must equal
    # the pre-export snapshot exactly -- nothing lost, nothing
    # reversed, no ledger history erased by exit.
    after = await _consent_ledger_snapshot(session, restored.id)
    _check("consent_ledger_equivalence", after == before,
           f"before={before} after={after}")
    _check("revoked_grant_stays_dead",
           await authenticate_grant(session, revoked_token) is None)
    steps["consent_ledger_equivalence"] = True

    # 4. Continue: originals + commitments present; life goes on under a
    #    freshly issued grant (re-grant is the documented exit path).
    restored_capture = await session.scalar(select(Capture).where(
        Capture.user_id == restored.id, Capture.intent == marker))
    _check("continue_capture", restored_capture is not None
           and marker in (restored_capture.text_content or ""))
    restored_commitment = await session.scalar(select(Commitment).where(
        Commitment.owner_user_id == restored.id,
        Commitment.title == f"{marker} return recorder"))
    _check("continue_commitment", restored_commitment is not None)
    new_grant, _ = await issue_grant(
        session, owner_user_id=restored.id, name="drill-restored-client",
        scope_all_areas=True, capabilities=["read", "capture"], mode="act",
        expires_in_days=7,
    )
    data, is_error = await _mcp_call(session, new_grant, "lifelog_commitments", {})
    _check("continue_mcp", not is_error and any(
        marker in row["title"] for row in data.get("deadlines", [])), str(data)[:300])
    data, is_error = await _mcp_call(
        session, new_grant, "lifelog_remember",
        {"text": f"{marker}: life continues after restore."})
    _check("continue_capture_write", not is_error and bool(data.get("capture_id")),
           str(data)[:300])
    steps["continue"] = True
    restored_held = await session.scalar(select(Commitment).where(
        Commitment.owner_user_id == restored.id,
        Commitment.title == f"{marker} held other-person item"))
    _check("restore_held_tombstone", restored_held is not None
           and (restored_held.data or {}).get("quarantined") is True
           and (restored_held.data or {}).get("attribution_pending") is False,
           str(getattr(restored_held, "data", None)))
    from app.services.workload import current_workload

    workload = await current_workload(session, owner_user_id=restored.id)
    _check("restore_held_excluded_workload",
           all("held other-person" not in item["title"]
               for item in workload["items"])
           and workload["held_commitments_count"] >= 1, str(workload)[:300])
    _check("restore_held_not_in_mcp", not any(
        "held other-person" in row["title"]
        for row in data.get("deadlines", [])), str(data)[:300])
    steps["restore_held_tombstone"] = True

    # 4b. Learned structure + loops + tombstones survived restore.
    from app.models.inference import (
        InferredStructure as _Structure,
    )
    from app.models.inference import MembershipAssignment as _Membership
    from app.models.inference import StructureEvidence as _Evidence
    from app.models.inference import UserConstraint as _Constraint
    from app.models.open_loops import OpenLoop as _Loop
    from app.services.forget_tombstones import is_tombstoned

    restored_structure = await session.scalar(select(_Structure).where(
        _Structure.owner_user_id == restored.id,
        _Structure.derivation_key == f"inference:drill:{suffix}"))
    _check("restore_structure", restored_structure is not None
           and restored_structure.state == "ratified", str(summary))
    assert restored_structure is not None
    _check("restore_structure_evidence", await session.scalar(
        select(_Evidence).where(
            _Evidence.structure_id == restored_structure.id)) is not None)
    _check("restore_membership", await session.scalar(
        select(_Membership).where(
            _Membership.structure_id == restored_structure.id)) is not None)
    _check("restore_constraint", await session.scalar(
        select(_Constraint).where(
            _Constraint.structure_id == restored_structure.id)) is not None)
    restored_loop = await session.scalar(select(_Loop).where(
        _Loop.owner_user_id == restored.id,
        _Loop.dedupe_key == f"drill-loop:{suffix}"))
    _check("restore_open_loop", restored_loop is not None
           and restored_loop.draft_state == "staged"
           and restored_loop.draft_staged_at is not None)
    _check("restore_tombstone", await is_tombstoned(
        session, restored.id, "structure_derivation",
        f"inference:forgotten:{suffix}"))
    steps["restore_derived"] = True

    # 5. Forget the restored commitment; capture/sibling survive.
    assert restored_commitment is not None
    forgotten = await forget_commitment(session, restored.id, restored_commitment.id)
    await session.commit()
    _check("forget", bool(forgotten and forgotten.get("forgotten")), str(forgotten))
    still_there = await session.scalar(select(Commitment).where(
        Commitment.id == restored_commitment.id))
    _check("forget_gone", still_there is None)
    data, is_error = await _mcp_call(session, new_grant, "lifelog_commitments", {})
    _check("forget_not_in_mcp", not is_error and not any(
        marker in row["title"] for row in data.get("deadlines", [])), str(data)[:300])
    steps["forget"] = True

    # 5b. Forgetting the restored capture cascades: its structure (sole
    # evidence) and the open loop quoting it must not survive.
    from app.services.capture_privacy import erase_capture

    assert restored_capture is not None
    await erase_capture(
        session, capture=restored_capture, owner_user_id=restored.id)
    await session.commit()
    _check("forget_cascade_structure", await session.scalar(
        select(_Structure).where(
            _Structure.id == restored_structure.id)) is None)
    scrubbed_loop = await session.scalar(select(_Loop).where(
        _Loop.owner_user_id == restored.id,
        _Loop.dedupe_key == f"drill-loop:{suffix}"))
    _check("forget_cascade_loop", scrubbed_loop is not None
           and scrubbed_loop.state == "dropped"
           and marker not in scrubbed_loop.title
           and not scrubbed_loop.evidence
           and not scrubbed_loop.draft_text)
    _check("forget_cascade_tombstone", await is_tombstoned(
        session, restored.id, "structure_derivation",
        f"inference:drill:{suffix}"))
    steps["forget_cascade"] = True

    # 6. Revoke the restored life's fresh grant: auth and in-flight
    # MCP both die now (the original grants died with the destroy
    # and never resurrected -- checked above).
    await revoke_grant(session, restored.id, new_grant.id)
    _check("revoke_auth",
           await authenticate_grant(session, token) is None
           and await authenticate_grant(session, revoked_token) is None)
    body, _code = await handle_mcp_rpc(session, new_grant, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "lifelog_commitments", "arguments": {}},
    })
    _check("revoke_mcp", bool(body and body.get("error")), str(body)[:300])
    steps["revoke"] = True

    # 7. Disconnect-and-erase a source: secrets/records/derivations gone,
    # receipt verified, export after erase has no trace of the marker.
    from app.models.config import Extension
    from app.models.ingest import Event, RawLog
    from app.models.sources import (
        SourceCheckpoint,
        SourceConnection,
        SourceRecord,
    )
    from app.services.source_erase import disconnect_and_erase_source
    from app.services.source_secrets import set_source_secret

    source_marker = f"source-erase-{suffix}"
    extension = Extension(id=f"com.drill.{suffix}", version="1")
    connection = SourceConnection(
        user_id=restored.id, extension_id=extension.id, name="drill source",
        config={"endpoint": "https://example.invalid"})
    session.add_all([extension, connection])
    await session.flush()
    record = SourceRecord(
        connection_id=connection.id, external_key=f"{source_marker}-1",
        current_revision="1")
    raw = RawLog(
        owner_user_id=restored.id, device_id="drill", extension_id=extension.id,
        source_connection_id=connection.id, external_key=f"{source_marker}-1",
        payload={"text": source_marker}, payload_hash=source_marker)
    session.add_all([record, raw, SourceCheckpoint(
        connection_id=connection.id, stream="default", value={"cursor": 1})])
    await session.flush()
    record.current_raw_log_id = raw.id
    session.add(record)
    session.add(Event(
        owner_user_id=restored.id, source_log_id=raw.id, event_type="note",
        start_time=now, end_time=now, data={"text": source_marker}))
    await set_source_secret(session, connection.id, "api_token", "drill-secret")
    await session.commit()
    receipt, _paths = await disconnect_and_erase_source(
        session, owner_user_id=restored.id, connection=connection)
    await session.commit()
    _check("source_erase_verified", receipt["verified"] is True, str(receipt))
    _check("source_erase_counts",
           receipt["counts"].get("secrets_deleted") == 1
           and receipt["counts"].get("source_records_deleted") == 1
           and receipt["counts"].get("raw_logs_deleted") == 1
           and receipt["counts"].get("events_deleted") == 1, str(receipt))
    archive_after = await build_account_export_zip(session, restored)
    _check("source_erase_export_clean",
           source_marker.encode() not in archive_after
           and b"drill-secret" not in archive_after)
    steps["source_erase"] = True

    return {"ok": True, "marker": marker, "steps": steps}
