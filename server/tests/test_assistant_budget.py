"""Bounded assistant runs must return useful, honest output at their budget boundary."""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.ownership import AgentAuditEvent
from app.services import intelligence


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    mock_user: User,
    model_function: Callable[..., Awaitable[ModelResponse]],
    message: str = "What do I need to do for school?",
) -> tuple[intelligence.IntelligenceResult, MagicMock]:
    monkeypatch.setattr(intelligence, "_configured_model", lambda: (FunctionModel(model_function), "test", "test"))
    monkeypatch.setattr(intelligence, "_assistant_model_settings", lambda: {})
    monkeypatch.setattr(intelligence, "ensure_ai_budget", AsyncMock())
    monkeypatch.setattr("app.core.lifecycle_lock.lock_memory", AsyncMock())
    session = MagicMock()
    session.flush = AsyncMock()
    # Chat checks suppressed topics before the model (c2); no suppressions.
    session.execute = AsyncMock(return_value=MagicMock(scalars=lambda: []))
    result = await intelligence.run_interactive_assistant(
        session=session,
        user_id=mock_user.id,
        area_id=None,
        scope_name="Whole life",
        timezone="UTC",
        history=[],
        message=message,
    )
    return result, session


def _added(session: MagicMock, kind: type) -> list:
    return [c.args[0] for c in session.add.call_args_list
            if isinstance(c.args[0], kind)]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_budget_hides_tools_and_allows_a_cited_final_answer(
    monkeypatch: pytest.MonkeyPatch, mock_user: User
) -> None:
    calls = 0

    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        if info.function_tools:
            return ModelResponse(parts=[ToolCallPart("search_lifelog", {"query": "scholarship"})])
        return ModelResponse(parts=[TextPart("The scholarship profile needs writing and submission [S1].")])

    execute = AsyncMock(
        return_value={
            "hits": [
                {
                    "source_type": "capture",
                    "source_id": "note",
                    "content": "I need to write and submit the scholarship profile.",
                }
            ]
        }
    )
    monkeypatch.setattr(intelligence, "execute_tool", execute)
    monkeypatch.setattr(intelligence.settings, "ASSISTANT_MAX_TOOL_CALLS", 2)
    result, session = await _run(monkeypatch, mock_user, model_function)
    assert execute.await_count == 2
    assert calls == 3
    assert result.response.endswith("[S1].")
    assert result.incomplete is False
    assert result.usage["tool_calls"] == 2
    # One usage row + one CN egress-ledger row per model request.
    assert len(_added(session, AIUsage)) == calls
    assert len(_added(session, AgentAuditEvent)) == calls


@pytest.mark.asyncio
@pytest.mark.unit
async def test_oversized_batch_returns_only_already_retrieved_evidence(
    monkeypatch: pytest.MonkeyPatch, mock_user: User
) -> None:
    calls = 0

    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        count = 1 if calls == 1 else 8
        return ModelResponse(
            parts=[
                ToolCallPart("search_lifelog", {"query": f"school {index}"}, tool_call_id=f"{calls}-{index}")
                for index in range(count)
            ]
        )

    execute = AsyncMock(
        return_value={
            "hits": [
                {
                    "source_type": "capture",
                    "source_id": "allowed-note",
                    "content": "I need to write and submit the scholarship profile.",
                }
            ]
        }
    )
    monkeypatch.setattr(intelligence, "execute_tool", execute)
    monkeypatch.setattr(intelligence.settings, "ASSISTANT_MAX_TOOL_CALLS", 8)
    result, session = await _run(monkeypatch, mock_user, model_function)
    assert execute.await_count == 1  # The over-budget batch must never execute.
    assert result.incomplete is True
    assert result.limitation == "usage_limit"
    assert "scholarship profile" in result.response
    assert "[S1]" in result.response
    assert "partial" in result.response.lower()
    assert result.usage["requests"] == 2
    assert result.usage["tool_calls"] == 1
    assert session.add.call_args.args[0].input_tokens > 0


