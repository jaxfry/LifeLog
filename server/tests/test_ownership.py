"""Ownership completeness: export->restore round-trip, commitment forget,
proactive bound + audit. Synthetic data only."""

import hashlib
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture, CaptureArtifact
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ContextLink, LifeArea
from app.models.files import Commitment, FileAttachment, Notification
from app.models.planning import WorkBreakdownItem
from app.services.attention import AttentionFinding, surface_discovery


def _zip_payloads(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _semantic(content: bytes) -> dict:
    files = _zip_payloads(content)
    commitments = json.loads(files["commitments.json"])
    claims = json.loads(files["memories.json"])["claims"]
    captures = json.loads(files["captures/index.json"])
    areas = json.loads(files["life_areas.json"])
    about = json.loads(files["about_me.json"]) if "about_me.json" in files else []
    suppressions = (
        json.loads(files["suppressions.json"]) if "suppressions.json" in files else []
    )
    binary = {
        hashlib.sha256(data).hexdigest()
        for name, data in files.items()
        if name.startswith("captures/files/")
    }
    return {
        "commitments": sorted(
            (
                c["title"], c["status"], c["due_at"],
                json.dumps({k: v for k, v in (c["data"] or {}).items()
                            if k not in {"capture_ids", "excluded_capture_ids",
                                         # CA derived stamp, re-derived on import
                                         "s1_metadata"}},
                           sort_keys=True),
            )
            for c in commitments["commitments"]
        ),
        "steps": sorted((s["title"], s["status"], s["position"]) for s in commitments["steps"]),
        "claims": sorted(
            (c["kind"], c["predicate"], json.dumps(c["value"], sort_keys=True), c["status"])
            for c in claims
        ),
        "captures": sorted(
            (c["kind"], c["text_content"], tuple(sorted(c.get("life_areas") or [])))
            for c in captures
        ),
        "areas": sorted((a["slug"], a["name"], a["description"]) for a in areas),
        "about": sorted((a["kind"], a["key"], a["content"]) for a in about),
        "suppressions": sorted((s["pattern"], s["reason"]) for s in suppressions),
        "binary_sha256": binary,
    }


async def _seed(session: AsyncSession, user: User, upload_dir: Path) -> dict:
    area = LifeArea(user_id=user.id, slug="school", name="School", description="Classes")
    session.add(area)
    await session.flush()
    photo_bytes = b"\x89PNG-synthetic-board-photo"
    digest = hashlib.sha256(photo_bytes).hexdigest()
    stored = f"{digest[:2]}/{digest[2:4]}/{digest}"
    target = upload_dir / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(photo_bytes)
    attachment = FileAttachment(
        owner_user_id=user.id, filename="board.png", stored_path=stored,
        mime_type="image/png", size_bytes=len(photo_bytes), content_hash=digest,
        processing_status="ready",
    )
    capture = Capture(
        user_id=user.id, kind="photo", captured_at=datetime(2026, 12, 24, 18, 0),
        timezone="America/Vancouver", text_content="Chem lab due Jan 8",
        status="ready", context_hints={"source_app": "camera"},
    )
    note = Capture(
        user_id=user.id, kind="note", captured_at=datetime(2026, 12, 24, 19, 0),
        timezone="America/Vancouver", text_content="Remember the lab coat",
        status="ready",
    )
    session.add_all([attachment, capture, note])
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id, role="original"))
    session.add(ContextLink(life_area_id=area.id, target_type="capture", target_id=capture.id))
    due = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=14)
    commitment = Commitment(
        owner_user_id=user.id, title="Finish Chemistry Lab 4", status="planned",
        due_at=due, description="Graph + conclusion",
        data={"due_date": due.date().isoformat(), "deadline_timezone": "America/Vancouver",
              "capture_ids": [str(capture.id)]},
    )
    done = Commitment(
        owner_user_id=user.id, title="Old quiz", status="completed",
        completed_at=datetime(2026, 12, 20, 12, 0), data={},
    )
    session.add_all([commitment, done])
    await session.flush()
    session.add(WorkBreakdownItem(
        owner_user_id=user.id, commitment_id=commitment.id,
        title="Plot graph", position=0, status="ready",
    ))
    session.add(MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="commitment.due",
        value={"title": "Finish Chemistry Lab 4"}, reconciliation_status="accepted",
        extractor="test", extraction_version=1, ontology_version="1",
        derivation_key=f"seed-{uuid.uuid4().hex}",
        canonical_target_type="commitment", canonical_target_id=commitment.id,
        data={"statement": "Chem lab due"},
    ))
    session.add(UserContext(
        owner_user_id=user.id, kind="background", key="classes",
        content="Taking Chemistry.", source_capture_id=note.id,
    ))
    conversation = Conversation(owner_user_id=user.id, timezone="America/Vancouver")
    session.add(conversation)
    await session.flush()
    session.add(ConversationTurn(
        conversation_id=conversation.id, request_id="req-1", role="user",
        content="What is due?", status="completed",
    ))
    session.add(SuppressedTopic(
        owner_user_id=user.id, pattern="lemons", reason="stale fact",
    ))
    session.add(ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_test",
        token_hash=hashlib.sha256(b"synthetic").hexdigest(),
        scope_all_areas=True, capabilities=["read"],
    ))
    await session.commit()
    return {"area": area, "capture": capture, "commitment": commitment}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_export_import_round_trip_into_fresh_account(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in ("app.core.files", "app.services.account_export", "app.services.account_import"):
        monkeypatch.setattr(f"{module}.UPLOAD_DIR", tmp_path, raising=False)
    await _seed(session, mock_user, tmp_path)

    exported = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert exported.status_code == 200, exported.text
    before = _semantic(exported.content)

    # Importing over a non-empty account is refused, not merged/duplicated.
    again = await async_client.post(
        "/api/v1/account/import",
        files={"file": ("export.zip", exported.content, "application/zip")},
    )
    assert again.status_code == 409, again.text

    fresh = User(username="restored", hashed_password=mock_user.hashed_password)
    session.add(fresh)
    await session.commit()
    from app.core.dependencies import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: fresh
    imported = await async_client.post(
        "/api/v1/account/import",
        files={"file": ("export.zip", exported.content, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    summary = imported.json()
    assert summary["commitments"] == 2
    assert summary["captures"] == 2
    assert summary["files"] == 1
    assert summary["grants_not_restored"] == 1
    assert summary["suppressions"] == 1
    assert summary["reminders_recreated"] >= 1

    # Grants/secrets are never restored: re-grant is required.
    grants = (await session.execute(
        select(ClientAccessGrant).where(ClientAccessGrant.owner_user_id == fresh.id)
    )).scalars().all()
    assert grants == []
    reminders = (await session.execute(
        select(Notification).where(
            Notification.owner_user_id == fresh.id, Notification.status == "pending")
    )).scalars().all()
    assert reminders, "open commitment should remind again after restore"

    reexported = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert reexported.status_code == 200, reexported.text
    assert _semantic(reexported.content) == before


@pytest.mark.asyncio
@pytest.mark.integration
async def test_import_rejects_tampered_and_unsafe_archives(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in ("app.services.account_export", "app.services.account_import"):
        monkeypatch.setattr(f"{module}.UPLOAD_DIR", tmp_path, raising=False)
    await _seed(session, mock_user, tmp_path)
    exported = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    payloads = _zip_payloads(exported.content)
    payloads["commitments.json"] = b'{"commitments": [], "steps": []}'  # checksum now wrong
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in payloads.items():
            zf.writestr(name, data)
    fresh = User(username="tamper-target", hashed_password="x")
    session.add(fresh)
    await session.commit()
    from app.core.dependencies import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: fresh
    bad = await async_client.post(
        "/api/v1/account/import",
        files={"file": ("export.zip", buf.getvalue(), "application/zip")},
    )
    assert bad.status_code == 400, bad.text
    assert not (await session.execute(
        select(Commitment).where(Commitment.owner_user_id == fresh.id)
    )).scalars().all()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_commitment_forget_propagates_without_touching_siblings_or_capture(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.account_export.UPLOAD_DIR", tmp_path, raising=False)
    seeded = await _seed(session, mock_user, tmp_path)
    doomed, capture = seeded["commitment"], seeded["capture"]
    sibling = Commitment(owner_user_id=mock_user.id, title="History essay", status="planned",
                         data={"capture_ids": [str(capture.id)]})
    session.add(sibling)
    await session.flush()
    for commitment, title in ((doomed, doomed.title), (sibling, sibling.title)):
        session.add(Notification(
            owner_user_id=mock_user.id, commitment_id=commitment.id, kind="commitment_due",
            title=f"Due: {title}", scheduled_for=datetime.now(UTC).replace(tzinfo=None),
            status="pending", idempotency_key=f"rem-{commitment.id}",
        ))
    await session.commit()

    resp = await async_client.delete(f"/api/v1/commitments/{doomed.id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["forgotten"] is True

    listed = await async_client.get("/api/v1/commitments")
    titles = [c["title"] for c in listed.json()]
    assert "Finish Chemistry Lab 4" not in titles
    assert "History essay" in titles and "Old quiz" in titles
    assert await session.get(Capture, capture.id) is not None
    notes = (await session.execute(select(Notification))).scalars().all()
    assert all("Chemistry Lab" not in n.title for n in notes)
    assert any("History essay" in n.title and n.status == "pending" for n in notes)

    # Brief surface: scoped grant brief must not resurrect the forgotten title.
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Brief", token_prefix="llg_brief",
        token_hash=hashlib.sha256(b"brief").hexdigest(), scope_all_areas=True,
        capabilities=["read"],
    )
    session.add(grant)
    await session.commit()
    from app.services.mcp_server import compile_context_brief

    brief = await compile_context_brief(session, grant)
    assert "Chemistry Lab" not in json.dumps(brief)

    workload = await async_client.get("/api/v1/workload")
    assert workload.status_code == 200
    assert "Chemistry Lab" not in workload.text

    exported = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert b"Finish Chemistry Lab 4" not in exported.content

    audit = await async_client.get("/api/v1/account/audit")
    assert audit.status_code == 200, audit.text
    tombstones = [e for e in audit.json() if e["action"] == "commitment_forgotten"]
    assert len(tombstones) == 1
    assert tombstones[0]["target_id"] == str(doomed.id)
    assert "Chemistry" not in json.dumps(tombstones[0]), "tombstone retains no content"

    # Another owner's commitment is invisible, not forgettable.
    other = User(username="other-owner", hashed_password="x")
    session.add(other)
    await session.flush()
    theirs = Commitment(owner_user_id=other.id, title="Theirs", status="planned", data={})
    session.add(theirs)
    await session.commit()
    assert (await async_client.delete(f"/api/v1/commitments/{theirs.id}")).status_code == 404


def _finding(title: str) -> AttentionFinding:
    return AttentionFinding(
        title=title, summary="synthetic", source_type="test_finding",
        source_id=uuid.uuid4(), consequential=True, verified=True, confidence=0.95,
    )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_proactive_daily_cap_audit_and_revoke(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    policy = await async_client.get("/api/v1/attention/policy")
    assert policy.json()["proactive_daily_cap"] == 1  # default bound

    first = await surface_discovery(session, owner_user_id=mock_user.id, finding=_finding("One"))
    assert first is not None
    second = await surface_discovery(session, owner_user_id=mock_user.id, finding=_finding("Two"))
    assert second is None, "second proactive action exceeds the default 1/day cap"
    await session.commit()

    audit = await async_client.get("/api/v1/account/audit")
    assert audit.status_code == 200, audit.text
    actions = [e["action"] for e in audit.json()]
    assert "proactive_created" in actions
    assert "proactive_suppressed" in actions
    created = next(e for e in audit.json() if e["action"] == "proactive_created")
    assert created["actor_type"] == "proactive"
    assert created["evidence_id"]  # evidence link present

    revoked = await async_client.post(f"/api/v1/account/audit/{created['id']}/revoke")
    assert revoked.status_code == 200, revoked.text
    await session.refresh(first)
    assert first.status == "cancelled"

    # Owner can raise the cap; the next proactive action then goes through.
    put = await async_client.put(
        "/api/v1/attention/policy",
        json={"level": "interrupt_for_consequences", "digest_hour": 18,
              "proactive_daily_cap": 3},
    )
    assert put.status_code == 200, put.text
    assert put.json()["proactive_daily_cap"] == 3
    third = await surface_discovery(session, owner_user_id=mock_user.id, finding=_finding("Three"))
    assert third is not None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_agent_write_is_audited(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Agent", token_prefix="llg_agent",
        token_hash=hashlib.sha256(b"agent").hexdigest(), scope_all_areas=True,
        capabilities=["read", "capture", "propose"],
    )
    session.add(grant)
    await session.commit()
    from app.services.mcp_server import _call_tool

    result, is_error = await _call_tool(
        session, grant, "lifelog_remember", {"text": "Synthetic agent note"})
    assert not is_error, result
    audit = await async_client.get("/api/v1/account/audit")
    writes = [e for e in audit.json() if e["action"] == "agent_capture_created"]
    assert len(writes) == 1
    assert writes[0]["actor_id"] == str(grant.id)
    assert writes[0]["target_id"] == result["capture_id"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_digest_append_is_one_proactive_action_not_many(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.attention import set_attention_settings

    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=1)
    first = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("Digest one"))
    second = await surface_discovery(
        session, owner_user_id=mock_user.id, finding=_finding("Digest two"))
    assert first is not None and second is not None
    assert first.id == second.id, "both findings ride the single daily digest"
    assert len(second.payload["items"]) == 2
    await session.commit()
    from app.services.audit import list_audit

    actions = [e.action for e in await list_audit(session, mock_user.id)]
    assert actions.count("proactive_created") == 1
    assert actions.count("proactive_appended") == 1
    assert "proactive_suppressed" not in actions


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suppression_create_delete_are_audited_content_free(
    async_client: AsyncClient, mock_user: User,
) -> None:
    created = await async_client.post(
        "/api/v1/brief/suppressions", json={"pattern": "lemons", "reason": "stale"},
    )
    assert created.status_code == 201, created.text
    deleted = await async_client.delete(
        f"/api/v1/brief/suppressions/{created.json()['id']}",
    )
    assert deleted.status_code == 204, deleted.text
    audit = (await async_client.get("/api/v1/account/audit")).json()
    actions = [e["action"] for e in audit]
    assert "suppression_created" in actions
    assert "suppression_deleted" in actions
    assert "lemons" not in json.dumps(audit)
