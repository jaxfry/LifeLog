"""B10 adversarial audit probes for tonight's new surfaces (synthetic only).

Each test is a probe: scoped-grant inference, import abuse, audit content,
suppression abuse, bulk/correction gating, loud-failure/manual entry.
"""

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

from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ContextLink, LifeArea, MemoryPolicy, ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.mcp_server import compile_context_brief


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _area(session: AsyncSession, user: User, name: str) -> LifeArea:
    area = LifeArea(user_id=user.id, slug=name.casefold(), name=name)
    session.add(area)
    await session.flush()
    return area


async def _grant(session: AsyncSession, user: User, areas: list[LifeArea]) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="SchoolOnly", token_prefix="llg_s",
        token_hash=uuid.uuid4().hex, scope_all_areas=False,
        area_ids=[str(a.id) for a in areas], capabilities=["read"],
    )
    session.add(grant)
    await session.commit()
    return grant


async def _commitment(
    session: AsyncSession, user: User, title: str, *, area: LifeArea | None = None,
    policy: str | None = None, days: int = 0, needs_review: bool = False,
) -> Commitment:
    row = Commitment(
        owner_user_id=user.id, title=title, status="planned",
        data={"due_date": (_now().date() + timedelta(days=days)).isoformat(),
              "deadline_timezone": "UTC", "date_status": "resolved",
              **({"date_needs_review": True} if needs_review else {})},
    )
    session.add(row)
    await session.flush()
    if area is not None:
        session.add(ContextLink(life_area_id=area.id, target_type="commitment", target_id=row.id))
    if policy:
        session.add(MemoryPolicy(
            user_id=user.id, target_type="commitment", target_id=row.id,
            visibility=policy,
            allowed_area_ids=[str(area.id)] if policy == "selected_areas" and area else [],
        ))
    await session.flush()
    return row


# --------------------------------------------------------------- 1. scoped grants

@pytest.mark.asyncio
@pytest.mark.integration
async def test_school_grant_cannot_infer_personal_counts_titles_or_missed(
    session: AsyncSession, mock_user: User,
) -> None:
    school = await _area(session, mock_user, "School")
    personal = await _area(session, mock_user, "Personal")
    await _commitment(session, mock_user, "Physics quiz", area=school)
    secret = await _commitment(
        session, mock_user, "Therapy appointment secret", area=personal, needs_review=True)
    private = await _commitment(
        session, mock_user, "Private diary deadline", area=school, policy="private")
    # Missed reminders: school one counts, personal/private must not.
    for row in (secret, private):
        session.add(Notification(
            owner_user_id=mock_user.id, commitment_id=row.id, kind="commitment_due",
            title=row.title, status="pending",
            scheduled_for=_now() - timedelta(hours=3),
            idempotency_key=f"missed-{row.id}",
        ))
    # Pending inbox: failure on a personal capture + obligation on private capture.
    for area, kind in ((personal, "capture_processing_failure"), (school, "source_obligation")):
        cap = Capture(user_id=mock_user.id, kind="photo", status="failed",
                      captured_at=_now(), timezone="UTC",
                      privacy={"visibility": "private"} if area is school else {})
        session.add(cap)
        await session.flush()
        session.add(ContextLink(life_area_id=area.id, target_type="capture", target_id=cap.id))
        session.add(ReviewItem(
            user_id=mock_user.id, kind=kind, source_type="capture_failure",
            source_id=cap.id, capture_id=cap.id, life_area_id=area.id,
            title="Couldn't read this photo — retake or type it in", status="pending",
        ))
    # Global phone-sync timestamps are device-activity metadata, not school data.
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"notification_sync": {"phone-1": {
            "last_ack_at": "2026-12-24T10:00:00",
            "last_schedule_fetch_at": "2026-12-24T10:01:00",
            "last_seen_at": "2026-12-24T10:01:00"}}},
    ))
    await session.commit()
    grant = await _grant(session, mock_user, [school])

    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    blob = json.dumps(brief)
    assert "Physics quiz" in blob
    assert "Therapy" not in blob and "Private diary" not in blob
    assert brief["counts"]["open_commitments"] == 1
    assert brief["needs_review_count"] == 0
    assert brief["pending_inbox_count"] == 0, brief
    assert brief["unreadable_captures"] == 0
    assert brief["missed_reminders"] == []
    assert brief["reminder_sync"]["missed_count"] == 0
    assert brief["reminder_sync"]["last_phone_sync_at"] is None, brief["reminder_sync"]
    assert brief["reminder_sync"]["last_schedule_fetch_at"] is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_pending_count_tag_cannot_override_anchor_area_links(
    session: AsyncSession, mock_user: User,
) -> None:
    """An item tagged School whose anchor commitment is Personal-only must not
    even increment the School pending count (existence inference)."""
    school = await _area(session, mock_user, "School")
    personal = await _area(session, mock_user, "Personal")
    secret = await _commitment(session, mock_user, "Personal only thing", area=personal)
    session.add(ReviewItem(
        user_id=mock_user.id, kind="commitment_update", source_type="commitment",
        source_id=secret.id, life_area_id=school.id,
        title="Update Personal only thing", status="pending",
    ))
    # Missed-reminder catch-up item for the personal commitment, tagged School.
    notice = Notification(
        owner_user_id=mock_user.id, commitment_id=secret.id, kind="commitment_due",
        title=secret.title, status="pending", scheduled_for=_now() - timedelta(hours=2),
        idempotency_key=f"missed-tag-{secret.id}",
    )
    session.add(notice)
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="missed_reminder", source_type="missed_reminder",
        source_id=notice.id, life_area_id=school.id,
        title=f"Missed reminder: {secret.title}", status="pending",
    ))
    await session.commit()
    grant = await _grant(session, mock_user, [school])
    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert brief["pending_inbox_count"] == 0, brief


