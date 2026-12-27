"""CX: self-serve account creation + recovery codes.

Fail-closed signup (first-run bootstrap or operator opt-in only),
enumeration-safe refusals, recovery codes shown once / hashed at
rest / burned on use, no email-reset fiction.
"""
import pytest
from sqlmodel import select

from app.core.config import settings
from app.core.security import hash_password, hash_recovery_code
from app.models.auth import RecoveryCode, User

PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "a brand new passphrase here"


def _reset_limiter():
    """Signup/recovery are 3/minute per IP by design; tests that
    make more attempts than a human should reset between them.
    The limit itself is pinned by its own test below."""
    from app.core.rate_limit import limiter

    limiter.reset()


async def _signup(client, username="margaret", password=PASSWORD):
    return await client.post("/api/v1/signup", json={
        "username": username, "password": password})


@pytest.mark.asyncio
async def test_first_account_bootstrap_creates_owner_with_codes(
        async_client, session):
    status = await async_client.get("/api/v1/signup/status")
    assert status.json() == {"signup_open": True}

    resp = await _signup(async_client, username="  Margaret ")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["username"] == "margaret"  # normalized
    assert body["access_token"] and body["refresh_token"]
    codes = body["recovery_codes"]
    assert len(codes) == 8
    assert all(len(c) == 14 and c.count("-") == 2 for c in codes)

    user = (await session.execute(select(User))).scalars().one()
    assert user.is_superuser is True  # bootstrap owner of own instance

    # Only hashes at rest: no plaintext code anywhere in the table.
    rows = (await session.execute(select(RecoveryCode))).scalars().all()
    assert len(rows) == 8
    assert {r.code_hash for r in rows} == {hash_recovery_code(c) for c in codes}
    assert all(r.used_at is None for r in rows)

    # And the account actually signs in (case-insensitively).
    login = await async_client.post("/api/v1/token", data={
        "username": "MARGARET", "password": PASSWORD})
    assert login.status_code == 200, login.text


@pytest.mark.asyncio
async def test_signup_closed_by_default_once_accounts_exist(
        async_client, session, monkeypatch):
    monkeypatch.setattr(settings, "SELF_SERVE_SIGNUP_ENABLED", False)
    session.add(User(username="existing",
                     hashed_password=hash_password(PASSWORD)))
    await session.commit()

    status = await async_client.get("/api/v1/signup/status")
    assert status.json() == {"signup_open": False}
    resp = await _signup(async_client, username="newcomer")
    assert resp.status_code == 403
    assert "not open" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_operator_enabled_signup_never_mints_superuser(
        async_client, session, monkeypatch):
    monkeypatch.setattr(settings, "SELF_SERVE_SIGNUP_ENABLED", True)
    session.add(User(username="existing", is_superuser=True,
                     hashed_password=hash_password(PASSWORD)))
    await session.commit()

    resp = await _signup(async_client, username="family-member")
    assert resp.status_code == 201, resp.text
    user = (await session.execute(
        select(User).where(User.username == "family-member"))).scalars().one()
    assert user.is_superuser is False


@pytest.mark.asyncio
async def test_signup_refusals_do_not_enumerate(async_client, monkeypatch):
    monkeypatch.setattr(settings, "SELF_SERVE_SIGNUP_ENABLED", True)
    assert (await _signup(async_client)).status_code == 201

    taken = await _signup(async_client, username="margaret")
    reserved = await _signup(async_client, username="admin")
    assert taken.status_code == reserved.status_code == 409
    # Identical words: cannot tell taken from reserved.
    assert taken.json()["detail"] == reserved.json()["detail"]


@pytest.mark.asyncio
async def test_signup_password_and_username_policy(async_client):
    short = await _signup(async_client, password="short-pass")
    assert short.status_code == 400
    assert "at least 12" in short.json()["detail"]

    _reset_limiter()
    common = await _signup(async_client, password="password1234")
    assert common.status_code == 400

    _reset_limiter()
    same = await _signup(async_client, username="margaret-long-name",
                         password="margaret-long-name")
    assert same.status_code == 400

    _reset_limiter()
    bad_name = await _signup(async_client, username="no spaces allowed!")
    assert bad_name.status_code == 400


