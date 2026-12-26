"""Security fixes (megaloop c8 AI, findings 5/6/11 + 3-residual).

- 5: superuser device routes are owner-scoped (no cross-owner rotate);
  extension upload never derives a path from the filename, caps
  size/shape, and a hostile archive cannot destroy the installed copy.
- 6: link/policy targets must be known kinds owned by the caller at
  the API boundary; service layer refuses proven cross-owner targets.
- 11: /ingest device->extension binding (pre-bind, backfill shape,
  TOFU first bind, spoof rejected).
- 3-residual: logout-all / single-token revoke / password change kill
  sessions server-side (refresh + access epoch), refresh rotation is
  atomic, rotated-token reuse nukes all sessions, bcrypt >72 bytes.
"""

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.security import hash_api_key, hash_password, verify_password
from app.models.auth import Device, RefreshToken, User
from app.models.captures import Capture
from app.models.context import ContextLink, LifeArea, MemoryPolicy
from app.services.context import link_target, set_policy
from tests.conftest import MOCK_PASSWORD_HASH

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _user(session: AsyncSession, username: str, **kw) -> User:
    user = User(username=username, hashed_password=MOCK_PASSWORD_HASH, **kw)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


# ---------------------------------------------------------------- finding 5

async def test_superuser_cannot_touch_other_owners_device(
    async_client: AsyncClient, session: AsyncSession, mock_superuser: User,
) -> None:
    victim = await _user(session, "victim-owner")
    foreign = Device(id="victim-phone", user_id=victim.id, name="Victim",
                     api_key_hash=hash_api_key("victim-key"))
    unowned = Device(id="legacy-unowned", user_id=None, api_key_hash=hash_api_key("x"))
    mine = Device(id="admin-phone", user_id=mock_superuser.id, name="Mine",
                  api_key_hash=hash_api_key("admin-key"))
    session.add_all([foreign, unowned, mine])
    await session.commit()

    listed = await async_client.get("/api/v1/devices")
    assert listed.status_code == 200
    assert [d["id"] for d in listed.json()] == ["admin-phone"]

    for device_id in ("victim-phone", "legacy-unowned"):
        assert (await async_client.get(f"/api/v1/devices/{device_id}")).status_code == 404
        assert (await async_client.patch(
            f"/api/v1/devices/{device_id}", json={"name": "pwned"})).status_code == 404
        assert (await async_client.post(
            f"/api/v1/devices/{device_id}/rotate-key")).status_code == 404
        assert (await async_client.delete(f"/api/v1/devices/{device_id}")).status_code == 404

    # Victim key untouched; own rotate still works.
    await session.refresh(foreign)
    assert foreign.api_key_hash == hash_api_key("victim-key")
    rotated = await async_client.post("/api/v1/devices/admin-phone/rotate-key")
    assert rotated.status_code == 200 and rotated.json()["api_key"] != "admin-key"


