"""OAuth broker bound to SourceConnection / SourceSecret (connectors §1.2).

Flow: ``start_oauth`` mints PKCE + state and stores the pending flow
(verifier, state *hash*, redirect, scopes, client mode) encrypted in
``SourceSecret`` under the reserved ``oauth_pending`` key -- one pending
flow per connection, 10-minute TTL, single use. ``complete_oauth``
verifies state, exchanges the code through an injectable transport, and
stores tokens as secrets (``access_token`` / ``refresh_token`` are the
names pollers already read). ``refresh_oauth`` rotates; ``invalid_grant``
flips the connection to a visible ``error`` + reconnect message instead
of dying silently. ``revoke_oauth`` revokes upstream where supported and
always erases local tokens.

Reserved secret keys (``oauth_pending``) are stripped before secrets are
handed to a poller (extension_runtime): a poller needs tokens, never the
PKCE verifier. No real credential is required to test any of this --
transport is injectable and tests use a mock.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.sources import SourceConnection, SourceSecret
from app.services.source_secrets import get_source_secrets, set_source_secret
from lifelog_sdk.connectors import ConnectorAuthError, ConnectorConfigError
from lifelog_sdk.oauth import (
    ClientCredentials,
    OAuthHttpResponse,
    OAuthProvider,
    OAuthTransport,
    TokenSet,
    authorization_url,
    exchange_code,
    new_pkce_pair,
    new_state,
    provider_for_extension,
    refresh_tokens,
    resolve_client,
    revoke_token,
    state_matches,
    validate_redirect_uri,
    validate_scopes,
)

PENDING_SECRET_KEY = "oauth_pending"
PENDING_TTL = timedelta(minutes=10)
REFRESH_SKEW = timedelta(seconds=60)
# Secret keys that must never reach a poller.
RESERVED_SECRET_KEYS = frozenset({PENDING_SECRET_KEY})
TOKEN_SECRET_KEYS = (
    "access_token", "refresh_token", "oauth_expires_at", "oauth_scopes",
    "oauth_provider", "oauth_client_mode",
)


def _now() -> datetime:
    return datetime.now(UTC)


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


async def httpx_transport(
    method: str, url: str, data: dict[str, str], headers: dict[str, str],
) -> OAuthHttpResponse:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.request(method, url, data=data, headers=headers)
    try:
        body = response.json()
    except ValueError:
        body = {}
    return OAuthHttpResponse(
        status_code=response.status_code,
        json=body if isinstance(body, dict) else {},
        headers=dict(response.headers))


def default_client_for(provider: OAuthProvider) -> ClientCredentials | None:
    if provider.key.startswith("google"):
        client_id, secret = settings.GOOGLE_OAUTH_CLIENT_ID, settings.GOOGLE_OAUTH_CLIENT_SECRET
    elif provider.key == "spotify":
        client_id, secret = settings.SPOTIFY_OAUTH_CLIENT_ID, settings.SPOTIFY_OAUTH_CLIENT_SECRET
    else:
        return None
    if not client_id:
        return None
    return ClientCredentials(client_id=client_id, client_secret=secret, mode="default")


async def _delete_secret_keys(
    session: AsyncSession, connection_id: uuid.UUID, keys: tuple[str, ...],
) -> int:
    rows = list((await session.execute(select(SourceSecret).where(
        SourceSecret.connection_id == connection_id,
        SourceSecret.key.in_(list(keys)),  # type: ignore[attr-defined]
    ))).scalars())
    for row in rows:
        await session.delete(row)
    await session.flush()
    return len(rows)


async def _store_tokens(
    session: AsyncSession,
    connection: SourceConnection,
    provider: OAuthProvider,
    client: ClientCredentials,
    tokens: TokenSet,
) -> None:
    await set_source_secret(session, connection.id, "access_token", tokens.access_token)
    if tokens.refresh_token:
        await set_source_secret(session, connection.id, "refresh_token", tokens.refresh_token)
    if tokens.expires_at:
        await set_source_secret(
            session, connection.id, "oauth_expires_at",
            tokens.expires_at.astimezone(UTC).isoformat())
    await set_source_secret(
        session, connection.id, "oauth_scopes", " ".join(tokens.scopes))
    await set_source_secret(session, connection.id, "oauth_provider", provider.key)
    await set_source_secret(session, connection.id, "oauth_client_mode", client.mode)


def oauth_status_from_secrets(
    connection: SourceConnection, secrets: dict[str, str],
) -> dict[str, Any]:
    """Non-secret connection auth state; safe to serialize."""
    try:
        provider = provider_for_extension(connection.extension_id)
        provider_key: str | None = provider.key
    except ConnectorConfigError:
        provider_key = None
    expires_at = secrets.get("oauth_expires_at")
    expired = False
    if expires_at:
        try:
            expired = datetime.fromisoformat(expires_at) <= _now()
        except ValueError:
            expired = True
    connected = bool(secrets.get("access_token"))
    needs_reconnect = bool(
        provider_key and (
            connection.status == "error"
            or (connected and expired and not secrets.get("refresh_token"))))
    return {
        "connection_id": str(connection.id),
        "provider": provider_key,
        "supported": provider_key is not None,
        "connected": connected,
        "client_mode": secrets.get("oauth_client_mode"),
        "scopes": (secrets.get("oauth_scopes") or "").split(),
        "expires_at": expires_at,
        "expired": expired,
        "has_refresh_token": bool(secrets.get("refresh_token")),
        "needs_reconnect": needs_reconnect,
        "status": connection.status,
        "last_sync_error": connection.last_sync_error,
    }


async def oauth_status(
    session: AsyncSession, connection: SourceConnection,
) -> dict[str, Any]:
    return oauth_status_from_secrets(
        connection, await get_source_secrets(session, connection.id))


async def start_oauth(
    session: AsyncSession,
    connection: SourceConnection,
    *,
    user_id: uuid.UUID,
    redirect_uri: str,
    scopes: list[str] | None = None,
) -> dict[str, Any]:
    """Begin a flow. Caller commits. Returns the authorize URL only."""
    if connection.user_id != user_id:
        raise ConnectorConfigError("source connection not found")
    provider = provider_for_extension(connection.extension_id)
    secrets = await get_source_secrets(session, connection.id)
    client = resolve_client(
        provider, connection.config, secrets, default_client_for(provider))
    granted_scopes = validate_scopes(provider, scopes)
    redirect_uri = validate_redirect_uri(redirect_uri)
    verifier, challenge = new_pkce_pair()
    state, state_hash = new_state()
    expires_at = _now() + PENDING_TTL
    pending = {
        "state_hash": state_hash,
        "code_verifier": verifier,
        "provider": provider.key,
        "redirect_uri": redirect_uri,
        "scopes": list(granted_scopes),
        "client_id": client.client_id,
        "client_mode": client.mode,
        "user_id": str(user_id),
        "expires_at": expires_at.isoformat(),
    }
    await set_source_secret(
        session, connection.id, PENDING_SECRET_KEY, json.dumps(pending))
    return {
        "authorize_url": authorization_url(
            provider, client, redirect_uri=redirect_uri,
            scopes=granted_scopes, state=state, code_challenge=challenge),
        "provider": provider.key,
        "client_mode": client.mode,
        "scopes": list(granted_scopes),
        "expires_at": expires_at.isoformat(),
        # Register this path (on your LifeLog origin) as the provider
        # redirect URI to use the browser GET callback; the POST
        # callback remains for clients that capture code+state.
        "browser_callback_path": (
            f"/api/v1/sources/{connection.id}/oauth/callback"),
    }


async def complete_oauth(
    session: AsyncSession,
    connection: SourceConnection,
    *,
    user_id: uuid.UUID,
    code: str,
    state: str,
    transport: OAuthTransport | None = None,
) -> dict[str, Any]:
    """Finish a flow: verify state (single-use), exchange, store tokens."""
    if connection.user_id != user_id:
        raise ConnectorConfigError("source connection not found")
    provider = provider_for_extension(connection.extension_id)
    secrets = await get_source_secrets(session, connection.id)
    raw_pending = secrets.get(PENDING_SECRET_KEY)
    if not raw_pending:
        raise ConnectorAuthError("no pending OAuth flow for this connection; start again")
    # Single use: consume the pending flow before exchanging, whatever
    # happens next, so a leaked code/state pair cannot be replayed.
    await _delete_secret_keys(session, connection.id, (PENDING_SECRET_KEY,))
    try:
        pending = json.loads(raw_pending)
    except ValueError as exc:
        raise ConnectorAuthError("pending OAuth flow is corrupt; start again") from exc
    if pending.get("provider") != provider.key or pending.get("user_id") != str(user_id):
        raise ConnectorAuthError("pending OAuth flow does not match this connection")
    if not state or not state_matches(state, str(pending.get("state_hash") or "")):
        raise ConnectorAuthError("OAuth state mismatch; start again")
    expires_at = datetime.fromisoformat(str(pending["expires_at"]))
    if expires_at <= _now():
        raise ConnectorAuthError("OAuth flow expired; start again")
    client = resolve_client(
        provider, connection.config, secrets, default_client_for(provider))
    if client.client_id != pending.get("client_id"):
        raise ConnectorAuthError(
            "OAuth client changed mid-flow; start again with one client id")
    tokens = await exchange_code(
        provider, client, code=code,
        code_verifier=str(pending["code_verifier"]),
        redirect_uri=str(pending["redirect_uri"]),
        scopes=tuple(pending.get("scopes") or provider.default_scopes),
        transport=transport or httpx_transport)
    await _store_tokens(session, connection, provider, client, tokens)
    connection.is_active = True
    connection.status = "active"
    connection.last_sync_error = None
    connection.updated_at = _naive(_now())
    session.add(connection)
    await session.flush()
    return await oauth_status(session, connection)



async def fail_oauth(
    session: AsyncSession,
    connection: SourceConnection,
    *,
    state: str,
    provider_error: str,
) -> dict[str, Any]:
    """Record a provider-side denial from the browser redirect.

    The pending flow is consumed only when ``state`` verifies, so a
    guessed connection id cannot cancel someone else's in-flight flow.
    The denial becomes a visible reconnect state, never silent limbo.
    Caller commits.
    """
    secrets = await get_source_secrets(session, connection.id)
    raw_pending = secrets.get(PENDING_SECRET_KEY)
    if not raw_pending:
        raise ConnectorAuthError(
            "no pending OAuth flow for this connection; start again")
    try:
        pending = json.loads(raw_pending)
    except ValueError as exc:
        raise ConnectorAuthError(
            "pending OAuth flow is corrupt; start again") from exc
    if pending.get("user_id") != str(connection.user_id) or not state or \
            not state_matches(state, str(pending.get("state_hash") or "")):
        raise ConnectorAuthError("OAuth state mismatch; start again")
    await _delete_secret_keys(session, connection.id, (PENDING_SECRET_KEY,))
    safe_error = " ".join(str(provider_error or "access_denied").split())[:80]
    connection.status = "error"
    connection.last_sync_error = (
        f"OAuth connection was not completed ({safe_error}); "
        "start again when ready")
    connection.updated_at = _naive(_now())
    session.add(connection)
    await session.flush()
    return await oauth_status(session, connection)

async def refresh_oauth(
    session: AsyncSession,
    connection: SourceConnection,
    *,
    transport: OAuthTransport | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Refresh if expired (or forced). Rotation replaces the refresh token.

    ``invalid_grant`` is a visible reconnect state, never silent death:
    connection -> ``error`` with a plain ``last_sync_error``.
    """
    provider = provider_for_extension(connection.extension_id)
    secrets = await get_source_secrets(session, connection.id)
    status = oauth_status_from_secrets(connection, secrets)
    if not force and connected_and_fresh(secrets):
        return {**status, "refreshed": False}
    client = resolve_client(
        provider, connection.config, secrets, default_client_for(provider))
    scopes = validate_scopes(
        provider, (secrets.get("oauth_scopes") or "").split() or None)
    try:
        tokens = await refresh_tokens(
            provider, client,
            refresh_token=secrets.get("refresh_token") or "",
            scopes=scopes, transport=transport or httpx_transport)
    except ConnectorAuthError as exc:
        connection.status = "error"
        connection.last_sync_error = f"OAuth reconnect required: {exc}"
        connection.updated_at = _naive(_now())
        session.add(connection)
        await session.flush()
        raise
    await _store_tokens(session, connection, provider, client, tokens)
    if connection.status == "error":
        connection.status = "active"
        connection.last_sync_error = None
    connection.updated_at = _naive(_now())
    session.add(connection)
    await session.flush()
    return {**(await oauth_status(session, connection)), "refreshed": True}


