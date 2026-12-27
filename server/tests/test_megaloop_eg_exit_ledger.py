"""EG: egress ledger survives export -> destroy -> restore.

The owner-visible record of what left the machine (model_egress),
what was withheld (model_withheld) and what queued (model_queue)
was not in the account archive at all: exit erased the audit
history. These tests pin equivalence across restore, legacy
archives restoring zero rows honestly, and crafted archives being
unable to smuggle free-form content into the restored ledger.
Synthetic only.
"""

import hashlib
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.auth import User
from app.models.ownership import AgentAuditEvent
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.egress_ledger import (
    EGRESS_LEDGER_ACTIONS,
    egress_summary,
    record_model_egress,
    record_model_withheld,
)


async def _user(session: AsyncSession, name: str) -> User:
    user = User(username=f"{name}-{uuid.uuid4().hex[:8]}",
                hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    return user


async def _seed_ledger(session: AsyncSession, owner: User) -> None:
    await record_model_egress(
        session, owner.id, purpose="nightly_inference",
        provider="drill-provider", model="drill-model", remote=True,
        payload=b"eg packet", evidence_items=2,
        sensitive_screening="consent_checked",
        sensitive_categories=["health"])
    await record_model_withheld(
        session, owner.id, purpose="brief_phrasing",
        provider="drill-provider", model="drill-model", remote=True,
        sensitive_categories=["finances"], fallback="local",
        aggregate_window_hours=24)
    session.add(AgentAuditEvent(
        owner_user_id=owner.id, actor_type="system",
        action="model_queue", target_type="ask_pipeline",
        detail={"purpose": "ask_pipeline",
                "reason": "budget_cap:daily",
                "provider": "drill-provider"}))
    await session.commit()


async def _rows(session: AsyncSession, owner_id: uuid.UUID) -> list[tuple]:
    rows = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == owner_id,
            col(AgentAuditEvent.action).in_(list(EGRESS_LEDGER_ACTIONS)),
        ).order_by(col(AgentAuditEvent.created_at)))).scalars())
    return sorted(
        (r.action, json.dumps(r.detail, sort_keys=True),
         r.created_at.isoformat()) for r in rows)


def _rewrite_zip(archive: bytes, mutate) -> bytes:
    with zipfile.ZipFile(io.BytesIO(archive)) as zin:
        payloads = {name: zin.read(name) for name in zin.namelist()}
    mutate(payloads)
    manifest = json.loads(payloads["manifest.json"])
    manifest["files"] = {
        name: {"bytes": len(data),
               "sha256": hashlib.sha256(data).hexdigest()}
        for name, data in payloads.items() if name != "manifest.json"}
    payloads["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zout:
        for name, data in payloads.items():
            zout.writestr(name, data)
    return out.getvalue()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_egress_ledger_round_trips_export_restore(
        session: AsyncSession):
    owner = await _user(session, "eg-owner")
    await _seed_ledger(session, owner)
    before = await _rows(session, owner.id)
    assert len(before) == 3
    archive = await build_account_export_zip(session, owner)
    assert b"eg packet" not in archive  # hash only, never payload

    target = await _user(session, "eg-target")
    summary = await import_account_export(session, target, archive)
    await session.commit()

    assert summary["egress_ledger_entries"] == 3
    assert await _rows(session, target.id) == before
    ledger = await egress_summary(session, target.id)
    assert ledger["ledger_calls"] == 1
    assert ledger["remote_calls"] == 1
    assert ledger["withheld_calls"] == 1
    assert ledger["withheld_categories"] == {"finances": 1}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_legacy_archive_without_egress_ledger_restores_zero(
        session: AsyncSession):
    owner = await _user(session, "eg-legacy")
    await _seed_ledger(session, owner)
    archive = await build_account_export_zip(session, owner)
    legacy = _rewrite_zip(
        archive, lambda p: p.pop("egress_ledger.json", None))

    target = await _user(session, "eg-legacy-target")
    summary = await import_account_export(session, target, legacy)
    await session.commit()
    assert summary["egress_ledger_entries"] == 0
    assert await _rows(session, target.id) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_crafted_egress_rows_cannot_smuggle_content(
        session: AsyncSession):
    owner = await _user(session, "eg-crafted")
    await _seed_ledger(session, owner)
    archive = await build_account_export_zip(session, owner)

    def poison(payloads):
        rows = json.loads(payloads["egress_ledger.json"])
        rows[0]["detail"]["note_text"] = "smuggled secret diary"
        rows[0]["detail"]["purpose"] = "x" * 5000
        rows.append({"action": "model_egress",
                     "detail": {"purpose": {"nested": "content"}},
                     "created_at": "2027-01-04T12:00:00"})
        rows.append({"action": "account_deleted", "detail": {},
                     "created_at": "2027-01-04T12:00:00"})
        payloads["egress_ledger.json"] = json.dumps(rows).encode()

    target = await _user(session, "eg-crafted-target")
    summary = await import_account_export(
        session, target, _rewrite_zip(archive, poison))
    await session.commit()

    assert summary["egress_ledger_entries"] == 3
    assert sum("egress ledger" in note
               for note in summary["skipped"]) == 2
    restored = await _rows(session, target.id)
    assert all("smuggled" not in detail for _, detail, _ in restored)
    assert all("note_text" not in detail for _, detail, _ in restored)
    purposes = [json.loads(detail).get("purpose", "")
                for _, detail, _ in restored]
    assert all(len(p) <= 300 for p in purposes)
