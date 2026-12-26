"""OAuth 2.0 authorization-code + PKCE broker skeleton (connectors §1.2).

One shared flow for Gmail / Google Calendar / Spotify instead of each
poller hand-rolling token minting (the Classroom pattern). Rules baked
in here, not left to callers:

- **Read-only scopes only.** Each provider spec carries an allowlist;
  requesting anything outside it (``gmail.modify``, playback control,
  ...) is a config error, and a token response granting scopes outside
  the allowlist is rejected rather than stored.
- **BYO client id is a first-class mode**, not a power-user extra: for
  Gmail (restricted scope / CASA) and Spotify (dev-mode quota) it is the
  only viable self-hosted distribution model (§4.1/§4.4). The client id
  lives in public ``config``; the client secret only ever arrives via
  secrets. A deployment-supplied default client is used only when the
  user supplied none, and neither is ever hardcoded.
- **PKCE S256 always**, single-use ``state`` (hashed at rest by the
  caller), redirect URIs must be https or loopback http, no fragments.
- **Secrets never echo.** Token/credential dataclasses redact in
  ``repr``; provider errors surface only the OAuth error code, scrubbed
  of anything credential-shaped the caller passed in.
- ``invalid_grant`` maps to :class:`ConnectorAuthError` (visible
  reconnect), 429 to :class:`ConnectorRateLimited` with Retry-After.

Transport is injectable (``OAuthTransport``) so tests use a mock and no
real credential or network is ever needed to prove the flow. This module
is pure: persistence into ``SourceSecret`` lives in
``app.services.oauth_broker``.
"""

import base64
import hashlib
import secrets as _secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlparse

from lifelog_sdk.connectors import (
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorRateLimited,
)


@dataclass(frozen=True)
class OAuthProvider:
    key: str
    extension_id: str
    authorization_url: str
    token_url: str
    revocation_url: str | None  # None: provider has no revoke endpoint
    allowed_scopes: frozenset[str]
    default_scopes: tuple[str, ...]
    client_secret_required: bool
    extra_authorization_params: tuple[tuple[str, str], ...] = ()
    # Spotify confidential clients authenticate with HTTP Basic; Google
    # takes client_secret in the form body.
    token_auth: str = "body"  # "body" | "basic_if_secret"


PROVIDERS: dict[str, OAuthProvider] = {
    "google_gmail": OAuthProvider(
        key="google_gmail",
        extension_id="com.lifelog.gmail",
        authorization_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        revocation_url="https://oauth2.googleapis.com/revoke",
        allowed_scopes=frozenset({
            "https://www.googleapis.com/auth/gmail.readonly",
        }),
        default_scopes=("https://www.googleapis.com/auth/gmail.readonly",),
        client_secret_required=True,
        # offline + consent so a refresh token is actually issued.
        extra_authorization_params=(("access_type", "offline"), ("prompt", "consent")),
    ),
    "google_calendar": OAuthProvider(
        key="google_calendar",
        extension_id="com.lifelog.calendar",
        authorization_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        revocation_url="https://oauth2.googleapis.com/revoke",
        allowed_scopes=frozenset({
            "https://www.googleapis.com/auth/calendar.readonly",
            "https://www.googleapis.com/auth/calendar.events.readonly",
        }),
        default_scopes=("https://www.googleapis.com/auth/calendar.readonly",),
        client_secret_required=True,
        extra_authorization_params=(("access_type", "offline"), ("prompt", "consent")),
    ),
    # Classroom was the original paste-a-refresh-token source; it joins
    # the broker so deleting that form does not strand it (AH). The
    # poller reads courses, coursework, materials, and the student's
    # own submissions — read-only scopes for exactly those.
    "google_classroom": OAuthProvider(
        key="google_classroom",
        extension_id="com.lifelog.classroom",
        authorization_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        revocation_url="https://oauth2.googleapis.com/revoke",
        allowed_scopes=frozenset({
            "https://www.googleapis.com/auth/classroom.courses.readonly",
            "https://www.googleapis.com/auth/classroom.coursework.me.readonly",
            "https://www.googleapis.com/auth/classroom.student-submissions.me.readonly",
            "https://www.googleapis.com/auth/classroom.courseworkmaterials.readonly",
        }),
        default_scopes=(
            "https://www.googleapis.com/auth/classroom.courses.readonly",
            "https://www.googleapis.com/auth/classroom.coursework.me.readonly",
            "https://www.googleapis.com/auth/classroom.student-submissions.me.readonly",
            "https://www.googleapis.com/auth/classroom.courseworkmaterials.readonly",
        ),
        client_secret_required=True,
        extra_authorization_params=(("access_type", "offline"), ("prompt", "consent")),
    ),
    "spotify": OAuthProvider(
        key="spotify",
        extension_id="com.lifelog.spotify",
        authorization_url="https://accounts.spotify.com/authorize",
        token_url="https://accounts.spotify.com/api/token",
        revocation_url=None,  # user revokes at spotify.com/account/apps
        allowed_scopes=frozenset({
            "user-read-recently-played",
            "user-top-read",
            "playlist-read-private",
            "user-read-playback-state",
            "user-read-currently-playing",
        }),
        default_scopes=(
            "user-read-recently-played", "user-top-read",
            "playlist-read-private", "user-read-playback-state",
        ),
        # PKCE public client works without a secret; a BYO confidential
        # client may still supply one.
        client_secret_required=False,
        token_auth="basic_if_secret",
    ),
}

