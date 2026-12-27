"""APNs CH2: token registration, routing, ledger, sender (stubbed).

Synthetic only: transport is stubbed, the .p8 key is generated in-test,
nothing touches Apple. Delivery proof needs a paid team + real device
and is explicitly not claimed here.
"""

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import Device, User
from app.models.files import Notification
from app.services.apns import (
    APNsConfig,
    APNsSender,
    build_headers,
    build_payload,
    make_provider_token,
    normalize_push_environment,
    send_notification_push,
    sweep_due_pushes,
    validate_push_token,
)
from app.services.reminder_reliability import delivery

TOKEN = "ab" * 32
TOKEN2 = "cd" * 32


def _ec_pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _config() -> APNsConfig:
    return APNsConfig(
        enabled=True, key_id="KEY1234567", team_id="TEAM123456",
        key_pem=_ec_pem(), topic="com.lifelog.ios")


def _notification(owner, *, due_in_hours: float = 2) -> Notification:
    return Notification(
        owner_user_id=owner, kind="commitment_due", channel="local",
        title="Return camera", body="Due soon",
        scheduled_for=datetime.now(UTC).replace(tzinfo=None)
        + timedelta(hours=due_in_hours),
        deep_link="lifelog://today", payload={})


async def _device(session, owner, device_id, **kwargs) -> Device:
    device = Device(
        id=device_id, user_id=owner, name=device_id, device_type="phone",
        api_key_hash=f"hash-{device_id}", **kwargs)
    session.add(device)
    await session.flush()
    return device


@pytest.mark.unit
def test_token_and_environment_validation() -> None:
    assert validate_push_token(TOKEN.upper()) == TOKEN
    assert validate_push_token("") == ""
    assert validate_push_token(None) is None
    with pytest.raises(ValueError):
        validate_push_token("not-hex!")
    assert normalize_push_environment("development") == "sandbox"
    assert normalize_push_environment("production") == "production"
    with pytest.raises(ValueError):
        normalize_push_environment("staging")


@pytest.mark.unit
def test_provider_jwt_shape() -> None:
    token = make_provider_token(
        key_pem=_ec_pem(), key_id="KEY1234567", team_id="TEAM123456",
        now=1_800_000_000)
    header, claims, signature = token.split(".")
    pad = lambda part: part + "=" * (-len(part) % 4)  # noqa: E731
    assert json.loads(base64.urlsafe_b64decode(pad(header))) == {
        "alg": "ES256", "kid": "KEY1234567"}
    assert json.loads(base64.urlsafe_b64decode(pad(claims))) == {
        "iss": "TEAM123456", "iat": 1_800_000_000}
    assert len(base64.urlsafe_b64decode(pad(signature))) == 64  # raw r||s