def connected_and_fresh(secrets: dict[str, str]) -> bool:
    if not secrets.get("access_token"):
        return False
    expires_at = secrets.get("oauth_expires_at")
    if not expires_at:
        return True  # provider gave no expiry; poller 401 will surface
    try:
        return datetime.fromisoformat(expires_at) > _now() + REFRESH_SKEW
    except ValueError:
        return False


async def revoke_oauth(
    session: AsyncSession,
    connection: SourceConnection,
    *,
    transport: OAuthTransport | None = None,
) -> dict[str, Any]:
    """Revoke upstream where supported; always erase local tokens.

    BYO client id/secret are kept so reconnecting does not mean re-typing
    them; disconnect-and-erase removes those too. Spotify has no
    revocation endpoint: the receipt says where to revoke provider-side.
    """
    provider = provider_for_extension(connection.extension_id)
    secrets = await get_source_secrets(session, connection.id)
    token = secrets.get("refresh_token") or secrets.get("access_token") or ""
    upstream_revoked = False
    upstream_error: str | None = None
    if token and provider.revocation_url:
        try:
            upstream_revoked = await revoke_token(
                provider, token=token, transport=transport or httpx_transport)
        except Exception as exc:  # local erase proceeds regardless
            upstream_error = f"{type(exc).__name__}: {exc}"[:300]
    erased = await _delete_secret_keys(
        session, connection.id, (*TOKEN_SECRET_KEYS, PENDING_SECRET_KEY))
    connection.is_active = False
    connection.status = "disconnected"
    connection.updated_at = _naive(_now())
    session.add(connection)
    await session.flush()
    return {
        "connection_id": str(connection.id),
        "provider": provider.key,
        "upstream_revoked": upstream_revoked,
        "upstream_error": upstream_error,
        "local_token_secrets_erased": erased,
        "provider_side_instruction": (
            None if upstream_revoked else
            "revoke LifeLog's access provider-side as well "
            "(Google Account > Security > Third-party access; "
            "Spotify > Account > Apps)"),
        "status": connection.status,
    }
