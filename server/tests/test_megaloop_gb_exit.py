"""GB: subject export carries exactly its partition's egress rows.

Attribution = recorded packet scope (detail.scope_subject_id):
exact id for a proxy, explicit None for self. Other partitions,
legacy rows with no scope key, and non-egress audit rows stay out.
"""

import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.ownership import AgentAuditEvent
from app.models.subjects import Subject
from app.services.subjects import build_subject_export_zip


def _audit(owner_id, action, detail):
    return AgentAuditEvent(
        owner_user_id=owner_id, actor_type="system", action=action,
        target_type="model_packet", detail=detail)


async def _seed(session: AsyncSession, user: User):
    proxy = Subject(owner_user_id=user.id, slug="proxy-a",
                    display_name="Proxy A", kind="proxy",
                    consent_status="granted",
                    consent_basis="subject_direct")
    other = Subject(owner_user_id=user.id, slug="proxy-b",
                    display_name="Proxy B", kind="proxy",
                    consent_status="granted",
                    consent_basis="subject_direct")
    self_subject = Subject(owner_user_id=user.id, slug="self",
                           display_name="Self", kind="self",
                           consent_status="granted",
                           consent_basis="self")
    session.add_all([proxy, other, self_subject])
    await session.flush()
    session.add_all([
        _audit(user.id, "model_egress",
               {"scope_subject_id": str(proxy.id), "purpose": "p1",
                "remote": True, "secret_content": "must not ride"}),
        _audit(user.id, "model_withheld",
               {"scope_subject_id": str(proxy.id), "purpose": "p2"}),
        _audit(user.id, "model_egress",
               {"scope_subject_id": str(other.id), "purpose": "other"}),
        _audit(user.id, "model_egress",
               {"scope_subject_id": None, "purpose": "self-packet"}),
        _audit(user.id, "model_egress",
               {"scope_subject_id": str(self_subject.id),
                "purpose": "self-id"}),
        _audit(user.id, "model_egress", {"purpose": "legacy-no-scope"}),
        _audit(user.id, "local_protection",
               {"scope_subject_id": str(proxy.id), "purpose": "local"}),
    ])
    await session.commit()
    return proxy, self_subject


def _payload(blob: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        return {"manifest": json.loads(zf.read("manifest.json")),
                "subject": json.loads(zf.read("subject.json"))}


@pytest.mark.asyncio
async def test_proxy_export_carries_only_its_egress_rows(
        session: AsyncSession, mock_user: User):
    proxy, _self = await _seed(session, mock_user)
    out = _payload(await build_subject_export_zip(
        session, owner_user_id=mock_user.id, subject_id=proxy.id))
    rows = out["subject"]["egress_ledger"]
    assert [r["detail"]["purpose"] for r in rows] == ["p1", "p2"]
    assert [r["action"] for r in rows] == ["model_egress", "model_withheld"]
    assert all("secret_content" not in r["detail"] for r in rows)
    assert out["manifest"]["counts"]["egress_ledger_entries"] == 2
    assert any("egress rows with no recorded packet scope" in line
               for line in out["manifest"]["excluded"])


@pytest.mark.asyncio
async def test_self_export_carries_explicit_self_scope_only(
        session: AsyncSession, mock_user: User):
    _proxy, self_subject = await _seed(session, mock_user)
    out = _payload(await build_subject_export_zip(
        session, owner_user_id=mock_user.id, subject_id=self_subject.id))
    rows = out["subject"]["egress_ledger"]
    assert sorted(r["detail"]["purpose"] for r in rows) == [
        "self-id", "self-packet"]
    assert out["manifest"]["counts"]["egress_ledger_entries"] == 2
    assert uuid.UUID(str(self_subject.id))
