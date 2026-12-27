import html
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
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


async def _ensure_schedule(
    session: AsyncSession, request: Request, connection: SourceConnection,
) -> None:
    """A connected source polls on its adapter's cadence by default.

    Connections created before the manifest cadence was honoured (or
    through the old secrets-and-cron form with the field left blank)
    have no schedule; completing OAuth is the moment to give them the
    adapter's own, never a cron string the owner had to invent.
    Caller commits.
    """
    if connection.schedule_cron:
        _apply_schedule(request, connection)
        return
    extension = await session.get(Extension, connection.extension_id)
    cadence = None
    if extension is not None:
        cadence = extension.scheduler_cron
        if not cadence:
            try:
                cadence = ExtensionManifest.model_validate(
                    extension.config).poll_cadence_hint
            except ValueError:
                cadence = None
    if cadence:
        connection.schedule_cron = cadence
        session.add(connection)
    _apply_schedule(request, connection)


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
    _guard_raw_boundary_config(body.extension_id, body.config)
    connection = SourceConnection(
        user_id=user.id,
        extension_id=body.extension_id,
        name=body.name,
        config=body.config,
        schedule_cron=(
            body.schedule_cron or extension.scheduler_cron
            or manifest.poll_cadence_hint),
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
        _guard_raw_boundary_config(connection.extension_id, body.config)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(connection, key, value)
    connection.updated_at = datetime.now(UTC).replace(tzinfo=None)
    connection.status = "active" if connection.is_active else "paused"
    session.add(connection)
    await session.commit()
    await session.refresh(connection)
    _apply_schedule(request, connection)
    return await _response(session, connection)


# ------------------------------------------------- CC raw-boundary opt-in
# BU wired BP ingest_raw behind config.raw_boundary + config.boundary_ctx
# with no surface: opting in meant hand-editing config JSON and guessing
# which ctx facts the adapter needs. These endpoints are the surface.
# Enabling is explicit, per-connection, and validated; unsupported
# sources fail loudly (never silent legacy fall-through for raw records).


class BoundaryCtx(BaseModel):
    model_config = ConfigDict(extra="forbid")

    self_ids: dict[str, str] = Field(default_factory=dict)
    self_display_name: str | None = Field(default=None, max_length=200)
    source_timezone: str | None = Field(default=None, max_length=64)
    banking_date_format: str | None = Field(default=None, max_length=32)
    currency: str | None = Field(default=None, max_length=3)


class RawBoundaryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    boundary_ctx: BoundaryCtx | None = None


def _boundary_requirements(source: str | None) -> list[str]:
    if source == "banking":
        return ["source_timezone", "banking_date_format"]
    if source == "transit":
        return ["source_timezone"]
    return []


def _validate_boundary_ctx(source: str, ctx: BoundaryCtx) -> dict:
    if len(ctx.self_ids) > 8 or any(
            len(k) > 64 or len(v) > 200 for k, v in ctx.self_ids.items()):
        raise HTTPException(status_code=400,
                            detail="boundary_ctx.self_ids is too large")
    if ctx.source_timezone:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(ctx.source_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(
                status_code=400,
                detail=f"unknown source_timezone {ctx.source_timezone!r}")
    if ctx.banking_date_format and ctx.banking_date_format not in {
            "%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d"}:
        raise HTTPException(
            status_code=400,
            detail="banking_date_format must be one of %Y-%m-%d, "
                   "%m/%d/%Y, %d/%m/%Y, %d.%m.%Y, %Y/%m/%d")
    if ctx.currency and not ctx.currency.isalpha():
        raise HTTPException(status_code=400,
                            detail="currency must be a 3-letter code")
    missing = [field for field in _boundary_requirements(source)
               if not getattr(ctx, field)]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"{source} raw records need {', '.join(missing)} "
                   "stated, not guessed; set them to enable")
    return ctx.model_dump(exclude_none=True)


def _coerce_boundary_ctx(raw: object) -> BoundaryCtx:
    """Stored/hand-edited ctx fails as 400, never a 500."""
    from pydantic import ValidationError

    if raw is None:
        return BoundaryCtx()
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400,
                            detail="boundary_ctx must be an object")
    try:
        return BoundaryCtx(**raw)
    except ValidationError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"invalid boundary_ctx: {exc.errors()[0]['msg']}") from exc


