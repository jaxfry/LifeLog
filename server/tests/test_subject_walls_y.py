"""Megaloop Y: subject partitions, per-subject grants/briefs, consent,
end-of-subject, per-subject export/erase -- and cross-partition leaks.

The adversarial core: a legacy (self-only) grant and a proxy-scoped
grant must each see exactly their partition across brief, commitments,
search, inspect, timeline, and user-context, including counts.
"""

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.brief import BriefGrant
from app.models.captures import Capture
from app.models.context import ContextLink, LifeArea
from app.models.files import Commitment
from app.models.retrieval import SearchDocument
from app.services import brief as brief_service
from app.services import subjects as subj
from app.services.client_grants import issue_grant
from app.services.mcp_server import compile_context_brief, handle_mcp_rpc
from app.services.retrieval import upsert_search_document


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _owner(session: AsyncSession, name: str = "walls-owner") -> User:
    user = User(username=name, hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _call(session, grant, name, arguments=None):
    body, code = await handle_mcp_rpc(session, grant, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert code == 200 and body is not None
    if body.get("error"):
        return {"error": body["error"]["message"]}, True
    result = body["result"]
    return result["structuredContent"], result["isError"]


async def _seed(session: AsyncSession):
    """Owner-self content + one granted proxy partition (baby)."""
    owner = await _owner(session)
    baby = await subj.create_subject(
        session, owner_user_id=owner.id, display_name="Baby",
        kind="household", consent_basis="guardian",
        consent_note="parent recorded")
    self_cap = Capture(user_id=owner.id, kind="note", status="ready",
                       captured_at=_now(), text_content="selftoken dentist notes")
    proxy_cap = Capture(user_id=owner.id, kind="note", status="ready",
                        captured_at=_now(), text_content="babytoken feeding log",
                        subject_id=baby.id, subject_kind="other",
                        subject_label="Baby", attribution_source="explicit")
    unknown_cap = Capture(user_id=owner.id, kind="note", status="ready",
                          captured_at=_now(), text_content="unknowntoken scale",
                          subject_kind="unknown", actor_kind="unknown",
                          attribution_source="explicit")
    self_commit = Commitment(owner_user_id=owner.id, title="Self passport renewal",
                             status="planned", due_at=_now() + timedelta(days=2), data={})
    proxy_commit = Commitment(owner_user_id=owner.id, title="Baby vaccine appointment",
                              status="planned", subject_id=baby.id,
                              due_at=_now() + timedelta(days=1), data={})
    session.add_all([self_cap, proxy_cap, unknown_cap, self_commit, proxy_commit])
    await session.commit()
    for cap in (self_cap, proxy_cap, unknown_cap):
        await upsert_search_document(
            session, source_type="capture", source_id=cap.id,
            title="note", content=cap.text_content, occurred_at=cap.captured_at,
            metadata={"owner_user_id": str(owner.id)})
    await session.commit()
    return owner, baby, self_cap, proxy_cap, unknown_cap, self_commit, proxy_commit


@pytest.mark.asyncio
@pytest.mark.integration
async def test_consent_precedes_content_grants_and_briefs(session: AsyncSession) -> None:
    owner = await _owner(session)
    client = await subj.create_subject(
        session, owner_user_id=owner.id, display_name="Client A", kind="client")
    assert client.consent_status == "pending"
    cap = Capture(user_id=owner.id, kind="note", status="ready",
                  captured_at=_now(), text_content="client work")
    session.add(cap)
    await session.commit()
    with pytest.raises(ValueError, match="not open"):
        await subj.assign_row(session, owner_user_id=owner.id,
                              target_type="capture", target_id=cap.id,
                              subject_id=client.id)
    with pytest.raises(ValueError, match="no recorded consent"):
        await issue_grant(session, owner_user_id=owner.id, name="client-app",
                          scope_all_areas=True, subject_ids=[client.id])
    await subj.record_consent(session, owner_user_id=owner.id,
                              subject_id=client.id, basis="contract")
    result = await subj.assign_row(session, owner_user_id=owner.id,
                                   target_type="capture", target_id=cap.id,
                                   subject_id=client.id)
    assert result["subject_id"] == str(client.id)
    grant, _ = await issue_grant(session, owner_user_id=owner.id, name="client-app",
                                 scope_all_areas=True, subject_ids=[client.id])
    assert grant.subject_ids == [str(client.id)]
    # One self partition only, idempotent.
    me1 = await subj.ensure_self_subject(session, owner.id)
    me2 = await subj.ensure_self_subject(session, owner.id, "Other name")
    assert me1.id == me2.id and me1.consent_basis == "self"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cross_partition_leak_matrix(session: AsyncSession) -> None:
    owner, baby, _self_cap, proxy_cap, _unknown_cap, _self_commit, _proxy_commit = \
        await _seed(session)
    legacy, _ = await issue_grant(session, owner_user_id=owner.id, name="legacy",
                                  scope_all_areas=True, capabilities=["read"])
    proxy_grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="baby-app", scope_all_areas=True,
        capabilities=["read"], subject_ids=[baby.id])
    all_grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="household", scope_all_areas=True,
        capabilities=["read"], scope_all_subjects=True)

    # Briefs: each grant sees only its partition; unknown row nowhere.
    legacy_brief = await compile_context_brief(session, legacy)
    assert legacy_brief["scope"] == "subject_partition"
    titles = [c["title"] for c in legacy_brief["open_commitments"]]
    assert titles == ["Self passport renewal"]
    assert "babytoken" not in json.dumps(legacy_brief)
    assert "unknowntoken" not in json.dumps(legacy_brief)

    proxy_brief = await compile_context_brief(session, proxy_grant)
    assert [c["title"] for c in proxy_brief["open_commitments"]] == \
        ["Baby vaccine appointment"]
    assert "selftoken" not in json.dumps(proxy_brief)
    assert "unknowntoken" not in json.dumps(proxy_brief)

    all_brief = await compile_context_brief(session, all_grant)
    assert {c["title"] for c in all_brief["open_commitments"]} == \
        {"Self passport renewal", "Baby vaccine appointment"}
    assert "unknowntoken" not in json.dumps(all_brief)

    # Commitments tool + counts do not leak the other partition's size.
    data, err = await _call(session, legacy, "lifelog_commitments", {})
    assert not err
    assert [d["title"] for d in data["deadlines"]] == ["Self passport renewal"]
    assert data["total_matching"] == 1
    data, err = await _call(session, proxy_grant, "lifelog_commitments", {})
    assert not err and [d["title"] for d in data["deadlines"]] == \
        ["Baby vaccine appointment"] and data["total_matching"] == 1

    # Search: proxy token invisible to legacy, self token invisible to proxy.
    data, err = await _call(session, legacy, "lifelog_search", {"query": "babytoken"})
    assert not err and data["hits"] == []
    data, err = await _call(session, proxy_grant, "lifelog_search", {"query": "babytoken"})
    assert not err and len(data["hits"]) == 1
    data, err = await _call(session, proxy_grant, "lifelog_search", {"query": "selftoken"})
    assert not err and data["hits"] == []

    # Inspect: cross-partition source id is indistinguishable from absent.
    data, err = await _call(session, legacy, "lifelog_inspect_evidence",
                            {"source_id": str(proxy_cap.id)})
    assert err
    data, err = await _call(session, proxy_grant, "lifelog_inspect_evidence",
                            {"source_id": str(proxy_cap.id)})
    assert not err

    # Timeline aggregates fail closed; user-context is self-only.
    start = (_now() - timedelta(days=1)).isoformat()
    end = (_now() + timedelta(days=1)).isoformat()
    data, err = await _call(session, legacy, "lifelog_timeline",
                            {"start_at": start, "end_at": end})
    assert err and "subject" in data["error"].casefold()
    data, err = await _call(session, proxy_grant, "lifelog_user_context", {})
    assert err