@pytest.mark.asyncio
@pytest.mark.unit
async def test_initial_oversized_batch_does_not_invent_an_answer(
    monkeypatch: pytest.MonkeyPatch, mock_user: User
) -> None:
    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[ToolCallPart("search_lifelog", {"query": "school"}, tool_call_id=str(index)) for index in range(10)]
        )

    execute = AsyncMock()
    monkeypatch.setattr(intelligence, "execute_tool", execute)
    monkeypatch.setattr(intelligence.settings, "ASSISTANT_MAX_TOOL_CALLS", 8)
    result, _ = await _run(monkeypatch, mock_user, model_function)
    execute.assert_not_called()
    assert result.incomplete is True
    assert result.citations == []
    assert "before retrieving evidence" in result.response
    assert "scholarship" not in result.response


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("budget", ["requests", "tokens"])
async def test_other_usage_limits_also_return_honest_partial_results(
    monkeypatch: pytest.MonkeyPatch, mock_user: User, budget: str
) -> None:
    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart("search_lifelog", {"query": "school"})])

    execute = AsyncMock(
        return_value={
            "hits": [
                {
                    "source_type": "capture",
                    "source_id": "note",
                    "content": "The lab continues on Monday.",
                }
            ]
        }
    )
    monkeypatch.setattr(intelligence, "execute_tool", execute)
    setting = "ASSISTANT_MAX_REQUESTS" if budget == "requests" else "ASSISTANT_MAX_TOTAL_TOKENS"
    monkeypatch.setattr(intelligence.settings, setting, 1)
    result, session = await _run(monkeypatch, mock_user, model_function)
    assert result.incomplete is True
    assert result.limitation == "usage_limit"
    assert result.usage["requests"] == 1
    assert execute.await_count == (1 if budget == "requests" else 0)
    # One usage row + one CN egress-ledger row for the single request.
    assert len(_added(session, AIUsage)) == 1
    assert len(_added(session, AgentAuditEvent)) == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_current_work_query_uses_relevant_tools_without_hiding_complex_queries(
    monkeypatch: pytest.MonkeyPatch, mock_user: User
) -> None:
    seen = []

    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        seen.append({tool.name for tool in info.function_tools})
        return ModelResponse(parts=[TextPart("I need more evidence to answer.")])

    for message in ("What do I need to do for school?", "前の学期と比較して、今週は何をすればいい",
                    "Lo de ayer, ¿cómo cambia mis planes?"):
        await _run(monkeypatch, mock_user, model_function, message)
    assert seen[0] == seen[1] == seen[2]
    assert {"inspect_current_work", "search_lifelog", "compare_recorded_periods",
            "plan_memory_query", "inspect_entity_graph"} <= seen[0]
    assert "inspect_schoolwork" not in seen[0]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_token_budget_reserves_room_for_a_cited_final_answer(
    monkeypatch: pytest.MonkeyPatch, mock_user: User
) -> None:
    """A provider that ignores sequential-tool hints must not spend the answer."""
    exposure: list[int] = []

    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        exposure.append(len(info.function_tools))
        if info.function_tools:
            return ModelResponse(
                parts=[ToolCallPart("search_lifelog", {"query": "scholarship"})],
                usage=RequestUsage(input_tokens=6_000, output_tokens=500),
            )
        return ModelResponse(parts=[TextPart("The scholarship profile needs writing and submission [S1].")])

    execute = AsyncMock(
        return_value={
            "hits": [
                {
                    "source_type": "capture",
                    "source_id": "note",
                    "content": "I need to write and submit the scholarship profile.",
                }
            ]
        }
    )
    monkeypatch.setattr(intelligence, "execute_tool", execute)
    monkeypatch.setattr(intelligence.settings, "ASSISTANT_MAX_TOTAL_TOKENS", 32_000)
    result, _ = await _run(monkeypatch, mock_user, model_function)
    assert result.incomplete is False
    assert result.response.endswith("[S1].")
    assert exposure[0] > 0 and exposure[1] > 0  # retrieval is offered first
    assert exposure[-1] == 0  # then tools retire to fund the cited answer
    assert result.usage["tool_calls"] == 2


@pytest.mark.unit
async def test_tool_catalog_is_selected_by_the_model_and_limited_to_enabled_tools(
    monkeypatch: pytest.MonkeyPatch, mock_user: User,
) -> None:
    from pydantic_ai.tools import ToolDefinition

    monkeypatch.setattr(intelligence.settings, "SCHOOL_ENABLED", True)
    seen = []

    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        seen.append({tool.name for tool in info.function_tools})
        if len(seen) == 1:
            plan = next(tool for tool in info.function_tools if tool.name == "plan_memory_query")
            assert "school" in plan.description
            return ModelResponse(parts=[ToolCallPart("plan_memory_query", {
                "intents": ["commitment_or_planning", "temporal_reconstruction"],
                "domains": ["school", "disabled"],
            })])
        return ModelResponse(parts=[TextPart("I need more evidence to answer.")])

    await _run(monkeypatch, mock_user, model_function, "¿Qué me falta para el semestre?")
    assert "inspect_schoolwork" not in seen[0] and "inspect_schoolwork" in seen[1]
    assert "inspect_current_work" in seen[1]
    deps = intelligence.IntelligenceDeps(MagicMock(), mock_user.id, None, "Whole life", "UTC", [])
    tools = [ToolDefinition(name="search_lifelog"), ToolDefinition(name="plant_today", metadata={"domain": "garden"})]
    assert [tool.name for tool in intelligence._offer_tools(deps, tools)] == ["search_lifelog"]


@pytest.mark.unit
def test_partial_claim_excerpts_do_not_expose_projection_json() -> None:
    ledger = intelligence.EvidenceLedger()
    ledger.add_source(
        {
            "source_type": "memory_claim",
            "source_id": "claim",
            "content": 'reading.deadline {"statement":"The scholarship profile is due on the 26th."} asserted positive',
        }
    )
    text = intelligence._budget_limited_response(ledger)
    assert "The scholarship profile is due on the 26th." in text
    assert "[S1]" in text
    assert "reading.deadline" not in text
    assert "asserted positive" not in text


@pytest.mark.unit
async def test_invalid_model_answer_returns_only_retrieved_evidence(
    monkeypatch: pytest.MonkeyPatch, mock_user: User,
) -> None:
    calls = 0

    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[ToolCallPart("search_lifelog", {"query": "Cedar"})])
        return ModelResponse(parts=[TextPart("Your project is finished [S99].")])

    monkeypatch.setattr(intelligence, "execute_tool", AsyncMock(return_value={"hits": [{
        "source_type": "capture", "source_id": "note", "content": "I need to finish the Cedar parser.",
    }]}))
    result, session = await _run(monkeypatch, mock_user, model_function)
    assert result.incomplete is True
    assert result.limitation == "output_validation"
    assert "I need to finish the Cedar parser." in result.response
    assert "[S1]" in result.response
    assert "S99" not in result.response
    assert "project is finished" not in result.response
    assert len(_added(session, AIUsage)) == calls
    assert len(_added(session, AgentAuditEvent)) == calls


@pytest.mark.unit
def test_native_openrouter_assistant_receives_reasoning_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intelligence.settings, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(intelligence.settings, "ASSISTANT_REASONING_EFFORT", "low")
    assert intelligence._assistant_model_settings()["openrouter_reasoning"] == {"effort": "low"}
