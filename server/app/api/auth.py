from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.core.database import get_session
from app.core.dependencies import (
    STEP_UP_PASSWORD_HEADER,
    get_current_user,
    require_step_up,
)
from app.core.rate_limit import limiter
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_recovery_code,
    hash_refresh_token,
    password_policy_error,
    verify_password,
)
from app.models.auth import RecoveryCode, RefreshToken, User
from app.services.account_recovery import (
    RESERVED_USERNAMES,
    issue_recovery_codes,
    normalize_username,
    remaining_recovery_codes,
    signup_state,
    username_error,
)

router = APIRouter()


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _issue_refresh_token(session: AsyncSession, user_id) -> str:
    token = generate_refresh_token()
    record = RefreshToken(
        user_id=user_id,
        token_hash=hash_refresh_token(token),
        expires_at=_utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    )
    session.add(record)
    return token


async def _revoke_all_sessions(session: AsyncSession, user: User) -> None:
    """Kill every session for ``user``: all refresh tokens revoked and
    the access-token epoch bumped, so outstanding JWTs die at the next
    request instead of living out their expiry. Caller commits."""
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked == False)
        .values(revoked=True, revoked_reason="revoked")
    )
    user.token_version = (user.token_version or 0) + 1
    user.updated_at = _utcnow()
    session.add(user)


class RefreshRequest(BaseModel):
    refresh_token: str


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=1, max_length=1024)


class SignupRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class RecoveryResetRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    recovery_code: str = Field(min_length=1, max_length=64)
    new_password: str = Field(min_length=1, max_length=1024)


async def _find_user(session: AsyncSession, raw_username: str) -> User | None:
    """Exact match first (legacy mixed-case accounts), then the
    normalized lowercase form signup stores, so sign-in is not
    case-sensitive for self-serve accounts."""
    user = (await session.execute(
        select(User).where(User.username == raw_username))).scalars().first()
    if user is None and raw_username != normalize_username(raw_username):
        user = (await session.execute(
            select(User).where(
                User.username == normalize_username(raw_username))
        )).scalars().first()
    return user


@router.post("/token")
@limiter.limit("5/minute")
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    session: AsyncSession = Depends(get_session),
):
    user = await _find_user(session, form_data.username)

    if user is None:
        # Same bcrypt cost as a wrong password: timing must not
        # reveal whether the account exists (CX/CE residual).
        verify_password(form_data.password, DUMMY_PASSWORD_HASH)
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")

    access_token = create_access_token(subject=user.id, token_version=user.token_version or 0)
    refresh_token = _issue_refresh_token(session, user.id)
    await session.commit()
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
    }


# --- Self-serve signup + recovery codes (CX) --------------------------
# No email provider exists, so there is deliberately no email reset
# endpoint and the UI never promises one. Recovery = one-time codes
# issued at signup, shown once, hashed at rest (see
# services/account_recovery.py for the full design + boundaries).

_GENERIC_USERNAME_REFUSAL = (
    "That username can't be used. Try another one."
)
_GENERIC_RECOVERY_REFUSAL = (
    "That username and recovery code don't match an account. "
    "Check both and try again."
)