def _guard_raw_boundary_config(extension_id: str, config: dict) -> None:
    """Generic config writes obey the same opt-in rules as the surface."""
    if not (config or {}).get("raw_boundary"):
        return
    from app.services.connector_boundary_wiring import SOURCE_BY_EXTENSION

    source = SOURCE_BY_EXTENSION.get(extension_id)
    if source is None:
        raise HTTPException(
            status_code=400,
            detail=f"no raw-shape adapter for {extension_id!r}; "
                   "raw_boundary cannot be enabled for this source")
    _validate_boundary_ctx(source, _coerce_boundary_ctx(
        config.get("boundary_ctx")))


async def _raw_boundary_payload(session, connection) -> dict:
    from app.services.connector_boundary_wiring import (
        SOURCE_BY_EXTENSION,
        boundary_state_summary,
    )

    source = SOURCE_BY_EXTENSION.get(connection.extension_id)
    config = connection.config or {}
    enabled = bool(config.get("raw_boundary"))
    payload = {
        "connection_id": str(connection.id),
        "extension_id": connection.extension_id,
        "supported": source is not None,
        "source": source,
        "enabled": enabled and source is not None,
        "misconfigured": enabled and source is None,
        "boundary_ctx": config.get("boundary_ctx") or {},
        "required_ctx": _boundary_requirements(source),
        "state": None,
        "note": (
            "Raw provider records are adapted locally by deterministic "
            "code; malformed/drifted records quarantine with counts "
            "below, never silently corrupt or kill the batch. No "
            "per-record model parsing."
            if source is not None else
            "No raw-shape adapter exists for this source; raw "
            "boundary cannot be enabled."),
    }
    if source is not None:
        payload["state"] = await boundary_state_summary(
            session, connection.id)
    return payload


