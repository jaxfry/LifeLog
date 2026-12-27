"""
Pluggable LLM provider adapters for LifeLog's processing service.

Supports:
- Ollama (local HTTP API, default)
- OpenAI-compatible local servers (LM Studio, vLLM, llama.cpp, LocalAI, etc.)
- Google Gemini (opt-in cloud adapter; google.genai is lazy-imported only when selected)
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

import requests

log = logging.getLogger(__name__)

PLACEHOLDER_GEMINI_KEYS = frozenset({
    "",
    "your_api_key_here",
    "your_gemini_api_key_here",
    "changeme",
})


class BaseLLMProvider(ABC):
    """Abstract interface for timeline enrichment LLM providers."""

    def __init__(self, model_name: str, timeout_seconds: int = 120):
        self.model_name = model_name
        self.timeout_seconds = timeout_seconds

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Canonical provider identifier."""

    @abstractmethod
    async def generate_json(self, prompt: str, temperature: float = 0.3) -> str:
        """
        Generates a JSON string response for the given prompt.
        Implementations should not log raw prompt or response contents.
        """


class OllamaProvider(BaseLLMProvider):
    """Local Ollama HTTP API provider (/api/chat)."""

    def __init__(
        self,
        model_name: str,
        base_url: str = "http://localhost:11434",
        timeout_seconds: int = 120,
    ):
        super().__init__(model_name=model_name, timeout_seconds=timeout_seconds)
        self.base_url = base_url.rstrip("/")

    @property
    def provider_name(self) -> str:
        return "ollama"

    def _call_sync(self, prompt: str, temperature: float) -> str:
        url = f"{self.base_url}/api/chat"
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a strict JSON generator for personal activity timelines. "
                        "Always respond with valid JSON matching the requested schema."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "format": "json",
            "options": {"temperature": temperature},
        }
        response = requests.post(url, json=payload, timeout=self.timeout_seconds)
        response.raise_for_status()
        body = response.json()
        message = body.get("message") or {}
        content = message.get("content")
        if content is None:
            content = body.get("response", "")
        return str(content)

    async def generate_json(self, prompt: str, temperature: float = 0.3) -> str:
        return await asyncio.to_thread(self._call_sync, prompt, temperature)


class OpenAICompatibleProvider(BaseLLMProvider):
    """
    OpenAI-compatible Chat Completions provider (/chat/completions).
    Works with local servers such as LM Studio, vLLM, llama.cpp server, and LocalAI.
    """

    def __init__(
        self,
        model_name: str,
        base_url: str = "http://localhost:1234/v1",
        api_key: str = "",
        timeout_seconds: int = 120,
    ):
        super().__init__(model_name=model_name, timeout_seconds=timeout_seconds)
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()

    @property
    def provider_name(self) -> str:
        return "openai_compatible"

    def _call_sync(self, prompt: str, temperature: float) -> str:
        url = f"{self.base_url}/chat/completions"
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a strict JSON generator for personal activity timelines. "
                        "Respond only with valid JSON matching the requested schema."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        response = requests.post(url, headers=headers, json=payload, timeout=self.timeout_seconds)
        if response.status_code in (400, 422):
            # Some local OpenAI-compatible servers do not support response_format
            payload.pop("response_format", None)
            response = requests.post(url, headers=headers, json=payload, timeout=self.timeout_seconds)
        response.raise_for_status()
        body = response.json()
        choices = body.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        return str(message.get("content") or "")

    async def generate_json(self, prompt: str, temperature: float = 0.3) -> str:
        return await asyncio.to_thread(self._call_sync, prompt, temperature)


class GeminiProvider(BaseLLMProvider):
    """Opt-in Google Gemini cloud provider. Lazy-imports google.genai on use."""

    def __init__(
        self,
        model_name: str,
        api_key: str,
        timeout_seconds: int = 120,
    ):
        super().__init__(model_name=model_name, timeout_seconds=timeout_seconds)
        cleaned_key = (api_key or "").strip()
        if not cleaned_key or cleaned_key.lower() in PLACEHOLDER_GEMINI_KEYS:
            raise ValueError(
                "GEMINI_API_KEY must be configured with a valid API key when LLM_PROVIDER=gemini."
            )
        self._api_key = cleaned_key
        self._client: Optional[Any] = None
        self._genai_types: Optional[Any] = None

    @property
    def provider_name(self) -> str:
        return "gemini"

    def _ensure_client(self) -> None:
        if self._client is not None:
            return
        from google import genai
        from google.genai import types as genai_types

        self._client = genai.Client(api_key=self._api_key)
        self._genai_types = genai_types

    def _call_sync(self, prompt: str, temperature: float) -> str:
        self._ensure_client()
        config = self._genai_types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=temperature,
        )
        response = self._client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=config,
        )
        if response.prompt_feedback and response.prompt_feedback.block_reason:
            log.error("Prompt blocked by Gemini provider (reason=%s).", response.prompt_feedback.block_reason)
            return ""
        return str(response.text or "")

    async def generate_json(self, prompt: str, temperature: float = 0.3) -> str:
        return await asyncio.to_thread(self._call_sync, prompt, temperature)


def create_llm_provider(settings: Any) -> BaseLLMProvider:
    """Factory that instantiates the configured LLM provider from settings."""
    provider_id = (getattr(settings, "LLM_PROVIDER", "ollama") or "ollama").strip().lower()
    model_name = getattr(settings, "ENRICHMENT_MODEL_NAME", "")
    timeout_seconds = int(getattr(settings, "LLM_TIMEOUT_SECONDS", 120))
    llm_base_url = (getattr(settings, "LLM_BASE_URL", "") or "").strip()

    if provider_id == "ollama":
        base_url = llm_base_url or getattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
        return OllamaProvider(
            model_name=model_name or "llama3.2",
            base_url=base_url,
            timeout_seconds=timeout_seconds,
        )

    if provider_id in ("openai_compatible", "openai-compatible", "openai", "local_openai"):
        base_url = llm_base_url or getattr(settings, "OPENAI_BASE_URL", "http://localhost:1234/v1")
        api_key = getattr(settings, "OPENAI_API_KEY", "") or ""
        return OpenAICompatibleProvider(
            model_name=model_name or "local-model",
            base_url=base_url,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
        )

    if provider_id in ("gemini", "google_gemini"):
        api_key = getattr(settings, "GEMINI_API_KEY", "") or ""
        return GeminiProvider(
            model_name=model_name or "gemini-2.5-flash",
            api_key=api_key,
            timeout_seconds=timeout_seconds,
        )

    raise ValueError(
        f"Unsupported LLM_PROVIDER '{provider_id}'. "
        "Supported providers are: 'ollama', 'openai_compatible', 'gemini'."
    )