@router.get("/signup/status")
@limiter.limit("30/minute")
async def signup_status(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Whether account creation is open right now. Reveals only the
    boolean the sign-in/welcome pages need to show or hide the
    create-account door -- no counts, no names."""
    open_, _first = await signup_state(session)
    return {"signup_open": open_}


@router.post("/signup", status_code=status.HTTP_201_CREATED)
@limiter.limit("3/minute")
async def signup(
    request: Request,
    body: SignupRequest,
    session: AsyncSession = Depends(get_session),
):
    """Create your own account (first-run bootstrap, or operator-
    enabled self-serve). Returns a session plus the one-time
    recovery codes -- the only time they are ever shown. A waiting
    welcome draft is untouched here; the client ingests it exactly
    once after signup, same as after sign-in (CJ)."""
    from sqlalchemy.exc import IntegrityError

    from app.services.audit import record_audit

    username = normalize_username(body.username)
    shape = username_error(username)
    if shape:
        raise HTTPException(status_code=400, detail=shape)
    policy = password_policy_error(body.password, username)
    if policy:
        raise HTTPException(status_code=400, detail=policy)

    # Serialize signup on Postgres so two concurrent first-run
    # signups cannot both claim the empty-instance bootstrap.
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        from sqlalchemy import text

        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('lifelog-signup'))"))

    open_, first = await signup_state(session)
    if not open_:
        raise HTTPException(
            status_code=403,
            detail=(
                "Account creation is not open on this LifeLog. "
                "Ask the person who runs it to create your account "
                "or turn on self-serve signup."
            ),
        )
    if username in RESERVED_USERNAMES:
        raise HTTPException(status_code=409, detail=_GENERIC_USERNAME_REFUSAL)
    existing = await _find_user(session, username)
    if existing is not None:
        # Same words as a reserved name: signup must not confirm
        # which usernames already exist.
        raise HTTPException(status_code=409, detail=_GENERIC_USERNAME_REFUSAL)

    user = User(
        username=username,
        hashed_password=hash_password(body.password),
        # Bootstrap owner administers their own instance; self-serve
        # signup on a populated instance never mints a superuser.
        is_superuser=first,
    )
    session.add(user)
    try:
        await session.flush()
        codes = await issue_recovery_codes(session, user.id)
        refresh_token = _issue_refresh_token(session, user.id)
        await record_audit(
            session, owner_user_id=user.id, actor_type="owner",
            action="account_created_self_serve", target_type="account",
            detail={"first_account": first})
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=409, detail=_GENERIC_USERNAME_REFUSAL) from None
    return {
        "access_token": create_access_token(
            subject=user.id, token_version=user.token_version or 0),
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "username": user.username,
        "recovery_codes": codes,
    }


@router.post("/recovery/reset")
@limiter.limit("3/minute")
async def recovery_reset(
    request: Request,
    body: RecoveryResetRequest,
    session: AsyncSession = Depends(get_session),
):
    """Set a new password with username + one unused recovery code.

    Enumeration-safe: unknown username, wrong/used code, code for a
    different account, and inactive account all return the identical
    401, and the bcrypt hash of the new password is computed before
    any of those checks so timing does not separate them either.
    Success burns the code atomically, revokes every session, and
    returns a fresh session for this device."""
    from app.services.audit import record_audit

    policy = password_policy_error(
        body.new_password, normalize_username(body.username))
    if policy:
        raise HTTPException(status_code=400, detail=policy)
    new_hash = hash_password(body.new_password)

    user = await _find_user(session, body.username)
    record = (await session.execute(
        select(RecoveryCode).where(
            RecoveryCode.code_hash == hash_recovery_code(body.recovery_code))
    )).scalars().first()

    if (
        user is None
        or not user.is_active
        or record is None
        or record.user_id != user.id
        or record.used_at is not None
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_GENERIC_RECOVERY_REFUSAL,
        )

    burned = await session.execute(
        update(RecoveryCode)
        .where(RecoveryCode.id == record.id,
               RecoveryCode.used_at == None)  # noqa: E711
        .values(used_at=_utcnow())
    )
    if burned.rowcount != 1:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_GENERIC_RECOVERY_REFUSAL,
        )
    user.hashed_password = new_hash
    await _revoke_all_sessions(session, user)
    refresh_token = _issue_refresh_token(session, user.id)
    remaining = await remaining_recovery_codes(session, user.id)
    await record_audit(
        session, owner_user_id=user.id, actor_type="owner",
        action="password_reset_via_recovery_code", target_type="account",
        detail={"recovery_codes_remaining": remaining})
    await session.commit()
    return {
        "access_token": create_access_token(
            subject=user.id, token_version=user.token_version or 0),
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "username": user.username,
        "recovery_codes_remaining": remaining,
    }


@router.get("/recovery/codes/status")
async def recovery_codes_status(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
):
    return {
        "recovery_codes_remaining": await remaining_recovery_codes(
            session, current_user.id),
    }


@router.post("/recovery/codes/regenerate")
@limiter.limit("3/minute")
async def regenerate_recovery_codes(
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
    step_up_password: str | None = Header(
        default=None, alias=STEP_UP_PASSWORD_HEADER),
):
    """Replace every unused recovery code with a fresh batch, shown
    once. Step-up gated: a stolen session alone cannot mint new
    recovery keys or burn the owner's paper copy."""
    from app.services.audit import record_audit

    require_step_up(current_user, step_up_password,
                    action="regenerate recovery codes")
    codes = await issue_recovery_codes(session, current_user.id)
    await record_audit(
        session, owner_user_id=current_user.id, actor_type="owner",
        action="recovery_codes_regenerated", target_type="account",
        detail={"codes_issued": len(codes)})
    await session.commit()
    return {"recovery_codes": codes, "recovery_codes_remaining": len(codes)}

@router.get("/me")
async def get_me(current_user: User = Depends(get_current_user)):
    return {
        "id": str(current_user.id),
        "username": current_user.username,
        "is_superuser": current_user.is_superuser,
    }


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
):
    """Log out everywhere: revoke all refresh tokens and bump the
    access-token epoch. This is the server-side kill switch a stolen
    refresh/access token previously did not have (finding 3 residual).
    The presenting access token dies with the rest; sign in again."""
    user = await session.get(User, current_user.id)
    if user is not None:
        await _revoke_all_sessions(session, user)
        await session.commit()