@pytest.mark.unit
def test_payload_and_headers() -> None:
    notice = _notification(None)
    alert = build_payload(notice, kind="alert", badge=2)
    assert alert["aps"]["alert"]["title"] == "Return camera"
    assert alert["aps"]["category"] == "LIFELOG_REMINDER"
    assert alert["aps"]["badge"] == 2
    background = build_payload(notice, kind="background")
    assert background["aps"] == {"content-available": 1}
    headers = build_headers(
        provider_token="jwt", topic="com.lifelog.ios",
        notification=notice, kind="background")
    assert headers["apns-push-type"] == "background"
    assert headers["apns-priority"] == "5"
    assert headers["apns-collapse-id"] == str(notice.id)
    assert headers["authorization"] == "bearer jwt"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_register_push_token_never_echoed_and_clearable(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    response = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": "iphone-push", "client_kind": "phone",
              "push_token": TOKEN, "push_environment": "development",
              "push_bundle_id": "com.lifelog.ios"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["push_registered"] is True
    assert TOKEN not in response.text
    device = await session.get(Device, "iphone-push")
    assert device.push_token == TOKEN
    assert device.push_environment == "sandbox"  # development normalized
    assert device.push_updated_at is not None

    bad = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": "iphone-push", "client_kind": "phone",
              "push_token": "nope"})
    assert bad.status_code == 422, bad.text

    cleared = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": "iphone-push", "client_kind": "phone",
              "push_token": ""})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["push_registered"] is False
    await session.refresh(device)
    assert device.push_token is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_push_routing_primary_and_opted_in_only_with_ledger(
    session: AsyncSession, mock_user: User,
) -> None:
    await _device(session, mock_user.id, "primary", push_token=TOKEN,
                  push_environment="sandbox", is_primary_alert_device=True)
    await _device(session, mock_user.id, "secondary", push_token=TOKEN2,
                  push_environment="production")
    await _device(session, mock_user.id, "opted", push_token=TOKEN2,
                  push_environment="production", alerts_opt_in=True)
    notice = _notification(mock_user.id)
    session.add(notice)
    await session.flush()

    calls: list[tuple[str, dict, dict]] = []

    async def transport(url, headers, payload):
        calls.append((url, headers, payload))
        return 200, {}

    sender = APNsSender(_config(), transport=transport)
    results = await send_notification_push(
        session, notice, kind="background", sender=sender)
    assert {r["client_id"] for r in results} == {"primary", "opted"}
    assert all(r["status"] == "sent" for r in results)
    assert calls[0][0].startswith("https://api.sandbox.push.apple.com/3/device/")
    events = delivery(notice)["events"]
    assert [e["event"] for e in events] == ["push_sent", "push_sent"]
    assert all(e["push_kind"] == "background" for e in events)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unconfigured_sender_is_ledger_visible_noop(
    session: AsyncSession, mock_user: User,
) -> None:
    await _device(session, mock_user.id, "primary", push_token=TOKEN,
                  is_primary_alert_device=True)
    notice = _notification(mock_user.id)
    session.add(notice)
    await session.flush()
    sender = APNsSender(APNsConfig(enabled=False))
    results = await send_notification_push(session, notice, sender=sender)
    assert results[0]["status"] == "skipped"
    assert results[0]["reason"] == "apns_not_configured"
    assert delivery(notice)["events"][0]["event"] == "push_skipped"
    # Sweep is a hard no-op unconfigured (no ledger spam every 5 min).
    assert await sweep_due_pushes(session, sender=sender) == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dead_token_410_clears_and_ledgers_failure(
    session: AsyncSession, mock_user: User,
) -> None:
    device = await _device(
        session, mock_user.id, "primary", push_token=TOKEN,
        push_environment="production", is_primary_alert_device=True)
    notice = _notification(mock_user.id, due_in_hours=-1)
    session.add(notice)
    await session.flush()

    async def transport(url, headers, payload):
        assert headers["apns-push-type"] == "alert"
        return 410, {"reason": "Unregistered"}

    sender = APNsSender(_config(), transport=transport)
    results = await send_notification_push(
        session, notice, kind="alert", sender=sender)
    assert results[0]["status"] == "failed"
    assert results[0]["reason"] == "Unregistered"
    assert device.push_token is None
    event = delivery(notice)["events"][0]
    assert event["event"] == "push_failed" and event["http_status"] == 410


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sweep_pushes_each_kind_once(
    session: AsyncSession, mock_user: User,
) -> None:
    await _device(session, mock_user.id, "primary", push_token=TOKEN,
                  push_environment="sandbox", is_primary_alert_device=True)
    future = _notification(mock_user.id, due_in_hours=3)
    due = _notification(mock_user.id, due_in_hours=-0.5)
    session.add_all([future, due])
    await session.flush()

    kinds: list[str] = []

    async def transport(url, headers, payload):
        kinds.append(headers["apns-push-type"])
        return 200, {}

    sender = APNsSender(_config(), transport=transport)
    assert await sweep_due_pushes(session, sender=sender) == 2
    assert sorted(kinds) == ["alert", "background"]
    # Second sweep: ledger says already pushed, no re-buzz.
    assert await sweep_due_pushes(session, sender=sender) == 0
    rows = list((await session.execute(select(Notification))).scalars())
    assert len(rows) == 2
