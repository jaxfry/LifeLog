import base64
import os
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


# Production cost 12. LIFELOG_BCRYPT_ROUNDS exists so the test suite
# (synthetic accounts only) does not pay ~250ms per hash; never set it
# in a real deployment. DUMMY_PASSWORD_HASH uses the same cost, so the
# timing-equalization property holds at whatever cost is configured.
_BCRYPT_ROUNDS = int(os.environ.get("LIFELOG_BCRYPT_ROUNDS", "12"))


def hash_password(password: str) -> str:
    return bcrypt.hashpw(
        _bcrypt_input(password), bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)
    ).decode("utf-8")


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


# --- Account creation / recovery (CX) ---------------------------------
# Password policy: length over composition rules (NIST SP 800-63B).
# 12+ characters, not the username, not on a tiny denylist of the
# passwords credential-stuffing tries first. No forced symbols/digits:
# a long passphrase a retiree can actually type beats "P@ssw0rd!".
PASSWORD_MIN_LENGTH = 12
_COMMON_PASSWORDS = frozenset({
    "password1234", "password12345", "123456789012", "qwertyuiop12",
    "letmein12345", "changeme1234", "lifelog12345", "iloveyou1234",
    "admin1234567", "welcome12345",
})


def password_policy_error(password: str, username: str = "") -> str | None:
    """Return a plain-language refusal, or None if acceptable."""
    if len(password) < PASSWORD_MIN_LENGTH:
        return (
            f"Use a longer password — at least {PASSWORD_MIN_LENGTH} "
            "characters. A short sentence you can remember works well."
        )
    if username and password.lower() == username.lower():
        return "Your password cannot be the same as your username."
    if password.lower() in _COMMON_PASSWORDS:
        return "That password is one attackers try first. Pick a different one."
    if len(set(password)) == 1:
        return "That password is one repeated character. Pick a different one."
    return None


# Verified against when a login/recovery names a user that does not
# exist, so "no such account" costs the same bcrypt time as "wrong
# password" and timing does not enumerate accounts (CE residual).
DUMMY_PASSWORD_HASH = hash_password("dummy-password-for-timing-only")

# Recovery codes: 12 characters from a 31-symbol alphabet with the
# look-alikes removed (no 0/O, 1/I/L), grouped XXXX-XXXX-XXXX for
# reading aloud / copying off paper. 60 bits per code: online
# guessing is rate-limited, and the stored SHA-256 hash is not a
# practical offline target at that entropy.
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
RECOVERY_CODE_COUNT = 8


def generate_recovery_code() -> str:
    raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(12))
    return f"{raw[0:4]}-{raw[4:8]}-{raw[8:12]}"


def normalize_recovery_code(code: str) -> str:
    """Accept however the owner typed it off paper: any case, with
    or without dashes/spaces. Look-alikes are NOT folded (the
    alphabet excludes them, so an O typed is a typo, and folding
    would silently widen the accepted space)."""
    return "".join(ch for ch in code.upper() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    return hash_api_key(normalize_recovery_code(code))