@router.post("/revoke-all")
@limiter.limit("3/minute")
async def revoke_all_access(
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
    step_up_password: str | None = Header(
        default=None, alias=STEP_UP_PASSWORD_HEADER),
) -> dict:
    """Panic button (CE): one step-up-gated call kills every credential
    class at once -- sessions (refresh + access epoch), every client
    grant (with its staged proposals invalidated via revoke_grant),
    and every device API key (deactivated). Previously each class had
    its own revoke and a stolen-token incident meant hunting all
    three; password change alone left grants/devices live. Source
    connections/secrets are untouched (disconnect is per-source and
    may erase data); audit-logged content-free. The presenting
    session dies too: sign in again afterwards.
    """
    require_step_up(current_user, step_up_password,
                    action="revoke all access")
    from sqlmodel import col

    from app.models.auth import Device
    from app.models.client_grants import ClientAccessGrant
    from app.services.audit import record_audit
    from app.services.client_grants import revoke_grant

    user = await session.get(User, current_user.id)
    grants = list((await session.execute(
        select(ClientAccessGrant).where(
            ClientAccessGrant.owner_user_id == current_user.id,
            ClientAccessGrant.is_active == True,
        ))).scalars())
    revoked_grants = 0
    for grant in grants:
        if await revoke_grant(session, current_user.id, grant.id):
            revoked_grants += 1
    devices = list((await session.execute(
        select(Device).where(
            Device.user_id == current_user.id,
            col(Device.is_active) == True,
        ))).scalars())
    for device in devices:
        device.is_active = False
        device.is_primary_alert_device = False
        # I15 CExCH: panic button also drops the APNs token/opt-in,
        # so a later reactivation cannot silently resume pushes to
        # a phone the owner just cut off.
        device.alerts_opt_in = False
        device.push_token = None
        device.push_updated_at = _utcnow()
        session.add(device)
    if user is not None:
        await _revoke_all_sessions(session, user)
    await record_audit(
        session, owner_user_id=current_user.id, actor_type="owner",
        action="all_access_revoked", target_type="account",
        detail={"grants_revoked": revoked_grants,
                "devices_deactivated": len(devices),
                "sessions_revoked": True})
    await session.commit()
    return {"grants_revoked": revoked_grants,
            "devices_deactivated": len(devices),
            "sessions_revoked": True}


@router.post("/token/revoke", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("10/minute")
async def revoke_refresh_token(
    request: Request,
    body: RefreshRequest,
    session: AsyncSession = Depends(get_session),
):
    """Revoke one refresh token (single-device logout, incl. when the
    access token already expired). Idempotent and oracle-free: unknown
    tokens get the same 204."""
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(body.refresh_token))
        .values(revoked=True, revoked_reason="revoked")
    )
    await session.commit()


@router.post("/password/change")
@limiter.limit("5/minute")
async def change_password(
    request: Request,
    body: PasswordChangeRequest,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
):
    """Change password (current password required) and revoke every
    existing session, returning a fresh token pair for this device."""
    policy = password_policy_error(body.new_password, current_user.username)
    if policy:
        raise HTTPException(status_code=400, detail=policy)
    user = await session.get(User, current_user.id)
    if user is None or not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect",
        )
    user.hashed_password = hash_password(body.new_password)
    await _revoke_all_sessions(session, user)
    access_token = create_access_token(subject=user.id, token_version=user.token_version)
    refresh_token = _issue_refresh_token(session, user.id)
    await session.commit()
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
    }


@router.post("/token/refresh")
@limiter.limit("10/minute")
async def refresh_token(
    request: Request,
    body: RefreshRequest,
    session: AsyncSession = Depends(get_session),
):
    statement = select(RefreshToken).where(
        RefreshToken.token_hash == hash_refresh_token(body.refresh_token)
    )
    result = await session.execute(statement)
    record = result.scalars().first()

    if not record or record.expires_at < _utcnow():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )

    if record.revoked:
        # Reuse of an already-rotated (but unexpired) refresh
        # token is the classic stolen-token signal: one of the two
        # holders is not the owner. Kill every session for the user
        # rather than only rejecting this presentation.
        if record.revoked_reason == "rotated":
            user = await session.get(User, record.user_id)
            if user is not None:
                await _revoke_all_sessions(session, user)
                await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )

    user = await session.get(User, record.user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")

    # Atomic rotation: exactly one concurrent refresh wins the
    # revoked=False -> True transition; the loser gets 401 instead of
    # a second live token pair (rotation race, finding 3 residual).
    rotated = await session.execute(
        update(RefreshToken)
        .where(RefreshToken.id == record.id, RefreshToken.revoked == False)
        .values(revoked=True, revoked_reason="rotated")
    )
    if rotated.rowcount != 1:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )
    new_refresh_token = _issue_refresh_token(session, user.id)
    await session.commit()

    return {
        "access_token": create_access_token(subject=user.id, token_version=user.token_version or 0),
        "refresh_token": new_refresh_token,
        "token_type": "bearer",
    }