@pytest.mark.asyncio
@pytest.mark.integration
async def test_foreign_ids_rejected_on_new_endpoints(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    other = User(username="other-b", hashed_password="x")
    session.add(other)
    await session.flush()
    foreign_commitment = await _commitment(session, other, "Other owner secret")
    notice = Notification(
        owner_user_id=other.id, commitment_id=foreign_commitment.id, kind="commitment_due",
        title="Other owner secret", status="pending", scheduled_for=_now() + timedelta(days=1),
        idempotency_key=f"foreign-{foreign_commitment.id}",
    )
    session.add(notice)
    item = ReviewItem(
        user_id=other.id, kind="source_obligation", source_type="memory_claim",
        source_id=uuid.uuid4(), title="Track? Other owner secret", status="pending",
    )
    session.add(item)
    suppression = SuppressedTopic(owner_user_id=other.id, pattern="lemons")
    session.add(suppression)
    await session.commit()

    for method, url, payload in [
        ("delete", f"/api/v1/commitments/{foreign_commitment.id}", None),
        ("get", f"/api/v1/commitments/{foreign_commitment.id}/reminder", None),
        ("post", f"/api/v1/notifications/{notice.id}/synced", {"client_id": "x"}),
        ("post", f"/api/v1/notifications/{notice.id}/fired", {"client_id": "x"}),
        ("post", f"/api/v1/inbox/{item.id}/decision", {"decision": "accept", "value": {}}),
        ("delete", f"/api/v1/brief/suppressions/{suppression.id}", None),
        ("post", f"/api/v1/account/audit/{uuid.uuid4()}/revoke", None),
    ]:
        resp = await async_client.request(method, url, json=payload)
        assert resp.status_code == 404, (method, url, resp.status_code, resp.text)
        assert "Other owner secret" not in resp.text
    bulk = await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"item_ids": [str(item.id), str(uuid.uuid4())]})
    assert bulk.status_code == 200
    assert bulk.json()["accepted"] == []
    assert {tuple(s["reasons"]) for s in bulk.json()["skipped"]} == {("not_found",)}
    ledger = await async_client.get(
        f"/api/v1/notifications/ledger?commitment_id={foreign_commitment.id}")
    assert ledger.json()["reminders"] == []
    # Foreign rows untouched.
    assert await session.get(Commitment, foreign_commitment.id) is not None
    refreshed = await session.get(Notification, notice.id)
    assert refreshed.status == "pending"


# --------------------------------------------------------------- 2. import

