import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.loader.contracts import ExtensionManifest
from app.models.auth import User
from app.models.config import Extension
from app.models.sources import SourceCheckpoint, SourceConnection, SourceSecret
from app.services.context import get_owned_area, link_target
from app.services.extension_runtime import schedule_source_poller
from app.services.source_secrets import (
    erase_source_secrets,
    is_sensitive_config_key,
    list_source_secret_keys,
    reencrypt_source_secrets,
    scrub_sensitive_config,
    set_source_secret,
    value_looks_sensitive,
)

router = APIRouter()
def _validate_public_config(config: dict) -> None:
    def _walk(value: object, path: str = "config") -> None:
        if isinstance(value, dict):
            for key, nested in value.items():
                if is_sensitive_config_key(key) or value_looks_sensitive(nested):
                    raise HTTPException(
                        status_code=400,
                        detail=f"{path}.{key} looks sensitive; submit it through the secrets endpoint",
                    )
                _walk(nested, f"{path}.{key}")
        elif isinstance(value, list):
            for index, nested in enumerate(value):
                _walk(nested, f"{path}[{index}]")

    _walk(config)


class SourceConnectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extension_id: str
    name: str = Field(min_length=1, max_length=200)
    config: dict = Field(default_factory=dict)
    schedule_cron: str | None = None
    secrets: dict[str, str] = Field(default_factory=dict)
    life_area_ids: list[uuid.UUID] = Field(default_factory=list)

    @field_validator("schedule_cron")
    @classmethod
    def validate_schedule(cls, value: str | None) -> str | None:
        if value:
            from apscheduler.triggers.cron import CronTrigger

            CronTrigger.from_crontab(value)
        return value


class SourceConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    config: dict | None = None
    schedule_cron: str | None = None
    is_active: bool | None = None

    @field_validator("schedule_cron")
    @classmethod
    def validate_schedule(cls, value: str | None) -> str | None:
        if value:
            from apscheduler.triggers.cron import CronTrigger

            CronTrigger.from_crontab(value)
        return value


class SourceConnectionResponse(BaseModel):
    id: uuid.UUID
    extension_id: str
    name: str
    config: dict
    schedule_cron: str | None
    status: str
    is_active: bool
    secret_keys: list[str]
    last_sync_started_at: datetime | None
    last_sync_completed_at: datetime | None
    last_sync_error: str | None
    created_at: datetime
    updated_at: datetime


class SecretValue(BaseModel):
    value: str = Field(min_length=1)


class SourceSyncResponse(BaseModel):
    connection_id: uuid.UUID
    status: Literal["queued"] = "queued"


class OAuthStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    redirect_uri: str = Field(min_length=1, max_length=2000)
    scopes: list[str] | None = None


class OAuthCallbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=4000)
    state: str = Field(min_length=1, max_length=1000)


async def _owned_connection(
    session: AsyncSession,
    connection_id: uuid.UUID,
    user: User,
) -> SourceConnection:
    connection = await session.get(SourceConnection, connection_id)
    if connection is None or connection.user_id != user.id:
        raise HTTPException(status_code=404, detail="Source connection not found")
    return connection


async def _response(session: AsyncSession, connection: SourceConnection) -> SourceConnectionResponse:
    return SourceConnectionResponse(
        **connection.model_dump(),
        secret_keys=await list_source_secret_keys(session, connection.id),
    )


def _apply_schedule(request: Request, connection: SourceConnection) -> None:
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is not None:
        schedule_source_poller(
            scheduler,
            connection,
            getattr(request.app.state, "arq_pool", None),
        )