@pytest.mark.asyncio
@pytest.mark.integration
async def test_subject_grant_writes_into_its_partition(session: AsyncSession) -> None:
    owner, baby, *_ = await _seed(session)
    grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="baby-capture", scope_all_areas=True,
        capabilities=["read", "capture", "propose"], subject_ids=[baby.id])
    data, err = await _call(session, grant, "lifelog_remember",
                            {"text": "baby slept through"})
    assert not err, data
    cap = await session.get(Capture, uuid.UUID(data["capture_id"]))
    assert cap.subject_id == baby.id and cap.subject_kind == "other"
    doc = await session.scalar(select(SearchDocument).where(
        SearchDocument.source_id == cap.id))
    assert doc is not None and doc.subject_id == baby.id

    # Propose create stamps the partition; targeting self commitment denied.
    data, err = await _call(session, grant, "lifelog_propose_action", {
        "summary": "book checkup", "action_type": "create_commitment",
        "action": {"title": "Baby checkup"}})
    assert not err, data
    from app.models.context import ReviewItem

    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "proposed_action"))).scalars().first()
    assert item.payload["action"]["subject_id"] == str(baby.id)

    self_commit = (await session.execute(select(Commitment).where(
        Commitment.title == "Self passport renewal"))).scalars().one()
    data, err = await _call(session, grant, "lifelog_propose_action", {
        "summary": "cancel it", "action_type": "cancel_commitment",
        "action": {"commitment_id": str(self_commit.id)}})
    assert err and "subject" in data["error"].casefold()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_revoke_and_end_seal_partition_but_export_survives(
    session: AsyncSession,
) -> None:
    owner, baby, *_ = await _seed(session)
    proxy_grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="baby-app", scope_all_areas=True,
        subject_ids=[baby.id])
    all_grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="household", scope_all_areas=True,
        scope_all_subjects=True)

    _subject, sealed = await subj.revoke_consent(
        session, owner_user_id=owner.id, subject_id=baby.id)
    assert sealed["client_grants_revoked"] == 1
    await session.refresh(proxy_grant)
    assert not proxy_grant.is_active and proxy_grant.revoked_at is not None

    # All-subjects grant survives but stops reading the sealed partition.
    brief = await compile_context_brief(session, all_grant)
    assert "babytoken" not in json.dumps(brief)
    assert [c["title"] for c in brief["open_commitments"]] == ["Self passport renewal"]

    # No new assignment into a sealed partition; export (handover) works.
    cap = Capture(user_id=owner.id, kind="note", status="ready",
                  captured_at=_now(), text_content="late note")
    session.add(cap)
    await session.commit()
    with pytest.raises(ValueError, match="not open"):
        await subj.assign_row(session, owner_user_id=owner.id,
                              target_type="capture", target_id=cap.id,
                              subject_id=baby.id)
    payload = await subj.build_subject_export_zip(
        session, owner_user_id=owner.id, subject_id=baby.id)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        exported = json.loads(archive.read("subject.json"))
    assert exported["manifest"]["counts"] == {
        "captures": 1, "events": 0, "commitments": 1,
        "claims": 0, "readings": 0, "open_loops": 0,
        "egress_ledger_entries": 0}  # AY derived; GB egress rows
    assert "selftoken" not in json.dumps(exported)
    assert "babytoken" in json.dumps(exported)

    ended, _ = await subj.end_subject(
        session, owner_user_id=owner.id, subject_id=baby.id, reason="grew up")
    assert ended.consent_status == "ended" and ended.ended_at is not None
    with pytest.raises(ValueError, match="already ended"):
        await subj.end_subject(session, owner_user_id=owner.id, subject_id=baby.id)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_erase_partition_leaves_self_intact(session: AsyncSession) -> None:
    owner, baby, self_cap, proxy_cap, *_ = await _seed(session)
    counts = await subj.erase_subject_partition(
        session, owner_user_id=owner.id, subject_id=baby.id)
    assert counts["captures"] == 1 and counts["commitments"] == 1
    assert await session.get(Capture, proxy_cap.id) is None
    assert await session.get(Capture, self_cap.id) is not None
    remaining = list((await session.execute(select(Commitment))).scalars())
    assert [c.title for c in remaining] == ["Self passport renewal"]
    docs = list((await session.execute(select(SearchDocument))).scalars())
    assert all(d.subject_id != baby.id for d in docs)
    subject = await subj.get_subject(session, owner.id, baby.id)
    assert subject.consent_status == "ended"
    assert not await subj.walls_active(session, owner.id)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_wake_brief_grant_is_subject_walled(session: AsyncSession) -> None:
    owner, baby, self_cap, proxy_cap, *_ = await _seed(session)
    area = LifeArea(user_id=owner.id, slug="home", name="Home")
    session.add(area)
    await session.commit()
    for cap in (self_cap, proxy_cap):
        session.add(ContextLink(life_area_id=area.id, target_type="capture",
                                target_id=cap.id, source="user"))
    await session.commit()
    # Self wake grant cannot be minted over a proxy question, and vice versa.
    assert await brief_service.issue(
        session, owner=owner.id, area=area.id, question=proxy_cap.id) is None
    assert await brief_service.issue(
        session, owner=owner.id, area=area.id, question=self_cap.id,
        subject=baby.id) is None
    issued = await brief_service.issue(
        session, owner=owner.id, area=area.id, question=proxy_cap.id,
        subject=baby.id)
    assert issued is not None
    grant, _token = issued
    assert grant.subject_id == baby.id
    # Ending the subject deletes its brief grants.
    await subj.end_subject(session, owner_user_id=owner.id, subject_id=baby.id)
    assert await session.get(BriefGrant, grant.id) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_subjects_api_round_trip_and_step_up(async_client, mock_user) -> None:
    created = await async_client.post("/api/v1/subjects", json={
        "display_name": "Mum", "kind": "proxy",
        "consent_basis": "subject_direct"})
    assert created.status_code == 201, created.text
    subject_id = created.json()["id"]
    listed = await async_client.get("/api/v1/subjects")
    assert listed.status_code == 200
    assert listed.json()[0]["slug"] == "mum"
    assert listed.json()[0]["counts"]["captures"] == 0

    # Export rides the conftest step-up header; without it, refused.
    exported = await async_client.get(f"/api/v1/subjects/{subject_id}/export?encrypted=false&confirm_plaintext=true")
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/zip"
    refused = await async_client.get(
        f"/api/v1/subjects/{subject_id}/export",
        headers={"X-LifeLog-Step-Up-Password": "wrong"})
    assert refused.status_code in (401, 403)

    ended = await async_client.post(
        f"/api/v1/subjects/{subject_id}/end", json={"reason": "moved out"})
    assert ended.status_code == 200
    assert ended.json()["subject"]["consent_status"] == "ended"
