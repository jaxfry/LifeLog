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
    authorize_grant_request,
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
    capabilities: list[Literal["read", "capture", "propose", "ratify"]] = Field(default_factory=lambda: ["read"])
    # Grants always expire, at most 90 days out (see client_grants cap).
    expires_in_days: int = Field(default=30, ge=1, le=90)
    stream_types: list[Literal[
        "brief", "captures", "commitments", "evidence", "timeline", "user_context",
        "proposals",
    ]] = Field(default_factory=list)
    window_start: datetime | None = None
    window_end: datetime | None = None
    purpose: str | None = Field(default=None, max_length=200)
    mode: Literal["read", "propose", "act"] | None = None
    tier: Literal["foreground", "background"] = "foreground"
    max_response_chars: int | None = Field(default=None, ge=400, le=200000)
    # Subject walls: empty + not all = owner-self partition only.
    subject_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    scope_all_subjects: bool = False


class ClientGrantView(BaseModel):
    id: uuid.UUID
    name: str
    client_type: str
    token_prefix: str
    scope_all_areas: bool
    area_ids: list[str]
    capabilities: list[str]
    stream_types: list[str]
    window_start: datetime | None
    window_end: datetime | None
    purpose: str | None
    mode: str
    tier: str
    max_response_chars: int | None
    subject_ids: list[str]
    scope_all_subjects: bool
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
        stream_types=list(grant.stream_types or []),
        window_start=grant.window_start,
        window_end=grant.window_end,
        purpose=grant.purpose,
        mode=grant.mode,
        tier=grant.tier,
        max_response_chars=grant.max_response_chars,
        subject_ids=list(grant.subject_ids or []),
        scope_all_subjects=grant.scope_all_subjects,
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
    if body.scope_all_areas or body.scope_all_subjects:
        # Whole-life / all-subjects access is the highest-blast-radius
        # grant: a stolen session token alone must not mint one.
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
            stream_types=list(body.stream_types),
            window_start=body.window_start.replace(tzinfo=None) if body.window_start else None,
            window_end=body.window_end.replace(tzinfo=None) if body.window_end else None,
            purpose=body.purpose,
            mode=body.mode,
            tier=body.tier,
            max_response_chars=body.max_response_chars,
            subject_ids=list(body.subject_ids),
            scope_all_subjects=body.scope_all_subjects,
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
    purpose: str | None = Query(default=None, max_length=200),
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
    denied = authorize_grant_request(
        grant, capability="read", stream="brief", purpose=purpose,
    )
    if denied:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=denied)
    resolved_mode = default_brief_mode(moment, mode, max_chars)
    brief = await compile_context_brief(
        session, grant, area_id=area_id, moment=moment,
        max_chars=default_brief_max_chars(moment, resolved_mode, max_chars),
        mode=resolved_mode, timezone=timezone,
        explicit_mode=mode is not None,
    )
    if brief.get("error"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(brief["error"]))
    await record_grant_usage(session, grant)
    return JSONResponse(content=brief, headers={"Cache-Control": "private, no-store"})


# EJ real-client conformance: protocol revisions this stateless
# Streamable HTTP endpoint accepts in the MCP-Protocol-Version header.
# initialize negotiates down to MCP_PROTOCOL_VERSION; a header naming
# anything else is a client speaking a revision we do not implement.
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {"2024-11-05", MCP_PROTOCOL_VERSION, "2025-06-18"})


