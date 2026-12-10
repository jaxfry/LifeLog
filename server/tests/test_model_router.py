from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import ai
from app.services.model_router import ModelRole, model_router


@pytest.mark.unit
@pytest.mark.parametrize("effort,wire", [("low", "low"), ("medium", "medium"), ("high", "high"),
                                       ("max", "xhigh"), ("minimal", "minimal"), ("none", "none")])
def test_reasoning_effort_reaches_native_adapter(effort: str, wire: str) -> None:
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.models.openrouter import _openrouter_settings_to_openai_settings

    from app.services.model_router import openrouter_reasoning

    transformed = _openrouter_settings_to_openai_settings({
        "extra_body": {"reasoning": {"effort": "high"}},
        "openrouter_reasoning": openrouter_reasoning(effort),
    }, ModelRequestParameters())
    assert transformed["extra_body"]["reasoning"] == {"effort": wire}
    with pytest.raises(ValueError, match="Reasoning effort"):
        openrouter_reasoning("typo-that-must-not-disable-reasoning")


@pytest.mark.unit
def test_openrouter_provider_pin_becomes_routing_extra_body(monkeypatch):
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_API_KEY", "key")
    monkeypatch.setattr(
        "app.services.model_router.settings.OPENROUTER_PROVIDER_ORDER",
        " DeepInfra , together ",
    )
    monkeypatch.setattr(
        "app.services.model_router.settings.OPENROUTER_ALLOW_FALLBACKS", False
    )
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_REASONING_EFFORT", "high")

    deployment = model_router.require(ModelRole.ASSISTANT)[0]

    assert deployment.provider == "openrouter"
    assert deployment.extra_body == {
        "provider": {"order": ["deepinfra", "together"], "allow_fallbacks": False},
        "reasoning": {"effort": "high"},
    }


@pytest.mark.unit
def test_openrouter_without_pin_still_pins_reasoning(monkeypatch):
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_API_KEY", "key")
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_PROVIDER_ORDER", "")
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_REASONING_EFFORT", "high")

    deployment = model_router.require(ModelRole.ASSISTANT)[0]

    assert deployment.provider == "openrouter"
    # Reasoning effort is a generation setting, not provider routing.
    assert deployment.extra_body == {"reasoning": {"effort": "high"}}


@pytest.mark.unit
def test_embedding_roles_never_receive_reasoning(monkeypatch):
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_API_KEY", "key")
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_PROVIDER_ORDER", "")

    deployment = model_router.require(ModelRole.EMBEDDING)[0]

    assert "reasoning" not in (deployment.extra_body or {})


@pytest.mark.asyncio
@pytest.mark.unit
async def test_call_llm_forwards_provider_routing(monkeypatch):
    routing = {"provider": {"order": ["deepinfra"], "allow_fallbacks": False}}
    monkeypatch.setattr(
        ai,
        "_PROVIDERS",
        [
            {
                "model": "openrouter/deepseek/deepseek-v4.1-flash-1017",
                "api_key": "test-key",
                "api_base": "https://openrouter.ai/api/v1",
                "provider_name": "openrouter",
                "extra_body": routing,
            }
        ],
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="grounded answer"))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )
    completion = AsyncMock(return_value=response)
    monkeypatch.setattr(ai.litellm, "acompletion", completion)

    assert await ai.call_llm(None, "system", "user") == "grounded answer"
    assert completion.await_args.kwargs["extra_body"] == routing
