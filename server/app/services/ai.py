import hashlib
import json
import time
import uuid
from typing import Any, Union

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logger import get_logger
from app.models.accounting import AIUsage
from app.services.cost_controls import (
    DailyBudgetReached,
    Purpose,
    Surface,
    check_caps,
    default_surface,
    estimate_call_usd,
    purpose_for_operation,
    release_reservation,
    reserve_budget,
    settle_reservation,
)
from app.services.egress_ledger import (
    SensitiveEgressBlocked as _LedgerSensitiveEgressBlocked,
)
from app.services.egress_ledger import (
    is_remote_endpoint,
    media_blocked_categories,
    media_egress_reason,
    media_withheld_reason,
    record_model_egress,
    record_model_withheld,
    sensitive_egress_decision,
)
from app.services.model_router import ModelRole, model_router

__all__ = ["DailyBudgetReached", "ModelProvidersUnavailable",
           "SensitiveEgressBlocked"]

logger = get_logger(__name__)

# DX perf: litellm/tiktoken/openai are imported lazily at their call
# sites (see __getattr__ below). Importing litellm alone cost ~15s of
# every process boot (measured in a harness cell profile), and most
# requests/jobs never call a model. Behaviour is unchanged: the same
# modules load on first actual use.

def __getattr__(name: str):  # PEP 562 lazy module attributes (DX perf)
    if name in {"litellm", "tiktoken"}:
        import importlib

        module = importlib.import_module(name)
        globals()[name] = module
        return module
    if name == "AsyncOpenAI":
        from openai import AsyncOpenAI

        globals()[name] = AsyncOpenAI
        return AsyncOpenAI
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _async_openai():
    # I28 (DX equivalence): call sites must resolve AsyncOpenAI
    # through the module global, not a local `from openai import` --
    # the local import bypassed the ai.AsyncOpenAI seam (tests and
    # overrides) and sent embedding/transcription calls to the real
    # client. Lazy load + cache on first real use, as DX intended.
    cls = globals().get("AsyncOpenAI")
    if cls is None:
        from openai import AsyncOpenAI as cls

        globals()["AsyncOpenAI"] = cls
    return cls

_PROVIDERS: list[dict[str, Any]] = []  # Explicit compatibility/test override.
_CIRCUITS: dict[tuple[str, str], tuple[int, float]] = {}

UserPrompt = Union[str, list[dict[str, Any]]]


def _build_providers(role: ModelRole = ModelRole.GENERAL) -> list[dict[str, Any]]:
    return [deployment.as_litellm_provider() for deployment in model_router.require(role)]


def _provider_candidates(role: ModelRole) -> list[dict[str, Any]]:
    return _PROVIDERS or _build_providers(role)


class ModelProvidersUnavailable(RuntimeError):
    """No configured generation provider returned usable output."""


class SensitiveEgressBlocked(
        ModelProvidersUnavailable, _LedgerSensitiveEgressBlocked):
    """Remote provider(s) withheld: sensitive text, no consent.

    Subclasses ModelProvidersUnavailable so existing local/template
    fallback paths trigger exactly as for a model outage.
    """

    def __init__(self, categories: tuple[str, ...] = ()):
        _LedgerSensitiveEgressBlocked.__init__(self, categories)


async def _load_consent(
    session: AsyncSession | None,
    owner_user_id: uuid.UUID | None,
) -> dict[str, bool] | None:
    """Consent before any egress; no owner/session = absent."""
    if session is not None and owner_user_id is not None:
        from app.services.amendments import sensitive_consent

        return await sensitive_consent(session, owner_user_id)
    return None


