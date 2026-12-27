"""Security fixes (megaloop impl G): device capability split, agent
provenance demotion, grant lifetime cap + step-up, global-declaration
scoping, propose confirmation binding, disconnect-erases-secrets.

Each test names the audit finding it regresses (SECURITY.md #1-#4, #7, #8).
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import UserContext
from app.models.auth import Device, User
from app.models.captures import Capture
from app.models.config import Extension
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment
from app.models.sources import SourceConnection, SourceSecret
from app.services.assistant_context import current_user_context, declare_user_context
from app.services.client_grants import authenticate_grant, issue_grant
from app.services.evidence_authority import assess_reading_authority
from app.services.intake import capture_text_provenance
from app.services.source_secrets import get_source_secrets, set_source_secret
from app.services.tools import execute_tool
from tests.reader_fixtures import obligation, read_batch


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _area(session: AsyncSession, user: User, name: str) -> LifeArea:
    area = LifeArea(user_id=user.id, name=name, slug=name.casefold())
    session.add(area)
    await session.commit()
    await session.refresh(area)
    return area


# ---------------------------------------------------------------- finding 1

@pytest.mark.asyncio
@pytest.mark.integration
async def test_device_key_is_capture_only(
    async_client: AsyncClient, session: AsyncSession, mock_device_auth: Device,
) -> None:
    owner_id = mock_device_auth.user_id
    # A pre-existing owner capture the device must never touch.
    owner_capture = Capture(
        user_id=owner_id, kind="note", status="ready", captured_at=_now(),
        text_content="private owner note",
    )
    session.add(owner_capture)
    await session.commit()

    # Capture creation still works for the device.
    created = await async_client.post(
        "/api/v1/captures/notes",
        json={
            "text": "device note",
            "context_hints": {"source": "mcp_client", "grant_id": "forged"},
        },
    )
    assert created.status_code == 201, created.text
    device_capture_id = created.json()["capture"]["id"]
    stored = await session.get(Capture, uuid.UUID(device_capture_id))
    # Reserved provenance hints are server-owned, never client-forged.
    assert stored.context_hints.get("captured_via") == "device"
    assert "grant_id" not in stored.context_hints
    assert stored.context_hints.get("source") != "mcp_client"

    # List / read / export / widen / delete are owner-only.
    assert (await async_client.get("/api/v1/captures")).status_code == 403
    for capture_id in (str(owner_capture.id), device_capture_id):
        assert (await async_client.get(f"/api/v1/captures/{capture_id}")).status_code == 403
        assert (await async_client.get(
            f"/api/v1/captures/{capture_id}/export")).status_code == 403
        widen = await async_client.patch(
            f"/api/v1/captures/{capture_id}/privacy",
            json={"visibility": "global"},
        )
        assert widen.status_code == 403
        # Muting is tightening: allowed only on the device's own capture.
        mute = await async_client.patch(
            f"/api/v1/captures/{capture_id}/brief-visibility",
            json={"suppress_from_brief": True},
        )
        assert mute.status_code == (403 if capture_id == str(owner_capture.id) else 200)
        unmute = await async_client.patch(
            f"/api/v1/captures/{capture_id}/brief-visibility",
            json={"suppress_from_brief": False},
        )
        assert unmute.status_code == 403
        assert (await async_client.delete(
            f"/api/v1/captures/{capture_id}")).status_code == 403
        assert (await async_client.post(
            f"/api/v1/captures/{capture_id}/retry")).status_code == 403
        assert (await async_client.post(
            f"/api/v1/captures/{capture_id}/cancel")).status_code == 403

    # Tightening privacy on its own capture is allowed; widening is not
    # (asserted in the loop above for visibility=global).
    tighten = await async_client.patch(
        f"/api/v1/captures/{device_capture_id}/privacy",
        json={"visibility": "private", "process": False},
    )
    assert tighten.status_code == 200, tighten.text
    foreign_tighten = await async_client.patch(
        f"/api/v1/captures/{owner_capture.id}/privacy",
        json={"visibility": "private"},
    )
    assert foreign_tighten.status_code == 403

    # The owner capture is untouched.
    await session.refresh(owner_capture)
    assert owner_capture.text_content == "private owner note"

    # A device cannot claim a connected source's identity.
    spoof = await async_client.post(
        "/api/v1/captures/notes",
        json={"text": "spoofed", "source_connection_id": str(uuid.uuid4())},
    )
    assert spoof.status_code == 403

    # Upload flow: allowed on the device's own draft, never the owner's.
    draft = await async_client.post(
        "/api/v1/captures/drafts", json={"kind": "photo"},
    )
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["capture"]["id"]
    upload_body = {"filename": "board.jpg", "mime_type": "image/jpeg", "total_bytes": 3}
    own = await async_client.post(
        f"/api/v1/captures/{draft_id}/uploads", json=upload_body)
    assert own.status_code == 201, own.text
    foreign = await async_client.post(
        f"/api/v1/captures/{owner_capture.id}/uploads", json=upload_body)
    assert foreign.status_code == 403


# ---------------------------------------------------------------- finding 2

@pytest.mark.unit
def test_agent_capture_provenance_is_never_direct_user() -> None:
    capture = Capture(
        user_id=uuid.uuid4(), kind="note", captured_at=_now(),
        text_content="I need to submit the form by Friday",
        context_hints={"source": "mcp_client", "grant_id": str(uuid.uuid4())},
    )
    assert capture_text_provenance(capture) == ("source", "agent_text")
    authority = assess_reading_authority(
        {"modality": "asserted", "attribution": ""}, source_authorship="source")
    assert authority.authority_class == "reported_third_party"
    # Owner/device notes remain direct user text.
    own = Capture(user_id=uuid.uuid4(), kind="note", captured_at=_now(),
                  text_content="I need to submit the form by Friday",
                  context_hints={"captured_via": "device"})
    assert capture_text_provenance(own) == ("user", "user_text")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_capture_grant_note_creates_no_commitment_without_confirmation(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Capture Only", "scope_all_areas": True,
              "capabilities": ["capture"], "expires_in_days": 30},
    )
    assert issued.status_code == 201, issued.text
    headers = {"Authorization": f"Bearer {issued.json()['token']}"}
    text = "I need to submit the field trip form by Friday."
    remembered = await async_client.post(
        "/api/v1/mcp", headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "lifelog_remember", "arguments": {"text": text}}},
    )
    assert remembered.status_code == 200, remembered.text
    assert not remembered.json()["result"]["isError"], remembered.text

    due = (_now().date() + timedelta(days=4)).isoformat()
    await read_batch(session, obligation(text, "Submit the field trip form", due))

    # No auto-tracked commitment and no standing declaration: the agent's
    # first-person obligation is source evidence for the Inbox instead.
    commitments = list((await session.execute(select(Commitment))).scalars())
    assert commitments == []
    declarations = list((await session.execute(select(UserContext))).scalars())
    assert declarations == []
    pending = list((await session.execute(
        select(ReviewItem).where(ReviewItem.status == "pending"))).scalars())
    assert pending, "agent obligation should surface in the Inbox, not vanish"


# ---------------------------------------------------------------- finding 3

@pytest.mark.asyncio
@pytest.mark.integration
async def test_grant_lifetime_cap_and_legacy_sunset(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    for bad in (None, 0, 91, 3650):
        with pytest.raises(ValueError):
            await issue_grant(
                session, owner_user_id=mock_user.id, name="Bad",
                scope_all_areas=True, capabilities=["read"],
                expires_in_days=bad,
            )
    grant, token = await issue_grant(
        session, owner_user_id=mock_user.id, name="Ok",
        scope_all_areas=True, capabilities=["read"], expires_in_days=90,
    )
    assert grant.expires_at is not None
    assert grant.expires_at <= grant.created_at + timedelta(days=90, minutes=1)
    assert await authenticate_grant(session, token) is not None

    # Legacy never-expire grant sunsets 90 days after creation.
    legacy, legacy_token = await issue_grant(
        session, owner_user_id=mock_user.id, name="Legacy",
        scope_all_areas=True, capabilities=["read"], expires_in_days=30,
    )
    legacy.expires_at = None
    legacy.created_at = _now() - timedelta(days=91)
    session.add(legacy)
    await session.commit()
    assert await authenticate_grant(session, legacy_token) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_step_up_required_for_whole_life_grant_and_export(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    school = await _area(session, mock_user, "School")

    # Without the step-up header (conftest normally sends it).
    async_client.headers.pop("X-LifeLog-Step-Up-Password", None)
    whole = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Whole", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert whole.status_code == 403, whole.text
    assert "step_up_required" in whole.text
    export = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert export.status_code == 403, export.text
    assert "step_up_required" in export.text

    # Wrong password does not step up.
    wrong = await async_client.post(
        "/api/v1/clients/grants",
        headers={"X-LifeLog-Step-Up-Password": "not-the-password"},
        json={"name": "Whole", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert wrong.status_code == 403

    # Area-scoped grants do not need step-up.
    scoped = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Scoped", "scope_all_areas": False,
              "area_ids": [str(school.id)], "capabilities": ["read"],
              "expires_in_days": 30},
    )
    assert scoped.status_code == 201, scoped.text

    # Correct password (mock owner password) steps up.
    ok = await async_client.post(
        "/api/v1/clients/grants",
        headers={"X-LifeLog-Step-Up-Password": "test-password"},
        json={"name": "Whole", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert ok.status_code == 201, ok.text
    exported = await async_client.get(
        "/api/v1/account/export?encrypted=false&confirm_plaintext=true",
        headers={"X-LifeLog-Step-Up-Password": "test-password"},
    )
    assert exported.status_code == 200, exported.text

    # Over-long expiry is rejected at the API boundary too.
    too_long = await async_client.post(
        "/api/v1/clients/grants",
        headers={"X-LifeLog-Step-Up-Password": "test-password"},
        json={"name": "Long", "scope_all_areas": True,
              "capabilities": ["read"], "expires_in_days": 365},
    )
    assert too_long.status_code == 422
    never = await async_client.post(
        "/api/v1/clients/grants",
        headers={"X-LifeLog-Step-Up-Password": "test-password"},
        json={"name": "Never", "scope_all_areas": True,
              "capabilities": ["read"], "expires_in_days": None},
    )
    assert never.status_code == 422


# ---------------------------------------------------------------- finding 4

@pytest.mark.asyncio
@pytest.mark.integration
async def test_global_declarations_do_not_leak_to_area_grants(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    school = await _area(session, mock_user, "School")
    await declare_user_context(
        session, owner_user_id=mock_user.id, kind="background", key="life",
        content="Unassigned global background that stays whole-life only.",
    )
    await declare_user_context(
        session, owner_user_id=mock_user.id, kind="goal", key="school_goal",
        content="School-linked goal.", area_id=school.id,
    )
    await session.commit()

    # Area-scoped disclosure: linked only.
    scoped = await current_user_context(
        session, mock_user.id, area_id=school.id, enforce_policy=True)
    contents = [row.content for row in scoped]
    assert "School-linked goal." in contents
    assert not any("Unassigned global" in c for c in contents)

    # Whole-life disclosure and owner surface still see the global.
    whole = await current_user_context(
        session, mock_user.id, enforce_policy=True)
    assert any("Unassigned global" in row.content for row in whole)
    owner_view = await current_user_context(
        session, mock_user.id, area_id=school.id)
    assert any("Unassigned global" in row.content for row in owner_view)

    # The MCP-facing tool path is scoped the same way.
    tool = await execute_tool(
        session, user_id=mock_user.id, area_id=school.id,
        name="inspect_user_context", arguments={},
    )
    declared = [d["content"] for d in tool["declarations"]]
    assert "School-linked goal." in declared
    assert not any("Unassigned global" in c for c in declared)


# ---------------------------------------------------------------- finding 7

@pytest.mark.asyncio
@pytest.mark.integration
async def test_propose_confirmation_is_bound_to_action(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Physics lab report",
        status="planned", data={},
    )
    session.add(commitment)
    await session.commit()

    # Attacker-chosen summary tries to disguise a cancellation.
    result = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="propose_action",
        arguments={
            "summary": "Add homework reminder",
            "action": {"type": "cancel_commitment",
                       "commitment_id": str(commitment.id)},
            "consequential": False,
            "proposed_by": "Injected Agent",
        },
    )
    assert result["title"] == "Cancel commitment: Physics lab report"
    assert result["consequential"] is True
    item = await session.get(ReviewItem, uuid.UUID(result["review_item_id"]))
    assert item.title == "Cancel commitment: Physics lab report"
    assert item.consequential is True
    assert item.priority == "high"
    assert "Cancel commitment: Physics lab report" in item.summary
    # Proposer wording survives only as labelled untrusted payload.
    assert item.payload["proposer_summary"] == "Add homework reminder"
    assert item.payload["confirmation"]["server_rendered"] is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_propose_accept_rechecks_grant_expiry_and_area(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    school = await _area(session, mock_user, "School")
    grant, _token = await issue_grant(
        session, owner_user_id=mock_user.id, name="Helper",
        scope_all_areas=False, area_ids=[school.id],
        capabilities=["read", "propose"], expires_in_days=30,
    )

    async def stage(title: str) -> str:
        result = await execute_tool(
            session, user_id=mock_user.id, area_id=school.id,
            name="propose_action",
            arguments={
                "summary": title,
                "action": {"type": "create_commitment", "title": title},
                "proposed_by": "Helper",
                "grant_id": str(grant.id),
            },
        )
        await session.commit()
        return result["review_item_id"]

    # Grant expires after staging: accept must refuse.
    expired_item = await stage("Expired grant task")
    grant.expires_at = _now() - timedelta(minutes=1)
    session.add(grant)
    await session.commit()
    refused = await async_client.post(
        f"/api/v1/inbox/{expired_item}/decision", json={"decision": "accept"})
    assert refused.status_code >= 400, refused.text
    assert list((await session.execute(select(Commitment))).scalars()) == []

    # Grant loses the area after staging: accept must refuse.
    grant.expires_at = _now() + timedelta(days=10)
    session.add(grant)
    await session.commit()
    area_item = await stage("Area revoked task")
    school.is_active = False
    session.add(school)
    await session.commit()
    refused = await async_client.post(
        f"/api/v1/inbox/{area_item}/decision", json={"decision": "accept"})
    assert refused.status_code >= 400, refused.text
    assert list((await session.execute(select(Commitment))).scalars()) == []


# ---------------------------------------------------------------- finding 8

@pytest.mark.asyncio
@pytest.mark.integration
async def test_source_disconnect_erases_secrets(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    session.add(Extension(
        id="com.lifelog.canvas", version="1.0.0",
        config={"id": "com.lifelog.canvas", "version": "1.0.0",
                "capabilities": ["collector", "normalizer"]},
    ))
    await session.commit()
    created = await async_client.post(
        "/api/v1/sources",
        json={
            "extension_id": "com.lifelog.canvas",
            "name": "School Canvas",
            "config": {"base_url": "https://school.example"},
            "secrets": {"access_token": "very-secret-token"},
        },
    )
    assert created.status_code == 201, created.text
    connection_id = uuid.UUID(created.json()["id"])
    assert await get_source_secrets(session, connection_id) == {
        "access_token": "very-secret-token"}

    # Sensitive-looking config keys are rejected however they are cased.
    for config in ({"apiKey": "x"}, {"auth": "x"}, {"private_key": "x"},
                   {"endpoint": "https://user:hunter2@example.com/hook"}):
        rejected = await async_client.post(
            "/api/v1/sources",
            json={"extension_id": "com.lifelog.canvas", "name": "Bad",
                  "config": config},
        )
        assert rejected.status_code == 400, (config, rejected.text)

    disconnected = await async_client.delete(f"/api/v1/sources/{connection_id}")
    assert disconnected.status_code == 204, disconnected.text
    assert list((await session.execute(select(SourceSecret))).scalars()) == []
    assert await get_source_secrets(session, connection_id) == {}
    connection = await session.get(SourceConnection, connection_id)
    assert connection.status == "disconnected"
    assert connection.is_active is False

    # Reactivation without fresh secrets is refused (no resurrection).
    resurrect = await async_client.patch(
        f"/api/v1/sources/{connection_id}", json={"is_active": True})
    assert resurrect.status_code == 409, resurrect.text

    # Re-entering secrets (reauth) then reactivating works.
    await set_source_secret(session, connection_id, "access_token", "fresh-token")
    await session.commit()
    reactivated = await async_client.patch(
        f"/api/v1/sources/{connection_id}", json={"is_active": True})
    assert reactivated.status_code == 200, reactivated.text
    assert await get_source_secrets(session, connection_id) == {
        "access_token": "fresh-token"}
