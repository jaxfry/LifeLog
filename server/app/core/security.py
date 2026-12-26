import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
from jose import JWTError, jwt

from app.core.config import settings


def _bcrypt_input(password: str) -> bytes:
    """bcrypt silently truncates (or, in newer versions, rejects) input
    past 72 bytes, so two passwords differing only after byte 72 would
    collide. Long passwords are pre-hashed to a fixed 44-byte input;
    short ones keep the historical raw form so existing hashes verify.
    """
    raw = password.encode("utf-8")
    if len(raw) <= 72:
        return raw
    return base64.b64encode(hashlib.sha256(raw).digest())


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_bcrypt_input(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        if bcrypt.checkpw(_bcrypt_input(plain_password), hashed_password.encode("utf-8")):
            return True
    except (ValueError, TypeError):
        return False
    # Legacy hashes of >72-byte passwords were made from the truncated
    # raw input; accept that form once so those users can still sign in
    # (and rotate via password change, which rehashes pre-hashed).
    raw = plain_password.encode("utf-8")
    if len(raw) > 72:
        try:
            return bcrypt.checkpw(raw[:72], hashed_password.encode("utf-8"))
        except (ValueError, TypeError):
            return False
    return False


def create_access_token(
    subject: Any, expires_delta: timedelta | None = None, token_version: int = 0
) -> str:
    expire = datetime.now(UTC) + (
        expires_delta or timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    )
    to_encode = {"exp": expire, "sub": str(subject), "tv": int(token_version)}
    return jwt.encode(
        to_encode, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM
    )


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(
            token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
        )
    except JWTError:
        return {}


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    return hash_api_key(token)