@pytest.mark.asyncio
async def test_recovery_code_resets_password_once_and_kills_sessions(
        async_client):
    body = (await _signup(async_client)).json()
    code, old_access = body["recovery_codes"][0], body["access_token"]

    # Typed off paper: lowercase, no dashes.
    resp = await async_client.post("/api/v1/recovery/reset", json={
        "username": "margaret",
        "recovery_code": code.lower().replace("-", " "),
        "new_password": NEW_PASSWORD,
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["recovery_codes_remaining"] == 7

    # Old session dead, old password dead, new password works.
    me = await async_client.get(
        "/api/v1/me", headers={"Authorization": f"Bearer {old_access}"})
    assert me.status_code == 401
    old_login = await async_client.post("/api/v1/token", data={
        "username": "margaret", "password": PASSWORD})
    assert old_login.status_code == 401
    new_login = await async_client.post("/api/v1/token", data={
        "username": "margaret", "password": NEW_PASSWORD})
    assert new_login.status_code == 200

    # The same code cannot be spent twice.
    reuse = await async_client.post("/api/v1/recovery/reset", json={
        "username": "margaret", "recovery_code": code,
        "new_password": "yet another passphrase ok"})
    assert reuse.status_code == 401


@pytest.mark.asyncio
async def test_recovery_refusals_are_identical(async_client, monkeypatch):
    monkeypatch.setattr(settings, "SELF_SERVE_SIGNUP_ENABLED", True)
    mine = (await _signup(async_client)).json()
    other = (await _signup(async_client, username="someone-else")).json()

    attempts = [
        # unknown username
        {"username": "nobody-here", "recovery_code": mine["recovery_codes"][0]},
        # wrong code
        {"username": "margaret", "recovery_code": "AAAA-AAAA-AAAA"},
        # somebody else's real code (must not burn it either)
        {"username": "margaret", "recovery_code": other["recovery_codes"][0]},
    ]
    details = set()
    for attempt in attempts:
        resp = await async_client.post("/api/v1/recovery/reset", json={
            **attempt, "new_password": NEW_PASSWORD})
        assert resp.status_code == 401
        details.add(resp.json()["detail"])
    assert len(details) == 1

    # The other account's code still works for its owner.
    _reset_limiter()
    ok = await async_client.post("/api/v1/recovery/reset", json={
        "username": "someone-else",
        "recovery_code": other["recovery_codes"][0],
        "new_password": NEW_PASSWORD})
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_regenerate_requires_step_up_and_burns_old_batch(
        async_client):
    body = (await _signup(async_client)).json()
    auth = {"Authorization": f"Bearer {body['access_token']}"}

    status = await async_client.get(
        "/api/v1/recovery/codes/status", headers=auth)
    assert status.json() == {"recovery_codes_remaining": 8}

    # conftest sends a default step-up header; override with wrong one.
    refused = await async_client.post(
        "/api/v1/recovery/codes/regenerate", headers={
            **auth, "X-LifeLog-Step-Up-Password": "not-the-password"})
    assert refused.status_code in (401, 403)

    regen = await async_client.post(
        "/api/v1/recovery/codes/regenerate", headers={
            **auth, "X-LifeLog-Step-Up-Password": PASSWORD})
    assert regen.status_code == 200, regen.text
    new_codes = regen.json()["recovery_codes"]
    assert len(new_codes) == 8
    assert not set(new_codes) & set(body["recovery_codes"])

    # Old batch is burned wholesale; new batch works.
    old = await async_client.post("/api/v1/recovery/reset", json={
        "username": "margaret", "recovery_code": body["recovery_codes"][0],
        "new_password": NEW_PASSWORD})
    assert old.status_code == 401
    new = await async_client.post("/api/v1/recovery/reset", json={
        "username": "margaret", "recovery_code": new_codes[0],
        "new_password": NEW_PASSWORD})
    assert new.status_code == 200, new.text


@pytest.mark.asyncio
async def test_no_email_reset_endpoint_exists(async_client):
    for path in ("/api/v1/password/reset", "/api/v1/password/forgot",
                 "/api/v1/recovery/email"):
        resp = await async_client.post(path, json={"username": "margaret"})
        assert resp.status_code in (404, 405), path


@pytest.mark.asyncio
async def test_signup_and_recovery_are_rate_limited(async_client, monkeypatch):
    monkeypatch.setattr(settings, "SELF_SERVE_SIGNUP_ENABLED", True)
    for i in range(3):
        resp = await _signup(async_client, username=f"person-{i}")
        assert resp.status_code == 201, resp.text
    fourth = await _signup(async_client, username="person-3")
    assert fourth.status_code == 429

    _reset_limiter()
    for _ in range(3):
        resp = await async_client.post("/api/v1/recovery/reset", json={
            "username": "person-0", "recovery_code": "AAAA-AAAA-AAAA",
            "new_password": NEW_PASSWORD})
        assert resp.status_code == 401
    fourth = await async_client.post("/api/v1/recovery/reset", json={
        "username": "person-0", "recovery_code": "AAAA-AAAA-AAAA",
        "new_password": NEW_PASSWORD})
    assert fourth.status_code == 429
