import os
import logging
from pathlib import Path
from dotenv import load_dotenv

# Configure logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Define project root and .env path
SERVICE_ROOT = Path(__file__).parent.parent
DOTENV_PATH = SERVICE_ROOT / '.env'

if DOTENV_PATH.exists():
    load_dotenv(DOTENV_PATH)
    logger.info(f"Loaded .env file from {DOTENV_PATH}")
else:
    logger.info(f".env file not found at {DOTENV_PATH}. Relying on environment variables.")

DEFAULT_MODEL_BY_PROVIDER = {
    "ollama": "llama3.2",
    "openai_compatible": "local-model",
    "openai-compatible": "local-model",
    "openai": "local-model",
    "local_openai": "local-model",
    "gemini": "gemini-2.5-flash",
    "google_gemini": "gemini-2.5-flash",
}


class Settings:
    """Manages application-wide settings and configurations for the processing service."""

    def __init__(self):
        # --- Pluggable LLM Provider Configuration ---
        self.LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
        self.LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "").strip()
        self.OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip()
        self.OPENAI_BASE_URL: str = os.getenv("OPENAI_BASE_URL", "http://localhost:1234/v1").strip()
        self.OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
        self.LLM_TIMEOUT_SECONDS: int = int(os.getenv("LLM_TIMEOUT_SECONDS", "120"))
        self.LLM_MAX_RETRIES: int = int(os.getenv("LLM_MAX_RETRIES", "2"))

        # --- Gemini API (opt-in only when LLM_PROVIDER=gemini) ---
        self.GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")

        # --- Caching (disabled by default for privacy; encrypted when enabled) ---
        self.CACHE_DIR: Path = Path(os.getenv("LLM_CACHE_DIR", str(SERVICE_ROOT / "cache")))
        self.ENABLE_LLM_CACHE: bool = os.getenv("ENABLE_LLM_CACHE", "false").strip().lower() == "true"
        self.CACHE_TTL_HOURS: int = int(os.getenv("CACHE_TTL_HOURS", "24"))
        self.LLM_CACHE_ENCRYPTION_KEY: str = os.getenv("LLM_CACHE_ENCRYPTION_KEY", "")

        # --- Timezone ---
        self.LOCAL_TZ: str = os.getenv("LOCAL_TZ", "America/Vancouver")

        # --- Timeline Enrichment ---
        default_model = DEFAULT_MODEL_BY_PROVIDER.get(self.LLM_PROVIDER, "llama3.2")
        self.ENRICHMENT_MODEL_NAME: str = os.getenv("ENRICHMENT_MODEL_NAME", default_model)
        self.ENRICHMENT_PROMPT_TRUNCATE_LIMIT: int = int(os.getenv("ENRICHMENT_PROMPT_TRUNCATE_LIMIT", "40"))
        self.ENRICHMENT_MIN_DURATION_S: int = int(os.getenv("ENRICHMENT_MIN_DURATION_S", "0"))
        self.AFK_APP_NAME: str = os.getenv("AFK_APP_NAME", "afk")

        # --- Daily Processing Time ---
        self.DAILY_PROCESSING_TIME: str = os.getenv("DAILY_PROCESSING_TIME", "03:00")

        # --- Processing Optimization ---
        self.MIN_EVENTS_FOR_LLM_PROCESSING: int = int(os.getenv("MIN_EVENTS_FOR_LLM_PROCESSING", "20"))

        # --- Gap Filling ---
        self.MIN_GAP_FILL_DURATION_S: int = int(os.getenv("MIN_GAP_FILL_DURATION_S", "900"))

        # --- Project Resolution ---
        self.PROJECT_EMBEDDING_SIZE: int = int(os.getenv("PROJECT_EMBEDDING_SIZE", "128"))
        self.PROJECT_SIMILARITY_THRESHOLD: float = float(os.getenv("PROJECT_SIMILARITY_THRESHOLD", "0.85"))

        # --- PostgreSQL Database ---
        self.POSTGRES_HOST: str = os.getenv("POSTGRES_HOST", "localhost")
        self.POSTGRES_PORT: int = int(os.getenv("POSTGRES_PORT", "5432"))
        self.POSTGRES_USER: str = os.getenv("POSTGRES_USER", "lifelog_user")
        self.POSTGRES_PASSWORD: str = os.getenv("POSTGRES_PASSWORD", "")
        self.POSTGRES_DB: str = os.getenv("POSTGRES_DB", "lifelog_db")

        if self.LLM_PROVIDER in ("gemini", "google_gemini") and (
            not self.GEMINI_API_KEY or self.GEMINI_API_KEY in ("YOUR_API_KEY_HERE", "your_gemini_api_key_here")
        ):
            logger.warning("LLM_PROVIDER is set to 'gemini' but GEMINI_API_KEY is not configured.")

        if self.ENABLE_LLM_CACHE:
            self.CACHE_DIR.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.CACHE_DIR, 0o700)
            except OSError:
                pass
            logger.info("Encrypted LLM caching is ON. Cache directory: %s", self.CACHE_DIR)
        else:
            logger.info("LLM caching is OFF.")

    @property
    def SQLALCHEMY_DATABASE_URL(self) -> str:
        return f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    @property
    def SQLALCHEMY_DATABASE_URL_ASYNC(self) -> str:
        return f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"


settings = Settings()

if __name__ == "__main__":
    logger.info("LLM Provider: %s (model=%s)", settings.LLM_PROVIDER, settings.ENRICHMENT_MODEL_NAME)
    logger.info("Gemini API Key configured: %s", bool(settings.GEMINI_API_KEY))
    logger.info("Local TZ: %s", settings.LOCAL_TZ)
    logger.info("Cache Enabled: %s", settings.ENABLE_LLM_CACHE)
    logger.info("Cache Dir: %s", settings.CACHE_DIR)
    logger.info("Database Host: %s:%s/%s", settings.POSTGRES_HOST, settings.POSTGRES_PORT, settings.POSTGRES_DB)
