"""Scoped MCP endpoint and owner management API for external AI clients."""

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import STEP_UP_PASSWORD_HEADER, get_current_user, require_step_up
from app.core.rate_limit import limiter
from app.models.auth import User
from app.models.client_grants import ClientAccessGrant
from app.services.client_grants import (
    authenticate_grant,
    issue_grant,
    list_grants,
    record_grant_usage,
    revoke_grant,
)
from app.services.mcp_server import (
    MCP_PROTOCOL_VERSION,
    SERVER_INFO,
    compile_context_brief,
    default_brief_max_chars,
    default_brief_mode,
    handle_mcp_rpc,
    mcp_resources_for_grant,
    mcp_tools_for_grant,
)

router = APIRouter()


class ClientGrantCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    client_type: Literal["mcp", "assistant", "device", "custom"] = "mcp"
    scope_all_areas: bool = False
    area_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    capabilities: list[Literal["read", "capture", "propose"]] = Field(default_factory=lambda: ["read"])
    # Grants always expire, at most 90 days out (see client_grants cap).
    expires_in_days: int = Field(default=30, ge=1, le=90)


class ClientGrantView(BaseModel):
    id: uuid.UUID
    name: str
    client_type: str
    token_prefix: str
    scope_all_areas: bool
    area_ids: list[str]
    capabilities: list[str]
    is_active: bool
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    use_count: int
    created_at: datetime


class ClientGrantIssued(BaseModel):
    grant: ClientGrantView
    token: str
    mcp_url: str


def _view(grant: ClientAccessGrant) -> ClientGrantView:
    return ClientGrantView(
        id=grant.id,
        name=grant.name,
        client_type=grant.client_type,
        token_prefix=grant.token_prefix,
        scope_all_areas=grant.scope_all_areas,
        area_ids=list(grant.area_ids or []),
        capabilities=list(grant.capabilities or []),
        is_active=grant.is_active,
        expires_at=grant.expires_at,
        revoked_at=grant.revoked_at,
        last_used_at=grant.last_used_at,
        use_count=grant.use_count,
        created_at=grant.created_at,
    )


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].casefold() != "bearer":
        return None
    return parts[1].strip() or None


def _public_origin(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc)
    host = host.split(",")[0].strip()
    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


@router.get("/clients/grants", response_model=list[ClientGrantView])
async def get_client_grants(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[ClientGrantView]:
    grants = await list_grants(session, current_user.id)
    return [_view(grant) for grant in grants]


@router.post("/clients/grants", response_model=ClientGrantIssued, status_code=status.HTTP_201_CREATED)
@limiter.limit("20/minute")
async def create_client_grant(
    request: Request,
    body: ClientGrantCreate,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
    step_up_password: str | None = Header(default=None, alias=STEP_UP_PASSWORD_HEADER),
) -> ClientGrantIssued:
    if body.scope_all_areas:
        # Whole-life access is the highest-blast-radius grant: a stolen
        # session token alone must not mint one.
        require_step_up(current_user, step_up_password,
                        action="create a whole-life access grant")
    try:
        grant, token = await issue_grant(
            session,
            owner_user_id=current_user.id,
            name=body.name,
            client_type=body.client_type,
            scope_all_areas=body.scope_all_areas,
            area_ids=body.area_ids,
            capabilities=list(body.capabilities),
            expires_in_days=body.expires_in_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    mcp_url = _public_origin(request) + "/api/v1/mcp"
    return ClientGrantIssued(grant=_view(grant), token=token, mcp_url=mcp_url)


@router.delete("/clients/grants/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_client_grant(
    grant_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Response:
    revoked = await revoke_grant(session, current_user.id, grant_id)
    if revoked is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client grant not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/clients/brief")
@limiter.limit("60/minute")
async def get_client_brief(
    request: Request,
    moment: str = Query(default="wake", min_length=1, max_length=60),
    area_id: uuid.UUID | None = Query(default=None),
    timezone: str | None = Query(default=None, max_length=100),
    max_chars: int | None = Query(default=None, ge=400, le=16000),
    # No mode = wake/morning speaks compact, other moments full
    # (default_brief_mode); explicit mode always wins.
    mode: str | None = Query(default=None, pattern="^(full|compact)$"),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Fast, zero-LLM REST context brief for ambient devices (e.g. Solace) and CLIs."""
    grant = await authenticate_grant(session, _bearer_token(authorization))
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked LifeLog token",
        )
    if "read" not in (grant.capabilities or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Grant does not include read capability",
        )
    resolved_mode = default_brief_mode(moment, mode, max_chars)
    brief = await compile_context_brief(
        session, grant, area_id=area_id, moment=moment,
        max_chars=default_brief_max_chars(moment, resolved_mode, max_chars),
        mode=resolved_mode, timezone=timezone,
    )
    if brief.get("error"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(brief["error"]))
    await record_grant_usage(session, grant)
    return JSONResponse(content=brief, headers={"Cache-Control": "private, no-store"})


@router.get("/mcp")
@limiter.limit("60/minute")
async def mcp_metadata(
    request: Request,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    grant = await authenticate_grant(session, _bearer_token(authorization))
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked LifeLog token",
        )
    return JSONResponse(
        content={
            "server": SERVER_INFO,
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "grant": {
                "id": str(grant.id),
                "name": grant.name,
                "scope_all_areas": grant.scope_all_areas,
                "area_ids": list(grant.area_ids or []),
                "capabilities": list(grant.capabilities or []),
            },
            "tools": [tool["name"] for tool in mcp_tools_for_grant(grant)],
            "resources": [res["uri"] for res in mcp_resources_for_grant(grant)],
        },
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/mcp")
@limiter.limit("120/minute")
async def mcp_rpc_endpoint(
    request: Request,
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Response:
    grant = await authenticate_grant(session, _bearer_token(authorization))
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked LifeLog token",
        )
    body, code = await handle_mcp_rpc(session, grant, payload)
    headers = {"Cache-Control": "private, no-store"}
    if body is None:
        return Response(status_code=code, headers=headers)
    return JSONResponse(content=body, status_code=code, headers=headers)
