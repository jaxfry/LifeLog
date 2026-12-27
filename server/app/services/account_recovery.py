"""Self-serve account creation + recovery-code lifecycle (CX).

Design (no email provider exists, so no email reset is offered or
faked):

- Signup is fail-closed. It is open only when the operator set
  ``SELF_SERVE_SIGNUP_ENABLED`` or when the instance has zero
  accounts (first-run bootstrap: there is nobody to pre-make the
  first account, so its owner creates it and is superuser of their
  own instance). Every later self-serve account is a plain user;
  signup can never mint a superuser on a populated instance.
- Recovery is possession of a one-time code issued at signup.
  Codes are shown once, stored only as SHA-256 hashes, burned on
  use, and burned wholesale on regeneration. Username + code sets
  a new password; every existing session dies with the reset.
- Losing password AND codes has no self-serve path. Only whoever
  runs the server can reset an account, out of band, with server
  access. The UI says exactly that; a helper sitting beside the
  owner gains nothing (they must look away from password/codes and
  keep no copies).
"""

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.core.security import (
    RECOVERY_CODE_COUNT,
    generate_recovery_code,
    hash_recovery_code,
)
from app.models.auth import RecoveryCode, User

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
# Names that would impersonate the system or collide with routes.
RESERVED_USERNAMES = frozenset({
    "admin", "administrator", "root", "system", "lifelog", "support",
    "help", "api", "welcome", "login", "signup", "recover", "me",
})


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_username(raw: str) -> str:
    return raw.strip().lower()


def username_error(username: str) -> str | None:
    """Plain-language refusal for a malformed username, else None.

    Reserved and already-taken names deliberately share one generic
    refusal at the API layer so signup does not confirm which
    usernames exist; only *shape* problems are described here.
    """
    if not _USERNAME_RE.match(username):
        return (
            "Pick a username of 3 to 32 characters: letters, numbers, "
            "dots, dashes or underscores, starting with a letter or number."
        )
    return None


async def signup_state(session: AsyncSession) -> tuple[bool, bool]:
    """(signup_open, first_account). Counts accounts, reveals no names."""
    count = (await session.execute(
        select(func.count()).select_from(User))).scalar_one()
    first = count == 0
    return (first or settings.SELF_SERVE_SIGNUP_ENABLED), first


async def issue_recovery_codes(
    session: AsyncSession, user_id: uuid.UUID
) -> list[str]:
    """Burn every unused code, issue a fresh batch, return plaintext.

    The returned codes are the only copy that will ever exist; the
    caller shows them once. Caller commits.
    """
    await session.execute(
        update(RecoveryCode)
        .where(RecoveryCode.user_id == user_id,
               RecoveryCode.used_at == None)  # noqa: E711
        .values(used_at=_utcnow())
    )
    codes = [generate_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    for code in codes:
        session.add(RecoveryCode(
            user_id=user_id, code_hash=hash_recovery_code(code)))
    return codes


async def remaining_recovery_codes(
    session: AsyncSession, user_id: uuid.UUID
) -> int:
    return (await session.execute(
        select(func.count()).select_from(RecoveryCode).where(
            RecoveryCode.user_id == user_id,
            RecoveryCode.used_at == None,  # noqa: E711
        ))).scalar_one()
