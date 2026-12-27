"""CN egress visibility: legacy packet ledger + summary honesty.

Synthetic only: fake providers, canary content/key that must never
appear in a ledger row or the egress summary.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlmodel import select

from app.models.ownership import AgentAuditEvent
from app.services import ai
from app.services.egress_ledger import egress_summary, is_remote_endpoint

CANARY = "CANARY-NOTE-TEXT-7f3a"
KEY_CANARY = "sk-CANARY-KEY-9b1c"


def _response(content='{"ok": true}'):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        _hidden_params={"response_cost": 0.0},
    )


async def _egress_rows(session, owner_id):
    return list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == owner_id,
            AgentAuditEvent.action == "model_egress",
        ).order_by(AgentAuditEvent.created_at))).scalars())


@pytest.mark.unit
@pytest.mark.parametrize(("api_base", "provider", "remote"), [
    ("https://api.example.com/v1", "openrouter", True),
    (None, "gemini", True),               # unknown endpoint = remote
    (None, "openrouter", True),
    ("http://127.0.0.1:11434/v1", "openrouter", False),
    ("http://localhost:8080", "whatever", False),
    ("http://my-mac.local:1234", "whatever", False),
    (None, "test", False),
    ("https://api.example.com", "fake", False),
])
def test_is_remote_endpoint_fails_toward_remote(api_base, provider, remote):
    assert is_remote_endpoint(api_base, provider) is remote


@pytest.mark.integration
async def test_call_llm_packet_ledgers_before_egress_content_free(
        session, mock_user, monkeypatch):
    monkeypatch.setattr(ai, "_PROVIDERS", [{
        "model": "openai/test-model", "api_key": KEY_CANARY,
        "provider_name": "openrouter",
        "api_base": "https://api.example.com/v1",
    }])
    seen_at_call = {}

    async def fake_completion(**kwargs):
        # The ledger row must already exist when the provider is hit.
        rows = await _egress_rows(session, mock_user.id)
        seen_at_call["rows"] = len(rows)
        seen_at_call["detail"] = dict(rows[0].detail) if rows else {}
        return _response()

    monkeypatch.setattr(ai.litellm, "acompletion", fake_completion)
    result = await ai.call_llm(
        session, "system", CANARY,
        session_context={"owner_user_id": str(mock_user.id),
                         "operation": "note_reading"})
    assert result == '{"ok": true}'
    assert seen_at_call["rows"] == 1
    detail = seen_at_call["detail"]
    assert detail["purpose"] == "legacy_interpretation"
    assert detail["operation"] == "note_reading"
    assert detail["remote"] is True
    assert detail["payload_bytes"] > len(CANARY)
    assert len(detail["packet_hash"]) == 64
    blob = json.dumps(detail)
    assert CANARY not in blob and KEY_CANARY not in blob

    summary = await egress_summary(session, mock_user.id)
    assert summary["remote_calls"] == 1 and summary["local_calls"] == 0
    assert summary["remote_payload_bytes"] == detail["payload_bytes"]
    assert summary["last_remote_egress_at"] is not None
    assert "legacy_interpretation" in summary["coverage"]["packet_ledgered"]
    assert "incremental_interpretation" in \
        summary["coverage"]["packet_ledgered"]
    assert CANARY not in json.dumps(summary)
    assert KEY_CANARY not in json.dumps(summary)


@pytest.mark.integration
async def test_call_llm_fallback_attempts_each_ledger(
        session, mock_user, monkeypatch):
    monkeypatch.setattr(ai, "_PROVIDERS", [
        {"model": "m1", "api_key": KEY_CANARY, "provider_name": "openrouter",
         "api_base": "https://one.example.com"},
        {"model": "m2", "api_key": KEY_CANARY, "provider_name": "gemini",
         "api_base": None},
    ])
    monkeypatch.setattr(ai.litellm, "acompletion", AsyncMock(
        side_effect=[RuntimeError("down"), _response()]))
    await ai.call_llm(
        session, "system", CANARY,
        session_context={"owner_user_id": mock_user.id,
                         "operation": "daily_summary"})
    rows = await _egress_rows(session, mock_user.id)
    assert [r.detail["model"] for r in rows] == ["m1", "m2"]
    assert all(r.detail["remote"] for r in rows)


@pytest.mark.integration
async def test_call_llm_local_endpoint_is_not_remote(
        session, mock_user, monkeypatch):
    monkeypatch.setattr(ai, "_PROVIDERS", [{
        "model": "local-model", "api_key": "x", "provider_name": "ollama",
        "api_base": "http://127.0.0.1:11434/v1",
    }])
    monkeypatch.setattr(ai.litellm, "acompletion",
                        AsyncMock(return_value=_response()))
    await ai.call_llm(
        session, "system", CANARY,
        session_context={"owner_user_id": mock_user.id,
                         "operation": "timeline_generation"})
    summary = await egress_summary(session, mock_user.id)
    assert summary["remote_calls"] == 0 and summary["local_calls"] == 1
    assert summary["remote_payload_bytes"] == 0
    assert summary["last_remote_egress_at"] is None


@pytest.mark.integration
async def test_embedding_and_transcription_packet_ledger(
        session, mock_user, monkeypatch, tmp_path):
    from app.services.model_router import ModelDeployment, ModelRole

    deployment = ModelDeployment(
        role=ModelRole.EMBEDDING, provider="openrouter",
        model="openrouter/embed-1", api_key=KEY_CANARY,
        api_base="https://api.example.com/v1", embedding_dimensions=3)
    monkeypatch.setattr(
        ai.model_router, "require", lambda role: [deployment])

    class FakeEmbeddings:
        async def create(self, *, model, input):
            assert CANARY in input[0]  # content goes to provider only
            return SimpleNamespace(
                data=[SimpleNamespace(index=0, embedding=[0.1, 0.2, 0.3])],
                usage=SimpleNamespace(prompt_tokens=4))

    monkeypatch.setattr(ai, "AsyncOpenAI", lambda **kw: SimpleNamespace(
        embeddings=FakeEmbeddings()))
    vectors = await ai.embeddings_with_fallback(
        [CANARY], db_session=session, owner_user_id=mock_user.id)
    assert vectors == [[0.1, 0.2, 0.3]]

    # EH: remote audio needs every sensitive category consented
    # (unscreenable media); grant all so this ledger test exercises
    # the consented remote path.
    from app.services.amendments import (
        SENSITIVE_CATEGORIES,
        set_sensitive_consent,
    )
    await set_sensitive_consent(
        session, mock_user.id, {c: True for c in SENSITIVE_CATEGORIES})
    await session.commit()
    audio = tmp_path / "note.wav"
    audio.write_bytes(CANARY.encode() * 10)
    monkeypatch.setattr(ai, "_PROVIDERS", [{
        "model": "whisper-1", "api_key": KEY_CANARY,
        "provider_name": "openai", "api_base": "https://api.example.com",
    }])
    monkeypatch.setattr(ai.litellm, "atranscription", AsyncMock(
        return_value=SimpleNamespace(text="hello", usage={})))
    text = await ai.transcribe_audio(
        str(audio), db_session=session, owner_user_id=mock_user.id)
    assert text == "hello"

    rows = await _egress_rows(session, mock_user.id)
    purposes = [r.detail["purpose"] for r in rows]
    assert purposes == ["legacy_embedding", "legacy_transcription"]
    assert rows[0].detail["document_count"] == 1
    assert rows[1].detail["payload_bytes"] == len(CANARY) * 10
    blob = json.dumps([r.detail for r in rows])
    assert CANARY not in blob and KEY_CANARY not in blob


@pytest.mark.integration
async def test_accounted_model_packet_ledgers_agent_requests(
        session, mock_user):
    from pydantic_ai.messages import ModelRequest, UserPromptPart
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.models.test import TestModel

    from app.services.usage_accounting import AccountedModel

    accounted = AccountedModel(
        TestModel(), "openrouter", egress_session=session,
        egress_owner_user_id=mock_user.id,
        egress_purpose="incremental_interpretation",
        egress_model="test-model")
    await accounted.request(
        [ModelRequest(parts=[UserPromptPart(content=CANARY)])],
        None, ModelRequestParameters())
    rows = await _egress_rows(session, mock_user.id)
    assert len(rows) == 1
    detail = rows[0].detail
    assert detail["purpose"] == "incremental_interpretation"
    assert detail["remote"] is True  # openrouter, no local proof
    assert detail["message_count"] == 1
    assert CANARY not in json.dumps(detail)


@pytest.mark.integration
async def test_egress_endpoint_coverage_and_no_leak(
        async_client, session, mock_user, monkeypatch):
    monkeypatch.setattr(ai, "_PROVIDERS", [{
        "model": "m", "api_key": KEY_CANARY, "provider_name": "openrouter",
        "api_base": "https://api.example.com",
    }])
    monkeypatch.setattr(ai.litellm, "acompletion",
                        AsyncMock(return_value=_response()))
    await ai.call_llm(
        session, "system", CANARY,
        session_context={"owner_user_id": mock_user.id,
                         "operation": "note_reading"})
    await session.commit()
    resp = await async_client.get("/api/v1/account/egress")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["by_purpose"] == {"legacy_interpretation": 1}
    assert "legacy_embedding" in body["coverage"]["packet_ledgered"]
    assert "no owner" in body["coverage"]["usage_accounted_only"]
    assert CANARY not in resp.text and KEY_CANARY not in resp.text