PROVIDER_BY_EXTENSION = {provider.extension_id: provider for provider in PROVIDERS.values()}


@dataclass(frozen=True)
class ClientCredentials:
    client_id: str
    client_secret: str | None = field(default=None, repr=False)
    mode: str = "byo"  # "byo" | "default"


@dataclass(frozen=True)
class TokenSet:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: datetime | None = None
    scopes: tuple[str, ...] = ()
    token_type: str = "Bearer"


@dataclass(frozen=True)
class OAuthHttpResponse:
    status_code: int
    json: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)


# (method, url, form_data, headers) -> response. Mock in tests; httpx in prod.
OAuthTransport = Callable[
    [str, str, dict[str, str], dict[str, str]], Awaitable[OAuthHttpResponse]]


def provider_for_extension(extension_id: str) -> OAuthProvider:
    provider = PROVIDER_BY_EXTENSION.get(extension_id)
    if provider is None:
        raise ConnectorConfigError(
            f"{extension_id} has no OAuth broker provider; "
            f"supported: {sorted(PROVIDER_BY_EXTENSION)}")
    return provider


def resolve_client(
    provider: OAuthProvider,
    config: dict[str, Any] | None,
    secrets: dict[str, str] | None,
    default_client: ClientCredentials | None = None,
) -> ClientCredentials:
    """BYO client id (config) + secret (secrets) wins; else deployment default.

    A client secret found in public config is refused outright -- it would
    be serialized in API responses. (The sources API already rejects
    sensitive config keys; this is the same wall at the broker boundary.)
    """
    config = config or {}
    secrets = secrets or {}
    if config.get("client_secret") or config.get("oauth_client_secret"):
        raise ConnectorConfigError(
            "client_secret must be submitted through the secrets endpoint, "
            "never public config")
    byo_id = str(config.get("oauth_client_id") or config.get("client_id") or "").strip()
    if byo_id:
        secret = secrets.get("oauth_client_secret") or secrets.get("client_secret")
        if provider.client_secret_required and not secret:
            raise ConnectorConfigError(
                f"{provider.key} BYO client id needs its client secret in "
                "secrets (oauth_client_secret); the id alone cannot exchange codes")
        return ClientCredentials(client_id=byo_id, client_secret=secret, mode="byo")
    if default_client is not None and default_client.client_id:
        if provider.client_secret_required and not default_client.client_secret:
            raise ConnectorConfigError(
                f"default {provider.key} client is missing its secret")
        return ClientCredentials(
            client_id=default_client.client_id,
            client_secret=default_client.client_secret, mode="default")
    raise ConnectorConfigError(
        f"no OAuth client for {provider.key}: supply a bring-your-own "
        "client id in config.oauth_client_id (secret via secrets) or "
        "configure a deployment default client")


def validate_scopes(
    provider: OAuthProvider, requested: list[str] | tuple[str, ...] | None,
) -> tuple[str, ...]:
    scopes = tuple(requested) if requested else provider.default_scopes
    if not scopes:
        raise ConnectorConfigError(f"{provider.key} requires at least one read-only scope")
    outside = [scope for scope in scopes if scope not in provider.allowed_scopes]
    if outside:
        raise ConnectorConfigError(
            f"scopes outside the read-only allowlist for {provider.key}: "
            f"{outside}; LifeLog never requests write scopes")
    return scopes


def validate_redirect_uri(redirect_uri: str) -> str:
    parsed = urlparse(redirect_uri)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
        raise ConnectorConfigError(
            "redirect_uri must be https (http only for loopback self-hosting)")
    if not parsed.hostname or parsed.fragment or parsed.username or parsed.password:
        raise ConnectorConfigError("redirect_uri must have a host and no fragment/credentials")
    return redirect_uri


def new_pkce_pair() -> tuple[str, str]:
    """(code_verifier, S256 code_challenge). Verifier is a secret."""
    verifier = _secrets.token_urlsafe(64)  # 86 chars, RFC 7636 range
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def new_state() -> tuple[str, str]:
    """(state, sha256(state)) -- store only the hash at rest."""
    state = _secrets.token_urlsafe(32)
    return state, hashlib.sha256(state.encode()).hexdigest()


def state_matches(state: str, expected_hash: str) -> bool:
    return _secrets.compare_digest(
        hashlib.sha256(state.encode()).hexdigest(), expected_hash)


def authorization_url(
    provider: OAuthProvider,
    client: ClientCredentials,
    *,
    redirect_uri: str,
    scopes: tuple[str, ...],
    state: str,
    code_challenge: str,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client.client_id,
        "redirect_uri": validate_redirect_uri(redirect_uri),
        "scope": " ".join(validate_scopes(provider, scopes)),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        **dict(provider.extra_authorization_params),
    }
    return f"{provider.authorization_url}?{urlencode(params)}"