@router.post("/sources", response_model=SourceConnectionResponse, status_code=status.HTTP_201_CREATED)
async def create_source_connection(
    body: SourceConnectionCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SourceConnectionResponse:
    extension = await session.get(Extension, body.extension_id)
    if extension is None or not extension.is_active:
        raise HTTPException(status_code=400, detail="Source adapter is not installed and active")
    try:
        manifest = ExtensionManifest.model_validate(extension.config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Source adapter manifest is invalid") from exc
    if "collector" not in manifest.capabilities:
        raise HTTPException(status_code=400, detail="Extension does not provide a collector source adapter")
    _validate_public_config(body.config)
    connection = SourceConnection(
        user_id=user.id,
        extension_id=body.extension_id,
        name=body.name,
        config=body.config,
        schedule_cron=body.schedule_cron or extension.scheduler_cron,
    )
    session.add(connection)
    await session.flush()
    for area_id in body.life_area_ids:
        if await get_owned_area(session, area_id, user.id) is None:
            raise HTTPException(status_code=400, detail=f"Unknown Life Area: {area_id}")
        await link_target(session, area_id, "source_connection", connection.id, source="user")
    try:
        for key, value in body.secrets.items():
            await set_source_secret(session, connection.id, key, value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()
    await session.refresh(connection)
    _apply_schedule(request, connection)
    return await _response(session, connection)


@router.get("/sources", response_model=list[SourceConnectionResponse])
async def list_source_connections(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[SourceConnectionResponse]:
    connections = (
        (
            await session.execute(
                select(SourceConnection)
                .where(SourceConnection.user_id == user.id)
                .order_by(col(SourceConnection.created_at).desc())
            )
        )
        .scalars()
        .all()
    )
    return [await _response(session, connection) for connection in connections]


@router.get("/sources/{connection_id}", response_model=SourceConnectionResponse)
async def get_source_connection(
    connection_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SourceConnectionResponse:
    return await _response(session, await _owned_connection(session, connection_id, user))


@router.patch("/sources/{connection_id}", response_model=SourceConnectionResponse)
async def update_source_connection(
    connection_id: uuid.UUID,
    body: SourceConnectionUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SourceConnectionResponse:
    connection = await _owned_connection(session, connection_id, user)
    if body.is_active and connection.status == "disconnected" and not await list_source_secret_keys(
            session, connection.id):
        # Disconnect erased the secrets; flipping back to active with
        # no credentials would resurrect polling the owner believes is
        # gone. Re-enter secrets first (reauth flow), then reactivate.
        raise HTTPException(
            status_code=409,
            detail=("This source was disconnected and its secrets erased; "
                    "re-enter its secrets before reactivating."),
        )
    if body.config is not None:
        _validate_public_config(body.config)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(connection, key, value)
    connection.updated_at = datetime.now(UTC).replace(tzinfo=None)
    connection.status = "active" if connection.is_active else "paused"
    session.add(connection)
    await session.commit()
    await session.refresh(connection)
    _apply_schedule(request, connection)
    return await _response(session, connection)


@router.put("/sources/{connection_id}/secrets/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def put_source_secret(
    connection_id: uuid.UUID,
    key: str,
    body: SecretValue,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> None:
    await _owned_connection(session, connection_id, user)
    try:
        await set_source_secret(session, connection_id, key, body.value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()


@router.delete("/sources/{connection_id}/secrets/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source_secret(
    connection_id: uuid.UUID,
    key: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> None:
    await _owned_connection(session, connection_id, user)
    secret = (
        (
            await session.execute(
                select(SourceSecret).where(
                    SourceSecret.connection_id == connection_id,
                    SourceSecret.key == key,
                )
            )
        )
        .scalars()
        .first()
    )
    if secret is not None:
        await session.delete(secret)
        await session.commit()


@router.post("/sources/{connection_id}/rotate-secrets", status_code=status.HTTP_204_NO_CONTENT)
async def rotate_source_secrets(
    connection_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> None:
    """Migrate secrets from configured retired keys to the active key material."""
    await _owned_connection(session, connection_id, user)
    await reencrypt_source_secrets(session, connection_id)
    await session.commit()


@router.delete("/sources/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_source_connection(
    connection_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> None:
    connection = await _owned_connection(session, connection_id, user)
    # Disconnect erases credentials, it does not just pause: stored
    # secrets are deleted and any sensitive-looking legacy config
    # values are scrubbed, so reactivation cannot resurrect them.
    # Ingested memory stays (forget is a separate, explicit action).
    await erase_source_secrets(session, connection.id)
    connection.config = scrub_sensitive_config(connection.config or {})
    connection.is_active = False
    connection.status = "disconnected"
    connection.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(connection)
    await session.commit()
    _apply_schedule(request, connection)


@router.post("/sources/{connection_id}/disconnect-erase")
async def disconnect_and_erase_source_connection(
    connection_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Disconnect & erase: secrets/records/derivations gone, verified receipt.

    Distinct from pause (PATCH is_active=false, data kept) and from
    DELETE (credentials erased, ingested memory kept). This erases the
    ingested memory too and returns per-class counts plus a post-erase
    verification recount. Exports/backups already taken are unchanged.
    """
    from pathlib import Path

    from app.core.files import UPLOAD_DIR

    UPLOAD_SESSION_DIR = Path("storage/upload_sessions")
    from app.core.lifecycle_lock import lock_memory
    from app.services.source_erase import disconnect_and_erase_source
    from app.services.workflows import cleanup_file, queue_file_cleanup

    await lock_memory(session, user.id)
    connection = await _owned_connection(session, connection_id, user)
    receipt, stored_paths = await disconnect_and_erase_source(
        session, owner_user_id=user.id, connection=connection)
    events = [
        await queue_file_cleanup(session, path, UPLOAD_DIR, UPLOAD_SESSION_DIR)
        for path in stored_paths
    ]
    await session.commit()
    for event in events:
        try:
            await cleanup_file(session, event)
            await session.commit()
        except OSError:
            await session.rollback()
    _apply_schedule(request, connection)
    return receipt


@router.post(
    "/sources/{connection_id}/sync",
    response_model=SourceSyncResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_source_connection(
    connection_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SourceSyncResponse:
    connection = await _owned_connection(session, connection_id, user)
    if not connection.is_active:
        raise HTTPException(status_code=409, detail="Source connection is paused")
    pool = getattr(request.app.state, "arq_pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="Background worker queue is unavailable")
    await pool.enqueue_job(
        "task_poll_source",
        str(connection.id),
        _job_id=f"source-poll:{connection.id}",
    )
    return SourceSyncResponse(connection_id=connection.id)


def _oauth_http_error(exc: Exception) -> HTTPException:
    from lifelog_sdk.connectors import ConnectorRateLimited

    if isinstance(exc, ConnectorRateLimited):
        return HTTPException(status_code=429, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.post("/sources/{connection_id}/oauth/start")
async def start_source_oauth(
    connection_id: uuid.UUID,
    body: OAuthStartRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Begin authorization-code+PKCE (BYO client id in config wins).

    Returns the provider authorize URL; tokens never appear in responses.
    """
    from app.services.oauth_broker import start_oauth
    from lifelog_sdk.connectors import ConnectorAuthError, ConnectorConfigError

    connection = await _owned_connection(session, connection_id, user)
    try:
        result = await start_oauth(
            session, connection, user_id=user.id,
            redirect_uri=body.redirect_uri, scopes=body.scopes)
    except (ConnectorAuthError, ConnectorConfigError) as exc:
        await session.rollback()
        raise _oauth_http_error(exc) from exc
    await session.commit()
    return result


@router.post("/sources/{connection_id}/oauth/callback")
async def complete_source_oauth(
    connection_id: uuid.UUID,
    body: OAuthCallbackRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Exchange the provider code (state is single-use) and store tokens."""
    from app.services.oauth_broker import complete_oauth
    from lifelog_sdk.connectors import (
        ConnectorAuthError,
        ConnectorConfigError,
        ConnectorRateLimited,
    )

    connection = await _owned_connection(session, connection_id, user)
    try:
        result = await complete_oauth(
            session, connection, user_id=user.id, code=body.code,
            state=body.state,
            transport=getattr(request.app.state, "oauth_transport", None))
    except (ConnectorAuthError, ConnectorConfigError, ConnectorRateLimited) as exc:
        # Pending flow consumption must persist even when exchange fails,
        # so a code/state pair can never be replayed.
        await session.commit()
        raise _oauth_http_error(exc) from exc
    await session.commit()
    return result


@router.get("/sources/{connection_id}/oauth/status")
async def source_oauth_status(
    connection_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.oauth_broker import oauth_status

    connection = await _owned_connection(session, connection_id, user)
    return await oauth_status(session, connection)


@router.post("/sources/{connection_id}/oauth/refresh")
async def refresh_source_oauth(
    connection_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.oauth_broker import refresh_oauth
    from lifelog_sdk.connectors import (
        ConnectorAuthError,
        ConnectorConfigError,
        ConnectorRateLimited,
    )

    connection = await _owned_connection(session, connection_id, user)
    try:
        result = await refresh_oauth(
            session, connection, force=True,
            transport=getattr(request.app.state, "oauth_transport", None))
    except (ConnectorAuthError, ConnectorConfigError, ConnectorRateLimited) as exc:
        # Persist the visible reconnect state refresh_oauth recorded.
        await session.commit()
        raise _oauth_http_error(exc) from exc
    await session.commit()
    return result


@router.post("/sources/{connection_id}/oauth/revoke")
async def revoke_source_oauth(
    connection_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.oauth_broker import revoke_oauth
    from lifelog_sdk.connectors import ConnectorConfigError

    connection = await _owned_connection(session, connection_id, user)
    try:
        result = await revoke_oauth(
            session, connection,
            transport=getattr(request.app.state, "oauth_transport", None))
    except ConnectorConfigError as exc:
        await session.rollback()
        raise _oauth_http_error(exc) from exc
    await session.commit()
    _apply_schedule(request, connection)
    return result


@router.get("/sources/{connection_id}/checkpoints", response_model=list[SourceCheckpoint])
async def list_source_checkpoints(
    connection_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[SourceCheckpoint]:
    await _owned_connection(session, connection_id, user)
    return list(
        (await session.execute(select(SourceCheckpoint).where(SourceCheckpoint.connection_id == connection_id)))
        .scalars()
        .all()
    )
