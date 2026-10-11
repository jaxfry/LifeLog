"""Secret-safe operational and School capability readiness checks."""

import shutil
import tempfile
from pathlib import Path

from app.core.files import UPLOAD_DIR


def storage_readiness(path: Path = UPLOAD_DIR) -> dict[str, object]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".lifelog-ready-", dir=path):
            pass
        usage = shutil.disk_usage(path)
        free_gb = round(usage.free / (1024**3), 2)
        return {
            "status": "ok" if free_gb >= 5 else "low_space",
            "writable": True,
            "free_gb": free_gb,
        }
    except OSError:
        return {"status": "unwritable", "writable": False, "free_gb": None}


def ai_provider_configured() -> bool:
    from app.core.config import settings

    return any(
        (
            settings.OPENCODE_ZEN_API_KEY,
            settings.OPENROUTER_API_KEY,
            settings.HACK_CLUB_AI_API_KEY,
            settings.GEMINI_API_KEY,
        )
    )
