"""Request-level usage and transaction-independent retry accounting snapshots.

Snapshots contain accounting metadata only, never evidence or model messages.
Workers restore them after rollback so charged successful requests are not lost
when validation or a later database write fails.
"""

import copy
import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic_ai.exceptions import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from sqlalchemy import func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.services.cost_controls import (
    Purpose,
    Surface,
    default_surface,
    purpose_for_operation,
    shadow_cost_usd,
    tier_for_provider,
    to_micro,
)

_snapshots: ContextVar[list[dict[str, Any]] | None] = ContextVar("ai_usage_snapshots", default=None)


class AccountedModel(WrapperModel):
    """Use the framework's model adapter for latency and provider-billed cost.

    OpenRouter's native adapter preserves cost metadata. Feeding it into usage
    also lets Pydantic AI enforce its existing cost limits for uncatalogued models.
    """

    def __init__(self, model: Model, provider: str, *, request_limit: int | None = None,
                 egress_session: AsyncSession | None = None,
                 egress_owner_user_id: uuid.UUID | None = None,
                 egress_purpose: str | None = None,
                 egress_model: str | None = None,
                 egress_targets: list[tuple[str, uuid.UUID]] | None = None) -> None:
        super().__init__(model)
        self.accounting_provider = provider
        self.request_limit = request_limit
        # CN packet ledger context. All three or none: a caller that
        # cannot name its owner/purpose gets no ledger row, and the
        # egress coverage statement says so instead of hiding it.
        self.egress_session = egress_session
        self.egress_owner_user_id = egress_owner_user_id
        self.egress_purpose = egress_purpose
        self.egress_model = egress_model
        # DY: one batched call carrying several captures ledgers one
        # row per capture (shared packet hash, batch_size set), the
        # DV extraction contract. Empty = the single packet row.
        self.egress_targets = list(egress_targets or [])
        self.output_limit: int | None = None
        self.request_latencies: list[int] = []
        self.responses: list[ModelResponse] = []
        self.attempts: list[dict[str, Any]] = []

    async def request(
        self, messages: list[ModelMessage], model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        if self.request_limit is not None and len(self.attempts) >= self.request_limit:
            raise UsageLimitExceeded("Model request budget exhausted")
        maximum = (model_settings or {}).get("max_tokens")
        if maximum and self.output_limit:
            model_settings = {**model_settings, "max_tokens": min(maximum, self.output_limit)}
        try:
            return await self._attempt(messages, model_settings, model_request_parameters)
        except ModelHTTPError as exc:
            # OpenRouter can refuse the requested output reservation before
            # inference. Retry once only for its explicit lower token offer.
            if (self.accounting_provider != "openrouter" or exc.status_code != 402
                    or not maximum or self.output_limit or self.request_limit is None
                    or len(self.attempts) >= self.request_limit or not isinstance(exc.body, dict)):
                raise
            offer = re.search(r"can only afford (\d{1,6})(?: tokens)?(?:\.|$)", str(exc.body.get("message", "")))
            if not offer or not 1024 <= int(offer[1]) < maximum:
                raise
            self.output_limit = int(offer[1])
            return await self._attempt(messages, {**model_settings, "max_tokens": self.output_limit},
                                       model_request_parameters)

    async def _attempt(
        self, messages: list[ModelMessage], model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        started = time.monotonic()
        # latency_ms starts at 0: the DL screen / ledger write below
        # can raise before the provider try/finally, and callers'
        # accounting must never KeyError-mask that refusal (EG).
        attempt: dict[str, Any] = {"response": None, "error_type": None,
                                   "latency_ms": 0,
                                   "max_tokens": (model_settings or {}).get("max_tokens"),
                                   "started_at": datetime.now(UTC).replace(tzinfo=None)}
        self.attempts.append(attempt)
        # DL choke-point screen (all attempts, ledger context or
        # not): detected sensitive text goes remote only under
        # per-category consent; absent owner/consent = blocked.
        # System-prompt parts are not screened (generic category
        # naming); user/tool-return content is.
        from app.services.egress_ledger import (
            SensitiveEgressBlocked,
            media_blocked_categories,
            media_egress_reason,
            media_withheld_reason,
            record_model_withheld,
            sensitive_egress_decision,
        )
        from app.services.egress_ledger import (
            is_remote_endpoint as _is_remote,
        )

        def _texts(value: Any) -> list[str]:
            dump = getattr(value, "model_dump", None)
            data = dump(mode="json") if callable(dump) else value
            out: list[str] = []
            if isinstance(data, dict):
                if data.get("part_kind") == "system-prompt":
                    return out
                for key, item in data.items():
                    if key == "content" and isinstance(item, str):
                        out.append(item)
                    else:
                        out.extend(_texts(item))
            elif isinstance(data, (list, tuple)):
                for item in data:
                    out.extend(_texts(item))
            return out

        remote = _is_remote(None, self.accounting_provider)

        def _media_kind(value: Any) -> str | None:
            # EH: binary/image/audio/document parts (pydantic-ai
            # BinaryContent / ImageUrl / AudioUrl / DocumentUrl
            # dumps) are unscreenable media, however spelled.
            dump = getattr(value, "model_dump", None)
            data = dump(mode="json") if callable(dump) else value
            if isinstance(data, dict):
                if data.get("part_kind") == "system-prompt":
                    return None
                kind = str(data.get("part_kind") or data.get("type")
                           or "").casefold()
                media_type = str(data.get("media_type") or "")
                if ("audio" in kind or media_type.startswith("audio/")):
                    return "audio"
                if ("image" in kind or media_type.startswith("image/")):
                    return "image"
                if kind in {"binary", "document", "video", "file"} \
                        or media_type:
                    return "file"
                for item in data.values():
                    found = _media_kind(item)
                    if found:
                        return found
            elif isinstance(data, (list, tuple)):
                for item in data:
                    found = _media_kind(item)
                    if found:
                        return found
            elif isinstance(data, str) and data.casefold().startswith(
                    ("data:image/", "data:audio/", "data:video/",
                     "data:application/pdf")):
                return "file"
            return None

        media_kind = next(
            (k for m in messages if (k := _media_kind(m))), None)
        consent = None
        # Consent only gates remote egress; a local/test provider
        # must not pay (or break on) the consent lookup (EG: the
        # lookup ran unconditionally and broke mock-session unit
        # seams for local models).
        if remote and self.egress_session is not None \
                and self.egress_owner_user_id is not None:
            from app.services.amendments import sensitive_consent

            consent = await sensitive_consent(
                self.egress_session, self.egress_owner_user_id)
        detected, blocked = sensitive_egress_decision(
            [t for m in messages for t in _texts(m)], consent)
        media_blocked = (media_blocked_categories(consent)
                         if media_kind and remote else ())
        remote_blocked = tuple(
            dict.fromkeys((*blocked, *media_blocked)))
        if remote and remote_blocked:
            await record_model_withheld(
                self.egress_session, self.egress_owner_user_id,
                purpose=self.egress_purpose or "accounted_model",
                provider=self.accounting_provider,
                model=self.egress_model, remote=True,
                sensitive_categories=remote_blocked,
                fallback="local_or_none",
                operation=self.egress_purpose,
                screening=("unscreenable_media_blocked"
                           if media_kind and media_blocked
                           else "consent_checked"),
                media_kind=media_kind if media_blocked else None,
                reason=(media_withheld_reason(media_kind, media_blocked)
                        if media_kind and media_blocked else None))
            raise SensitiveEgressBlocked(remote_blocked)
        if self.egress_purpose is not None:
            # CN packet ledger BEFORE the provider attempt (the 402
            # retry re-enters here and ledger its own row: it egresses
            # too). Hash/counts only -- messages are serialized solely
            # to hash them, never stored. Outside the try below: if
            # the ledger write fails, nothing leaves.
            import json

            from app.services.egress_ledger import record_model_egress

            def _dump(value: Any) -> Any:
                dump = getattr(value, "model_dump", None)
                return dump(mode="json") if callable(dump) else str(value)

            payload = json.dumps(
                {"messages": [_dump(m) for m in messages],
                 "parameters": _dump(model_request_parameters)},
                sort_keys=True, default=str).encode()
            targets: list[tuple[str, uuid.UUID] | None] = (
                list(self.egress_targets) if self.egress_targets else [None])
            for target in targets:
                await record_model_egress(
                    self.egress_session, self.egress_owner_user_id,
                    purpose=self.egress_purpose,
                    provider=self.accounting_provider,
                    model=self.egress_model,
                    # No base URL reaches this wrapper; known test/fake
                    # providers are local, everything else counts remote.
                    remote=remote,
                    payload=payload,
                    evidence_items=1 if target else len(messages),
                    message_count=len(messages),
                    operation=self.egress_purpose,
                    sensitive_screening=(
                        "media_all_consent" if media_kind and remote
                        else "unscreenable_media_local" if media_kind
                        else "consent_checked"),
                    sensitive_categories=detected,
                    media_kind=media_kind,
                    egress_reason=(media_egress_reason(
                                       media_kind, remote=remote)
                                   if media_kind else None),
                    batch_size=len(targets) if target else None,
                    target_type=target[0] if target else None,
                    target_id=target[1] if target else None)
        try:
            response = await self.wrapped.request(messages, model_settings, model_request_parameters)
            cost, known, _pricing = response_price(response, self.accounting_provider)
            if known:
                response.usage.cost = Decimal(str(cost))
            self.responses.append(response)
            attempt["response"] = response
            return response
        except BaseException as exc:
            attempt["error_type"] = type(exc).__name__
            raise
        finally:
            attempt["latency_ms"] = int((time.monotonic() - started) * 1000)
            self.request_latencies.append(int((time.monotonic() - started) * 1000))


@contextmanager
def capture_usage() -> Iterator[list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    token = _snapshots.set(records)
    try:
        yield records
    finally:
        _snapshots.reset(token)


def enrich_usage(usage: AIUsage) -> AIUsage:
    """Fill purpose/tier/surface/shadow/micro fields (cost/latency s8.2).

    Shadow pricing applies to every record, free and unknown-cost included,
    so caps enforcing on max(charged, shadow) never see a silent $0.
    """
    purpose = Purpose(usage.purpose) if usage.purpose in {p.value for p in Purpose} \
        else purpose_for_operation(usage.operation)
    usage.purpose = purpose.value
    usage.tier = usage.tier or tier_for_provider(usage.provider, purpose)
    if usage.surface not in {s.value for s in Surface}:
        usage.surface = default_surface(purpose).value
    if not usage.shadow_cost:
        duration = (usage.data or {}).get("duration_seconds")
        usage.shadow_cost = shadow_cost_usd(
            usage.input_tokens, usage.output_tokens, tier=usage.tier,
            purpose=purpose,
            duration_seconds=float(duration) if isinstance(duration, (int, float)) else None,
        )
    usage.cost_micro_usd = to_micro(usage.cost or 0.0)
    usage.shadow_cost_micro_usd = to_micro(usage.shadow_cost or 0.0)
    return usage


async def record_usage(session: AsyncSession, usage: AIUsage) -> None:
    enrich_usage(usage)
    snapshots = _snapshots.get()
    if snapshots is not None:
        snapshots.append(copy.deepcopy(usage.model_dump()))
    session.add(usage)
    await session.flush()


async def restore_usage(session: AsyncSession, records: list[dict[str, Any]]) -> None:
    for record in records:
        if await session.get(AIUsage, record["id"]) is None:
            session.add(AIUsage(**record))
    await session.flush()


def response_price(response: Any, provider: str) -> tuple[float, bool, str]:
    """Provider usage is measured; catalogue prices are explicitly estimates."""
    reported = (getattr(response, "provider_details", None) or {}).get("cost")
    if isinstance(reported, (int, float)) and reported >= 0:
        return float(reported), True, "provider_reported"
    if provider in {"hackclub", "opencode_zen"}:
        return 0.0, True, "configured_access"
    if provider == "test":
        return 0.0, True, "simulated"
    try:
        return float(response.cost().total_price), True, "catalogue_estimate"
    except Exception:
        return 0.0, False, "unknown"


async def monthly_usage(session: AsyncSession, owner: uuid.UUID) -> dict[str, Any]:
    """Monthly meter. Warning/ceiling use effective (max charged/shadow) CAD
    so unknown-cost and free-tier records cannot hide from the ceiling."""
    from app.services.cost_controls import meter

    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    spent, requests = (await session.execute(select(
        func.coalesce(func.sum(AIUsage.cost), 0.0), func.count(AIUsage.id),
    ).where(AIUsage.owner_user_id == owner, AIUsage.created_at >= start))).one()
    unknown = await session.scalar(select(func.count(AIUsage.id)).where(
        AIUsage.owner_user_id == owner, AIUsage.created_at >= start,
        or_(AIUsage.data["cost_known"].as_boolean() == False,
            AIUsage.data["cost_known"].as_boolean().is_(None)),
    ))
    detail = await meter(session, owner)
    cad = float(spent) * settings.AI_USD_TO_CAD
    return {
        "period_start": start.isoformat(), "estimated_usd": float(spent), "estimated_cad": cad,
        "shadow_usd": detail["shadow_usd"], "effective_usd": detail["effective_usd"],
        "effective_cad": detail["effective_cad"], "reserved_usd": detail["reserved_usd"],
        "by_purpose": detail["by_purpose"], "caps": detail["caps"],
        "degradation": detail["degradation"],
        "usd_to_cad": settings.AI_USD_TO_CAD, "exchange_rate_source": "operator_configuration",
        "usage_records": requests, "unknown_cost_records": unknown,
        "warning": detail["warning"],
        "optional_ceiling_reached": detail["optional_ceiling_reached"],
    }
