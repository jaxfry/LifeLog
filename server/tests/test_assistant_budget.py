"""Bounded assistant runs must return useful, honest output at their budget boundary."""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from app.models.auth import User
from app.services import intelligence


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    mock_user: User,
    model_function: Callable[..., Awaitable[ModelResponse]],
) -> tuple[intelligence.IntelligenceResult, MagicMock]:
    monkeypatch.setattr(intelligence, "_configured_model", lambda: (FunctionModel(model_function), "test", "test"))
    monkeypatch.setattr(intelligence, "_assistant_model_settings", lambda: {})
    monkeypatch.setattr(intelligence, "ensure_ai_budget", AsyncMock())
    monkeypatch.setattr("app.core.lifecycle_lock.lock_memory", AsyncMock())
    session = MagicMock()
    session.flush = AsyncMock()
    result = await intelligence.run_interactive_assistant(
        session=session,
        user_id=mock_user.id,
        area_id=None,
        scope_name="Whole life",
        timezone="UTC",
        history=[],
        message="What do I need to do for school?",
    )
    return result, session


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
    assert session.add.call_count == calls  # One usage row per model request.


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
    session.add.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_current_work_query_uses_relevant_tools_without_hiding_complex_queries(
    monkeypatch: pytest.MonkeyPatch, mock_user: User
) -> None:
    seen = []

    async def model_function(messages: list[Any], info: AgentInfo) -> ModelResponse:
        seen.append({tool.name for tool in info.function_tools})
        return ModelResponse(parts=[TextPart("I need more evidence to answer.")])

    await _run(monkeypatch, mock_user, model_function)
    assert seen[0] <= {
        "inspect_current_work",
        "search_lifelog",
        "inspect_exact_evidence",
        "inspect_declared_context",
        "inspect_commitment_work",
        "inspect_schoolwork",
        "inspect_situation",
        "investigate_information_gap",
    }
    assert {"inspect_current_work", "search_lifelog"} <= seen[0]
    from app.services.query_planning import plan_query

    assert (
        "current_work"
        not in plan_query("What do I need to do, and how has my sleep changed over time?").retrieval_steps
    )
    assert "current_work" not in plan_query("Why do my assignment deadlines conflict?").retrieval_steps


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
def test_domain_packs_are_only_offered_for_their_own_questions() -> None:
    from pydantic_ai.tools import ToolDefinition

    intelligence.register_domain_pack("garden", lambda prompt, steps: "garden" in prompt)
    tools = [
        ToolDefinition(name="search_lifelog"),
        ToolDefinition(name="plant_today", metadata={"domain": "garden"}),
    ]
    active = intelligence._active_domains("tend the garden", {"hybrid_recall"})
    assert [tool.name for tool in intelligence._filter_domain_tools(tools, active)] == [
        "search_lifelog",
        "plant_today",
    ]
    idle = intelligence._active_domains("write a note", {"hybrid_recall"})
    assert [tool.name for tool in intelligence._filter_domain_tools(tools, idle)] == ["search_lifelog"]


@pytest.mark.unit
def test_school_pack_stays_hidden_for_a_source_lookup() -> None:
    from app.services.school_intelligence import relevant

    assert not relevant(
        "Check the authorized source for the missing date that the worksheets depend on.",
        {"hybrid_recall", "claim_and_source_history"},
    )
    assert relevant("What do I need to do for school?", {"hybrid_recall", "current_work"})
    assert relevant("Show me my courses", {"hybrid_recall"})
    assert not relevant("What do I still need to do for Cedar?", {"current_work", "commitment_state"})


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
    assert session.add.call_count == calls


@pytest.mark.unit
def test_native_openrouter_assistant_receives_reasoning_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intelligence.settings, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(intelligence.settings, "ASSISTANT_REASONING_EFFORT", "low")
    assert intelligence._assistant_model_settings()["openrouter_reasoning"] == {"effort": "low"}