def _scrub(message: str, sensitive: list[str | None]) -> str:
    for value in sensitive:
        if value:
            message = message.replace(value, "[REDACTED]")
    return message[:500]


def _retry_after(response: OAuthHttpResponse) -> float | None:
    raw = response.headers.get("Retry-After") or response.headers.get("retry-after")
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def _parse_token_response(
    provider: OAuthProvider,
    response: OAuthHttpResponse,
    *,
    requested_scopes: tuple[str, ...],
    sensitive: list[str | None],
    now: datetime,
    previous_refresh_token: str | None = None,
) -> TokenSet:
    body = response.json or {}
    if response.status_code == 429:
        raise ConnectorRateLimited(_retry_after(response))
    if response.status_code != 200 or body.get("error"):
        error = str(body.get("error") or f"http_{response.status_code}")
        if error == "invalid_grant":
            raise ConnectorAuthError(
                f"{provider.key} authorization is no longer valid "
                "(invalid_grant); reconnect required")
        raise ConnectorConfigError(_scrub(
            f"{provider.key} token request failed: {error}", sensitive))
    access_token = body.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise ConnectorConfigError(f"{provider.key} returned no access_token")
    granted = tuple(str(body["scope"]).split()) if body.get("scope") else requested_scopes
    outside = [scope for scope in granted if scope not in provider.allowed_scopes]
    if outside:
        # Never store a token more powerful than the read-only allowlist,
        # even if the provider/user granted more than we asked for.
        raise ConnectorConfigError(
            f"{provider.key} granted scopes outside the read-only allowlist: "
            f"{outside}; token not stored")
    expires_in = body.get("expires_in")
    expires_at = (
        now + timedelta(seconds=float(expires_in))
        if isinstance(expires_in, (int, float)) and float(expires_in) > 0 else None)
    refresh_token = body.get("refresh_token")
    return TokenSet(
        access_token=access_token,
        # Rotation: a new refresh token replaces the old; absence keeps it.
        refresh_token=refresh_token if isinstance(refresh_token, str) and refresh_token
        else previous_refresh_token,
        expires_at=expires_at,
        scopes=granted,
        token_type=str(body.get("token_type") or "Bearer"),
    )


def _token_request(
    provider: OAuthProvider, client: ClientCredentials, form: dict[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    headers = {"Accept": "application/json",
               "Content-Type": "application/x-www-form-urlencoded"}
    data = {**form, "client_id": client.client_id}
    if provider.token_auth == "basic_if_secret" and client.client_secret:
        basic = base64.b64encode(
            f"{client.client_id}:{client.client_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {basic}"
        data.pop("client_id", None)
    elif client.client_secret:
        data["client_secret"] = client.client_secret
    return data, headers


async def exchange_code(
    provider: OAuthProvider,
    client: ClientCredentials,
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    scopes: tuple[str, ...],
    transport: OAuthTransport,
    now: datetime | None = None,
) -> TokenSet:
    if not code or not code_verifier:
        raise ConnectorConfigError("authorization code and PKCE verifier are required")
    data, headers = _token_request(provider, client, {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": validate_redirect_uri(redirect_uri),
        "code_verifier": code_verifier,
    })
    response = await transport("POST", provider.token_url, data, headers)
    return _parse_token_response(
        provider, response, requested_scopes=scopes,
        sensitive=[code, code_verifier, client.client_secret],
        now=now or datetime.now(UTC))


async def refresh_tokens(
    provider: OAuthProvider,
    client: ClientCredentials,
    *,
    refresh_token: str,
    scopes: tuple[str, ...],
    transport: OAuthTransport,
    now: datetime | None = None,
) -> TokenSet:
    if not refresh_token:
        raise ConnectorAuthError(f"{provider.key} has no refresh token; reconnect required")
    data, headers = _token_request(provider, client, {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    })
    response = await transport("POST", provider.token_url, data, headers)
    return _parse_token_response(
        provider, response, requested_scopes=scopes,
        sensitive=[refresh_token, client.client_secret],
        now=now or datetime.now(UTC), previous_refresh_token=refresh_token)


async def revoke_token(
    provider: OAuthProvider,
    *,
    token: str,
    transport: OAuthTransport,
) -> bool:
    """Upstream revocation where the provider supports it.

    Returns False (not an error) when there is no revocation endpoint --
    the caller must tell the user exactly where to revoke provider-side.
    """
    if provider.revocation_url is None or not token:
        return False
    response = await transport(
        "POST", provider.revocation_url, {"token": token},
        {"Accept": "application/json",
         "Content-Type": "application/x-www-form-urlencoded"})
    if response.status_code == 429:
        raise ConnectorRateLimited(_retry_after(response))
    if response.status_code not in (200, 204):
        error = str((response.json or {}).get("error") or f"http_{response.status_code}")
        raise ConnectorConfigError(_scrub(
            f"{provider.key} revocation failed: {error}", [token]))
    return True
