# central_server/processing_service/logic/llm_processing.py
"""
LLM processing module for LifeLog Data Processing Service.
Decouples timeline enrichment behind a pluggable provider interface (Ollama,
OpenAI-compatible local servers, and opt-in Google Gemini) and protects
optional cached responses with authenticated encryption at rest.
"""

import base64
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from typing import Any, List, Optional

import polars as pl
from cryptography.fernet import Fernet, InvalidToken

from central_server.processing_service.logic import prompts
from central_server.processing_service.logic.llm_providers import (
    BaseLLMProvider,
    create_llm_provider,
)
from central_server.processing_service.logic.settings import Settings as ServiceSettingsType
from central_server.processing_service.models import TimelineEntry

log = logging.getLogger(__name__)

JSON_RETRY_CORRECTION_SUFFIX = (
    "\n\nIMPORTANT: Your previous response could not be parsed as valid JSON matching the required schema. "
    "Return ONLY a single valid JSON array of objects (no markdown fences, no commentary, no trailing commas) "
    'with keys "start", "end", "activity", "project", and "notes".'
)


def _derive_fernet_key(raw_key: str) -> bytes:
    key_bytes = raw_key.strip().encode("utf-8")
    try:
        Fernet(key_bytes)
        return key_bytes
    except (ValueError, TypeError):
        return base64.urlsafe_b64encode(hashlib.sha256(key_bytes).digest())


