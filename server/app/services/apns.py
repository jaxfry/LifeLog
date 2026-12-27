"""APNs push sender (megaloop CH2): env-gated, stubbed-transport tested.

What this is: the server half of waking a phone that never opens the
app. Token registration lives on ``POST /notifications/clients/register``
(fields on ``Device``); this module sends token-based-auth (.p8) pushes
over HTTP/2 to primary/opted-in phones only and records
``push_sent`` / ``push_failed`` / ``push_skipped`` in the reminder's
delivery ledger, so ``awaiting_phone_sync`` can distinguish "pushed,
unacked" from "never pushed".

What this is not: proof of delivery. That needs a paid developer team,
provisioning, a real device and APNs sandbox/production. The sender is
OFF unless ``APNS_ENABLED`` plus key id/team id/.p8 key are configured
(environment only, never the repo); unconfigured it is a ledger-visible
no-op and local notifications remain the channel, exactly as before.
Synthetic tests stub the transport; no test touches Apple.
"""

from __future__ import annotations

import base64
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.auth import Device
from app.models.files import Notification

# (url, headers, payload) -> (http_status, response_json)
Transport = Callable[[str, dict, dict], Awaitable[tuple[int, dict]]]

_HOSTS = {
    "sandbox": "https://api.sandbox.push.apple.com",
    "production": "https://api.push.apple.com",
}
_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{32,512}$")
# APNs reasons that mean the token is dead and must be cleared.
_DEAD_TOKEN_REASONS = {"Unregistered", "BadDeviceToken", "DeviceTokenNotForTopic"}


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_push_environment(value: str | None) -> str | None:
    """sandbox|production, accepting Apple's 'development' alias."""
    if value is None:
        return None
    cleaned = value.strip().casefold()
    if cleaned in {"sandbox", "development", "dev"}:
        return "sandbox"
    if cleaned in {"production", "prod"}:
        return "production"
    raise ValueError("push_environment must be sandbox or production")


def validate_push_token(value: str | None) -> str | None:
    """Hex APNs token, or None; empty string means 'clear my token'."""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned == "":
        return ""
    if not _TOKEN_RE.match(cleaned):
        raise ValueError("push_token must be a hex APNs device token")
    return cleaned.lower()


