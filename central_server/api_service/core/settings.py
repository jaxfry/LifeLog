import os
import logging
from typing import List
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

logger = logging.getLogger(__name__)

INSECURE_SECRET_VALUES = frozenset({
    "",
    "admin123",
    "password",
    "changeme",
    "your-secret-key-change-in-production",
    "your-super-secret-key-that-is-long-and-random",
    "your-secret-key-here",
    "your_secret_token_here",
    "your_secure_password_here",
})

BCRYPT_HASH_PREFIXES = ("$2a$", "$2b$", "$2y$")


class Settings(BaseSettings):
    """Manages application-wide settings and configurations for the API service."""

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    # API Configuration
    API_V1_STR: str = "/api/v1"
    PROJECT_NAME: str = "LifeLog API"
    VERSION: str = "1.0.0"

    # Database Configuration
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "lifelog"
    POSTGRES_PASSWORD: str = ""
    POSTGRES_DB: str = "lifelog"

    @property
    def SQLALCHEMY_DATABASE_URL(self) -> str:
        return f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    # RabbitMQ Configuration
    RABBITMQ_HOST: str = "localhost"
    RABBITMQ_PORT: int = 5672
    RABBITMQ_USER: str = "user"
    RABBITMQ_PASS: str = ""
    RABBITMQ_QUEUE: str = "lifelog_events_queue"

    # JWT Configuration
    SECRET_KEY: str = ""
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30

    # Ingestion shared bearer token
    INGESTION_AUTH_TOKEN: str = ""

    # AI Configuration (optional when using local LLM providers)
    GEMINI_API_KEY: str = ""

    # CORS Configuration
    ALLOWED_ORIGINS_STR: str = Field(
        default="http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173,http://localhost:8080,http://127.0.0.1:8080",
        validation_alias="ALLOWED_ORIGINS",
    )

    @property
    def ALLOWED_ORIGINS(self) -> List[str]:
        """
        Returns a list of allowed origins for CORS.
        Reads from the ALLOWED_ORIGINS environment variable.
        """
        if not self.ALLOWED_ORIGINS_STR:
            return []
        return [origin.strip() for origin in self.ALLOWED_ORIGINS_STR.split(",") if origin.strip()]

    # Development settings
    DEBUG: bool = False

    # Single user configuration (LIFELOG_PASSWORD must be a bcrypt hash)
    LIFELOG_USERNAME: str = "admin"
    LIFELOG_PASSWORD: str = ""

    def validate_security_settings(self) -> None:
        """
        Validates that required security credentials are explicitly configured
        with non-default values and that LIFELOG_PASSWORD is a bcrypt hash.
        Raises ValueError with actionable remediation instructions on failure.
        """
        errors: List[str] = []

        secret_key = (self.SECRET_KEY or "").strip()
        if not secret_key or secret_key.lower() in INSECURE_SECRET_VALUES:
            errors.append(
                "SECRET_KEY must be set to a strong, non-default secret "
                "(generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\")."
            )

        password_val = (self.LIFELOG_PASSWORD or "").strip()
        if not password_val or password_val.lower() in INSECURE_SECRET_VALUES:
            errors.append(
                "LIFELOG_PASSWORD must be set to a bcrypt password hash and must not be empty or 'admin123' "
                "(generate one with: python -c \"import bcrypt; print(bcrypt.hashpw(b'your-pass', bcrypt.gensalt()).decode())\")."
            )
        elif not password_val.startswith(BCRYPT_HASH_PREFIXES) or len(password_val) < 59:
            errors.append(
                "LIFELOG_PASSWORD must be a valid bcrypt hash (starting with $2a$, $2b$, or $2y$), not plaintext."
            )

        ingestion_token = (self.INGESTION_AUTH_TOKEN or "").strip()
        if not ingestion_token or ingestion_token.lower() in INSECURE_SECRET_VALUES:
            errors.append(
                "INGESTION_AUTH_TOKEN must be set to a strong, non-default bearer token "
                "(placeholder values like 'your_secret_token_here' are rejected)."
            )

        if errors:
            raise ValueError(
                "LifeLog API startup aborted due to insecure or missing security configuration:\n- "
                + "\n- ".join(errors)
            )


settings = Settings()
