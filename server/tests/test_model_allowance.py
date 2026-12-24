"""Provider reservations must preserve accounting and the request limit."""

from unittest.mock import AsyncMock

import pytest
from pydantic_ai.exceptions import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel

from app.services.usage_accounting import AccountedModel

pytestmark = pytest.mark.unit


async def test_provider_offers_smaller_reservation_once_within_budget() -> None:
    model = TestModel()
    refusal = ModelHTTPError(402, "test", {"message": "Requested 8000, but can only afford 2300."})
    model.request = AsyncMock(side_effect=[refusal, ModelResponse(parts=[TextPart("ok")])])
    accounted = AccountedModel(model, "openrouter", request_limit=2)
    config = {"max_tokens": 8000}
    response = await accounted.request([], config, ModelRequestParameters())
    assert response.parts[0].content == "ok"
    assert [r["max_tokens"] for r in accounted.attempts] == [8000, 2300]
    assert accounted.attempts[0]["error_type"] == "ModelHTTPError"
    assert len(accounted.responses) == 1 and config["max_tokens"] == 8000
    with pytest.raises(UsageLimitExceeded):
        await accounted.request([], config, ModelRequestParameters())
    assert model.request.await_count == 2


@pytest.mark.parametrize(("status", "message", "limit"), [
    (402, "No credits", 3), (402, "can only afford 2000.", 1),
    (402, "can only afford 10.", 2), (429, "can only afford 2000.", 3),
])
async def test_provider_errors_cannot_trigger_unbounded_retries(status: int, message: str, limit: int) -> None:
    model = TestModel()
    model.request = AsyncMock(side_effect=ModelHTTPError(status, "test", {"message": message}))
    accounted = AccountedModel(model, "openrouter", request_limit=limit)
    with pytest.raises(ModelHTTPError):
        await accounted.request([], {"max_tokens": 8000}, ModelRequestParameters())
    assert model.request.await_count == 1