def _zip_bytes(members: dict[str, bytes], *, symlink: str | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = 0o120777 << 16
            zf.writestr(info, "/etc/passwd")
    return buffer.getvalue()


async def test_extension_upload_hardening(
    async_client: AsyncClient, session: AsyncSession, mock_superuser: User,
    tmp_path, monkeypatch,
) -> None:
    from app.api import extensions as ext_api
    from app.core import extension_utils

    monkeypatch.setattr(ext_api, "EXTENSIONS_DIR", str(tmp_path))
    monkeypatch.setattr(extension_utils, "EXTENSIONS_DIR", str(tmp_path))
    manifest = json.dumps({"id": "com.example.safe", "version": "1.0.0"}).encode()

    # Hostile filename: no temp_{filename} path is ever created.
    ok = await async_client.post(
        "/api/v1/extensions/upload",
        files={"file": ("../../evil.zip", _zip_bytes(
            {"manifest.json": manifest, "processor.py": b"# v1\n"}), "application/zip")},
    )
    assert ok.status_code == 200, ok.text
    assert (tmp_path / "com.example.safe" / "processor.py").read_bytes() == b"# v1\n"
    assert not list(tmp_path.glob("temp_*")) and not list(tmp_path.glob(".upload-*"))

    # Traversal / symlink / duplicate archives are rejected AND the
    # installed extension survives (staging, not rmtree-first).
    for members, kwargs in (
        ({"manifest.json": manifest, "../escape.py": b"x"}, {}),
        ({"manifest.json": manifest, "/abs.py": b"x"}, {}),
        ({"manifest.json": manifest}, {"symlink": "link.py"}),
    ):
        bad = await async_client.post(
            "/api/v1/extensions/upload",
            files={"file": ("x.zip", _zip_bytes(members, **kwargs), "application/zip")},
        )
        assert bad.status_code == 400, bad.text
        assert (tmp_path / "com.example.safe" / "processor.py").read_bytes() == b"# v1\n"
        assert not (tmp_path.parent / "escape.py").exists()

    dup = io.BytesIO()
    with zipfile.ZipFile(dup, "w") as zf:
        zf.writestr("manifest.json", manifest)
        zf.writestr("processor.py", b"# a\n")
        zf.writestr("processor.py", b"# b\n")
    bad = await async_client.post(
        "/api/v1/extensions/upload",
        files={"file": ("x.zip", dup.getvalue(), "application/zip")},
    )
    assert bad.status_code == 400
    assert (tmp_path / "com.example.safe" / "processor.py").read_bytes() == b"# v1\n"

    # No manifest / not a zip: clean 400, installed copy intact.
    for payload in (_zip_bytes({"processor.py": b"x"}), b"not a zip"):
        bad = await async_client.post(
            "/api/v1/extensions/upload",
            files={"file": ("x.zip", payload, "application/zip")},
        )
        assert bad.status_code == 400
    assert (tmp_path / "com.example.safe" / "processor.py").exists()


# ---------------------------------------------------------------- finding 6

async def test_link_and_policy_target_ownership(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    other = await _user(session, "other-owner")
    area = LifeArea(user_id=mock_user.id, name="School", slug="school")
    mine = Capture(user_id=mock_user.id, kind="note", status="ready",
                   captured_at=_now(), text_content="mine")
    foreign = Capture(user_id=other.id, kind="note", status="ready",
                      captured_at=_now(), text_content="foreign")
    session.add_all([area, mine, foreign])
    await session.commit()

    # Own target: link + policy work.
    ok = await async_client.post(f"/api/v1/life-areas/{area.id}/links", json={
        "target_type": "capture", "target_id": str(mine.id)})
    assert ok.status_code == 201, ok.text
    ok = await async_client.put("/api/v1/memory-policies", json={
        "target_type": "capture", "target_id": str(mine.id), "visibility": "private"})
    assert ok.status_code == 200, ok.text

    # Foreign / nonexistent / unknown-kind: identical 404, nothing written.
    for target_type, target_id in (
        ("capture", foreign.id), ("capture", uuid.uuid4()), ("nonsense_kind", mine.id),
    ):
        link = await async_client.post(f"/api/v1/life-areas/{area.id}/links", json={
            "target_type": target_type, "target_id": str(target_id)})
        assert link.status_code == 404, link.text
        policy = await async_client.put("/api/v1/memory-policies", json={
            "target_type": target_type, "target_id": str(target_id),
            "visibility": "global"})
        assert policy.status_code == 404, policy.text
    links = (await session.execute(select(ContextLink))).scalars().all()
    assert [(link.target_type, link.target_id) for link in links] == [("capture", mine.id)]
    policies = (await session.execute(select(MemoryPolicy))).scalars().all()
    assert [(p.user_id, p.target_id) for p in policies] == [(mock_user.id, mine.id)]

    # Service layer refuses proven cross-owner writes even off-API.
    area_id, foreign_id, owner_id = area.id, foreign.id, mock_user.id
    with pytest.raises(ValueError, match="cross-owner"):
        await link_target(session, area_id, "capture", foreign_id)
    await session.rollback()
    with pytest.raises(ValueError, match="cross-owner"):
        await set_policy(session, owner_id, "capture", foreign_id, visibility="global")
    await session.rollback()


# --------------------------------------------------------------- finding 11

async def test_ingest_extension_binding(
    async_client: AsyncClient, session: AsyncSession, mock_device_auth: Device,
) -> None:
    # Unbound device TOFU-binds its first extension...
    first = await async_client.post("/api/v1/ingest", json={
        "extension_id": "com.lifelog.ios", "payload": {"n": 1}})
    assert first.status_code == 201, first.text
    device = await session.get(Device, mock_device_auth.id)
    await session.refresh(device)
    assert device.allowed_extension_ids == ["com.lifelog.ios"]

    # ...and cannot then spoof another source's provenance.
    spoof = await async_client.post("/api/v1/ingest", json={
        "extension_id": "com.lifelog.gmail", "payload": {"n": 2}})
    assert spoof.status_code == 403, spoof.text

    # Owner widens the binding; both extensions then ingest.
    device.allowed_extension_ids = ["com.lifelog.ios", "com.lifelog.gmail"]
    session.add(device)
    await session.commit()
    ok = await async_client.post("/api/v1/ingest", json={
        "extension_id": "com.lifelog.gmail", "payload": {"n": 3}})
    assert ok.status_code == 201, ok.text


async def test_register_device_prebinds_extensions(
    async_client: AsyncClient, session: AsyncSession, mock_superuser: User,
) -> None:
    created = await async_client.post("/api/v1/devices", json={
        "id": "collector-1", "allowed_extension_ids": ["com.lifelog.aw", "com.lifelog.aw"]})
    assert created.status_code == 201, created.text
    assert created.json()["allowed_extension_ids"] == ["com.lifelog.aw"]
    patched = await async_client.patch("/api/v1/devices/collector-1", json={
        "allowed_extension_ids": ["com.lifelog.aw", "com.lifelog.macos"]})
    assert patched.json()["allowed_extension_ids"] == ["com.lifelog.aw", "com.lifelog.macos"]


# ---------------------------------------------------------- finding 3 residual

async def _login(async_client: AsyncClient, username: str, password: str = "secret123"):
    response = await async_client.post(
        "/api/v1/token", data={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


async def test_logout_revokes_access_and_refresh(
    async_client: AsyncClient, session: AsyncSession,
) -> None:
    session.add(User(username="logout-user", hashed_password=hash_password("secret123")))
    await session.commit()
    pair = await _login(async_client, "logout-user")
    auth = {"Authorization": f"Bearer {pair['access_token']}"}
    assert (await async_client.get("/api/v1/me", headers=auth)).status_code == 200

    assert (await async_client.post("/api/v1/logout", headers=auth)).status_code == 204
    # Access token dies immediately (epoch), refresh cannot mint anew.
    assert (await async_client.get("/api/v1/me", headers=auth)).status_code == 401
    refresh = await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": pair["refresh_token"]})
    assert refresh.status_code == 401
    # Presenting the logged-out token does not nuke a fresh login.
    fresh = await _login(async_client, "logout-user")
    await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": pair["refresh_token"]})
    ok = await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": fresh["refresh_token"]})
    assert ok.status_code == 200, ok.text


async def test_single_token_revoke_and_rotated_reuse_nukes_sessions(
    async_client: AsyncClient, session: AsyncSession,
) -> None:
    session.add(User(username="reuse-user", hashed_password=hash_password("secret123")))
    await session.commit()
    pair = await _login(async_client, "reuse-user")

    rotated = await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": pair["refresh_token"]})
    assert rotated.status_code == 200
    new_pair = rotated.json()

    # Replay of the rotated token = theft signal: all sessions die,
    # including the legitimately rotated pair.
    replay = await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": pair["refresh_token"]})
    assert replay.status_code == 401
    assert (await async_client.get(
        "/api/v1/me",
        headers={"Authorization": f"Bearer {new_pair['access_token']}"})).status_code == 401
    assert (await async_client.post(
        "/api/v1/token/refresh",
        json={"refresh_token": new_pair["refresh_token"]})).status_code == 401

    # Single-token revoke: idempotent, oracle-free, other session lives.
    a = await _login(async_client, "reuse-user")
    b = await _login(async_client, "reuse-user")
    assert (await async_client.post(
        "/api/v1/token/revoke", json={"refresh_token": a["refresh_token"]})).status_code == 204
    assert (await async_client.post(
        "/api/v1/token/revoke", json={"refresh_token": "garbage"})).status_code == 204
    assert (await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": a["refresh_token"]})).status_code == 401
    assert (await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": b["refresh_token"]})).status_code == 200


async def test_password_change_revokes_sessions(
    async_client: AsyncClient, session: AsyncSession,
) -> None:
    session.add(User(username="pw-user", hashed_password=hash_password("secret123")))
    await session.commit()
    pair = await _login(async_client, "pw-user")
    auth = {"Authorization": f"Bearer {pair['access_token']}"}

    wrong = await async_client.post("/api/v1/password/change", headers=auth, json={
        "current_password": "nope-nope", "new_password": "new-secret-456"})
    assert wrong.status_code == 401

    changed = await async_client.post("/api/v1/password/change", headers=auth, json={
        "current_password": "secret123", "new_password": "new-secret-456"})
    assert changed.status_code == 200, changed.text
    # Old pair dead, returned pair live, old password dead.
    assert (await async_client.get("/api/v1/me", headers=auth)).status_code == 401
    assert (await async_client.post(
        "/api/v1/token/refresh", json={"refresh_token": pair["refresh_token"]})).status_code == 401
    assert (await async_client.get(
        "/api/v1/me",
        headers={"Authorization": f"Bearer {changed.json()['access_token']}"})).status_code == 200
    assert (await async_client.post("/api/v1/token", data={
        "username": "pw-user", "password": "secret123"})).status_code == 401
    await _login(async_client, "pw-user", "new-secret-456")
    records = (await session.execute(select(RefreshToken))).scalars().all()
    assert any(r.revoked and r.revoked_reason == "revoked" for r in records)


async def test_bcrypt_long_passwords_do_not_collide() -> None:
    base = "a" * 72
    hashed = hash_password(base + "-first-tail")
    assert verify_password(base + "-first-tail", hashed)
    assert not verify_password(base + "-other-tail", hashed)
    assert verify_password("short", hash_password("short"))