@router.get("/mcp")
@limiter.limit("60/minute")
async def mcp_metadata(
    request: Request,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    # Streamable HTTP: a client GET with Accept: text/event-stream is
    # opening the server-push stream. This endpoint is stateless and
    # offers no such stream; the spec answer is 405, which SDK clients
    # treat as "no server-initiated messages" and proceed. Returning
    # the JSON metadata below with 200 instead hands them a non-SSE
    # body on a stream they are parsing as events (EJ baseline probe).
    # Plain GETs (humans, health checks, grant inspection) keep the
    # metadata document.
    grant = await authenticate_grant(session, _bearer_token(authorization))
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked LifeLog token",
        )
    if "text/event-stream" in (request.headers.get("accept") or ""):
        return JSONResponse(
            content={"detail": "No server-push SSE stream; POST JSON-RPC to this endpoint."},
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
            headers={"Allow": "POST", "Cache-Control": "private, no-store"},
        )
    return JSONResponse(
        content={
            "server": SERVER_INFO,
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "grant": {
                "id": str(grant.id),
                "name": grant.name,
                "scope_all_areas": grant.scope_all_areas,
                "subject_ids": list(grant.subject_ids or []),
                "scope_all_subjects": grant.scope_all_subjects,
                "area_ids": list(grant.area_ids or []),
                "capabilities": list(grant.capabilities or []),
                "stream_types": list(grant.stream_types or []),
                "purpose": grant.purpose,
                "mode": grant.mode,
                "tier": grant.tier,
                "window_start": grant.window_start.isoformat() if grant.window_start else None,
                "window_end": grant.window_end.isoformat() if grant.window_end else None,
                "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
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
    # Spec: after initialize the client sends MCP-Protocol-Version on
    # every request; an unsupported revision is a 400, not silent
    # misinterpretation. Absent header = pre-header client, allowed
    # (initialize already negotiated the version in-band).
    declared_version = request.headers.get("mcp-protocol-version")
    if declared_version and declared_version not in SUPPORTED_PROTOCOL_VERSIONS:
        return JSONResponse(
            content={
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "error": {
                    "code": -32600,
                    "message": (
                        f"Unsupported MCP-Protocol-Version: {declared_version}. "
                        f"This server speaks {MCP_PROTOCOL_VERSION}."
                    ),
                },
            },
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={"Cache-Control": "private, no-store"},
        )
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


# --- Inference rules: owner-only ratification surface -------------------
# These endpoints require the owner's session (get_current_user). They are
# deliberately NOT MCP tools: a client grant / model can propose actions,
# but can never ratify a rule, enable automation, forget, or export.


class InferenceRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    evidence: str = Field(min_length=1, max_length=4000)
    condition: dict[str, Any] = Field(default_factory=dict)
    effect: dict[str, Any] = Field(default_factory=dict)
    expires_in_days: int | None = Field(default=90, ge=1, le=3650)


class InferenceRuleView(BaseModel):
    id: uuid.UUID
    name: str
    evidence: str
    condition: dict[str, Any]
    effect: dict[str, Any]
    state: str
    dry_run_evaluations: int
    dry_run_hits: int
    dry_run_log: list[dict[str, Any]]
    ratified_at: datetime | None
    expires_at: datetime | None
    created_at: datetime


def _rule_view(rule: Any) -> InferenceRuleView:
    return InferenceRuleView(
        id=rule.id, name=rule.name, evidence=rule.evidence,
        condition=rule.condition or {}, effect=rule.effect or {},
        state=rule.state, dry_run_evaluations=rule.dry_run_evaluations,
        dry_run_hits=rule.dry_run_hits, dry_run_log=list(rule.dry_run_log or []),
        ratified_at=rule.ratified_at, expires_at=rule.expires_at,
        created_at=rule.created_at,
    )


@router.get("/inference-rules", response_model=list[InferenceRuleView])
async def get_inference_rules(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[InferenceRuleView]:
    from app.services.inference_rules import list_rules

    return [_rule_view(rule) for rule in await list_rules(session, current_user.id)]


@router.post("/inference-rules", response_model=InferenceRuleView, status_code=status.HTTP_201_CREATED)
async def create_inference_rule(
    body: InferenceRuleCreate,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> InferenceRuleView:
    """Record an inferred rule proposal. It starts disabled, always."""
    from app.services.inference_rules import propose_rule

    try:
        rule = await propose_rule(
            session, owner_user_id=current_user.id, name=body.name,
            evidence=body.evidence, condition=body.condition, effect=body.effect,
            expires_in_days=body.expires_in_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _rule_view(rule)


async def _rule_transition(
    action: str, rule_id: uuid.UUID, session: AsyncSession, current_user: User
) -> InferenceRuleView:
    from app.services import inference_rules as rules

    fn = {
        "dry-run": rules.start_dry_run,
        "ratify-enable": rules.ratify_enable,
        "disable": rules.disable_rule,
        "reject": rules.reject_rule,
    }[action]
    try:
        rule = await fn(session, owner_user_id=current_user.id, rule_id=rule_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _rule_view(rule)


@router.post("/inference-rules/{rule_id}/dry-run", response_model=InferenceRuleView)
async def dry_run_inference_rule(
    rule_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> InferenceRuleView:
    return await _rule_transition("dry-run", rule_id, session, current_user)


@router.post("/inference-rules/{rule_id}/ratify-enable", response_model=InferenceRuleView)
async def ratify_inference_rule(
    rule_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> InferenceRuleView:
    """Owner ratification: dry_run -> enabled. Not model-callable."""
    return await _rule_transition("ratify-enable", rule_id, session, current_user)


@router.post("/inference-rules/{rule_id}/disable", response_model=InferenceRuleView)
async def disable_inference_rule(
    rule_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> InferenceRuleView:
    return await _rule_transition("disable", rule_id, session, current_user)


@router.post("/inference-rules/{rule_id}/reject", response_model=InferenceRuleView)
async def reject_inference_rule(
    rule_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> InferenceRuleView:
    return await _rule_transition("reject", rule_id, session, current_user)