@dataclass(frozen=True)
class APNsConfig:
    enabled: bool = False
    key_id: str | None = None
    team_id: str | None = None
    key_pem: str | None = None
    topic: str = "com.lifelog.ios"

    @property
    def configured(self) -> bool:
        return bool(
            self.enabled and self.key_id and self.team_id and self.key_pem)

    @classmethod
    def from_settings(cls, settings: object | None = None) -> APNsConfig:
        if settings is None:
            from app.core.config import settings as app_settings

            settings = app_settings
        pem = getattr(settings, "APNS_KEY_PEM", None)
        path = getattr(settings, "APNS_KEY_PATH", None)
        if not pem and path:
            try:
                pem = Path(path).read_text(encoding="utf-8")
            except OSError:
                pem = None
        return cls(
            enabled=bool(getattr(settings, "APNS_ENABLED", False)),
            key_id=getattr(settings, "APNS_KEY_ID", None),
            team_id=getattr(settings, "APNS_TEAM_ID", None),
            key_pem=pem,
            topic=getattr(settings, "APNS_TOPIC", None) or "com.lifelog.ios",
        )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_provider_token(
    *, key_pem: str, key_id: str, team_id: str, now: int | None = None,
) -> str:
    """ES256 provider JWT for token-based APNs auth (.p8 key)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    issued = int(time.time()) if now is None else now
    header = {"alg": "ES256", "kid": key_id}
    claims = {"iss": team_id, "iat": issued}
    signing_input = ".".join([
        _b64url(json.dumps(header, separators=(",", ":")).encode()),
        _b64url(json.dumps(claims, separators=(",", ":")).encode()),
    ]).encode("ascii")
    key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("APNs .p8 key must be an EC private key")
    der = key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{signing_input.decode('ascii')}.{_b64url(raw)}"


def build_payload(
    notification: Notification, *, kind: str = "alert", badge: int | None = None,
) -> dict:
    """APNs payload. Alert = user-visible reminder; background = silent
    reconcile trigger (content-available, no alert/sound/badge)."""
    if kind == "background":
        return {
            "aps": {"content-available": 1},
            "lifelog_notification_id": str(notification.id),
            "deep_link": notification.deep_link or "lifelog://today",
        }
    aps: dict = {
        "alert": {"title": notification.title, "body": notification.body or ""},
        "sound": "default",
        "category": "LIFELOG_REMINDER",
        "thread-id": str(notification.commitment_id or notification.id),
    }
    if badge is not None:
        aps["badge"] = badge
    return {
        "aps": aps,
        "lifelog_notification_id": str(notification.id),
        "deep_link": notification.deep_link or "lifelog://today",
    }


def build_headers(
    *, provider_token: str, topic: str, notification: Notification,
    kind: str = "alert",
) -> dict:
    return {
        "authorization": f"bearer {provider_token}",
        "apns-topic": topic,
        "apns-push-type": "background" if kind == "background" else "alert",
        "apns-priority": "5" if kind == "background" else "10",
        # One outstanding push per reminder row; a newer push replaces it.
        "apns-collapse-id": str(notification.id),
        "apns-expiration": str(int(
            notification.scheduled_for.replace(tzinfo=UTC).timestamp())),
    }


async def _httpx_transport(url: str, headers: dict, payload: dict) -> tuple[int, dict]:
    """Real APNs transport: HTTP/2 POST. Untested against Apple here."""
    import httpx

    async with httpx.AsyncClient(http2=True, timeout=10.0) as client:
        response = await client.post(url, headers=headers, json=payload)
    try:
        body = response.json()
    except ValueError:
        body = {}
    return response.status_code, body if isinstance(body, dict) else {}


class APNsSender:
    """Sends to one device; routing/ledger live in send_notification_push."""

    def __init__(
        self, config: APNsConfig, transport: Transport | None = None,
    ) -> None:
        self.config = config
        self.transport = transport or _httpx_transport
        self._provider_token: str | None = None
        self._provider_token_at = 0

    def _token(self) -> str:
        now = int(time.time())
        # Apple: refresh provider token no more than hourly, at least
        # every 20 min is fine; cache 50 minutes.
        if self._provider_token is None or now - self._provider_token_at > 3000:
            self._provider_token = make_provider_token(
                key_pem=self.config.key_pem or "",
                key_id=self.config.key_id or "",
                team_id=self.config.team_id or "",
                now=now,
            )
            self._provider_token_at = now
        return self._provider_token

    async def send(
        self, device: Device, notification: Notification, *,
        kind: str = "alert", badge: int | None = None,
    ) -> dict:
        if not self.config.configured:
            return {"status": "skipped", "reason": "apns_not_configured",
                    "client_id": device.id}
        if not device.push_token:
            return {"status": "skipped", "reason": "no_push_token",
                    "client_id": device.id}
        environment = normalize_push_environment(
            device.push_environment) or "production"
        host = _HOSTS[environment]
        topic = device.push_bundle_id or self.config.topic
        try:
            headers = build_headers(
                provider_token=self._token(), topic=topic,
                notification=notification, kind=kind)
            status, body = await self.transport(
                f"{host}/3/device/{device.push_token}", headers,
                build_payload(notification, kind=kind, badge=badge))
        except Exception as exc:  # transport/key failure: ledger, not crash
            return {"status": "failed", "reason": type(exc).__name__,
                    "client_id": device.id}
        if status == 200:
            return {"status": "sent", "reason": None, "http_status": status,
                    "client_id": device.id, "environment": environment}
        reason = str(body.get("reason") or f"http_{status}")
        return {
            "status": "failed", "reason": reason, "http_status": status,
            "client_id": device.id, "environment": environment,
            "clear_token": status == 410 or reason in _DEAD_TOKEN_REASONS,
        }


async def push_targets(session: AsyncSession, owner: uuid.UUID) -> list[Device]:
    """Primary/opted-in phones with a token — same routing as schedule.

    A secondary phone that never opted in gets no push, so two phones
    cannot both buzz for one reminder (c4 duplicate-fire lesson).
    """
    from app.services.reminder_reliability import _device_is_phone_capable

    rows = list((await session.execute(select(Device).where(
        Device.user_id == owner,
        Device.is_active.is_(True),
        col(Device.push_token).is_not(None),
    ).order_by(col(Device.created_at).asc(), col(Device.id).asc()))).scalars())
    return [d for d in rows if _device_is_phone_capable(d.device_type)
            and (d.is_primary_alert_device or d.alerts_opt_in)]


async def send_notification_push(
    session: AsyncSession, notification: Notification, *,
    kind: str = "background", sender: APNsSender | None = None,
    badge: int | None = None,
) -> list[dict]:
    """Push one notification to its owner's routed phones + ledger it.

    Default kind is the silent background push: it wakes the app to
    reconcile and schedule the local alert (with snooze/dismiss
    actions), rather than double-firing an alert push beside it.
    Caller commits. Dead tokens (410/Unregistered) are cleared.
    """
    from app.services.reminder_reliability import record_event

    if notification.owner_user_id is None:
        return []
    sender = sender or APNsSender(APNsConfig.from_settings())
    results: list[dict] = []
    for device in await push_targets(session, notification.owner_user_id):
        result = await sender.send(
            device, notification, kind=kind, badge=badge)
        results.append(result)
        event = {
            "sent": "push_sent", "failed": "push_failed",
        }.get(result["status"], "push_skipped")
        record_event(
            notification, event, client_id=device.id, push_kind=kind,
            reason=result.get("reason"),
            http_status=result.get("http_status"),
            environment=result.get("environment"))
        if result.get("clear_token"):
            device.push_token = None
            device.push_updated_at = _utcnow()
            session.add(device)
    if results:
        session.add(notification)
    return results


async def sweep_due_pushes(
    session: AsyncSession, *, sender: APNsSender | None = None,
    now: datetime | None = None, limit: int = 100,
) -> int:
    """Scheduler sweep: wake routed phones for outstanding reminders.

    Future reminder -> one silent background push (reconcile + schedule
    the local alert). Due/past-due reminder with no fired report -> one
    alert push. Each kind is sent at most once per notification row
    (ledger events are the record), so the 5-minute cadence cannot
    re-buzz. Unconfigured APNs: immediate no-op, nothing ledgered.
    Caller commits. Returns pushes attempted.
    """
    from datetime import timedelta

    from app.services.reminder_reliability import delivery

    sender = sender or APNsSender(APNsConfig.from_settings())
    if not sender.config.configured:
        return 0
    moment = now or _utcnow()
    rows = list((await session.execute(select(Notification).where(
        Notification.status.in_(["pending", "delivered"]),
        Notification.scheduled_for <= moment + timedelta(hours=24),
        Notification.scheduled_for >= moment - timedelta(hours=24),
        col(Notification.owner_user_id).is_not(None),
    ).order_by(col(Notification.scheduled_for).asc())
        .limit(limit * 4))).scalars())
    attempted = 0
    for notification in rows:
        if attempted >= limit:
            break
        ledger = delivery(notification)
        if ledger.get("fired_at"):
            continue
        kind = "alert" if notification.scheduled_for <= moment else "background"
        already = any(
            event.get("event") in {"push_sent", "push_failed"}
            and event.get("push_kind") == kind
            for event in (ledger.get("events") or []))
        if already:
            continue
        results = await send_notification_push(
            session, notification, kind=kind, sender=sender)
        attempted += len(results)
    return attempted
