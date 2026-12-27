import logging
import os
from pathlib import Path
from typing import List
from dotenv import load_dotenv
from pydantic_settings import BaseSettings

# Load environment variables
load_dotenv()

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Manages application-wide settings and configurations for the unified LifeLog server."""

    # API Configuration
    API_V1_STR: str = "/api/v1"
    PROJECT_NAME: str = "LifeLog API"
    VERSION: str = "1.0.0"

    # Database Configuration
    POSTGRES_HOST: str = os.getenv("POSTGRES_HOST", "localhost")
    POSTGRES_PORT: int = int(os.getenv("POSTGRES_PORT", "5432"))
    POSTGRES_USER: str = os.getenv("POSTGRES_USER", "lifelog")
    POSTGRES_PASSWORD: str = os.getenv("POSTGRES_PASSWORD", "lifelogpassword")
    POSTGRES_DB: str = os.getenv("POSTGRES_DB", "lifelog")

    @property
    def SQLALCHEMY_DATABASE_URL(self) -> str:
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    # JWT Configuration
    SECRET_KEY: str = os.getenv("SECRET_KEY", "your-secret-key-change-in-production")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30

    # AI Configuration
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")

    # Scheduling & Timezone Configuration
    LOCAL_TZ: str = os.getenv("LOCAL_TZ", "America/Vancouver")
    DAILY_PROCESSING_TIME: str = os.getenv("DAILY_PROCESSING_TIME", "03:00")

    # Frontend Static Bundle Directory
    FRONTEND_DIST_DIR: str = os.getenv(
        "FRONTEND_DIST_DIR", str(REPO_ROOT / "frontend" / "dist")
    )

    # CORS Configuration
    ALLOWED_ORIGINS_STR: str = os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:8000,http://127.0.0.1:8000,http://localhost:5173,http://127.0.0.1:5173",
    )

    @property
    def ALLOWED_ORIGINS(self) -> List[str]:
        """Returns a list of allowed origins for CORS."""
        if not self.ALLOWED_ORIGINS_STR:
            return []
        return [origin.strip() for origin in self.ALLOWED_ORIGINS_STR.split(",") if origin.strip()]

    # Development settings
    DEBUG: bool = os.getenv("DEBUG", "False").lower() == "true"

    # Single user configuration (this is a single-user system)
    LIFELOG_USERNAME: str = os.getenv("LIFELOG_USERNAME", "admin")
    LIFELOG_PASSWORD: str = os.getenv("LIFELOG_PASSWORD", "admin123")

    class Config:
        case_sensitive = True


settings = Settings()
