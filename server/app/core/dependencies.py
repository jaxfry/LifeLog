import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Query, Security, status
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.database import get_session
from app.core.security import decode_access_token, hash_api_key, verify_password
from app.models.auth import Device, User

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/v1/token", auto_error=False
)
api_key_header_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)


@dataclass(frozen=True)
class CaptureActor:
    """Who is acting on captures, and with what capability.

    A device API key is a capture-only credential: it may create/ingest/
    upload new captures for its owner, but it is never owner-equivalent.
    Reading, listing, exporting, privacy changes (including widening),
    and deletion require the owner's own JWT. Routes that need the owner
    depend on :func:`get_owner_capture_actor`, not this actor directly.
    """

    user: User
    device: Device | None = None

    @property
    def is_device(self) -> bool:
        return self.device is not None

    def require_owner(self) -> User:
        if self.device is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Device keys are capture-only: they can save new captures "
                    "but cannot list, read, export, change privacy, or delete. "
                    "Sign in as the owner for that."
                ),
            )
        return self.user


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_session),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_exception

    payload = decode_access_token(token)
    user_id_raw: str | None = payload.get("sub")
    if not user_id_raw:
        raise credentials_exception

    try:
        user_id = uuid.UUID(user_id_raw)
    except (ValueError, TypeError):
        raise credentials_exception

    user = await session.get(User, user_id)
    if not user or not user.is_active:
        raise credentials_exception
    # Session revocation epoch: logout-all / password change / refresh
    # reuse bump user.token_version; tokens minted before carry a stale
    # ``tv`` (legacy tokens without the claim read as 0) and die here
    # immediately, not at JWT expiry.
    try:
        token_version = int(payload.get("tv") or 0)
    except (ValueError, TypeError):
        raise credentials_exception
    if token_version != (user.token_version or 0):
        raise credentials_exception
    return user


async def get_current_superuser(
    current_user: User = Depends(get_current_user),
) -> User:
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough privileges",
        )
    return current_user


async def verify_device(
    api_key: str = Security(api_key_header_scheme),
    session: AsyncSession = Depends(get_session),
) -> Device:
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key required. Include X-API-Key header.",
        )

    api_key_hash = hash_api_key(api_key)
    statement = select(Device).where(Device.api_key_hash == api_key_hash)
    result = await session.execute(statement)
    device = result.scalars().first()

    if not device or not device.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid API key",
        )
    return device


async def get_capture_actor(
    token: str | None = Depends(oauth2_scheme),
    api_key: str | None = Security(api_key_header_scheme),
    session: AsyncSession = Depends(get_session),
) -> CaptureActor:
    """Authenticate universal capture through either a user token or an owned device key."""
    if token:
        return CaptureActor(user=await get_current_user(token, session))
    if api_key:
        device = await verify_device(api_key, session)
        if device.user_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Device is not assigned to a user",
            )
        user = await session.get(User, device.user_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Device owner is inactive")
        return CaptureActor(user=user, device=device)
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User token or device API key required")


class Pagination:
    def __init__(
        self,
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ):
        self.limit = limit
        self.offset = offset


async def get_owner_capture_actor(
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureActor:
    """Capture actor restricted to the owner JWT (device keys rejected)."""
    actor.require_owner()
    return actor


STEP_UP_PASSWORD_HEADER = "X-LifeLog-Step-Up-Password"


def require_step_up(user: User, password: str | None, *, action: str) -> None:
    """Password re-authentication for high-blast-radius owner actions.

    A stolen access/refresh token alone must not convert into a
    whole-life grant or a full account export. The owner confirms their
    password in the ``X-LifeLog-Step-Up-Password`` header for those
    actions; ordinary owner routes are unaffected.
    """
    verified = False
    if password:
        try:
            verified = verify_password(password, user.hashed_password)
        except (ValueError, TypeError):
            verified = False
    if not verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"step_up_required: confirm your password to {action}. "
                f"Send it in the {STEP_UP_PASSWORD_HEADER} header."
            ),
        )
