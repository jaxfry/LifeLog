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

_snapshots: ContextVar[list[dict[str, Any]] | None] = ContextVar("ai_usage_snapshots", default=None)


class AccountedModel(WrapperModel):
    """Use the framework's model adapter for latency and provider-billed cost.

    OpenRouter's native adapter preserves cost metadata. Feeding it into usage
    also lets Pydantic AI enforce its existing cost limits for uncatalogued models.
    """

    def __init__(self, model: Model, provider: str, *, request_limit: int | None = None) -> None:
        super().__init__(model)
        self.accounting_provider = provider
        self.request_limit = request_limit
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
        attempt: dict[str, Any] = {"response": None, "error_type": None,
                                   "max_tokens": (model_settings or {}).get("max_tokens"),
                                   "started_at": datetime.now(UTC).replace(tzinfo=None)}
        self.attempts.append(attempt)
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


async def record_usage(session: AsyncSession, usage: AIUsage) -> None:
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
    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    spent, requests = (await session.execute(select(
        func.coalesce(func.sum(AIUsage.cost), 0.0), func.count(AIUsage.id),
    ).where(AIUsage.owner_user_id == owner, AIUsage.created_at >= start))).one()
    unknown = await session.scalar(select(func.count(AIUsage.id)).where(
        AIUsage.owner_user_id == owner, AIUsage.created_at >= start,
        or_(AIUsage.data["cost_known"].as_boolean() == False,
            AIUsage.data["cost_known"].as_boolean().is_(None)),
    ))
    cad = float(spent) * settings.AI_USD_TO_CAD
    return {
        "period_start": start.isoformat(), "estimated_usd": float(spent), "estimated_cad": cad,
        "usd_to_cad": settings.AI_USD_TO_CAD, "exchange_rate_source": "operator_configuration",
        "usage_records": requests, "unknown_cost_records": unknown,
        "warning": cad >= settings.AI_MONTHLY_WARNING_CAD,
        "optional_ceiling_reached": settings.AI_MONTHLY_OPTIONAL_CEILING_CAD is not None
        and cad >= settings.AI_MONTHLY_OPTIONAL_CEILING_CAD,
    }
