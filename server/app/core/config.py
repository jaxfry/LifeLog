from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    # School is inferred + ratified per owner, like any other structure
    # (megaloop AU): it is NOT default-on for a non-school life.
    #   None (default, "auto"): module composed but dormant per owner --
    #     school activates only when the owner ratifies an evidence-backed
    #     proposal, explicitly creates school data, or already has legacy
    #     school rows (migrated, never deleted).
    #   True: operator force-on (legacy deployments): composed and shown
    #     to every owner, exactly the pre-AU behaviour.
    #   False: hard off: no school routes, tables, tools or hooks at all.
    SCHOOL_ENABLED: bool | None = None
    model_config = SettingsConfigDict(
        env_file=ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # App
    APP_NAME: str = "LifeLog"
    APP_VERSION: str = "5.0"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    LOG_FILE: str | None = None

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://lifelog:lifelogpassword@localhost:5432/lifelog_db"
    DATABASE_POOL_SIZE: int = 10
    DATABASE_MAX_OVERFLOW: int = 20
    DATABASE_ECHO: bool = False

    # Redis
    REDIS_URL: str = "redis://localhost:6379"

    # Security
    SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 90
    SOURCE_SECRET_KEY: str | None = None
    SOURCE_SECRET_PREVIOUS_KEYS: str = ""
    # Optional deployment-default OAuth clients for the connector broker.
    # BYO client id per connection (config.oauth_client_id) always wins;
    # for Gmail/Spotify BYO is the expected self-hosted mode. Never set
    # these to a real credential in the repo -- environment only.
    GOOGLE_OAUTH_CLIENT_ID: str | None = None
    GOOGLE_OAUTH_CLIENT_SECRET: str | None = None
    SPOTIFY_OAUTH_CLIENT_ID: str | None = None
    SPOTIFY_OAUTH_CLIENT_SECRET: str | None = None

    # APNs push (CH2): env-gated OFF by default. Token-based auth with a
    # .p8 key from environment only (path or PEM contents) -- never in
    # the repo. Without all of enabled+key id+team id+key, the sender
    # is a no-op and local notifications remain the only channel.
    APNS_ENABLED: bool = False
    APNS_KEY_ID: str | None = None
    APNS_TEAM_ID: str | None = None
    APNS_KEY_PATH: str | None = None
    APNS_KEY_PEM: str | None = None
    # Default topic when a device did not report its bundle id.
    APNS_TOPIC: str = "com.lifelog.ios"

    # CORS
    ALLOWED_HOSTS: str = "localhost,127.0.0.1"
    BACKEND_CORS_ORIGINS: str = "http://localhost:3000,http://localhost:5173"

    # Self-serve account creation (CX). Fail-closed: on an instance
    # that already has accounts, signup is OFF unless the operator
    # explicitly enables it (family/shared instance). The one
    # exception is first-run bootstrap -- with zero accounts there
    # is nobody to pre-make one, so the first person creates their
    # own (and becomes superuser of their own instance). There is
    # no email provider, so there is no email reset: recovery is
    # one-time recovery codes shown once at signup (hashed at rest).
    SELF_SERVE_SIGNUP_ENABLED: bool = False

    # Rate Limiting
    RATE_LIMIT_LOGIN: str = "5/minute"
    RATE_LIMIT_INGEST: str = "60/minute"
    RATE_LIMIT_DEFAULT: str = "100/minute"

    # AI
    OPENCODE_ZEN_API_KEY: str | None = None
    OPENCODE_ZEN_BASE_URL: str = "https://opencode.ai/zen/v1"
    OPENCODE_ZEN_MODEL: str = "deepseek-v4-flash-free"
    OPENROUTER_API_KEY: str | None = None
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    # Comma-separated OpenRouter provider slugs (e.g. ``deepinfra``) to try in
    # order. Empty leaves OpenRouter's default price-based load balancing on.
    OPENROUTER_PROVIDER_ORDER: str = ""
    OPENROUTER_ALLOW_FALLBACKS: bool = True
    HACK_CLUB_AI_API_KEY: str | None = None
    GEMINI_API_KEY: str | None = None
    LITELLM_MODEL: str = "gemini/gemini-flash-latest"
    ASSISTANT_MODEL: str = "deepseek/deepseek-v4-flash"
    GENERAL_MODEL: str | None = None
    VISION_MODEL: str | None = None
    VISION_PROVIDER_ORDER: str = ""
    VISION_ALLOW_FALLBACKS: bool = True
    EXTRACTION_MODEL: str | None = None
    RESOLUTION_MODEL: str | None = None
    SUMMARY_MODEL: str | None = None
    EMBEDDING_MODEL: str = "qwen/qwen3-embedding-8b"
    EMBEDDING_DIMENSIONS: int = 768
    RERANK_MODEL: str | None = None
    TRANSCRIPTION_MODEL: str = "whisper-1"
    TRANSCRIPTION_BACKEND: str = "provider"
    WHISPERX_MODEL: str = "small"
    WHISPERX_DEVICE: str = "cpu"
    WHISPERX_DIARIZATION_TOKEN: str | None = None
    HACK_CLUB_AI_BASE_URL: str = "https://ai.hackclub.com/proxy/v1"
    # DeepSeek-class T1 nightly inference (megaloop BF/BE). No key = stub/
    # queue; retention terms unverified, so remote egress is non-sensitive
    # scopes only (enforced in app.services.model_layer).
    DEEPSEEK_API_KEY: str | None = None
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    DEEPSEEK_MODEL: str = "deepseek-flash"
    # DU Fireworks cheap lanes via Secure Vault helper subprocess
    # (services/fireworks_client.py). The helper path is the whole
    # configuration: the raw key lives in the vault, never in this
    # process/env. Setting it makes Fireworks the cheap-lane client
    # (precedence over DeepSeek-direct: an explicit helper path is an
    # operator decision). Model is pinned; auto/router is refused.
    # DV: reasoning off by default (probe in fireworks_client.py:
    # effort none = valid nightly JSON in 3.5s vs 31s truncated).
    # FIREWORKS_MAX_TOKENS is a ceiling; per-purpose budgets cap below.
    FIREWORKS_HELPER_PATH: str | None = None
    FIREWORKS_MODEL: str = (
        "accounts/fireworks/models/deepseek-v4p1-flash-1214")
    FIREWORKS_MAX_TOKENS: int = 8192
    # GN: 75s bounds a hung helper call (c37 max observed lane
    # latency 16.9s); timeout queues/abstains as before, never
    # invents output. Was 180s -- four hangs ate a whole cell.
    FIREWORKS_TIMEOUT_SECONDS: float = 75.0
    FIREWORKS_REASONING_EFFORT: str = "none"
    # SS stall breaker: after this many consecutive helper
    # timeouts, abstain fast for the cooldown instead of letting
    # every sequential lane call stall to the timeout (c38 day-0
    # hang: ~6 calls x 75s burned a cell with no score).
    FIREWORKS_BREAKER_THRESHOLD: int = 2
    FIREWORKS_BREAKER_COOLDOWN_SECONDS: float = 120.0
    # Model lanes (DI defaults-on): tri-state, env is an override,
    # not the only switch. None (unset, default) = auto: the lane is
    # ON for an owner who ratified the model-lane bundle in product
    # (Settings -> Model, egress packet + caps shown there), unless
    # they switched that lane off. True = operator force-on (legacy).
    # False = operator hard-off kill switch beating ratification.
    # Enabled with no key = stub abstains visibly (on_no_key), never
    # invented output and never silent egress; deterministic fallback
    # carries. Packet walls, ledger-before-call and nested cost caps
    # bind every lane regardless of how it was enabled
    # (services/model_lanes.py).
    MODEL_NIGHTLY_ENABLED: bool | None = None
    MODEL_NIGHTLY_CRON_HOUR: int = 3
    MODEL_NIGHTLY_CRON_MINUTE: int = 45
    MODEL_EXTRACTION_ENABLED: bool | None = None
    MODEL_EXTRACTION_INTERVAL_MINUTES: int = Field(default=15, ge=1, le=1440)
    MODEL_STAKES_ENABLED: bool | None = None
    MODEL_BRIEF_PHRASING_ENABLED: bool | None = None
    MODEL_ASK_PIPELINE_ENABLED: bool | None = None
    ASSISTANT_MAX_REQUESTS: int = 12
    ASSISTANT_MAX_TOOL_CALLS: int = 8
    ASSISTANT_MAX_OUTPUT_TOKENS: int = 2_048
    ASSISTANT_MAX_TOTAL_TOKENS: int = 32_000
    ASSISTANT_REASONING_EFFORT: str = "low"
    AI_REQUEST_TIMEOUT_SECONDS: float = 90.0
    # Image understanding is slower than text-only roles. The worker job timeout
    # below is the hard ceiling; this bounds a single provider attempt.
    VISION_REQUEST_TIMEOUT_SECONDS: float = Field(default=180.0, gt=0, le=900)
    ASSISTANT_RUN_TIMEOUT_SECONDS: float = Field(default=180.0, gt=0, le=900)
    # ARQ defaults to 300s, which is shorter than a large page OCR + memory
    # extraction. Keep background work bounded without truncating valid work.
    WORKER_JOB_TIMEOUT_SECONDS: int = Field(default=900, ge=60, le=3600)
    # OpenRouter accepts max/high/low/none. High is the provider default for the
    # configured reasoning model; OCR needs speed rather than deep reasoning.
    # Extraction/phrasing roles default low (cost/latency vision s4); reserve
    # high for escalation and document runs (DOCUMENT_REASONING_EFFORT).
    OPENROUTER_REASONING_EFFORT: str = "low"
    VISION_REASONING_EFFORT: str = "low"
    # Legacy whole-owner daily cap; None disables only this layer. The nested
    # caps below ship ON (vision s6): a cap that ships off is a dashboard.
    AI_DAILY_BUDGET_USD: float | None = None
    # Nested cost controls (megaloop vision/cost-latency.md s6). Caps nest and
    # the tightest binding cap wins. Set any to None/off to disable that layer
    # by operator ratification; enforcement uses max(charged, shadow) cost.
    AI_BACKGROUND_DAILY_CAP_USD: float | None = Field(default=0.25, gt=0)
    AI_PURPOSE_DAILY_CAP_INTERPRET_USD: float | None = Field(default=0.15, gt=0)
    AI_PURPOSE_DAILY_CAP_EXTRACT_USD: float | None = Field(default=0.15, gt=0)
    AI_PURPOSE_DAILY_CAP_VISION_USD: float | None = Field(default=0.10, gt=0)
    AI_PURPOSE_DAILY_CAP_STT_USD: float | None = Field(default=0.10, gt=0)
    AI_PURPOSE_DAILY_CAP_EMBED_USD: float | None = Field(default=0.05, gt=0)
    AI_PURPOSE_DAILY_CAP_BRIEF_USD: float | None = Field(default=0.05, gt=0)
    AI_PURPOSE_DAILY_CAP_SYNTHESIS_USD: float | None = Field(default=0.05, gt=0)
    AI_PURPOSE_DAILY_CAP_ESCALATE_USD: float | None = Field(default=0.10, gt=0)
    AI_PURPOSE_DAILY_CAP_RECALL_USD: float | None = Field(default=0.10, gt=0)
    AI_PURPOSE_DAILY_CAP_VOICE_USD: float | None = Field(default=0.10, gt=0)
    # Per-run caps for purposes without an existing dedicated setting
    # (interpretation: INTELLIGENCE_RUN_COST_USD, documents: DOCUMENT_MAX_COST_USD).
    AI_VISION_RUN_CAP_USD: float = Field(default=0.05, gt=0)
    AI_SYNTHESIS_RUN_CAP_USD: float = Field(default=0.05, gt=0)
    # Fraction of the monthly ceiling background work may never touch, so the
    # moment of need (recall/voice) is never starved by background spend.
    AI_INTERACTIVE_RESERVE_FRACTION: float = Field(default=0.20, ge=0, lt=1)
    AI_MAX_INTERPRET_RUNS_PER_DAY: int = Field(default=48, ge=1)
    AI_RESERVATION_TTL_SECONDS: int = Field(default=900, ge=30, le=86400)
    # Background interpretation is a base capability, independent of Life Areas.
    INCREMENTAL_INTELLIGENCE_ENABLED: bool = True
    # Periodic longitudinal LLM synthesis (DQ): tri-state like the DI
    # model lanes. None (unset, default) = auto: ON for an owner whose
    # ratification bundle includes memory_synthesis (re-ratification
    # after DQ, or explicit per-lane switch), unless switched off.
    # True = operator force-on (legacy opt-in). False = hard-off.
    # Enabled with no general-provider model configured abstains via
    # the synthesis path's own budget/model errors; deterministic
    # summary fallback carries. See services/model_lanes.py.
    AUTOMATIC_MEMORY_SYNTHESIS_ENABLED: bool | None = None
    INTELLIGENCE_QUIET_SECONDS: int = Field(default=60, ge=0, le=600)
    INTELLIGENCE_MAX_REQUESTS: int = Field(default=6, ge=1, le=12)
    INTELLIGENCE_MAX_TOOL_CALLS: int = Field(default=6, ge=0, le=10)
    INTELLIGENCE_MAX_TOKENS: int = Field(default=64000, ge=1024, le=64000)
    INTELLIGENCE_MAX_OUTPUT_TOKENS: int = Field(default=8192, ge=1024, le=131072)
    INTELLIGENCE_RUN_TIMEOUT_SECONDS: float = Field(default=90, gt=0, le=240)
    # Background interpretation infers obligations and ambiguities from raw
    # evidence. "none" disables reasoning; low keeps latency/cost bounded.
    INTELLIGENCE_REASONING_EFFORT: str = "low"
    INTELLIGENCE_RUN_COST_USD: float = Field(default=0.02, gt=0)
    AI_MONTHLY_WARNING_CAD: float = Field(default=5, gt=0)
    AI_MONTHLY_OPTIONAL_CEILING_CAD: float | None = Field(default=10, gt=0)
    # An explicit operator conversion rate, not a claim of a live exchange rate.
    AI_USD_TO_CAD: float = Field(default=1.4, gt=0)

    @field_validator(
        "AI_MONTHLY_OPTIONAL_CEILING_CAD", "AI_BACKGROUND_DAILY_CAP_USD",
        "AI_PURPOSE_DAILY_CAP_INTERPRET_USD", "AI_PURPOSE_DAILY_CAP_EXTRACT_USD",
        "AI_PURPOSE_DAILY_CAP_VISION_USD", "AI_PURPOSE_DAILY_CAP_STT_USD",
        "AI_PURPOSE_DAILY_CAP_EMBED_USD", "AI_PURPOSE_DAILY_CAP_BRIEF_USD",
        "AI_PURPOSE_DAILY_CAP_SYNTHESIS_USD", "AI_PURPOSE_DAILY_CAP_ESCALATE_USD",
        "AI_PURPOSE_DAILY_CAP_RECALL_USD", "AI_PURPOSE_DAILY_CAP_VOICE_USD",
        mode="before",
    )
    @classmethod
    def parse_optional_ceiling(cls, value: object) -> object:
        if isinstance(value, str) and value.strip().casefold() in {"", "none", "null", "off", "disabled"}:
            return None
        return value

    @field_validator(
        "ASSISTANT_MAX_REQUESTS",
        "ASSISTANT_MAX_TOOL_CALLS",
        "ASSISTANT_MAX_OUTPUT_TOKENS",
        "ASSISTANT_MAX_TOTAL_TOKENS",
        mode="before",
    )
    @classmethod
    def parse_human_integer(cls, value: object) -> object:
        """Allow readable environment values such as ``32,000``."""
        return value.replace(",", "").replace("_", "") if isinstance(value, str) else value

    @field_validator("ASSISTANT_REASONING_EFFORT", "OPENROUTER_REASONING_EFFORT", "VISION_REASONING_EFFORT",
                     "INTELLIGENCE_REASONING_EFFORT", "DOCUMENT_REASONING_EFFORT", mode="before")
    @classmethod
    def validate_reasoning_effort(cls, value: object) -> str:
        effort = str(value).strip().casefold()
        effort = "xhigh" if effort == "max" else effort
        if effort not in {"xhigh", "high", "medium", "low", "minimal", "none"}:
            raise ValueError("Reasoning effort must be xhigh, high, medium, low, minimal, or none")
        return effort

    # Ingestion
    MAX_PAYLOAD_SIZE_MB: int = 10
    INGEST_BATCH_SIZE: int = 500

    # Processing
    SESSION_GAP_MINUTES: int = 30
    # Safety valve only; evidence aggregation, elapsed time, and AFK boundaries
    # are the meaningful episode limits for high-frequency collectors.
    SESSION_MAX_EVENTS: int = 2000
    SESSION_MAX_MINUTES: int = 180
    SESSION_AFK_GAP_MINUTES: int = 10
    SESSIONIZER_INTERVAL_MINUTES: int = 30
    # CB shared-source sweep: quarantine-only, explicit corrections
    # never overridden, held work tracked -- safe unattended, so it
    # ships ON at a conservative half-hour cadence. Disabling it
    # reopens the cue-less-before-detection brief window.
    SHARED_SOURCE_SWEEP_ENABLED: bool = True
    SHARED_SOURCE_SWEEP_INTERVAL_MINUTES: int = Field(default=30, ge=5, le=1440)
    # CM push-plan scheduler: applies the CA whole-cap plan
    # (plan_owner_pushes + displacements) on a timer through the
    # existing delivery paths. Deterministic, no model egress,
    # cap/quiet/night rules enforced by the plan and re-checked at
    # minting, so it ships ON; disabling it returns displacement
    # and provisional/digest minting to owner-activity-only.
    PUSH_PLAN_SCHEDULER_ENABLED: bool = True
    PUSH_PLAN_INTERVAL_MINUTES: int = Field(default=15, ge=5, le=1440)
    PUSH_PLAN_OWNER_LIMIT: int = Field(default=100, ge=1, le=10000)
    PUSH_PLAN_PER_OWNER_LIMIT: int = Field(default=50, ge=1, le=1000)
    SUMMARY_CRON_HOUR: int = 1
    SUMMARY_CRON_MINUTE: int = 0
    # Structure inference (impl J): nightly detector pass + dirty-scope
    # trigger consumption. Deterministic, no model cost.
    INFERENCE_ENABLED: bool = True
    INFERENCE_CRON_HOUR: int = 3
    INFERENCE_CRON_MINUTE: int = 15
    INFERENCE_TRIGGER_INTERVAL_MINUTES: int = 15

    # LLM Caching
    LLM_CACHE_ENABLED: bool = True
    LLM_CACHE_TTL_HOURS: int = 24
    LLM_CACHE_DIR: str = "storage/cache"

    # Artifact intelligence
    ARTIFACT_CHUNK_CHARS: int = 6000
    ARTIFACT_CHUNK_OVERLAP_CHARS: int = 500
    # A 6000-character chunk can produce more than 4096 tokens of JSON; the old
    # ceiling truncated responses mid-object and silently skipped enrichment.
    ARTIFACT_OCR_MAX_TOKENS: int = Field(default=8192, ge=1024, le=131072)
    ARTIFACT_MEMORY_MAX_TOKENS: int = Field(default=16_384, ge=1024, le=131072)
    # Operator ceilings must fit the selected deployment. Documents are kept
    # whole within these bounds; exceeding them is explicit, never page fanout.
    DOCUMENT_CONTEXT_TOKENS: int = Field(default=131072, ge=16384, le=2097152)
    DOCUMENT_MAX_OUTPUT_TOKENS: int = Field(default=32768, ge=8192, le=131072)
    DOCUMENT_MAX_RUN_TOKENS: int = Field(default=262144, ge=32768, le=4194304)
    DOCUMENT_MAX_COST_USD: float = Field(default=0.25, gt=0)
    DOCUMENT_MAX_PAGES: int = Field(default=64, ge=1, le=500)
    DOCUMENT_RUN_TIMEOUT_SECONDS: float = Field(default=240, gt=0, le=600)
    DOCUMENT_REASONING_EFFORT: str = "high"
    MEMORY_AUTO_ACCEPT_CONFIDENCE: float = 0.9
    # Abstention second pass (audit A1): when the reader proposes
    # nothing for a dated capture the regex hint does not recognize
    # (rent, shift swaps, French boards), one cheap model check asks
    # whether anything is owed before staying silent. Bounded to
    # zero-proposal + date-hint captures; regex remains a recall hint.
    ABSTENTION_SECOND_PASS_ENABLED: bool = True
    MAX_ARTIFACT_SIZE_MB: int = 1024
    UPLOAD_SESSION_TTL_HOURS: int = 24
    DEFAULT_REMINDER_LEAD_MINUTES: int = 1440
    # A capture still pending after this long with no live/scheduled job is
    # stuck (worker down, setup incomplete) and must surface loudly instead
    # of looking saved-but-pending forever.
    CAPTURE_STUCK_THRESHOLD_MINUTES: int = Field(default=30, ge=1, le=60 * 24 * 7)


settings = Settings()


def school_module_composed() -> bool:
    """School code/routes/tables exist unless hard-disabled.

    Composed is not active: in the default auto mode activation is
    per-owner and ratified (services/school_activation.py).
    """
    return settings.SCHOOL_ENABLED is not False


def school_force_enabled() -> bool:
    """Operator force-on: legacy default-on behaviour for every owner."""
    return settings.SCHOOL_ENABLED is True