def _enforce_file_mode(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError as exc:
        log.warning("Could not set permissions %o on %s: %s", mode, path, exc)


class LLMResponseCache:
    """
    Manages optional encrypted caching of LLM responses.
    Disabled by default so raw timeline summaries do not persist on disk.
    When enabled, cached files are encrypted with Fernet and stored with 0o600 permissions.
    """

    def __init__(self, settings: ServiceSettingsType):
        self.settings = settings
        self.cache_enabled = bool(getattr(settings, "ENABLE_LLM_CACHE", False))
        self.cache_dir = Path(settings.CACHE_DIR)
        self._fernet: Optional[Fernet] = None

        if self.cache_enabled:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            _enforce_file_mode(self.cache_dir, 0o700)
            self._fernet = self._init_fernet()
            log.info("Encrypted LLM cache enabled, using directory: %s", self.cache_dir)
        else:
            log.info("LLM cache disabled.")

    def _init_fernet(self) -> Fernet:
        env_key = (
            getattr(self.settings, "LLM_CACHE_ENCRYPTION_KEY", "")
            or os.getenv("LLM_CACHE_ENCRYPTION_KEY", "")
        ).strip()
        if env_key:
            return Fernet(_derive_fernet_key(env_key))

        key_file = self.cache_dir / ".cache.key"
        if key_file.exists():
            _enforce_file_mode(key_file, 0o600)
            return Fernet(key_file.read_bytes().strip())

        key_bytes = Fernet.generate_key()
        fd = os.open(str(key_file), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, key_bytes)
        finally:
            os.close(fd)
        _enforce_file_mode(key_file, 0o600)
        return Fernet(key_bytes)

    def _generate_cache_key(self, events_df_chunk: pl.DataFrame, local_day: date, project_names: List[str]) -> str:
        """Generates a unique cache key for a given chunk of events and provider/model."""
        provider = getattr(self.settings, "LLM_PROVIDER", "ollama")
        model = getattr(self.settings, "ENRICHMENT_MODEL_NAME", "")
        provider_hash = hashlib.sha256(f"{provider}:{model}".encode("utf-8")).hexdigest()[:12]

        if events_df_chunk.is_empty():
            return f"empty_{local_day.isoformat()}_{provider_hash}_ps"

        cols_for_hash = ["time_display", "duration_s", "app", "title", "url"]
        present_cols = [col for col in cols_for_hash if col in events_df_chunk.columns]

        if not present_cols:
            data_str = ""
        else:
            data_str = (
                events_df_chunk
                .select(present_cols)
                .fill_null("")
                .sort(by=present_cols[0] if present_cols else "time_display", descending=False)
                .to_pandas()
                .to_string()
            )
        data_hash = hashlib.sha256(data_str.encode("utf-8")).hexdigest()[:24]
        project_hash = hashlib.sha256(" ".join(sorted(project_names)).encode("utf-8")).hexdigest()[:16]
        return f"{local_day.isoformat()}_{provider_hash}_{data_hash}_{project_hash}_ps"

    def get_cached_response(self, cache_key: str) -> Optional[List[TimelineEntry]]:
        """Retrieves and decrypts a cached LLM response if enabled and not expired."""
        if not self.cache_enabled or self._fernet is None:
            return None
        cache_file = self.cache_dir / f"{cache_key}.enc"
        if not cache_file.exists():
            return None
        try:
            cache_age = datetime.now(timezone.utc) - datetime.fromtimestamp(
                cache_file.stat().st_mtime, tz=timezone.utc
            )
            if cache_age > timedelta(hours=self.settings.CACHE_TTL_HOURS):
                log.debug("Cache expired for key %s, removing.", cache_key)
                cache_file.unlink()
                return None
            encrypted_bytes = cache_file.read_bytes()
            decrypted_bytes = self._fernet.decrypt(encrypted_bytes)
            cached_data = json.loads(decrypted_bytes.decode("utf-8"))
            log.info("Using encrypted cached LLM response for key %s.", cache_key)
            return [TimelineEntry.model_validate(entry) for entry in cached_data]
        except (InvalidToken, json.JSONDecodeError, ValueError, OSError) as exc:
            log.warning("Failed to load encrypted cache for key %s: %s", cache_key, exc)
            if cache_file.exists():
                try:
                    cache_file.unlink()
                except OSError as unlink_exc:
                    log.error("Failed to unlink corrupted cache file: %s", unlink_exc)
            return None

    def save_to_cache(self, cache_key: str, entries: List[TimelineEntry]) -> None:
        """Encrypts and saves an LLM response to disk with owner-only permissions."""
        if not self.cache_enabled or self._fernet is None:
            return
        try:
            cache_file = self.cache_dir / f"{cache_key}.enc"
            entries_data = [entry.model_dump(mode="json") for entry in entries]
            plaintext = json.dumps(entries_data).encode("utf-8")
            ciphertext = self._fernet.encrypt(plaintext)
            fd = os.open(str(cache_file), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            try:
                os.write(fd, ciphertext)
            finally:
                os.close(fd)
            _enforce_file_mode(cache_file, 0o600)
            log.debug("Saved encrypted LLM response to cache with key %s.", cache_key)
        except Exception as exc:
            log.warning("Failed to save encrypted cache for key %s: %s", cache_key, exc)


class LLMProcessor:
    """Handles LLM-based timeline enrichment through a pluggable provider."""

    def __init__(
        self,
        settings: ServiceSettingsType,
        provider: Optional[BaseLLMProvider] = None,
    ):
        self.settings = settings
        self.provider: Optional[BaseLLMProvider] = provider
        self.cache = LLMResponseCache(settings)
        self._provider_initialized = provider is not None

    def _initialize_provider(self) -> None:
        """Lazy initialization of the configured LLM provider."""
        if self._provider_initialized:
            return
        try:
            self.provider = create_llm_provider(self.settings)
            self._provider_initialized = True
            log.info(
                "LLM provider '%s' initialized successfully with model target: %s",
                self.provider.provider_name,
                self.provider.model_name,
            )
        except Exception as exc:
            log.error("Failed to initialize LLM provider: %s. LLM processing will be disabled.", exc)
            self.provider = None
            self._provider_initialized = True

    def _build_prompt(self, events_df_chunk: pl.DataFrame, local_day: date, project_names: List[str]) -> str:
        if events_df_chunk.is_empty():
            return ""

        if project_names:
            project_list = ", ".join(f'"{name}"' for name in sorted(project_names))
        else:
            project_list = "No projects have been created yet."

        required_cols = ["time_display", "duration_s", "app", "title", "url"]
        missing_cols = [
            pl.lit("", dtype=pl.Utf8).alias(col)
            for col in required_cols
            if col not in events_df_chunk.columns
        ]
        if missing_cols:
            events_df_chunk = events_df_chunk.with_columns(missing_cols)

        events_table_md = (
            events_df_chunk.select(required_cols)
            .fill_null("")
            .to_pandas()
            .to_markdown(index=False)
        )
        schema_description = (
            '[{"start": "YYYY-MM-DDTHH:MM:SSZ", '
            '"end": "YYYY-MM-DDTHH:MM:SSZ", '
            '"activity": "string", '
            '"project": "string | null", '
            '"notes": "string | null"}]'
        )
        return prompts.TIMELINE_ENRICHMENT_SYSTEM_PROMPT.format(
            day_iso=local_day.isoformat(),
            schema_description=schema_description,
            events_table_md=events_table_md,
            project_list=project_list,
        )

    @staticmethod
    def _extract_json_payload(raw_text: str) -> Any:
        """
        Extracts and parses JSON from an LLM response, tolerating markdown code fences
        and surrounding prose commonly produced by smaller local models.
        """
        cleaned = raw_text.strip()
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
        if fence_match:
            cleaned = fence_match.group(1).strip()

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass

        # Attempt to extract outermost JSON array or object from prose
        array_start = cleaned.find("[")
        array_end = cleaned.rfind("]")
        if array_start != -1 and array_end > array_start:
            try:
                return json.loads(cleaned[array_start : array_end + 1])
            except json.JSONDecodeError:
                pass

        obj_start = cleaned.find("{")
        obj_end = cleaned.rfind("}")
        if obj_start != -1 and obj_end > obj_start:
            return json.loads(cleaned[obj_start : obj_end + 1])

        raise json.JSONDecodeError("No valid JSON structure found in LLM response.", cleaned, 0)

    def _parse_timeline_entries(self, raw_text: str, local_day: date) -> List[TimelineEntry]:
        """Parses and validates raw LLM text into TimelineEntry models."""
        parsed = self._extract_json_payload(raw_text)

        if isinstance(parsed, dict):
            # Unwrap common wrapper objects produced by models using json_object mode
            for wrapper_key in ("timeline", "entries", "events", "items", "data"):
                if isinstance(parsed.get(wrapper_key), list):
                    parsed = parsed[wrapper_key]
                    break
            else:
                list_values = [v for v in parsed.values() if isinstance(v, list)]
                if len(list_values) == 1:
                    parsed = list_values[0]
                elif all(k in parsed for k in ("start", "end", "activity")):
                    parsed = [parsed]
                else:
                    raise ValueError("LLM JSON object did not contain a timeline entry list.")

        if not isinstance(parsed, list):
            raise ValueError(f"Expected JSON array for timeline entries, got {type(parsed).__name__}.")

        entries: List[TimelineEntry] = []
        for item in parsed:
            if not isinstance(item, dict):
                raise ValueError("Each timeline entry must be a JSON object.")
            entry_copy = dict(item)
            for key in ("start", "end"):
                if key in entry_copy and isinstance(entry_copy[key], str):
                    if "T" not in entry_copy[key].upper():
                        entry_copy[key] = f"{local_day.isoformat()}T{entry_copy[key]}"
                        log.warning("Corrected partial timestamp from LLM for field '%s'.", key)
            entries.append(TimelineEntry.model_validate(entry_copy))

        return entries

    async def process_chunk_with_llm(
        self,
        events_df_chunk: pl.DataFrame,
        local_day: date,
        project_names: List[str],
    ) -> List[TimelineEntry]:
        """
        Processes a chunk of events with the configured LLM provider to generate timeline entries.
        Retries on malformed JSON and falls back gracefully to [] if all attempts fail.
        """
        if events_df_chunk.is_empty():
            log.warning("Empty event chunk provided to LLM processor.")
            return []

        if not self._provider_initialized:
            log.info("Initializing LLM provider on first use...")
            self._initialize_provider()

        if not self.provider:
            log.error("LLM provider not available. Cannot process chunk.")
            return []

        cache_key = self.cache._generate_cache_key(events_df_chunk, local_day, project_names)
        cached_response = self.cache.get_cached_response(cache_key)
        if cached_response is not None:
            return cached_response

        base_prompt = self._build_prompt(events_df_chunk, local_day, project_names)
        if not base_prompt:
            return []

        max_retries = max(0, int(getattr(self.settings, "LLM_MAX_RETRIES", 2)))
        total_attempts = max_retries + 1

        for attempt in range(total_attempts):
            prompt_text = base_prompt if attempt == 0 else (base_prompt + JSON_RETRY_CORRECTION_SUFFIX)
            try:
                raw_response = await self.provider.generate_json(prompt_text, temperature=0.3)
                if not raw_response or not raw_response.strip():
                    log.warning(
                        "Empty response from LLM provider '%s' (attempt %d/%d).",
                        self.provider.provider_name,
                        attempt + 1,
                        total_attempts,
                    )
                    continue

                entries = self._parse_timeline_entries(raw_response, local_day)
                self.cache.save_to_cache(cache_key, entries)
                return entries
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                log.warning(
                    "Malformed LLM JSON response from provider '%s' (attempt %d/%d, length=%d): %s",
                    self.provider.provider_name,
                    attempt + 1,
                    total_attempts,
                    len(raw_response) if "raw_response" in locals() and raw_response else 0,
                    exc,
                )
            except Exception as exc:
                log.error(
                    "LLM provider '%s' failed for chunk on %s (attempt %d/%d): %s",
                    self.provider.provider_name,
                    local_day,
                    attempt + 1,
                    total_attempts,
                    exc,
                )

        log.error(
            "Exhausted %d attempt(s) for LLM chunk on %s with provider '%s'; falling back to empty timeline.",
            total_attempts,
            local_day,
            self.provider.provider_name,
        )
        return []
