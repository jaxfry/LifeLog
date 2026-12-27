import json
import logging
import os
import stat
import sys
from datetime import date, datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import polars as pl
import pytest

from central_server.processing_service.logic.llm_processing import (
    LLMProcessor,
    LLMResponseCache,
)
from central_server.processing_service.logic.llm_providers import (
    GeminiProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    create_llm_provider,
)
from central_server.processing_service.logic.settings import Settings
from central_server.processing_service.logic.timeline import TimelineProcessorService
from central_server.processing_service.models import ProcessingEventData, TimelineEntry


SAMPLE_TIMELINE_JSON = json.dumps(
    [
        {
            "start": "2026-01-15T09:00:00Z",
            "end": "2026-01-15T09:45:00Z",
            "activity": "Implementing privacy filter",
            "project": "LifeLog",
            "notes": "Wrote privacy policy evaluation and unit tests.",
        }
    ]
)


def _sample_events_df() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "time_display": ["09:00:00", "09:15:00"],
            "duration_s": [900, 1800],
            "app": ["VSCode", "VSCode"],
            "title": ["privacy.py", "test_privacy.py"],
            "url": ["", ""],
        }
    )


@pytest.mark.asyncio
async def test_ollama_provider_end_to_end_without_gemini_key(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("ENRICHMENT_MODEL_NAME", "llama3.2")
    monkeypatch.setenv("ENABLE_LLM_CACHE", "false")
    monkeypatch.setenv("LLM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    settings = Settings()
    assert settings.LLM_PROVIDER == "ollama"
    assert settings.ENABLE_LLM_CACHE is False

    mock_http_response = MagicMock()
    mock_http_response.status_code = 200
    mock_http_response.raise_for_status.return_value = None
    mock_http_response.json.return_value = {"message": {"content": SAMPLE_TIMELINE_JSON}}

    with patch("central_server.processing_service.logic.llm_providers.requests.post", return_value=mock_http_response) as mock_post:
        processor = LLMProcessor(settings)
        entries = await processor.process_chunk_with_llm(
            _sample_events_df(), date(2026, 1, 15), ["LifeLog"]
        )

    assert len(entries) == 1
    assert isinstance(entries[0], TimelineEntry)
    assert entries[0].activity == "Implementing privacy filter"
    assert entries[0].project == "LifeLog"
    assert isinstance(processor.provider, OllamaProvider)
    assert mock_post.call_count == 1
    assert mock_post.call_args.args[0] == "http://127.0.0.1:11434/api/chat"


@pytest.mark.asyncio
async def test_openai_compatible_provider_with_response_format_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("ENRICHMENT_MODEL_NAME", "qwen2.5-7b")
    monkeypatch.setenv("ENABLE_LLM_CACHE", "false")
    monkeypatch.setenv("LLM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    settings = Settings()

    # First call rejects response_format with 400; second succeeds with wrapped JSON object
    resp_400 = MagicMock(status_code=400)
    resp_200 = MagicMock(status_code=200)
    resp_200.raise_for_status.return_value = None
    resp_200.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps({"timeline": json.loads(SAMPLE_TIMELINE_JSON)})
                }
            }
        ]
    }

    with patch(
        "central_server.processing_service.logic.llm_providers.requests.post",
        side_effect=[resp_400, resp_200],
    ) as mock_post:
        processor = LLMProcessor(settings)
        entries = await processor.process_chunk_with_llm(
            _sample_events_df(), date(2026, 1, 15), ["LifeLog"]
        )

    assert len(entries) == 1
    assert isinstance(processor.provider, OpenAICompatibleProvider)
    assert entries[0].activity == "Implementing privacy filter"
    assert mock_post.call_count == 2
    assert "response_format" not in mock_post.call_args_list[1].kwargs["json"]