def _archive(files: dict[str, bytes], *, manifest_files: dict | None = None,
             extra: list[tuple[str, bytes]] | None = None) -> bytes:
    manifest = {
        "format": "lifelog-account-export-v1",
        "files": manifest_files if manifest_files is not None else {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in files.items()
        },
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        for name, data in extra or []:
            zf.writestr(name, data)
        zf.writestr("manifest.json", json.dumps(manifest))
    return buf.getvalue()


async def _import_as(async_client: AsyncClient, session: AsyncSession, content: bytes,
                     username: str):
    fresh = User(username=username, hashed_password="x")
    session.add(fresh)
    await session.commit()
    from app.core.dependencies import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: fresh
    resp = await async_client.post(
        "/api/v1/account/import",
        files={"file": ("export.zip", content, "application/zip")})
    return fresh, resp


@pytest.mark.asyncio
@pytest.mark.integration
async def test_import_rejects_unlisted_duplicate_and_symlink_entries(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.account_import.UPLOAD_DIR", tmp_path, raising=False)
    commitments = json.dumps({"commitments": [], "steps": []}).encode()
    # Tamper bypass: payload present but omitted from manifest checksums.
    unlisted = _archive({"commitments.json": commitments}, manifest_files={})
    _, resp = await _import_as(async_client, session, unlisted, "imp-unlisted")
    assert resp.status_code == 400, resp.text

    dup = _archive({"commitments.json": commitments},
                   extra=[("commitments.json", commitments)])
    _, resp = await _import_as(async_client, session, dup, "imp-dup")
    assert resp.status_code == 400, resp.text

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("captures/files/link.png")
        info.external_attr = 0o120777 << 16  # symlink
        zf.writestr(info, "/etc/passwd")
        zf.writestr("manifest.json", json.dumps({
            "format": "lifelog-account-export-v1",
            "files": {"captures/files/link.png": {
                "sha256": hashlib.sha256(b"/etc/passwd").hexdigest()}}}))
    _, resp = await _import_as(async_client, session, buf.getvalue(), "imp-symlink")
    assert resp.status_code == 400, resp.text
    assert not list(tmp_path.rglob("*passwd*"))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_import_malformed_rows_and_step_cycles_are_400_not_500(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.account_import.UPLOAD_DIR", tmp_path, raising=False)
    malformed = _archive({
        "commitments.json": json.dumps({"commitments": [{"status": "planned"}], "steps": []}).encode(),
    })
    _, resp = await _import_as(async_client, session, malformed, "imp-malformed")
    assert resp.status_code == 400, resp.text

    cid, s1, s2 = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    cyclic = _archive({
        "commitments.json": json.dumps({
            "commitments": [{"id": cid, "title": "Loop", "status": "planned", "data": {}}],
            "steps": [
                {"id": s1, "commitment_id": cid, "parent_id": s2, "title": "a", "status": "ready"},
                {"id": s2, "commitment_id": cid, "parent_id": s1, "title": "b", "status": "ready"},
            ],
        }).encode(),
    })
    fresh, resp = await _import_as(async_client, session, cyclic, "imp-cycle")
    assert resp.status_code == 400, resp.text
    assert not (await session.execute(
        select(Commitment).where(Commitment.owner_user_id == fresh.id))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_import_restores_area_links_and_privacy_policies(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Restore must not widen privacy: a private School commitment stays
    private and area-linked, not global whole-life."""
    for module in ("app.services.account_export", "app.services.account_import"):
        monkeypatch.setattr(f"{module}.UPLOAD_DIR", tmp_path, raising=False)
    school = await _area(session, mock_user, "School")
    await _commitment(session, mock_user, "Private school deadline",
                      area=school, policy="private")
    await session.commit()
    exported = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert exported.status_code == 200, exported.text

    fresh, resp = await _import_as(async_client, session, exported.content, "imp-privacy")
    assert resp.status_code == 200, resp.text
    restored = (await session.execute(
        select(Commitment).where(Commitment.owner_user_id == fresh.id))).scalars().one()
    assert restored.title == "Private school deadline"
    policy = (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == fresh.id, MemoryPolicy.target_id == restored.id,
    ))).scalars().one()
    assert policy.visibility == "private"
    links = (await session.execute(select(ContextLink).where(
        ContextLink.target_type == "commitment", ContextLink.target_id == restored.id,
    ))).scalars().all()
    assert len(links) == 1
    restored_area = await session.get(LifeArea, links[0].life_area_id)
    assert restored_area is not None and restored_area.user_id == fresh.id
    assert restored_area.name == "School"


# --------------------------------------------------------------- 3/4. audit + suppression

@pytest.mark.asyncio
@pytest.mark.integration
async def test_audit_log_is_content_free_for_suppressions_and_forget(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    created = await async_client.post(
        "/api/v1/brief/suppressions", json={"pattern": "lemons", "reason": "stale"})
    assert created.status_code == 201, created.text
    row = await _commitment(session, mock_user, "Secret mapping title")
    row.mapping_key = "school:secret-course-contract"
    session.add(row)
    await session.commit()
    assert (await async_client.delete(f"/api/v1/commitments/{row.id}")).status_code == 200

    audit = await async_client.get("/api/v1/account/audit")
    blob = json.dumps(audit.json())
    # Unsalted hashes of low-entropy patterns/mapping keys are dictionary-
    # reversible, so they are content, not content-free metadata.
    assert hashlib.sha256(b"lemons").hexdigest()[:16] not in blob
    assert hashlib.sha256(b"school:secret-course-contract").hexdigest() not in blob
    assert "lemons" not in blob and "Secret mapping" not in blob


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suppression_pattern_validation_and_owner_isolation(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    # Punctuation-only pattern folds to empty (would be a no-op rule) -> reject.
    resp = await async_client.post("/api/v1/brief/suppressions", json={"pattern": "!!"})
    assert resp.status_code == 422, resp.text
    resp = await async_client.post("/api/v1/brief/suppressions", json={"pattern": "  "})
    assert resp.status_code == 422, resp.text

    from app.services.brief_quality import matches_suppression

    assert matches_suppression("anything at all", ["", "!!", "   "]) is False
    assert matches_suppression("Lemons, again!", ["lemons"]) is True
    # Regex metacharacters are literal text, never a pattern engine.
    assert matches_suppression("aaaaaaaaaaaaaaaaaaaaaaaaaaaaab", ["(a+)+$"]) is False

    other = User(username="supp-other", hashed_password="x")
    session.add(other)
    await session.flush()
    session.add(SuppressedTopic(owner_user_id=other.id, pattern="physics"))
    school = await _area(session, mock_user, "School")
    await _commitment(session, mock_user, "Physics quiz", area=school)
    await session.commit()
    grant = await _grant(session, mock_user, [school])
    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert "Physics quiz" in json.dumps(brief), "another owner's suppression hid my brief"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suppressed_topic_does_not_leak_via_deadline_description_or_life_md(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.models.assistant_context import UserContext
    from app.models.captures import Capture as Cap
    from app.services.assistant_context import render_life_markdown
    from app.services.tools import execute_tool

    session.add(SuppressedTopic(owner_user_id=mock_user.id, pattern="lemons"))
    row = await _commitment(session, mock_user, "Buy groceries")
    row.description = "remember the lemons for Friday"
    row.data = {**row.data, "original_due_phrase": "lemons due Friday"}
    session.add(row)
    note = Cap(user_id=mock_user.id, kind="note", status="ready",
               captured_at=_now(), text_content="likes lemons")
    session.add(note)
    await session.flush()
    session.add(UserContext(
        owner_user_id=mock_user.id, kind="preference", key="fruit",
        content="Loves lemons daily", source_capture_id=note.id, visibility="global",
    ))
    await session.commit()

    deadlines = await execute_tool(
        session, user_id=mock_user.id, area_id=None,
        name="list_deadlines", arguments={"limit": 25})
    assert "lemons" not in json.dumps(deadlines).casefold(), deadlines
    md = await render_life_markdown(
        session, mock_user.id, enforce_policy=True, apply_suppressions=True)
    assert "lemons" not in md.casefold(), md


# --------------------------------------------------------------- 5. bulk / correction

async def _obligation_item(
    session: AsyncSession, user: User, *, title: str, confidence: float | None = 0.95,
    days: int = 7,
) -> ReviewItem:
    from tests.test_inbox_trust import seed_obligation

    due = _now().date() + timedelta(days=days)
    return await seed_obligation(
        session, user, title=title,
        due_expression=f"due {due.strftime('%B')} {due.day}, {due.year}",
        confidence=confidence)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_gate_blocks_missing_confidence_and_ambiguous_exact_match(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    no_conf = await _obligation_item(session, mock_user, title="Unrated homework", confidence=None)
    await _commitment(session, mock_user, "Duplicate title task", days=3)
    await _commitment(session, mock_user, "Duplicate title task", days=4)
    ambiguous = await _obligation_item(session, mock_user, title="Duplicate title task", days=9)
    await session.commit()

    inbox = await async_client.get("/api/v1/inbox?status=pending&limit=50")
    rows = inbox.json()
    # BW: both commitment asks coalesce into ONE digest card; members
    # are named in its payload, not listed as individual cards.
    digests = [i["payload"]["digest_card"] for i in rows
               if (i.get("payload") or {}).get("digest_card")]
    assert len(digests) == 1, rows
    assert set(digests[0]["member_ids"]) == {str(no_conf.id), str(ambiguous.id)}
    expanded = await async_client.get(
        "/api/v1/inbox", params={"digest_batch_id": digests[0]["batch_id"]})
    previews = {i["id"]: i["obligation"] for i in expanded.json()
                if i.get("obligation")}
    assert previews[str(no_conf.id)]["confident"] is False, previews[str(no_conf.id)]
    assert previews[str(ambiguous.id)]["confident"] is False, previews[str(ambiguous.id)]
    assert previews[str(ambiguous.id)]["blockers"], previews[str(ambiguous.id)]

    bulk = await async_client.post("/api/v1/inbox/bulk-accept", json={
        "item_ids": [str(no_conf.id), str(ambiguous.id)]})
    assert bulk.json()["accepted"] == [], bulk.text
    assert bulk.json()["failed"] == [], bulk.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_accept_same_title_items_do_not_merge_into_each_other(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    """Two distinct same-title obligations in one bulk run: the second must
    not silently merge into (and redate) the commitment the first created."""
    first = await _obligation_item(session, mock_user, title="Quiz review", days=7)
    second = await _obligation_item(session, mock_user, title="Quiz review", days=14)
    await session.commit()
    bulk = await async_client.post("/api/v1/inbox/bulk-accept", json={
        "item_ids": [str(first.id), str(second.id)]})
    body = bulk.json()
    assert len(body["accepted"]) == 1, body
    assert len(body["skipped"]) == 1, body
    rows = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars().all()
    assert len(rows) == 1


# --------------------------------------------------------------- 6. loud failure / manual

@pytest.mark.asyncio
@pytest.mark.integration
async def test_manual_entry_on_private_capture_stays_private_and_scoped(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    school = await _area(session, mock_user, "School")
    capture = Capture(
        user_id=mock_user.id, kind="photo", status="failed", captured_at=_now(),
        timezone="UTC", privacy={"visibility": "private"},
    )
    session.add(capture)
    await session.flush()
    session.add(ContextLink(life_area_id=school.id, target_type="capture", target_id=capture.id))
    await session.commit()

    resp = await async_client.post(
        f"/api/v1/captures/{capture.id}/manual-obligations",
        json={"obligations": [{"title": "Private typed secret",
                               "due_date": (_now().date() + timedelta(days=2)).isoformat()}]})
    assert resp.status_code == 200, resp.text
    grant = await _grant(session, mock_user, [school])
    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert "Private typed secret" not in json.dumps(brief), brief
    assert brief["counts"]["open_commitments"] == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_manual_entry_dedupe_does_not_cross_life_areas(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    school = await _area(session, mock_user, "School")
    personal = await _area(session, mock_user, "Personal")
    due = (_now().date() + timedelta(days=5)).isoformat()
    existing = await _commitment(session, mock_user, "Dentist forms", area=personal, days=5)
    existing.status = "suggested"
    existing.data = {**existing.data, "date_needs_review": True}
    session.add(existing)
    capture = Capture(user_id=mock_user.id, kind="photo", status="failed",
                      captured_at=_now(), timezone="UTC")
    session.add(capture)
    await session.flush()
    session.add(ContextLink(life_area_id=school.id, target_type="capture", target_id=capture.id))
    await session.commit()

    resp = await async_client.post(
        f"/api/v1/captures/{capture.id}/manual-obligations",
        json={"obligations": [{"title": "Dentist forms", "due_date": due}]})
    assert resp.status_code == 200, resp.text
    created = resp.json()["obligations"][0]
    assert created["created"] is True, resp.text
    assert created["id"] != str(existing.id)
    refreshed = await session.get(Commitment, existing.id)
    assert refreshed.status == "suggested", "school manual entry confirmed a personal suggestion"
    assert refreshed.data.get("date_needs_review") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_forget_scrubs_claim_and_inbox_payload_title(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    row = await _commitment(session, mock_user, "Forgettable secret title")
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment", predicate="obligation",
        value={"title": "Forgettable secret title"}, reconciliation_status="accepted",
        extractor="test", extraction_version=1, ontology_version="1",
        derivation_key=uuid.uuid4().hex,
        canonical_target_type="commitment", canonical_target_id=row.id,
        data={"quote": "Forgettable secret title due Friday",
              "proposed_action": {"title": "Forgettable secret title", "intent": "obligation"}},
    )
    session.add(claim)
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, title="Track this obligation? Forgettable secret title",
        summary="Forgettable secret title due Friday", status="accepted",
        payload={"commitment_id": str(row.id), "claim_id": str(claim.id)},
    ))
    await session.commit()

    claim_id, owner_id = claim.id, mock_user.id
    assert (await async_client.delete(f"/api/v1/commitments/{row.id}")).status_code == 200
    session.expire_all()
    items = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id))).scalars().all()
    assert all("Forgettable" not in (i.title + (i.summary or "") + json.dumps(i.payload))
               for i in items), [(i.title, i.payload) for i in items]
    refreshed_claim = await session.get(MemoryClaim, claim_id)
    assert refreshed_claim is not None and refreshed_claim.invalidated_at is not None
    assert "Forgettable" not in json.dumps(
        {"value": refreshed_claim.value, "data": refreshed_claim.data})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ack_on_cancelled_reminder_does_not_fake_phone_sync(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    notice = Notification(
        owner_user_id=mock_user.id, kind="commitment_due", title="Cancelled thing",
        status="cancelled", scheduled_for=_now() + timedelta(days=1),
        idempotency_key=f"cancelled-{uuid.uuid4()}",
    )
    session.add(notice)
    await session.commit()
    resp = await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced", json={"client_id": "phone-1"})
    assert resp.status_code == 409, resp.text
    ledger = await async_client.get("/api/v1/notifications/ledger")
    assert ledger.json()["last_phone_sync_at"] is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_untagged_obligation_does_not_confidently_merge_into_area_work(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    personal = await _area(session, mock_user, "Personal")
    existing = await _commitment(
        session, mock_user, "Submit Chemistry titration lab report",
        area=personal, days=5)
    item = await _obligation_item(
        session, mock_user, title="Chemistry titration lab report", days=7)
    await session.commit()
    inbox = await async_client.get("/api/v1/inbox?status=pending&limit=50")
    preview = next(i["obligation"] for i in inbox.json() if i["id"] == str(item.id))
    assert preview["moved_deadline"]["match"] != "confident", preview
    assert preview["confident"] is False
    bulk = await async_client.post("/api/v1/inbox/bulk-accept", json={})
    assert bulk.json()["accepted"] == []
    existing_id = existing.id
    session.expire_all()
    refreshed = await session.get(Commitment, existing_id)
    assert refreshed.data["due_date"] == (_now().date() + timedelta(days=5)).isoformat()


def test_import_archive_zip_slip_variants_and_decompression_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import account_import
    from app.services.account_import import ImportRejected, _read_archive

    for evil in ("../escape.txt", "/abs.txt", "a/../../b.txt", "a\\..\\b.txt",
                 "captures/files/../../escape"):
        with pytest.raises(ImportRejected):
            _read_archive(_archive({evil: b"x"}))
    # Highly compressible payload over the (monkeypatched) cap is rejected
    # on actual decompressed bytes, not the header claim alone.
    monkeypatch.setattr(account_import, "MAX_UNCOMPRESSED_BYTES", 1024)
    bomb = _archive({"commitments.json": b"0" * 100_000})
    assert len(bomb) < 5000  # tiny on the wire
    with pytest.raises(ImportRejected):
        _read_archive(bomb)