@router.get("/sources/{connection_id}/raw-boundary")
async def get_raw_boundary(
    connection_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    connection = await _owned_connection(session, connection_id, user)
    return await _raw_boundary_payload(session, connection)


@router.put("/sources/{connection_id}/raw-boundary")
async def put_raw_boundary(
    connection_id: uuid.UUID,
    body: RawBoundaryUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.connector_boundary_wiring import SOURCE_BY_EXTENSION

    connection = await _owned_connection(session, connection_id, user)
    source = SOURCE_BY_EXTENSION.get(connection.extension_id)
    config = dict(connection.config or {})
    if body.enabled:
        if source is None:
            raise HTTPException(
                status_code=400,
                detail=f"no raw-shape adapter for "
                       f"{connection.extension_id!r}; raw boundary "
                       "cannot be enabled for this source")
        ctx = body.boundary_ctx or _coerce_boundary_ctx(
            config.get("boundary_ctx"))
        config["boundary_ctx"] = _validate_boundary_ctx(source, ctx)
        config["raw_boundary"] = True
    else:
        config["raw_boundary"] = False
        if body.boundary_ctx is not None and source is not None:
            config["boundary_ctx"] = _validate_boundary_ctx(
                source, body.boundary_ctx)
    _validate_public_config(config)
    connection.config = config
    connection.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(connection)
    await session.commit()
    await session.refresh(connection)
    return await _raw_boundary_payload(session, connection)


# ------------------------------------------- CQ quarantine repair surface
# Inspect redacted shape -> local deterministic mapping proposal ->
# owner-ratified adapter -> exactly-once replay; drift alarm status.
# No per-record model parsing, no egress, banking local-only; vault
# records never appear in any response (see quarantine_repair).


class QuarantineProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shape_fingerprint: str = Field(min_length=1, max_length=4000)
    kind: str = Field(min_length=1, max_length=64)


class QuarantineRatifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool = False


class QuarantineReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shape_fingerprint: str | None = Field(default=None, max_length=4000)


class QuarantineDismissRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shape_fingerprint: str = Field(min_length=1, max_length=4000)


def _repair_http_error(exc: Exception) -> HTTPException:
    from app.services.quarantine_repair import RepairError

    if isinstance(exc, RepairError):
        return HTTPException(status_code=exc.status, detail=exc.detail)
    raise exc


@router.get("/sources/{connection_id}/raw-boundary/quarantine")
async def get_quarantine_repair(
    connection_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.quarantine_repair import quarantine_inspect

    connection = await _owned_connection(session, connection_id, user)
    try:
        return await quarantine_inspect(session, connection)
    except Exception as exc:
        raise _repair_http_error(exc) from exc


@router.post("/sources/{connection_id}/raw-boundary/quarantine/propose")
async def propose_quarantine_mapping(
    connection_id: uuid.UUID,
    body: QuarantineProposeRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.quarantine_repair import propose_mapping

    connection = await _owned_connection(session, connection_id, user)
    try:
        proposal = await propose_mapping(
            session, connection,
            fingerprint=body.shape_fingerprint, kind=body.kind)
    except Exception as exc:
        await session.rollback()
        raise _repair_http_error(exc) from exc
    await session.commit()
    return proposal


@router.post(
    "/sources/{connection_id}/raw-boundary/quarantine"
    "/proposals/{proposal_id}/ratify")
async def ratify_quarantine_mapping(
    connection_id: uuid.UUID,
    proposal_id: str,
    body: QuarantineRatifyRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.quarantine_repair import ratify_proposal

    connection = await _owned_connection(session, connection_id, user)
    try:
        result = await ratify_proposal(
            session, connection,
            proposal_id=proposal_id, confirm=body.confirm)
    except Exception as exc:
        # Ratification failure records last_error on the proposal;
        # that disposition must persist, not roll back with the 422.
        from app.services.quarantine_repair import RepairError

        if isinstance(exc, RepairError) and exc.status == 422:
            await session.commit()
        else:
            await session.rollback()
        raise _repair_http_error(exc) from exc
    await session.commit()
    return result


@router.post(
    "/sources/{connection_id}/raw-boundary/quarantine"
    "/proposals/{proposal_id}/reject")
async def reject_quarantine_mapping(
    connection_id: uuid.UUID,
    proposal_id: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.quarantine_repair import reject_proposal

    connection = await _owned_connection(session, connection_id, user)
    try:
        proposal = await reject_proposal(
            session, connection, proposal_id=proposal_id)
    except Exception as exc:
        await session.rollback()
        raise _repair_http_error(exc) from exc
    await session.commit()
    return proposal


@router.post("/sources/{connection_id}/raw-boundary/quarantine/replay")
async def replay_quarantined_records(
    connection_id: uuid.UUID,
    body: QuarantineReplayRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.quarantine_repair import replay_quarantine

    connection = await _owned_connection(session, connection_id, user)
    try:
        # Commits itself: events land before disposition state does.
        return await replay_quarantine(
            session, connection, fingerprint=body.shape_fingerprint)
    except Exception as exc:
        await session.rollback()
        raise _repair_http_error(exc) from exc


@router.post("/sources/{connection_id}/raw-boundary/quarantine/dismiss")
async def dismiss_quarantined_shape(
    connection_id: uuid.UUID,
    body: QuarantineDismissRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.quarantine_repair import dismiss_quarantine

    connection = await _owned_connection(session, connection_id, user)
    try:
        result = await dismiss_quarantine(
            session, connection, fingerprint=body.shape_fingerprint)
    except Exception as exc:
        await session.rollback()
        raise _repair_http_error(exc) from exc
    await session.commit()
    return result


@router.post("/sources/{connection_id}/raw-boundary/quarantine/drift/ack")
async def acknowledge_drift_alarm(
    connection_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.quarantine_repair import acknowledge_drift

    connection = await _owned_connection(session, connection_id, user)
    try:
        result = await acknowledge_drift(session, connection)
    except Exception as exc:
        await session.rollback()
        raise _repair_http_error(exc) from exc
    await session.commit()
    return result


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
    await _ensure_schedule(session, request, connection)
    await session.commit()
    return result



def _oauth_callback_page(*, ok: bool, heading: str, message: str,
                         status_code: int) -> HTMLResponse:
    """Minimal browser landing page; never echoes code/state/tokens."""
    body = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>LifeLog connection</title></head>"
        "<body style=\"font-family:system-ui,sans-serif;margin:3rem auto;"
        "max-width:32rem;padding:0 1rem;line-height:1.5\">"
        f"<h1>{html.escape(heading)}</h1><p>{html.escape(message)}</p>"
        "<p>You can close this tab and return to LifeLog.</p>"
        "</body></html>"
    )
    return HTMLResponse(
        body, status_code=status_code,
        headers={
            "Cache-Control": "private, no-store",
            # The URL carried code+state; never leak it via Referer.
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        })


@router.get("/sources/{connection_id}/oauth/callback")
@limiter.limit("30/minute")
async def browser_source_oauth_callback(
    connection_id: uuid.UUID,
    request: Request,
    code: str | None = Query(default=None, max_length=4000),
    state: str | None = Query(default=None, max_length=1000),
    error: str | None = Query(default=None, max_length=200),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """Browser redirect target for provider OAuth (megaloop AA).

    No owner JWT: a provider redirect cannot carry one. Authorization
    rests on the single-use, 10-minute ``state`` minted at start (hash
    verified in the broker) plus PKCE — the same checks the
    authenticated POST callback makes. Tokens never appear in the
    page. Register this URL as the redirect URI at ``oauth/start``
    (the start response names it as ``browser_callback_path``).
    """
    from app.services.oauth_broker import complete_oauth, fail_oauth
    from lifelog_sdk.connectors import (
        ConnectorAuthError,
        ConnectorConfigError,
        ConnectorRateLimited,
    )

    connection = await session.get(SourceConnection, connection_id)
    if connection is None:
        return _oauth_callback_page(
            ok=False, heading="Connection not found",
            message="This connection link is no longer valid. "
                    "Start connecting again from LifeLog.",
            status_code=404)
    if error:
        try:
            await fail_oauth(
                session, connection, state=state or "",
                provider_error=error)
        except (ConnectorAuthError, ConnectorConfigError):
            await session.rollback()
            return _oauth_callback_page(
                ok=False, heading="Connection not completed",
                message="That sign-in link could not be verified. "
                        "Start connecting again from LifeLog.",
                status_code=400)
        await session.commit()
        return _oauth_callback_page(
            ok=False, heading="Connection not completed",
            message="The provider did not grant access, so nothing was "
                    "connected. You can try again from LifeLog whenever "
                    "you are ready. If this was a work or school account, "
                    "check that connecting it is allowed.",
            status_code=200)
    if not code or not state:
        return _oauth_callback_page(
            ok=False, heading="Connection not completed",
            message="The provider returned without a sign-in code. "
                    "Start connecting again from LifeLog.",
            status_code=400)
    try:
        result = await complete_oauth(
            session, connection, user_id=connection.user_id, code=code,
            state=state,
            transport=getattr(request.app.state, "oauth_transport", None))
    except (ConnectorAuthError, ConnectorConfigError,
            ConnectorRateLimited) as exc:
        # Pending-flow consumption persists (no replay), as on POST.
        await session.commit()
        return _oauth_callback_page(
            ok=False, heading="Connection not completed",
            message=f"{exc} Start connecting again from LifeLog.",
            status_code=429 if isinstance(exc, ConnectorRateLimited) else 400)
    await _ensure_schedule(session, request, connection)
    await session.commit()
    provider = str(result.get("provider") or "source").replace("_", " ")
    return _oauth_callback_page(
        ok=True, heading="Connected",
        message=f"Your {provider} connection is ready. LifeLog will "
                "start reading only what this connection is scoped to, "
                "and you can disconnect and erase it at any time.",
        status_code=200)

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
    # The connector_boundary stream holds dedup keys, redacted
    # samples, and (CQ) the local quarantine vault; it is runtime
    # state, never an API payload. Repair surfaces counts/shapes
    # through the quarantine endpoints instead.
    return list(
        (await session.execute(select(SourceCheckpoint).where(
            SourceCheckpoint.connection_id == connection_id,
            SourceCheckpoint.stream != "connector_boundary")))
        .scalars()
        .all()
    )