@pytest.mark.asyncio
async def test_gemini_provider_opt_in_via_same_interface(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-valid-gemini-key-abc")
    monkeypatch.setenv("ENRICHMENT_MODEL_NAME", "gemini-2.5-flash")
    monkeypatch.setenv("ENABLE_LLM_CACHE", "false")
    monkeypatch.setenv("LLM_CACHE_DIR", str(tmp_path / "cache"))

    settings = Settings()

    # Mock google.genai module without requiring outbound network or package install
    fake_response = SimpleNamespace(prompt_feedback=None, text=SAMPLE_TIMELINE_JSON)
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = fake_response

    fake_genai_types = SimpleNamespace(GenerateContentConfig=MagicMock(return_value="cfg"))
    fake_genai = ModuleType("google.genai")
    fake_genai.Client = MagicMock(return_value=fake_client)
    fake_genai.types = fake_genai_types
    fake_google = ModuleType("google")
    fake_google.genai = fake_genai

    with patch.dict(
        sys.modules,
        {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_genai_types},
    ):
        processor = LLMProcessor(settings)
        entries = await processor.process_chunk_with_llm(
            _sample_events_df(), date(2026, 1, 15), ["LifeLog"]
        )

    assert len(entries) == 1
    assert isinstance(processor.provider, GeminiProvider)
    assert entries[0].activity == "Implementing privacy filter"
    fake_client.models.generate_content.assert_called_once()


def test_gemini_provider_rejects_missing_or_placeholder_key():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiProvider(model_name="gemini-2.5-flash", api_key="")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiProvider(model_name="gemini-2.5-flash", api_key="YOUR_API_KEY_HERE")


@pytest.mark.asyncio
async def test_malformed_json_retries_and_graceful_fallback_without_leaking_text(
    monkeypatch, tmp_path, caplog
):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MAX_RETRIES", "2")
    monkeypatch.setenv("ENABLE_LLM_CACHE", "false")
    monkeypatch.setenv("LLM_CACHE_DIR", str(tmp_path / "cache"))

    settings = Settings()
    caplog.set_level(logging.WARNING)

    # Case 1: Malformed first attempt, valid fenced JSON on retry
    mock_provider = MagicMock()
    mock_provider.provider_name = "ollama"
    mock_provider.model_name = "llama3.2"

    responses = iter(
        [
            "NOT VALID JSON PRIVATE_TITLE_SHOULD_NOT_LOG",
            f"Here is the timeline:\n```json\n{SAMPLE_TIMELINE_JSON}\n```",
        ]
    )

    async def fake_generate(prompt, temperature=0.3):
        return next(responses)

    mock_provider.generate_json = fake_generate
    processor = LLMProcessor(settings, provider=mock_provider)
    entries = await processor.process_chunk_with_llm(
        _sample_events_df(), date(2026, 1, 15), ["LifeLog"]
    )
    assert len(entries) == 1
    assert "PRIVATE_TITLE_SHOULD_NOT_LOG" not in caplog.text

    # Case 2: All attempts return invalid JSON -> graceful fallback to []
    async def always_bad(prompt, temperature=0.3):
        return "broken { json PRIVATE_FALLBACK_LEAK_CHECK"

    mock_provider.generate_json = always_bad
    entries_fallback = await processor.process_chunk_with_llm(
        _sample_events_df(), date(2026, 1, 15), ["LifeLog"]
    )
    assert entries_fallback == []
    assert "PRIVATE_FALLBACK_LEAK_CHECK" not in caplog.text


def test_llm_response_cache_disabled_by_default_and_encrypted_when_enabled(monkeypatch, tmp_path):
    cache_dir = tmp_path / "llm_cache"
    monkeypatch.setenv("LLM_CACHE_DIR", str(cache_dir))
    monkeypatch.delenv("ENABLE_LLM_CACHE", raising=False)

    # Default: disabled, writes nothing to disk
    default_settings = Settings()
    assert default_settings.ENABLE_LLM_CACHE is False
    disabled_cache = LLMResponseCache(default_settings)
    sample_entry = TimelineEntry(
        start=datetime(2026, 1, 15, 9, 0, tzinfo=timezone.utc),
        end=datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc),
        activity="Reviewing confidential tax documents",
        project="Personal",
        notes="Checked W-2 and banking portal.",
    )
    disabled_cache.save_to_cache("test-key", [sample_entry])
    assert not cache_dir.exists() or list(cache_dir.iterdir()) == []

    # When enabled: writes encrypted .enc file with 0o600 permissions, zero plaintext
    monkeypatch.setenv("ENABLE_LLM_CACHE", "true")
    enabled_settings = Settings()
    enabled_cache = LLMResponseCache(enabled_settings)
    enabled_cache.save_to_cache("test-key", [sample_entry])

    enc_file = cache_dir / "test-key.enc"
    assert enc_file.exists()
    assert stat.S_IMODE(os.stat(enc_file).st_mode) == 0o600
    raw_bytes = enc_file.read_bytes()
    assert b"confidential tax documents" not in raw_bytes
    assert b"banking portal" not in raw_bytes

    # Round-trip decryption
    loaded = enabled_cache.get_cached_response("test-key")
    assert loaded is not None
    assert len(loaded) == 1
    assert loaded[0].activity == "Reviewing confidential tax documents"


@pytest.mark.asyncio
async def test_timeline_processor_service_with_ollama(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("MIN_EVENTS_FOR_LLM_PROCESSING", "1")
    monkeypatch.setenv("ENABLE_LLM_CACHE", "false")
    monkeypatch.setenv("LLM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    settings = Settings()
    service = TimelineProcessorService(settings)

    mock_http_response = MagicMock()
    mock_http_response.status_code = 200
    mock_http_response.raise_for_status.return_value = None
    mock_http_response.json.return_value = {"message": {"content": SAMPLE_TIMELINE_JSON}}

    start_dt = datetime(2026, 1, 15, 9, 0, tzinfo=timezone.utc)
    events = [
        ProcessingEventData(
            event_id="ev-1",
            start_time=start_dt,
            end_time=start_dt + timedelta(minutes=45),
            duration_s=2700,
            app="VSCode",
            title="privacy.py",
            url=None,
            event_type="digital_activity",
        )
    ]

    with patch(
        "central_server.processing_service.logic.llm_providers.requests.post",
        return_value=mock_http_response,
    ):
        entries = await service.process_events_batch(
            source_events_data=events,
            batch_local_day=date(2026, 1, 15),
            known_project_names=["LifeLog"],
        )

    assert any(e.activity == "Implementing privacy filter" for e in entries)
    assert all(isinstance(e, TimelineEntry) for e in entries)