async def _sensitive_decision(
    session: AsyncSession | None,
    owner_user_id: uuid.UUID | None,
    texts: list[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """DL choke-point screen: consent loaded before any egress.

    No owner/session = consent cannot be shown = absent. A
    default-on model never overrides this gate.
    """
    consent = await _load_consent(session, owner_user_id)
    return sensitive_egress_decision(texts, consent)


# EH adversarial media shapes: every provider part spelling that
# carries unscreenable bytes/a reference, not just image_url. A
# part we do not recognise as text is treated as media (fail
# closed) rather than waved through unscreened.
_MEDIA_PART_TYPES = frozenset({
    "image_url", "input_image", "image", "input_audio", "audio",
    "input_file", "file", "document", "video", "input_video",
})
_MEDIA_PART_KEYS = frozenset({
    "image_url", "input_audio", "audio", "file", "file_data",
    "image", "document", "video", "source", "media_type",
    "data_uri", "b64_json",
})
_DATA_URI_MEDIA = ("data:image/", "data:audio/", "data:video/",
                   "data:application/pdf", "data:application/octet")


def _part_media_kind(part: dict) -> str | None:
    ptype = str(part.get("type") or "").casefold()
    if ptype in _MEDIA_PART_TYPES or _MEDIA_PART_KEYS & part.keys():
        if "audio" in ptype or "input_audio" in part:
            return "audio"
        if "image" in ptype or "image_url" in part:
            return "image"
        return "file"
    text = part.get("text")
    if isinstance(text, str) and any(
            marker in text.casefold() for marker in _DATA_URI_MEDIA):
        # Media smuggled as a base64 data URI inside a text part.
        return "file"
    if ptype and ptype != "text" and not isinstance(text, str):
        return "file"
    return None


def _user_prompt_texts(
    user_prompt: UserPrompt,
) -> tuple[list[str], bool]:
    """(screenable texts, has unscreenable media) for a user prompt."""
    texts, kind = _user_prompt_parts(user_prompt)
    return texts, kind is not None


def _user_prompt_parts(
    user_prompt: UserPrompt,
) -> tuple[list[str], str | None]:
    """(screenable texts, media kind or None) for a user prompt."""
    if isinstance(user_prompt, str):
        kind = ("file" if any(m in user_prompt.casefold()
                              for m in _DATA_URI_MEDIA) else None)
        return [user_prompt], kind
    texts: list[str] = []
    kind: str | None = None
    for part in user_prompt:
        if not isinstance(part, dict):
            # Unknown part shape: cannot screen it, fail closed.
            kind = kind or "file"
            continue
        if isinstance(part.get("text"), str):
            texts.append(part["text"])
        kind = kind or _part_media_kind(part)
    return texts, kind


async def embedding_with_fallback(text: str, *, db_session: AsyncSession | None = None,
                                  owner_user_id: uuid.UUID | None = None) -> list[float]:
    """Generate one embedding through the capability router."""
    embeddings = await embeddings_with_fallback([text], db_session=db_session, owner_user_id=owner_user_id)
    return embeddings[0]


async def embeddings_with_fallback(texts: list[str], *, db_session: AsyncSession | None = None,
                                   owner_user_id: uuid.UUID | None = None) -> list[list[float]]:
    """Generate a batch of recall embeddings in one provider request."""
    # DL: legacy raw text screened at the choke point; remote
    # deployments are skipped without category consent, local
    # deployments remain the fallback.
    detected, blocked = await _sensitive_decision(
        db_session, owner_user_id, list(texts))
    withheld_ledgered = False
    last_error: Exception | None = None
    for deployment in model_router.require(ModelRole.EMBEDDING):
        remote = is_remote_endpoint(
            deployment.api_base, deployment.provider)
        if remote and blocked:
            if not withheld_ledgered:
                withheld_ledgered = True
                await record_model_withheld(
                    db_session, owner_user_id,
                    purpose="legacy_embedding",
                    provider=deployment.provider,
                    model=deployment.model, remote=True,
                    sensitive_categories=blocked,
                    fallback="local_embedding_or_none",
                    operation="embedding")
            continue
        if db_session is not None:
            await ensure_ai_budget(
                db_session, owner_user_id=owner_user_id, purpose=Purpose.EMBED,
                estimated_usd=estimate_call_usd(
                    sum(len(t) for t in texts) // 3, 0, tier="embedding"))
        started = time.monotonic()
        response = None
        error_type = None
        # CN packet ledger: hash/counts only, before the attempt.
        # Outside the try: if the ledger write fails, no egress.
        await record_model_egress(
            db_session, owner_user_id, purpose="legacy_embedding",
            provider=deployment.provider, model=deployment.model,
            remote=remote,
            payload=json.dumps(texts, ensure_ascii=False).encode(),
            evidence_items=len(texts), document_count=len(texts),
            role=ModelRole.EMBEDDING.value, operation="embedding",
            sensitive_screening="consent_checked",
            sensitive_categories=detected)
        try:
            client = _async_openai()(
                api_key=deployment.api_key,
                base_url=deployment.api_base,
                max_retries=0,
            )
            model = (
                deployment.model.removeprefix("openrouter/")
                if deployment.provider == "openrouter"
                else deployment.model.removeprefix("openai/")
            )
            response = await client.embeddings.create(model=model, input=texts)
            ordered = sorted(response.data, key=lambda item: item.index)
            dimensions = deployment.embedding_dimensions or settings.EMBEDDING_DIMENSIONS
            return [item.embedding[:dimensions] for item in ordered]
        except Exception as exc:
            last_error = exc
            error_type = type(exc).__name__
            logger.warning(
                "Embedding deployment %s/%s failed: %s",
                deployment.provider,
                deployment.model,
                exc,
            )
        finally:
            if db_session is not None:
                from app.services.usage_accounting import record_usage

                usage = getattr(response, "usage", None)
                tokens = getattr(usage, "prompt_tokens", 0) or 0
                reported = getattr(usage, "cost", None)
                cost = float(reported) if isinstance(reported, (int, float)) else estimate_model_cost(
                    deployment.provider, deployment.model, tokens, 0)
                known = isinstance(reported, (int, float)) or cost > 0
                await record_usage(db_session, AIUsage(owner_user_id=owner_user_id, operation="embedding",
                    provider=deployment.provider, model=deployment.model, input_tokens=tokens, cost=cost,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    data={"request_count": 1, "status": "responded" if response else "failed",
                          "error_type": error_type, "cost_known": known, "token_usage_available": usage is not None,
                          "pricing": "provider_reported" if isinstance(reported, (int, float)) else
                          "catalogue_estimate" if known else "unknown", "document_count": len(texts)}))
    if blocked and last_error is None:
        raise SensitiveEgressBlocked(blocked)
    raise RuntimeError(f"All embedding deployments failed. Last error: {last_error}") from last_error


_TOKEN_ENCODINGS: dict[str, object] = {}


def count_tokens(text: str, model: str = "gpt-4") -> int:
    # DX perf: cache the tiktoken encoding per model instead of
    # resolving it on every call (~2.7s of a 14d cell).
    try:
        enc = _TOKEN_ENCODINGS.get(model)
        if enc is None:
            import tiktoken

            enc = tiktoken.encoding_for_model(model)
            _TOKEN_ENCODINGS[model] = enc
        return len(enc.encode(text))
    except Exception:
        return len(text) // 4


async def call_llm(
    db_session: AsyncSession | None,
    system_prompt: str,
    user_prompt: UserPrompt,
    session_context: dict | None = None,
    cache_key: str | None = None,
    model_override: str | None = None,
    max_tokens: int = 1024,
    response_format: dict[str, Any] | None = None,
    role: ModelRole = ModelRole.GENERAL,
    timeout_seconds: float | None = None,
) -> str:
    owner_user_id = _optional_uuid((session_context or {}).get("owner_user_id"))
    if db_session is not None:
        from app.core.lifecycle_lock import lock_memory
        from app.models.files import FileAttachment
        from app.services.context import file_processable

        file_id = _optional_uuid((session_context or {}).get("source_file_id"))
        if owner_user_id is None and file_id is not None:
            attachment = await db_session.get(FileAttachment, file_id)
            owner_user_id = attachment.owner_user_id if attachment else None
        await lock_memory(db_session, owner_user_id)
        if file_id is not None and not await file_processable(db_session, file_id):
            raise RuntimeError("Source does not permit AI processing")
    purpose = _purpose_for_call(role, session_context)
    surface = _surface_for_call(purpose, session_context)
    reservation = None
    if db_session is not None and owner_user_id is not None:
        prompt_tokens = _estimate_prompt_tokens(system_prompt, user_prompt)
        reservation = await reserve_budget(
            db_session, owner_user_id, purpose=purpose, surface=surface,
            estimated_usd=estimate_call_usd(prompt_tokens, max(max_tokens, 4096),
                                            purpose=purpose),
        )
    elif db_session is not None:
        await ensure_ai_budget(db_session, owner_user_id=owner_user_id,
                               purpose=purpose, surface=surface)
    # DL: screen the user-side raw text at this choke point before
    # any provider attempt. System prompts are not screened (they
    # name categories generically). EH: media parts cannot be
    # screened, so they are local-only unless EVERY sensitive
    # category is consented -- never merely ledgered and sent.
    prompt_texts, media_kind = _user_prompt_parts(user_prompt)
    consent = await _load_consent(db_session, owner_user_id)
    detected, blocked = sensitive_egress_decision(
        prompt_texts, consent)
    media_blocked = (media_blocked_categories(consent)
                     if media_kind else ())
    remote_blocked = tuple(dict.fromkeys((*blocked, *media_blocked)))
    withheld_ledgered = False
    last_error: Exception | None = None

    for provider in _provider_candidates(role):
        model = model_override or provider["model"]
        circuit_key = (str(provider.get("provider_name") or "unknown"), model)
        failures, open_until = _CIRCUITS.get(circuit_key, (0, 0.0))
        if open_until > time.monotonic():
            logger.info("Skipping temporarily unhealthy deployment %s/%s", *circuit_key)
            continue
        effective_cache_key = _versioned_cache_key(
            cache_key,
            role=role,
            provider=str(provider.get("provider_name") or "unknown"),
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_format=response_format,
        )
        if effective_cache_key and settings.LLM_CACHE_ENABLED and owner_user_id is None:
            try:
                from app.services.cache import get_cached_response

                cached = await get_cached_response(effective_cache_key)
                if cached is not None:
                    logger.info("LLM cache hit for %s", effective_cache_key)
                    return cached
            except Exception:
                pass
        # CN packet ledger: one row per provider attempt (fallback
        # attempts egress too), hash/counts only, before the call and
        # outside its try -- if the ledger write fails, nothing
        # leaves. A cache hit above returns before this: no egress,
        # no row. No owner/session = cannot owner-ledger (coverage
        # in egress_ledger names that case, never hides it).
        provider_name = provider.get("provider_name") or (
            "hackclub"
            if provider.get("api_base") == settings.HACK_CLUB_AI_BASE_URL
            else (model.split("/")[0] if "/" in model else "unknown")
        )
        remote = is_remote_endpoint(
            provider.get("api_base"), provider_name)
        if remote and remote_blocked:
            # Consent absent: skip remote, try a local provider
            # (the fallback); ledger the withheld attempt once,
            # with the owner-visible media reason when media held.
            if not withheld_ledgered:
                withheld_ledgered = True
                await record_model_withheld(
                    db_session, owner_user_id,
                    purpose="legacy_interpretation",
                    provider=provider_name, model=model, remote=True,
                    sensitive_categories=remote_blocked,
                    fallback="local_provider_or_none",
                    operation=(session_context or {}).get("operation"),
                    screening=("unscreenable_media_blocked"
                               if media_kind and media_blocked
                               else "consent_checked"),
                    media_kind=media_kind if media_blocked else None,
                    reason=(media_withheld_reason(
                                media_kind, media_blocked)
                            if media_kind and media_blocked else None))
            continue
        await record_model_egress(
            db_session, owner_user_id, purpose="legacy_interpretation",
            provider=provider_name, model=model,
            remote=remote,
            payload=json.dumps(
                {"model": model,
                 "messages": [
                     {"role": "system", "content": system_prompt},
                     {"role": "user", "content": user_prompt}],
                 "response_format": response_format},
                sort_keys=True, default=str).encode(),
            evidence_items=1, message_count=2, role=role.value,
            operation=(session_context or {}).get("operation"),
            sensitive_screening=(
                "media_all_consent" if media_kind and remote
                else "unscreenable_media_local" if media_kind
                else "consent_checked"),
            sensitive_categories=detected,
            media_kind=media_kind,
            egress_reason=(media_egress_reason(
                               media_kind, remote=remote)
                           if media_kind else None))
        request_started = time.monotonic()
        recorded = False
        try:
            # Reasoning models consume completion tokens before emitting visible text.
            # A generic 1K ceiling can therefore yield a successful but empty answer.
            effective_max_tokens = max(max_tokens, 4096) if "deepseek" in model.casefold() else max_tokens
            completion_kwargs: dict[str, Any] = {
                "model": model,
                "api_key": provider.get("api_key"),
                "api_base": provider.get("api_base"),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.3,
                "num_retries": 0,
                "max_tokens": effective_max_tokens,
                "timeout": timeout_seconds or provider.get("timeout_seconds", settings.AI_REQUEST_TIMEOUT_SECONDS),
            }
            if response_format is not None:
                completion_kwargs["response_format"] = response_format
            if provider.get("extra_body"):
                completion_kwargs["extra_body"] = provider["extra_body"]
            import litellm

            response = await litellm.acompletion(
                **completion_kwargs,
            )

            elapsed_ms = int((time.monotonic() - request_started) * 1000)
            content = response.choices[0].message.content or ""
            usage = getattr(response, "usage", None)

            prompt_text = _prompt_to_text(system_prompt, user_prompt)
            input_tokens = usage.prompt_tokens if usage else count_tokens(prompt_text)
            output_tokens = usage.completion_tokens if usage else count_tokens(content)

            if db_session is not None:
                actual_cost = (getattr(response, "_hidden_params", None) or {}).get("response_cost")
                estimated_cost = _response_cost(response, provider_name, input_tokens, output_tokens, model=model)
                usage_record = AIUsage(
                    owner_user_id=owner_user_id,
                    operation=(session_context or {}).get("operation"),
                    source_file_id=_optional_uuid(
                        (session_context or {}).get("source_file_id")
                    ),
                    source_event_id=_optional_uuid(
                        (session_context or {}).get("source_event_id")
                    ),
                    data={**(session_context or {}).get("data", {}), "request_count": 1,
                          "usage_measured": usage is not None,
                          "empty_response": not bool(content.strip()),
                          "finish_reason": getattr(response.choices[0], "finish_reason", None),
                          "max_output_tokens": effective_max_tokens,
                          "cost_known": isinstance(actual_cost, (int, float))
                          or provider_name in {"hackclub", "opencode_zen"} or estimated_cost > 0,
                          "pricing": "provider_reported" if isinstance(actual_cost, (int, float)) else "estimated",
                          "usd_to_cad": settings.AI_USD_TO_CAD,
                          "cached_tokens": getattr(getattr(usage, "prompt_tokens_details", None),
                                                   "cached_tokens", 0) or 0,
                          "reasoning_tokens": getattr(getattr(usage, "completion_tokens_details", None),
                                                      "reasoning_tokens", 0) or 0},
                    provider=provider_name,
                    model=model,
                    purpose=purpose.value,
                    surface=surface.value,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost=estimated_cost,
                    latency_ms=elapsed_ms,
                )
                from app.services.usage_accounting import record_usage

                await record_usage(db_session, usage_record)
                recorded = True

            if not content.strip():
                raise RuntimeError(
                    f"Provider {model} returned an empty response; "
                    "the completion may have exhausted its token budget while reasoning"
                )
            if getattr(response.choices[0], "finish_reason", None) in {"length", "max_tokens"}:
                raise RuntimeError(
                    "Model output was truncated at its completion limit; no partial extraction was accepted"
                )

            if effective_cache_key and settings.LLM_CACHE_ENABLED and owner_user_id is None:
                try:
                    from app.services.cache import set_cached_response

                    await set_cached_response(effective_cache_key, content)
                except Exception:
                    pass

            logger.info(
                "LLM call: model=%s input=%d output=%d latency=%dms",
                model,
                input_tokens,
                output_tokens,
                elapsed_ms,
            )
            _CIRCUITS.pop(circuit_key, None)
            if db_session is not None:
                await settle_reservation(
                    db_session, reservation,
                    actual_usd=max(estimated_cost, estimate_call_usd(
                        input_tokens, output_tokens, purpose=purpose)))
            return content

        except Exception as exc:
            if db_session is not None and not recorded:
                from app.services.usage_accounting import record_usage

                await record_usage(db_session, AIUsage(owner_user_id=owner_user_id,
                    operation=(session_context or {}).get("operation"), provider=circuit_key[0], model=model,
                    purpose=purpose.value, surface=surface.value,
                    latency_ms=int((time.monotonic() - request_started) * 1000),
                    data={"request_count": 1, "usage_measured": False, "cost_known": False,
                          "failure": type(exc).__name__}))
            last_error = exc
            failures += 1
            _CIRCUITS[circuit_key] = (
                failures,
                time.monotonic() + 60.0 if failures >= 3 else 0.0,
            )
            logger.warning("Provider %s failed: %s", model, exc)
            continue

    if db_session is not None:
        # Failure records carry shadow cost where tokens are known; the
        # reservation itself is released so it cannot double-count.
        await release_reservation(db_session, reservation)
    if remote_blocked and last_error is None:
        raise SensitiveEgressBlocked(remote_blocked)
    raise ModelProvidersUnavailable(f"All LLM providers failed. Last error: {last_error}") from last_error


def _purpose_for_call(role: ModelRole, session_context: dict | None) -> Purpose:
    declared = (session_context or {}).get("purpose")
    if declared in {p.value for p in Purpose}:
        return Purpose(declared)
    operation = (session_context or {}).get("operation")
    if operation:
        return purpose_for_operation(operation)
    return {
        ModelRole.ASSISTANT: Purpose.RECALL,
        ModelRole.EMBEDDING: Purpose.EMBED,
        ModelRole.TRANSCRIPTION: Purpose.STT,
        ModelRole.VISION: Purpose.VISION,
        ModelRole.SUMMARIZATION: Purpose.SYNTHESIS,
    }.get(role, Purpose.EXTRACT)


def _surface_for_call(purpose: Purpose, session_context: dict | None) -> Surface:
    declared = (session_context or {}).get("surface")
    if declared in {s.value for s in Surface}:
        return Surface(declared)
    return default_surface(purpose)


async def ensure_ai_budget(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID | str | None,
    purpose: Purpose = Purpose.EXTRACT,
    surface: Surface | None = None,
    estimated_usd: float = 0.0,
) -> None:
    """Reject metered model work that would breach any nested cap layer.

    Every metered entry point goes through this one gate (vision s6);
    capture and deterministic reads are never gated here.
    """
    if owner_user_id is None:
        return
    owner = owner_user_id if isinstance(owner_user_id, uuid.UUID) else _optional_uuid(owner_user_id)
    if owner is None:
        return
    await check_caps(session, owner, purpose=purpose,
                     surface=surface or default_surface(purpose),
                     estimated_usd=estimated_usd)


async def transcribe_audio(
    file_path: str, language: str | None = None, *, db_session: AsyncSession | None = None,
    owner_user_id: uuid.UUID | None = None, source_file_id: uuid.UUID | None = None,
) -> str:
    """Transcribe audio through LiteLLM's provider-neutral transcription API.

    EH: audio cannot be screened before egress, so remote
    transcription is local-only unless every sensitive category is
    consented; otherwise the remote attempt is withheld+ledgered
    and a local provider (if any) serves.
    """
    consent = await _load_consent(db_session, owner_user_id)
    media_blocked = media_blocked_categories(consent)
    withheld_ledgered = False
    last_error: Exception | None = None
    for provider in _provider_candidates(ModelRole.TRANSCRIPTION):
        remote = is_remote_endpoint(
            provider.get("api_base"), provider.get("provider_name"))
        if remote and media_blocked:
            if not withheld_ledgered:
                withheld_ledgered = True
                await record_model_withheld(
                    db_session, owner_user_id,
                    purpose="legacy_transcription",
                    provider=provider.get("provider_name") or "unknown",
                    model=provider["model"], remote=True,
                    sensitive_categories=media_blocked,
                    fallback="local_transcription_or_none",
                    operation="transcription",
                    screening="unscreenable_media_blocked",
                    media_kind="audio",
                    reason=media_withheld_reason(
                        "audio", media_blocked))
            continue
        if db_session is not None:
            await ensure_ai_budget(db_session, owner_user_id=owner_user_id,
                                   purpose=Purpose.STT)
        started = time.monotonic()
        # CN packet ledger: stream-hash the audio (never stored),
        # before the attempt and outside its try.
        digest = hashlib.sha256()
        audio_bytes = 0
        with open(file_path, "rb") as audio_file:
            for chunk in iter(lambda: audio_file.read(65536), b""):
                digest.update(chunk)
                audio_bytes += len(chunk)
        await record_model_egress(
            db_session, owner_user_id, purpose="legacy_transcription",
            provider=provider.get("provider_name") or "unknown",
            model=provider["model"],
            remote=remote,
            packet_hash=digest.hexdigest(), payload_bytes=audio_bytes,
            evidence_items=1, role=ModelRole.TRANSCRIPTION.value,
            operation="transcription",
            # EH: audio egresses only local or all-category
            # consented; the row says which, never "screened".
            sensitive_screening=(
                "media_all_consent" if remote
                else "unscreenable_media_local"),
            media_kind="audio",
            egress_reason=media_egress_reason("audio", remote=remote))
        try:
            with open(file_path, "rb") as audio_file:
                if provider.get("provider_name") == "openrouter":
                    # LiteLLM's transcription adapter does not route OpenRouter STT.
                    model = provider["model"].removeprefix("openrouter/")
                    if "/" not in model:
                        model = f"openai/{model}"
                    client = _async_openai()(
                        api_key=provider.get("api_key"), base_url=provider.get("api_base"),
                        max_retries=0, timeout=60,
                    )
                    response = await client.audio.transcriptions.create(
                        model=model, file=audio_file, **({"language": language} if language else {}),
                    )
                else:
                    import litellm

                    response = await litellm.atranscription(
                        model=provider["model"], file=audio_file, language=language, timeout=60,
                        num_retries=0, api_key=provider.get("api_key"), api_base=provider.get("api_base"),
                    )
            if db_session is not None:
                from app.services.usage_accounting import record_usage

                measured = getattr(response, "usage", None)
                measured = measured if isinstance(measured, dict) else (
                    measured.model_dump() if hasattr(measured, "model_dump") else {})
                cost = measured.get("cost", (getattr(response, "_hidden_params", None) or {}).get("response_cost"))
                await record_usage(db_session, AIUsage(owner_user_id=owner_user_id, source_file_id=source_file_id,
                    operation="transcription", provider=provider.get("provider_name", "unknown"),
                    model=provider["model"], cost=float(cost) if isinstance(cost, (int, float)) else 0,
                    input_tokens=measured.get("input_tokens", measured.get("prompt_tokens", 0)) or 0,
                    output_tokens=measured.get("output_tokens", measured.get("completion_tokens", 0)) or 0,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    data={"request_count": 1, "cost_known": isinstance(cost, (int, float)),
                          "duration_seconds": measured.get("seconds", getattr(response, "duration", None)),
                          "usage": measured, "status": "responded",
                          "pricing": "provider_reported" if isinstance(cost, (int, float)) else "unknown",
                          "token_usage_available": any(isinstance(measured.get(key), int)
                              for key in ("input_tokens", "prompt_tokens", "output_tokens", "completion_tokens"))}))
            return str(response.text)
        except Exception as exc:
            last_error = exc
            if db_session is not None:
                from app.services.usage_accounting import record_usage

                await record_usage(db_session, AIUsage(owner_user_id=owner_user_id, source_file_id=source_file_id,
                    operation="transcription", provider=provider.get("provider_name", "unknown"),
                    model=provider["model"], latency_ms=int((time.monotonic() - started) * 1000),
                    data={"request_count": 1, "status": "failed", "error_type": type(exc).__name__,
                          "cost_known": False, "token_usage_available": False}))
            logger.warning("Transcription provider failed: %s", exc)
    if media_blocked and last_error is None:
        raise SensitiveEgressBlocked(media_blocked)
    raise RuntimeError(f"All transcription providers failed. Last error: {last_error}") from last_error


def _estimate_prompt_tokens(system_prompt: str, user_prompt: UserPrompt) -> int:
    """Pre-flight token estimate; images count at the vision anchor
    (~2.5k tokens/photo), never as base64 text length."""
    if isinstance(user_prompt, str):
        return count_tokens(system_prompt + user_prompt)
    total = count_tokens(system_prompt)
    for part in user_prompt:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "image_url" or "image_url" in part:
            total += 2500
        elif isinstance(part.get("text"), str):
            total += count_tokens(part["text"])
    return total


def _prompt_to_text(system_prompt: str, user_prompt: UserPrompt) -> str:
    if isinstance(user_prompt, str):
        return system_prompt + user_prompt
    return system_prompt + json.dumps(user_prompt, default=str)


def _versioned_cache_key(
    base_key: str | None,
    *,
    role: ModelRole,
    provider: str,
    model: str,
    system_prompt: str,
    user_prompt: UserPrompt,
    response_format: dict[str, Any] | None,
) -> str | None:
    if base_key is None:
        return None
    contract = json.dumps(
        {
            "role": role.value,
            "provider": provider,
            "model": model,
            "prompt": _prompt_to_text(system_prompt, user_prompt),
            "response_format": response_format,
        },
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    )
    return f"{base_key}:v2:{hashlib.sha256(contract.encode()).hexdigest()[:24]}"


def _estimate_cost(provider: str, input_tokens: int, output_tokens: int) -> float:
    # Rates are USD per million tokens. Hack Club access is free to the user;
    # do not present an upstream proxy estimate as money they were charged.
    rates = {
        "hackclub": {"input": 0.0, "output": 0.0},
        "gemini": {"input": 0.075, "output": 0.30},
        "openai": {"input": 1.50, "output": 6.00},
    }
    rate = rates.get(provider)
    if rate is None:
        return 0.0
    return (input_tokens * rate["input"] + output_tokens * rate["output"]) / 1_000_000


def estimate_model_cost(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Use LiteLLM's current model catalogue when provider metadata lacks actual cost."""
    if provider in {"hackclub", "opencode_zen"}:
        return 0.0
    model_name = f"openrouter/{model}" if provider == "openrouter" else model
    try:
        import litellm

        input_cost, output_cost = litellm.cost_per_token(
            model=model_name,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
        )
        return max(0.0, float(input_cost or 0.0) + float(output_cost or 0.0))
    except Exception:
        return _estimate_cost(provider, input_tokens, output_tokens)


def _response_cost(
    response: Any,
    provider: str,
    input_tokens: int,
    output_tokens: int,
    *, model: str | None = None,
) -> float:
    hidden = getattr(response, "_hidden_params", None) or {}
    actual = hidden.get("response_cost")
    if isinstance(actual, (int, float)) and actual >= 0:
        return float(actual)
    return (estimate_model_cost(provider, model, input_tokens, output_tokens) if model
            else _estimate_cost(provider, input_tokens, output_tokens))


def _optional_uuid(value: object | None) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None
