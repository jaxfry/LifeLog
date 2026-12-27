import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.database import get_session
from app.core.dependencies import Pagination, get_current_user
from app.models.auth import User
from app.models.files import Commitment, CommitmentProgress, Notification, PlanBlock
from app.models.planning import (
    AvailabilityWindow,
    PlanningProfile,
    WorkBreakdownItem,
    WorkSession,
)
from app.services.commitments import (
    apply_deadline_default,
    ensure_due_reminder,
    outstanding_notifications,
    record_schedule_change,
)
from app.services.planning import generate_plan, regenerate_current_plan

router = APIRouter()


async def _with_stale_retry(session: AsyncSession, operation, *, attempts: int = 4):
    """Retry a notification mutation that lost an optimistic-lock race.

    The delivery ledger is JSON on the notification row (and the sync
    registry JSON on the profile); both rows carry version tokens, so a
    concurrent fired-vs-dismiss / ack-vs-ack raises StaleDataError for
    the second writer instead of silently overwriting the first event.
    Rolling back and re-running the whole operation against fresh state
    appends both events. HTTPExceptions (409 etc.) are decisions, not
    races, and are never retried.
    """
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm.exc import StaleDataError

    for attempt in range(attempts):
        try:
            return await operation()
        except (StaleDataError, IntegrityError):
            await session.rollback()
            if attempt == attempts - 1:
                raise
    raise AssertionError("unreachable")  # pragma: no cover


CommitmentStatus = Literal["suggested", "planned", "in_progress", "completed", "cancelled"]


class SubjectRef(BaseModel):
    """Who a commitment is about, when it is not (only) the owner."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["self", "other", "unknown"] = "self"
    label: str | None = Field(default=None, max_length=200)


class CommitmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    description: str | None = None
    status: CommitmentStatus = "planned"
    due_at: datetime | None = None
    not_before: datetime | None = None
    data: dict = Field(default_factory=dict)
    fulfillment_action: Literal["submit", "send", "pay", "deliver"] | None = None
    # Typed commitment shape (interval/window/threshold/owed_to_me/due),
    # validated by app.services.commitment_shapes; rides data["shape"].
    shape: dict | None = None
    subject: SubjectRef | None = None
    time_semantics: Literal[
        "instant", "wall_clock_in_place", "wall_clock_follows_me",
        "date_only", "interval",
    ] | None = None


class NoteActionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["automatic", "review", "off"]
    timezone: str = Field(default="UTC", max_length=80)


@router.get("/commitments/action-policy")
async def read_note_action_policy(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    from app.services.commitments import action_policy

    return {"mode": await action_policy(session, user.id)}


@router.put("/commitments/action-policy")
async def save_note_action_policy(
    body: NoteActionPolicy, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, user.id)
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == user.id,
    ))).scalars().first()
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(body.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(status_code=400, detail="Invalid timezone") from exc
    profile = profile or PlanningProfile(owner_user_id=user.id, timezone=body.timezone)
    profile.data = {**profile.data, "note_action_policy": body.mode}
    session.add(profile)
    await session.commit()
    return {"mode": body.mode}


class ReminderDefault(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # "learned" clears a previously chosen preset, handing timing
    # back to behaviour. It is the only direction the UI offers now
    # that the preset list is gone (REAUDIT-c7 item 9).
    preset: Literal["standard", "instructions", "previous_morning", "previous_evening", "same_morning", "learned"]
    timezone: str = Field(default="UTC", max_length=80)


@router.get("/commitments/reminder-default")
async def get_reminder_default(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    """The one reminder-timing knob, plus what behaviour has taught.

    ``preset`` is what the owner chose (``standard`` when they never
    chose); ``learned`` is the timing derived from snoozes/completions/
    personal day, applied only while no preset has been chosen. PUT a
    preset to override learning — there is no settings maze behind it.
    """
    profile = await session.scalar(select(PlanningProfile).where(PlanningProfile.owner_user_id == user.id))
    chosen = profile.data.get("deadline_reminder") if profile else None
    from app.services.reminder_learning import learned_timing_for_owner

    learned = await learned_timing_for_owner(session, user.id, profile=profile)
    return {
        "preset": chosen or "standard",
        "preset_chosen": chosen is not None,
        "learned": learned.as_dict() if learned else None,
        "learned_applies": bool(learned and chosen is None),
    }


@router.put("/commitments/reminder-default")
async def set_reminder_default(
    body: ReminderDefault, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    from app.core.lifecycle_lock import lock_memory

    try:
        ZoneInfo(body.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(status_code=422, detail="Invalid timezone") from exc
    await lock_memory(session, user.id)
    profile = await session.scalar(select(PlanningProfile).where(PlanningProfile.owner_user_id == user.id))
    profile = profile or PlanningProfile(owner_user_id=user.id, timezone=body.timezone)
    data = {**profile.data}
    if body.preset == "learned":
        data.pop("deadline_reminder", None)
    else:
        data["deadline_reminder"] = body.preset
    profile.data = data
    session.add(profile)
    await session.commit()
    from app.services.reminder_learning import learned_timing_for_owner

    learned = await learned_timing_for_owner(session, user.id, profile=profile)
    chosen = profile.data.get("deadline_reminder")
    return {
        "preset": chosen or "standard",
        "preset_chosen": chosen is not None,
        "learned": learned.as_dict() if learned else None,
        "learned_applies": bool(learned and chosen is None),
    }


class LanguageWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # None clears back to the English default.
    language: Literal["en", "fr"] | None = None
    timezone: str = Field(default="UTC", max_length=80)


@router.get("/planning/language")
async def get_language(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    """The owner's brief/card language (one knob, per person)."""
    from app.services.language import resolve_language

    profile = await session.scalar(select(PlanningProfile).where(PlanningProfile.owner_user_id == user.id))
    language, source = resolve_language(profile.data if profile else None)
    return {"language": language, "source": source, "supported": ["en", "fr"]}


@router.put("/planning/language")
async def put_language(
    body: LanguageWrite,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    from app.core.lifecycle_lock import lock_memory

    try:
        ZoneInfo(body.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(status_code=422, detail="Invalid timezone") from exc
    await lock_memory(session, user.id)
    profile = await session.scalar(select(PlanningProfile).where(PlanningProfile.owner_user_id == user.id))
    profile = profile or PlanningProfile(owner_user_id=user.id, timezone=body.timezone)
    data = dict(profile.data or {})
    if body.language is None:
        data.pop("language", None)
    else:
        data["language"] = body.language
    profile.data = data
    session.add(profile)
    await session.commit()
    return {
        "language": body.language or "en",
        "source": "profile" if body.language else "default",
        "supported": ["en", "fr"],
    }


class CommitmentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=500)
    description: str | None = None
    status: CommitmentStatus | None = None
    due_at: datetime | None = None
    # Date-only deadline (no fictional clock time). Setting it clears due_at;
    # explicit null clears the date. Mutually exclusive with a set due_at.
    due_date: date | None = None
    deadline_timezone: str | None = Field(default=None, max_length=100)
    not_before: datetime | None = None
    shape: dict | None = None
    subject: SubjectRef | None = None
    time_semantics: Literal[
        "instant", "wall_clock_in_place", "wall_clock_follows_me",
        "date_only", "interval",
    ] | None = None


class CommitmentOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["finished", "submitted", "delivered", "paid", "fulfilled"]


class ProgressCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: uuid.UUID | None = None
    amount: float = 1.0
    unit: str = Field(default="observation", min_length=1, max_length=100)
    note: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    observed_at: datetime | None = None


class PlanGenerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_at: datetime
    end_at: datetime
    # None = unknown capacity: inferred from evidence or proposed
    # by the planner, never silently invented as a stated limit.
    daily_capacity_minutes: int | None = Field(default=None, ge=15, le=1440)
    block_minutes: int | None = Field(default=None, ge=5, le=720)


class PlanBlockUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["suggested", "accepted", "completed", "skipped", "cancelled"]


class PlanningProfileWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str = Field(min_length=1, max_length=80)
    daily_capacity_minutes: dict[str, int] = Field(default_factory=dict)
    preferred_block_minutes: list[int] = Field(default_factory=lambda: [5, 15, 25])
    buffer_days: int = Field(default=1, ge=0, le=30)
    quiet_hours: dict[str, str] = Field(default_factory=dict)
    data: dict = Field(default_factory=dict)


class AvailabilityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weekday: int = Field(ge=0, le=6)
    starts_at: time
    ends_at: time
    kind: Literal["available", "blocked", "preferred"] = "available"
    label: str | None = Field(default=None, max_length=120)


class BreakdownCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    parent_id: uuid.UUID | None = None
    position: int = Field(default=0, ge=0)
    estimated_minutes: int = Field(default=15, ge=0, le=1440)


class FocusStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commitment_id: uuid.UUID
    breakdown_item_id: uuid.UUID | None = None
    # None = unknown plan duration; a suggested start may propose
    # one, but it is not recorded as the owner's plan.
    planned_minutes: int | None = Field(default=None, ge=1, le=720)
    step_token: str | None = Field(default=None, min_length=64, max_length=64)


class FocusFinish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "blocked", "abandoned"] = "completed"
    note: str | None = Field(default=None, max_length=4000)
    complete_breakdown_item: bool = False
    complete_commitment: bool = False
    suggestion_helpful: bool | None = None


def _apply_shape_fields(
    commitment: Commitment,
    *,
    shape: dict | None,
    subject: SubjectRef | None,
    time_semantics: str | None,
) -> None:
    """Validate + fold typed shape/subject/time-semantics into data."""
    from app.services.commitment_shapes import (
        normalize_shape_columns,
        validate_shape,
    )

    data = dict(commitment.data or {})
    if shape is not None:
        try:
            validated = validate_shape(shape)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        due_at, not_before, validated = normalize_shape_columns(
            validated,
            due_at=commitment.due_at,
            not_before=commitment.not_before,
            now=_utcnow(),
        )
        commitment.due_at, commitment.not_before = due_at, not_before
        data["shape"] = validated
        if validated["type"] == "interval" and time_semantics is None:
            data.setdefault("time_semantics", "interval")
    if subject is not None:
        data["subject"] = {"kind": subject.kind, "label": subject.label}
    if time_semantics is not None:
        data["time_semantics"] = time_semantics
    commitment.data = data


@router.get("/commitments", response_model=list[Commitment])
async def list_commitments(
    response: Response,
    status_filter: CommitmentStatus | None = None,
    pagination: Pagination = Depends(),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[Commitment]:
    statement = (
        select(Commitment)
        .where(Commitment.owner_user_id == current_user.id)
        .order_by(col(Commitment.due_at).asc(), col(Commitment.created_at).desc())
    )
    if status_filter:
        statement = statement.where(Commitment.status == status_filter)
    rows = list((await db_session.execute(statement)).scalars())
    # EV: held/quarantined/not-mine rows are excluded from the owner
    # list (the attribution card + this count header are the honest
    # exceptions); own suggested rows stay. Filtering precedes
    # pagination so pages never shrink around hidden rows.
    from app.services.shared_device import surface_held_commitment_ids

    held_ids = await surface_held_commitment_ids(
        db_session, current_user.id, rows)
    response.headers["X-Held-Commitments-Count"] = str(len(held_ids))
    visible = [row for row in rows if row.id not in held_ids]
    return visible[pagination.offset:pagination.offset + pagination.limit]


@router.post("/commitments", response_model=Commitment, status_code=201)
async def create_commitment(
    body: CommitmentCreate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Commitment:
    # CA fail-closed: client-supplied stakes/S1 metadata is an
    # assertion, not a classification -- drop it and stamp from
    # proven fields only (tier stays unknown until nightly BQ).
    _client_data = {
        k: v for k, v in body.data.items()
        if k not in {"stakes", "stakes_tier", "s1_metadata"}}
    commitment = Commitment(
        owner_user_id=current_user.id,
        title=body.title,
        description=body.description,
        status=body.status,
        due_at=_normalize_dt(body.due_at),
        not_before=_normalize_dt(body.not_before),
        data={**_client_data, "fulfillment_action": body.fulfillment_action or body.data.get("fulfillment_action")},
    )
    _apply_shape_fields(
        commitment, shape=body.shape, subject=body.subject,
        time_semantics=body.time_semantics,
    )
    # I15 BZxCA: the owner entering planned work themselves is the
    # explicit intent BZ's stale-overdue decay exempts -- without
    # this, an owner-entered owed invoice 12d overdue (unknown tier)
    # silently left the brief. Suggested rows stay unconfirmed.
    if commitment.status in {"planned", "in_progress"}:
        # GE: owner-entered work is explicit by construction; the
        # source stamp is what the obligation breaker reads.
        commitment.data = {**(commitment.data or {}),
                           "user_confirmed": True,
                           "source": "user_entry"}
    _validate_window(commitment)
    from app.services.amendments import stamp_commitment_s1_metadata

    stamp_commitment_s1_metadata(commitment)
    db_session.add(commitment)
    await db_session.flush()
    await apply_deadline_default(db_session, commitment)
    await _sync_notification(db_session, commitment)
    await db_session.commit()
    await db_session.refresh(commitment)
    return commitment


@router.get("/commitments/{commitment_id}", response_model=Commitment)
async def get_commitment(
    commitment_id: uuid.UUID, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> Commitment:
    record = await _owned_commitment(session, commitment_id, user.id)
    if record is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    return record


@router.delete("/commitments/{commitment_id}")
async def forget_commitment_endpoint(
    commitment_id: uuid.UUID, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Forget one commitment entirely; its capture and siblings stay.

    Reminders, brief, workload and export all read commitments, so deletion
    propagates to every surface. Only a content-free audit tombstone remains.
    """
    from app.services.commitment_forget import forget_commitment

    summary = await forget_commitment(session, user.id, commitment_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    await session.commit()
    return summary


@router.post("/commitments/{commitment_id}/keep-memory", response_model=Commitment)
async def keep_memory(
    commitment_id: uuid.UUID, db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Commitment:
    from app.services.commitments import keep_as_memory

    # EV: held rows are unaddressable here too (see _owned_commitment).
    if await _owned_commitment(db_session, commitment_id, current_user.id) is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    try:
        record = await keep_as_memory(db_session, current_user.id, commitment_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    await db_session.commit()
    await db_session.refresh(record)
    return record


@router.patch("/commitments/{commitment_id}", response_model=Commitment)
async def update_commitment(
    commitment_id: uuid.UUID,
    body: CommitmentUpdate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Commitment:
    commitment = await _owned_commitment(db_session, commitment_id, current_user.id)
    if commitment is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    updates = body.model_dump(exclude_unset=True)
    if body.due_date is not None and body.due_at is not None:
        raise HTTPException(status_code=400, detail="Specify either due_date or due_at, not both")
    previous_due_at, previous_not_before = commitment.due_at, commitment.not_before
    previous_due_date = commitment.data.get("due_date")
    if "deadline_timezone" in updates and body.deadline_timezone:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(body.deadline_timezone)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail="Unknown timezone") from exc
        commitment.data = {**commitment.data, "deadline_timezone": body.deadline_timezone}
    if "due_date" in updates:
        if body.due_date is not None:
            commitment.due_at = None
            commitment.data = {**commitment.data, "due_date": body.due_date.isoformat(),
                               "due_local_date": body.due_date.isoformat(),
                               "date_precision": "date", "user_confirmed": True,
                               "date_status": "resolved", "date_flags": [],
                               "date_candidates": [body.due_date.isoformat()],
                               "date_needs_review": False,
                               "date_reason": "date edited by user"}
        elif "due_at" not in updates:
            commitment.data = {**commitment.data, "due_date": None, "due_local_date": None,
                               "date_precision": "unknown",
                               "date_status": "none", "date_flags": [], "date_candidates": [],
                               "date_needs_review": False, "date_reason": "date cleared by user"}
    if "due_at" in updates and body.due_date is None:
        commitment.data = {**commitment.data, "due_date": None, "due_local_date": None,
                           "date_precision": "exact" if body.due_at else "unknown",
                           "date_status": "resolved" if body.due_at else "none",
                           "date_flags": [], "date_needs_review": False,
                           "date_candidates": [body.due_at.date().isoformat()] if body.due_at else [],
                           "date_reason": "date edited by user" if body.due_at else "date cleared by user"}
    for key, value in updates.items():
        if key in {"due_date", "deadline_timezone", "shape", "subject",
                   "time_semantics"}:
            continue
        if key in {"due_at", "not_before"}:
            value = _normalize_dt(value)
        setattr(commitment, key, value)
    if commitment.due_at is not None:
        from zoneinfo import ZoneInfo as _ZoneInfo

        try:
            _zone = _ZoneInfo(str(commitment.data.get("deadline_timezone") or "UTC"))
        except Exception:
            _zone = _ZoneInfo("UTC")
        commitment.data = {**commitment.data, "due_local_date": commitment.due_at.replace(
            tzinfo=UTC).astimezone(_zone).date().isoformat()}
    if body.status == "completed" and commitment.completed_at is None:
        from app.services.commitments import record_outcome

        record_outcome(commitment, "finished", _utcnow())
    elif body.status is not None and body.status != "completed":
        commitment.completed_at = None
    if "shape" in updates or "subject" in updates or "time_semantics" in updates:
        _apply_shape_fields(
            commitment,
            shape=body.shape if "shape" in updates else None,
            subject=body.subject if "subject" in updates else None,
            time_semantics=(
                body.time_semantics if "time_semantics" in updates else None
            ),
        )
    commitment.updated_at = _utcnow()
    _validate_window(commitment)
    await record_schedule_change(db_session, commitment, previous_due_at, previous_not_before,
                                 previous_due_date=previous_due_date)
    db_session.add(commitment)
    if not previous_due_at and not previous_due_date:
        await apply_deadline_default(db_session, commitment)
    await _sync_notification(db_session, commitment)
    await db_session.commit()
    await db_session.refresh(commitment)
    return commitment


class CommitmentReminderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reminder_phrase: str | None = Field(default=None, max_length=200)
    reminder_lead_days: int | None = Field(default=None, ge=0, le=60)
    reminder_lead_minutes: int | None = Field(default=None, ge=0, le=60 * 24 * 60)
    reminder_local_hour: int | None = Field(default=None, ge=0, le=23)
    reminder_at: datetime | None = None
    deadline_timezone: str | None = Field(default=None, max_length=100)
    clear: bool = False


@router.patch("/commitments/{commitment_id}/reminder")
async def update_commitment_reminder(
    commitment_id: uuid.UUID,
    body: CommitmentReminderUpdate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Configure or clear explicit reminder timing for an open commitment."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    from app.services.commitments import parse_reminder_spec

    commitment = await _owned_commitment(db_session, commitment_id, current_user.id)
    if commitment is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    if commitment.status in {"completed", "cancelled"}:
        raise HTTPException(status_code=409, detail="Cannot schedule a reminder on a closed commitment")

    data = dict(commitment.data or {})
    for key in ("reminder_at", "reminder_lead_days", "reminder_lead_minutes", "reminder_local_hour", "reminder_quote"):
        data.pop(key, None)

    data.pop("reminder_default", None)
    data.pop("reminder_instruction_id", None)
    data["reminder_disabled"] = body.clear
    if body.clear:
        data["explicit_reminder_requested"] = False
        commitment.data = data
        commitment.updated_at = _utcnow()
        db_session.add(commitment)
        from app.services.reminder_reliability import record_event

        for stale in (await db_session.execute(select(Notification).where(
            Notification.commitment_id == commitment.id, outstanding_notifications(),
        ))).scalars():
            stale.status = "cancelled"
            record_event(stale, "cancelled", reason="reminder_cleared")
            db_session.add(stale)
        await db_session.commit()
        return {"commitment_id": str(commitment.id), "scheduled_for": None, "cleared": True,
                "state": "none"}

    if body.deadline_timezone:
        try:
            ZoneInfo(body.deadline_timezone)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail="Unknown timezone") from exc
        data["deadline_timezone"] = body.deadline_timezone
    if body.reminder_phrase:
        parsed = parse_reminder_spec(body.reminder_phrase)
        data["reminder_quote"] = body.reminder_phrase
        if "lead_days" in parsed:
            data["reminder_lead_days"] = parsed["lead_days"]
        if "lead_minutes" in parsed:
            data["reminder_lead_minutes"] = parsed["lead_minutes"]
        if "local_hour" in parsed:
            data["reminder_local_hour"] = parsed["local_hour"]
    if body.reminder_lead_days is not None:
        data["reminder_lead_days"] = body.reminder_lead_days
    if body.reminder_lead_minutes is not None:
        data["reminder_lead_minutes"] = body.reminder_lead_minutes
    if body.reminder_local_hour is not None:
        data["reminder_local_hour"] = body.reminder_local_hour
    if body.reminder_at is not None:
        data["reminder_at"] = _normalize_dt(body.reminder_at).isoformat()

    if commitment.due_at is None and not data.get("due_date") and not data.get("reminder_at"):
        raise HTTPException(status_code=400, detail="Set a deadline or exact reminder_at timestamp first")

    data["explicit_reminder_requested"] = True
    data["user_confirmed"] = True
    commitment.data = data
    commitment.updated_at = _utcnow()
    db_session.add(commitment)
    notice = await ensure_due_reminder(
        db_session, commitment, deep_link=f"lifelog://commitments/{commitment.id}"
    )
    await db_session.commit()
    from app.services.reminder_reliability import ledger_entry

    entry = ledger_entry(notice) if notice else None
    return {
        "commitment_id": str(commitment.id),
        "scheduled_for": notice.scheduled_for.isoformat() if notice else None,
        "state": entry["state"] if entry else "none",
        "message": entry["message"] if entry else "No reminder scheduled.",
        "catch_up": entry["catch_up"] if entry else False,
        "overdue": entry["overdue"] if entry else False,
        "cleared": False,
        "reminder_lead_days": data.get("reminder_lead_days"),
        "reminder_lead_minutes": data.get("reminder_lead_minutes"),
        "reminder_local_hour": data.get("reminder_local_hour"),
    }


class ReminderFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Literal["too_early", "too_late", "never"]


@router.post("/commitments/{commitment_id}/reminder-feedback")
async def reminder_feedback(
    commitment_id: uuid.UUID,
    body: ReminderFeedback,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Correct a reminder where it lives: too early / too late / never.

    Replaces the Settings preset maze (REAUDIT-c7 item 9). Too-early
    and too-late move this reminder one rung and record the asked-for
    timing as a learning signal, so future reminders lean that way.
    Never clears only this reminder and teaches nothing — silence
    learned from one dismissal would be the wrong lesson.
    """
    from app.services.reminder_learning import shift_timing
    from app.services.reminder_reliability import ledger_entry, record_event

    commitment = await _owned_commitment(db_session, commitment_id, current_user.id)
    if commitment is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    if commitment.status in {"completed", "cancelled"}:
        raise HTTPException(
            status_code=409,
            detail="Cannot adjust a reminder on a closed commitment")
    data = dict(commitment.data or {})

    if body.label == "never":
        data["reminder_disabled"] = True
        data["explicit_reminder_requested"] = False
        commitment.data = data
        commitment.updated_at = _utcnow()
        db_session.add(commitment)
        for stale in (await db_session.execute(select(Notification).where(
            Notification.commitment_id == commitment.id,
            outstanding_notifications(),
        ))).scalars():
            stale.status = "cancelled"
            record_event(stale, "cancelled", reason="reminder_never")
            db_session.add(stale)
        await db_session.commit()
        return {"commitment_id": str(commitment.id), "label": body.label,
                "scheduled_for": None, "cleared": True, "state": "none"}

    if commitment.due_at is None and not data.get("due_date"):
        raise HTTPException(
            status_code=400,
            detail="Set a deadline first; there is no reminder to adjust")
    current: dict[str, int] | None = None
    if data.get("reminder_lead_minutes") is not None:
        current = {"lead_minutes": int(data["reminder_lead_minutes"])}
    elif data.get("reminder_lead_days") is not None:
        current = {
            "lead_days": int(data["reminder_lead_days"]),
            "local_hour": int(data.get("reminder_local_hour") or 9),
            "local_minute": int(data.get("reminder_local_minute") or 0),
        }
    rung = shift_timing(
        current, body.label, has_due_time=commitment.due_at is not None)
    for key in ("reminder_at", "reminder_lead_days", "reminder_lead_minutes",
                "reminder_local_hour", "reminder_local_minute",
                "reminder_quote", "reminder_default",
                "reminder_instruction_id"):
        data.pop(key, None)
    data.update(rung)
    data["reminder_disabled"] = False
    data["explicit_reminder_requested"] = True
    data["user_confirmed"] = True
    commitment.data = data
    commitment.updated_at = _utcnow()
    db_session.add(commitment)

    # Record the asked-for timing as a learning signal.
    profile = await db_session.scalar(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == current_user.id))
    profile = profile or PlanningProfile(
        owner_user_id=current_user.id,
        timezone=data.get("deadline_timezone") or "UTC")
    if "lead_minutes" in rung and commitment.due_at is not None:
        from zoneinfo import ZoneInfo

        try:
            zone = ZoneInfo(data.get("deadline_timezone") or profile.timezone)
        except Exception:
            zone = ZoneInfo("UTC")
        instant = (commitment.due_at.replace(tzinfo=UTC)
                   - timedelta(minutes=rung["lead_minutes"]))
        local = instant.astimezone(zone)
        local_minutes = local.hour * 60 + local.minute
        lead_days = rung["lead_minutes"] / 1440
    else:
        local_minutes = rung["local_hour"] * 60 + rung.get("local_minute", 0)
        lead_days = float(rung["lead_days"])
    entries = list((profile.data or {}).get("reminder_feedback") or [])
    entries.append({
        "label": body.label,
        "local_minutes": local_minutes,
        "lead_days": lead_days,
        "at": _utcnow().isoformat(),
        "subject_id": str(commitment.subject_id)
        if getattr(commitment, "subject_id", None) else None,
    })
    profile.data = {**(profile.data or {}),
                    "reminder_feedback": entries[-50:]}
    db_session.add(profile)

    notice = await ensure_due_reminder(
        db_session, commitment,
        deep_link=f"lifelog://commitments/{commitment.id}")
    await db_session.commit()
    entry = ledger_entry(notice) if notice else None
    return {
        "commitment_id": str(commitment.id),
        "label": body.label,
        "scheduled_for": notice.scheduled_for.isoformat() if notice else None,
        "state": entry["state"] if entry else "none",
        "cleared": False,
        "timing": rung,
    }


@router.get("/commitments/{commitment_id}/reminder")
async def get_commitment_reminder(
    commitment_id: uuid.UUID,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Is the reminder merely scheduled server-side, or actually on the phone?

    Delivery is a phone-local notification, so ``awaiting_phone_sync`` and
    ``synced_to_phone`` are different promises and are reported distinctly.
    """
    from app.services.reminder_reliability import (
        REMINDER_KINDS,
        client_sync_state,
        commitment_reminder_summary,
        ledger_entry,
    )

    commitment = await _owned_commitment(db_session, commitment_id, current_user.id)
    if commitment is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    rows = list((await db_session.execute(select(Notification).where(
        Notification.owner_user_id == current_user.id,
        Notification.commitment_id == commitment_id,
        Notification.kind.in_(REMINDER_KINDS),
    ).order_by(col(Notification.created_at).asc()))).scalars())
    summary = commitment_reminder_summary(rows)
    data = commitment.data or {}
    tracked_without_reminder = bool(
        summary["state"] == "none" and data.get("auto_activated")
        and (commitment.due_at or data.get("due_date"))
        and not data.get("reminder_disabled")
        and commitment.status in {"planned", "in_progress"}
    )
    if tracked_without_reminder:
        # Auto-tracked work with no reminder must say so, not read as a
        # plain "none" the user has to infer from a missing row.
        decision = data.get("reminder_decision") or {}
        summary["message"] = (
            "Tracked automatically, but no reminder is set for it"
            + (f" ({decision['reason']})." if decision.get("reason") else ".")
            + " Set a reminder if you want an alert."
        )
    sync = await client_sync_state(db_session, current_user.id)
    return {"commitment_id": str(commitment_id), **summary,
            "tracked_without_reminder": tracked_without_reminder,
            "reminder_decision": data.get("reminder_decision"),
            "last_phone_sync_at": sync["last_phone_sync_at"],
            "last_schedule_fetch_at": sync["last_schedule_fetch_at"],
            "clients": sync["clients"],
            "ledger": [ledger_entry(row) for row in rows]}


@router.get("/commitments/{commitment_id}/progress", response_model=list[CommitmentProgress])
async def list_commitment_progress(
    commitment_id: uuid.UUID,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[CommitmentProgress]:
    if await _owned_commitment(db_session, commitment_id, current_user.id) is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    return (
        await db_session.execute(
            select(CommitmentProgress)
            .where(CommitmentProgress.commitment_id == commitment_id)
            .order_by(col(CommitmentProgress.observed_at).asc())
        )
    ).scalars().all()


@router.post("/commitments/{commitment_id}/progress", response_model=CommitmentProgress, status_code=201)
async def record_commitment_progress(
    commitment_id: uuid.UUID,
    body: ProgressCreate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> CommitmentProgress:
    commitment = await _owned_commitment(db_session, commitment_id, current_user.id)
    if commitment is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    if body.event_id is not None:
        from app.models.ingest import Event

        event = await db_session.get(Event, body.event_id)
        if event is None or event.owner_user_id != current_user.id:
            raise HTTPException(status_code=400, detail="Event not found")
    progress = CommitmentProgress(
        owner_user_id=current_user.id,
        commitment_id=commitment.id,
        event_id=body.event_id,
        amount=body.amount,
        unit=body.unit,
        note=body.note,
        confidence=body.confidence,
        observed_at=_normalize_dt(body.observed_at) or _utcnow(),
    )
    db_session.add(progress)
    from app.services.commitment_shapes import apply_progress

    commitment.data = apply_progress(commitment.data or {}, progress.observed_at)
    if commitment.status in {"suggested", "planned"}:
        commitment.status = "in_progress"
    commitment.updated_at = _utcnow()
    db_session.add(commitment)
    await db_session.flush()
    await _sync_notification(db_session, commitment)
    await db_session.commit()
    await db_session.refresh(progress)
    return progress


@router.get("/plan", response_model=list[PlanBlock])
async def list_plan_blocks(
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    pagination: Pagination = Depends(),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[PlanBlock]:
    statement = select(PlanBlock).where(
        PlanBlock.owner_user_id == current_user.id,
        PlanBlock.status != "cancelled",
    )
    if start_at is not None:
        statement = statement.where(PlanBlock.end_at > _normalize_dt(start_at))
    if end_at is not None:
        statement = statement.where(PlanBlock.start_at < _normalize_dt(end_at))
    statement = statement.order_by(col(PlanBlock.start_at).asc())
    # EV: a stale block for a now-held commitment never lists (its
    # rationale can name the held work).
    from app.services.shared_device import open_held_commitment_ids

    held_ids = await open_held_commitment_ids(db_session, current_user.id)
    if held_ids:
        statement = statement.where(
            col(PlanBlock.commitment_id).notin_(list(held_ids)))
    return (
        await db_session.execute(statement.offset(pagination.offset).limit(pagination.limit))
    ).scalars().all()


@router.post("/plan/generate", response_model=list[PlanBlock])
async def generate_suggested_plan(
    body: PlanGenerate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[PlanBlock]:
    try:
        blocks = await generate_plan(
            db_session,
            _normalize_dt(body.start_at),
            _normalize_dt(body.end_at),
            owner_user_id=current_user.id,
            daily_capacity_minutes=body.daily_capacity_minutes,
            block_minutes=body.block_minutes,
        )
        await db_session.commit()
        return blocks
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/plan/{block_id}", response_model=PlanBlock)
async def update_plan_block(
    block_id: uuid.UUID,
    body: PlanBlockUpdate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> PlanBlock:
    block = (
        await db_session.execute(
            select(PlanBlock).where(
                PlanBlock.id == block_id,
                PlanBlock.owner_user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if block is None:
        raise HTTPException(status_code=404, detail="Plan block not found")
    block.status = body.status
    block.updated_at = _utcnow()
    db_session.add(block)
    if body.status == "skipped":
        await db_session.flush()
        await regenerate_current_plan(db_session, current_user.id, changed_at=block.updated_at)
    await db_session.commit()
    await db_session.refresh(block)
    return block


@router.get("/notifications", response_model=list[Notification])
async def list_notifications(
    due_only: bool = False,
    pagination: Pagination = Depends(),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[Notification]:
    from app.services.notifications import cancel_suppressed_class_reminders

    await cancel_suppressed_class_reminders(db_session, owner_user_id=current_user.id)
    await db_session.commit()
    statement = select(Notification).where(
        Notification.owner_user_id == current_user.id,
        Notification.status == "pending",
    )
    if due_only:
        statement = statement.where(Notification.scheduled_for <= _utcnow())
    # EV: pending alerts naming held work never list (hold cancels
    # the held row's own; a plain twin's stale alert is caught here).
    from sqlalchemy import or_ as _or

    from app.services.shared_device import open_held_commitment_ids

    held_ids = await open_held_commitment_ids(db_session, current_user.id)
    if held_ids:
        statement = statement.where(_or(
            Notification.commitment_id.is_(None),
            col(Notification.commitment_id).notin_(list(held_ids))))
    statement = statement.order_by(col(Notification.scheduled_for).asc())
    return (
        await db_session.execute(statement.offset(pagination.offset).limit(pagination.limit))
    ).scalars().all()


@router.get("/notifications/schedule", response_model=list[Notification])
async def device_schedule(
    response: Response,
    client_id: str | None = None,
    client_kind: str | None = None,
    limit: int = Query(default=48, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db_session: AsyncSession = Depends(get_session), current_user: User = Depends(get_current_user),
) -> list[Notification]:
    """The next device queue, including future alerts previously handed to a phone.

    A fetch is recorded per client, but fetching is not syncing: an alert only
    counts as on the phone when a device-bound phone client acks it after
    scheduling it locally (``POST /notifications/{id}/delivered`` or
    ``/synced``; see ``POST /notifications/clients/register``).

    Ordering makes the window slide and keeps a past-due backlog from
    blocking future alerts: unacked future alerts first, then past-due
    late-fire catch-up, then already-acked future alerts (kept so a
    reinstall/re-sync can rebuild the local queue). Acking a page
    therefore surfaces the next unacked page on the following fetch.
    ``X-Total-Count`` / ``X-Truncated`` / ``X-Next-Offset`` headers say
    when more pages exist — truncation is never silent.

    Primary-device routing (c4): once a primary alert phone is elected,
    only it (or an opted-in secondary) receives alerts; other fetches
    return an empty schedule with ``X-Alert-Device`` /
    ``X-Primary-Alert-Device`` headers naming where alerts go, instead
    of a duplicate queue every phone fires. An alert any phone has
    reported fired leaves the schedule entirely — first fired report
    suppresses it everywhere, no re-offer, no re-add.

    Past-due catch-up includes delivered alerts this client never acked
    (per-client ack tracking, bounded to ``REOFFER_WINDOW``, and only
    while no client has reported firing): if the phone that acked an
    alert dies before it fires, the next phone to sync late-fires it
    instead of the alert being presumed-fired forever. Once this client
    acks it, or any client reports it fired, it is not re-offered again.
    """
    from sqlalchemy import and_, case, func, or_

    from app.services.notifications import cancel_suppressed_class_reminders
    from app.services.reminder_reliability import (
        REOFFER_WINDOW,
        record_client_sync,
        resolve_ack_provenance,
        schedule_alert_eligibility,
    )

    await cancel_suppressed_class_reminders(db_session, owner_user_id=current_user.id)
    # AT: a device sync must return a complete queue -- reconcile
    # provisional lead alerts/digest for unratified deadlines first,
    # so protection never waits on an Inbox open or worker cadence.
    # Idempotent and push-budget capped inside the sweep.
    from app.services.escalation import sweep_inbox_escalations

    await sweep_inbox_escalations(db_session, current_user.id)
    provenance = await resolve_ack_provenance(
        db_session, current_user.id, client_id=client_id,
        client_kind=client_kind, device_api_key=x_api_key,
    )
    effective_client_id = provenance["client_id"]
    eligibility = await schedule_alert_eligibility(
        db_session, current_user.id, provenance.get("device_id"),
        claimed_client_id=client_id)
    response.headers["X-Alert-Device"] = eligibility["reason"]
    primary = eligibility.get("primary_alert_device") or {}
    if primary.get("client_id"):
        response.headers["X-Primary-Alert-Device"] = str(primary["client_id"])
    if not eligibility["eligible"]:
        # Secondary phone, not opted in: no duplicate queue. The fetch
        # is still recorded (visible in the ledger registry) and the
        # headers say where alerts go; opting in is one PATCH away.
        response.headers["X-Total-Count"] = "0"
        response.headers["X-Truncated"] = "false"

        owner_id = current_user.id

        async def _record_suppressed_fetch() -> None:
            await record_client_sync(
                db_session, owner_id,
                client_id=effective_client_id,
                client_kind=provenance["kind"],
                provenance=provenance["provenance"],
                fetched=True, pending_count=0)
            await db_session.commit()

        await _with_stale_retry(db_session, _record_suppressed_fetch)
        return []
    active = select(Commitment.id).where(
        Commitment.owner_user_id == current_user.id, Commitment.status.in_(["planned", "in_progress"]),
    )
    now = _utcnow()
    delivery_json = Notification.payload["delivery"]
    never_acked_by_client = True
    if effective_client_id:
        # Per-client acks live in the delivery ledger JSON; the legacy
        # single synced_client_id counts as that client's ack too.
        never_acked_by_client = and_(
            delivery_json["client_acks"][str(effective_client_id)].as_string().is_(None),
            or_(
                delivery_json["synced_client_id"].as_string().is_(None),
                delivery_json["synced_client_id"].as_string() != str(effective_client_id),
            ),
        )
    reoffer = and_(
        Notification.status == "delivered",
        Notification.scheduled_for <= now,
        Notification.scheduled_for >= now - REOFFER_WINDOW,
        delivery_json["fired_at"].as_string().is_(None),
        never_acked_by_client,
    )
    # EV: held work (incl. a plain twin of a held row) never reaches
    # a device queue, even via a stale pre-hold alert.
    from app.services.shared_device import open_held_commitment_ids

    held_ids = await open_held_commitment_ids(db_session, current_user.id)
    conditions = [
        Notification.owner_user_id == current_user.id,
        or_(outstanding_notifications(), reoffer),
        or_(Notification.commitment_id.is_(None), Notification.commitment_id.in_(active)),
        or_(Notification.commitment_id.is_(None),
            col(Notification.commitment_id).notin_(list(held_ids)))
        if held_ids else Notification.owner_user_id == current_user.id,
        # First fired report suppresses everywhere: a fired alert never
        # re-enters any phone's schedule (re-adding a delivered-future
        # row would fire it a second time).
        delivery_json["fired_at"].as_string().is_(None),
    ]
    total = int(await db_session.scalar(
        select(func.count()).select_from(Notification).where(*conditions)
    ) or 0)
    bucket = case(
        (and_(Notification.status == "delivered",
              Notification.scheduled_for > now), 2),
        (Notification.scheduled_for > now, 0),
        else_=1,
    )
    # One-page refill starvation (c3 caps): rows THIS client already
    # acked — phone ack, legacy synced_client_id, or a recorded
    # client_ack from an unregistered install — sort after everything
    # it has not acked, so acking page 1 always surfaces page 2 on the
    # next fetch even for a client that never pages. A reinstall (new
    # client id, acked nothing) still rebuilds from the earliest rows.
    from sqlalchemy import literal

    acked_by_client = case((literal(False), 1), else_=0)
    if effective_client_id:
        cid = str(effective_client_id)
        acked_by_client = case((
            or_(
                delivery_json["client_acks"][cid].as_string().is_not(None),
                delivery_json["synced_client_id"].as_string() == cid,
                delivery_json["last_client_ack"]["client_id"].as_string() == cid,
            ), 1), else_=0)
    rows = list(await db_session.scalars(select(Notification).where(*conditions)
        .order_by(acked_by_client, bucket, Notification.scheduled_for,
                  Notification.id)
        .offset(offset).limit(limit)))
    truncated = offset + len(rows) < total
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Truncated"] = "true" if truncated else "false"
    if truncated:
        response.headers["X-Next-Offset"] = str(offset + len(rows))
    owner_id = current_user.id

    async def _record_fetch() -> None:
        await record_client_sync(db_session, owner_id,
                                 client_id=effective_client_id,
                                 client_kind=provenance["kind"],
                                 provenance=provenance["provenance"],
                                 fetched=True, pending_count=total)
        await db_session.commit()

    await _with_stale_retry(db_session, _record_fetch)
    return rows


class NotificationClientRegister(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(min_length=1, max_length=120)
    client_kind: str | None = Field(default="phone", max_length=40)
    name: str | None = Field(default=None, max_length=200)
    rotate_key: bool = False
    # Alert routing (c4): claim primary explicitly (reinstall/new
    # phone), or opt a secondary phone into receiving alerts too.
    make_primary: bool = False
    alerts_opt_in: bool | None = None
    # APNs (CH2): optional; omitted = untouched, "" token = clear.
    push_token: str | None = Field(default=None, max_length=512)
    push_environment: str | None = Field(default=None, max_length=20)
    push_bundle_id: str | None = Field(default=None, max_length=200)


@router.post("/notifications/clients/register")
async def register_notification_client_endpoint(
    body: NotificationClientRegister,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Bind this phone install to a registered device record.

    Phone acks only count when bound to a registered device (see
    ``resolve_ack_provenance``); this is the enrollment step. The returned
    ``api_key`` is shown once, on creation (or ``rotate_key``); the phone
    stores it and presents it as ``X-API-Key`` on schedule/ack/fired so
    its acks are device-bound rather than self-declared.
    """
    from app.services.reminder_reliability import register_notification_client

    owner_id = current_user.id

    async def _register() -> dict:
        result = await register_notification_client(
            db_session, owner_id, client_id=body.client_id,
            client_kind=body.client_kind, name=body.name,
            rotate_key=body.rotate_key, make_primary=body.make_primary,
            alerts_opt_in=body.alerts_opt_in, push_token=body.push_token,
            push_environment=body.push_environment,
            push_bundle_id=body.push_bundle_id,
        )
        await db_session.commit()
        return result

    try:
        # Concurrent first registrations race the one-primary index;
        # the loser retries and lands as secondary, not a 500.
        return await _with_stale_retry(db_session, _register)
    except ValueError as exc:
        status_code = 422 if str(exc).startswith("push_") else 409
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc


class NotificationClientPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    make_primary: bool = False
    alerts_opt_in: bool | None = None


@router.patch("/notifications/clients/{client_id}")
async def update_notification_client_preferences(
    client_id: str,
    body: NotificationClientPreferences,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Per-device alert routing: opt a secondary in, or move primary."""
    from app.services.reminder_reliability import set_alert_device_preferences

    owner_id = current_user.id

    async def _update() -> dict | None:
        result = await set_alert_device_preferences(
            db_session, owner_id, client_id,
            make_primary=body.make_primary, alerts_opt_in=body.alerts_opt_in)
        await db_session.commit()
        return result

    try:
        result = await _with_stale_retry(db_session, _update)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Notification client not found")
    return result


class NotificationAck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str | None = Field(default=None, max_length=120)
    # Provenance: only a phone/device client ack proves phone sync. A web
    # ack is recorded distinctly and never falsifies the ledger.
    client_kind: str | None = Field(default=None, max_length=40)
    fired_at: datetime | None = None


@router.get("/notifications/ledger")
async def notification_ledger(
    commitment_id: uuid.UUID | None = None,
    state: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Queryable per-reminder lifecycle: scheduled -> synced -> fired/missed.

    Includes cancelled and dismissed reminders — nothing disappears silently.
    The state filter and every count are computed in SQL before the page
    limit, and ``total``/``truncated`` say when the page is not the whole
    ledger.
    """
    from sqlalchemy import func

    from app.services.reminder_reliability import (
        REMINDER_KINDS,
        REMINDER_STATES,
        client_sync_state,
        ledger_entry,
        reminder_state_counts,
        state_condition,
    )

    if state is not None and state not in REMINDER_STATES:
        raise HTTPException(status_code=400, detail=f"Unknown reminder state: {state}")
    base = [Notification.owner_user_id == current_user.id,
            Notification.kind.in_(REMINDER_KINDS)]
    if commitment_id is not None:
        base.append(Notification.commitment_id == commitment_id)
    now = _utcnow()
    filtered = [*base, state_condition(state, now=now)] if state else base
    total = int(await db_session.scalar(
        select(func.count()).select_from(Notification).where(*filtered)
    ) or 0)
    rows = list((await db_session.execute(
        select(Notification).where(*filtered)
        .order_by(col(Notification.created_at).desc(), col(Notification.id).desc())
        .offset(offset).limit(limit)
    )).scalars())
    entries = [ledger_entry(row) for row in reversed(rows)]
    counts = await reminder_state_counts(
        db_session, current_user.id, now=now, commitment_id=commitment_id,
    )

    async def _state_page(name: str) -> list[dict]:
        page = list((await db_session.execute(
            select(Notification).where(*base, state_condition(name, now=now))
            .order_by(col(Notification.scheduled_for).asc(), col(Notification.id).asc())
            .limit(limit)
        )).scalars())
        return [ledger_entry(row) for row in page]

    missed = await _state_page("missed")
    awaiting = await _state_page("awaiting_phone_sync")
    sync = await client_sync_state(db_session, current_user.id)
    return {**sync, "reminders": entries,
            "total": total, "limit": limit, "offset": offset,
            "truncated": offset + len(entries) < total,
            "counts": counts,
            "missed": missed, "missed_count": counts["missed"],
            "missed_truncated": len(missed) < counts["missed"],
            "awaiting_phone_sync": awaiting,
            "awaiting_phone_sync_count": counts["awaiting_phone_sync"],
            "awaiting_phone_sync_truncated": len(awaiting) < counts["awaiting_phone_sync"]}


async def _owned_notification(
    session: AsyncSession, notification_id: uuid.UUID, owner: uuid.UUID,
) -> Notification:
    notification = (await session.execute(select(Notification).where(
        Notification.id == notification_id, Notification.owner_user_id == owner,
    ))).scalars().first()
    if notification is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    return notification


@router.post("/notifications/{notification_id}/dismiss", response_model=Notification)
async def dismiss_notification(
    notification_id: uuid.UUID,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    # Capture the owner id before the retry loop: rollback expires the
    # ORM user, and touching it afterwards raises MissingGreenlet.
    owner_id = current_user.id
    return await _with_stale_retry(
        db_session,
        lambda: _dismiss_notification_once(notification_id, db_session, owner_id))


async def _dismiss_notification_once(
    notification_id: uuid.UUID,
    db_session: AsyncSession,
    owner_id: uuid.UUID,
) -> Notification:
    from app.services.reminder_reliability import record_event

    notification = await _owned_notification(db_session, notification_id, owner_id)
    if notification.status != "dismissed":
        notification.status = "dismissed"
        notification.dismissed_at = _utcnow()
        record_event(notification, "dismissed")
        db_session.add(notification)
        from app.services.attention import PROACTIVE_KINDS, apply_proactive_label

        if notification.kind in PROACTIVE_KINDS and not (
            (notification.payload or {}).get("label")
        ):
            # Terminal feedback label (§9) + topic cooldown on dismissal.
            await apply_proactive_label(db_session, notification, "dismissed")
        await db_session.commit()
        await db_session.refresh(notification)
    return notification


async def _ack_synced(
    session: AsyncSession, notification_id: uuid.UUID, owner: uuid.UUID,
    client_id: str | None, client_kind: str | None = None,
    device_api_key: str | None = None,
) -> Notification:
    """Record an ack with device-bound provenance.

    Only an ack bound to a registered phone device proves the phone
    scheduled the alert: it sets delivered/synced, records the per-client
    ack, and moves last_phone_sync_at. A web, unidentified, or merely
    self-declared-phone ack (``client_kind=phone`` with no registered
    device behind it — the c2 spoof) is recorded distinctly
    (``client_ack``) and leaves the reminder pending/awaiting, so a real
    phone can still fetch it — including late, after its time, where it
    then reads missed instead of a falsified presumed_fired.

    Acks are per-client and idempotent: a second phone acking an
    already-delivered alert is recorded (it was previously invisible),
    while the same phone re-acking on every reconcile adds no new event.
    """
    from app.services.reminder_reliability import (
        client_has_acked,
        record_client_sync,
        record_event,
        resolve_ack_provenance,
        synced_at,
    )

    notification = await _owned_notification(session, notification_id, owner)
    if notification.status in {"cancelled", "dismissed", "failed"}:
        # Acking a dead reminder must not record a phone sync that never
        # happened (it would falsify last_phone_sync_at in the brief).
        raise HTTPException(status_code=409, detail="Reminder is no longer active")
    provenance = await resolve_ack_provenance(
        session, owner, client_id=client_id, client_kind=client_kind,
        device_api_key=device_api_key,
    )
    effective_client_id = provenance["client_id"]
    if provenance["kind"] != "phone":
        record_event(notification, "client_ack", client_id=effective_client_id,
                     client_kind=provenance["kind"],
                     provenance=provenance["provenance"],
                     claimed_client_kind=provenance["claimed_client_kind"])
        session.add(notification)
        await record_client_sync(session, owner, client_id=effective_client_id,
                                 client_kind=provenance["kind"],
                                 provenance=provenance["provenance"],
                                 client_acked=True)
        await session.commit()
        await session.refresh(notification)
        return notification
    if notification.status == "pending":
        notification.status = "delivered"
        notification.delivered_at = _utcnow()
    if not client_has_acked(notification, effective_client_id) \
            or synced_at(notification) is None:
        record_event(notification, "synced", client_id=effective_client_id,
                     client_kind="phone", provenance=provenance["provenance"])
    session.add(notification)
    await record_client_sync(session, owner, client_id=effective_client_id,
                             client_kind="phone",
                             provenance=provenance["provenance"], acked=True)
    await session.commit()
    await session.refresh(notification)
    return notification


@router.post("/notifications/{notification_id}/delivered", response_model=Notification)
async def mark_notification_delivered(
    notification_id: uuid.UUID,
    body: NotificationAck | None = None,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    """Legacy iOS ack: sent right after scheduling locally, i.e. synced.

    The name is kept for client compatibility; it has never meant the user
    saw the alert. ``/synced`` is the honest alias, ``/fired`` reports firing.
    """
    owner_id = current_user.id
    return await _with_stale_retry(db_session, lambda: _ack_synced(
        db_session, notification_id, owner_id,
        body.client_id if body else None,
        body.client_kind if body else None,
        device_api_key=x_api_key))


@router.post("/notifications/{notification_id}/synced", response_model=Notification)
async def mark_notification_synced(
    notification_id: uuid.UUID,
    body: NotificationAck | None = None,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    owner_id = current_user.id
    return await _with_stale_retry(db_session, lambda: _ack_synced(
        db_session, notification_id, owner_id,
        body.client_id if body else None,
        body.client_kind if body else None,
        device_api_key=x_api_key))


@router.post("/notifications/{notification_id}/fired", response_model=Notification)
async def mark_notification_fired(
    notification_id: uuid.UUID,
    body: NotificationAck | None = None,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    owner_id = current_user.id
    return await _with_stale_retry(db_session, lambda: _mark_notification_fired_once(
        notification_id, body, x_api_key, db_session, owner_id))


async def _mark_notification_fired_once(
    notification_id: uuid.UUID,
    body: NotificationAck | None,
    x_api_key: str | None,
    db_session: AsyncSession,
    owner_id: uuid.UUID,
) -> Notification:
    """Client reports the local alert actually fired (closes the ledger).

    Clock skew is recorded, not rejected: a phone whose clock runs ahead
    fires early and reports a future ``fired_at`` — dropping that report
    (422) erased the only evidence the alert showed early. The claimed
    time, server receipt time and their divergence all land in the
    ledger, flagged when they differ by more than five minutes. Only a
    device-bound phone report closes the ledger; a web/unknown/
    self-declared claim is recorded distinctly, like a web ack. One
    bound: a claim more than an hour ahead of receipt is recorded as
    ``fired_future_claim`` and does NOT close the ledger — the reminder
    stays open for missed/presumed logic and a later honest report.

    A fired report for a cancelled/dismissed reminder is recorded as
    ``fired_after_cancel`` (200, state unchanged), not 409-erased: the
    phone held a stale copy (edited/cleared/completed while offline) and
    the user really saw that alert — the ledger must match the device.
    Repeat reports from the same client (iOS re-reports every delivered
    notification each reconcile) do not duplicate the event.
    """
    from app.services.reminder_reliability import (
        CLOCK_SKEW_FLAG,
        FUTURE_FIRED_LIMIT,
        delivery,
        record_client_sync,
        record_event,
        resolve_ack_provenance,
    )
    from app.services.reminder_reliability import fired_at as recorded_fired_at

    notification = await _owned_notification(db_session, notification_id, owner_id)
    received_at = _utcnow()
    claimed = _normalize_dt(body.fired_at) if body and body.fired_at else received_at
    provenance = await resolve_ack_provenance(
        db_session, owner_id,
        client_id=body.client_id if body else None,
        client_kind=body.client_kind if body else None,
        device_api_key=x_api_key,
    )
    effective_client_id = provenance["client_id"]
    skew_seconds = int((claimed - received_at).total_seconds())
    skew = abs(skew_seconds) > CLOCK_SKEW_FLAG.total_seconds() or None
    if claimed - received_at > FUTURE_FIRED_LIMIT:
        # Implausibly future fire claim: keep the evidence, flagged, but
        # the ledger stays open — status, fired_at and per-client fired
        # acks are untouched, so missed catch-up can still surface it.
        record_event(notification, "fired_future_claim", at=claimed,
                     client_id=effective_client_id,
                     client_kind=provenance["kind"],
                     provenance=provenance["provenance"],
                     fired_received_at=received_at.isoformat(),
                     fired_clock_skew_seconds=skew_seconds,
                     clock_skew=True)
        db_session.add(notification)
        await record_client_sync(
            db_session, owner_id,
            client_id=effective_client_id,
            client_kind=provenance["kind"],
            provenance=provenance["provenance"],
            acked=provenance["kind"] == "phone",
            client_acked=provenance["kind"] != "phone")
        await db_session.commit()
        await db_session.refresh(notification)
        return notification
    if provenance["kind"] != "phone":
        record_event(notification, "client_fired_claim", at=claimed,
                     client_id=effective_client_id,
                     client_kind=provenance["kind"],
                     provenance=provenance["provenance"],
                     claimed_client_kind=provenance["claimed_client_kind"],
                     fired_received_at=received_at.isoformat(),
                     fired_clock_skew_seconds=skew_seconds,
                     clock_skew=skew)
        db_session.add(notification)
        await record_client_sync(db_session, owner_id,
                                 client_id=effective_client_id,
                                 client_kind=provenance["kind"],
                                 provenance=provenance["provenance"],
                                 client_acked=True)
        await db_session.commit()
        await db_session.refresh(notification)
        return notification
    if notification.status in {"cancelled", "dismissed", "failed"}:
        already = delivery(notification).get("fired_after_cancel") or {}
        if effective_client_id not in (already.get("client_ids") or []):
            record_event(notification, "fired_after_cancel", at=claimed,
                         client_id=effective_client_id, client_kind="phone",
                         provenance=provenance["provenance"],
                         status_at_report=notification.status,
                         fired_received_at=received_at.isoformat(),
                         fired_clock_skew_seconds=skew_seconds,
                         clock_skew=skew)
            db_session.add(notification)
        await record_client_sync(db_session, owner_id,
                                 client_id=effective_client_id,
                                 client_kind="phone",
                                 provenance=provenance["provenance"], acked=True)
        await db_session.commit()
        await db_session.refresh(notification)
        return notification
    if notification.status == "pending":
        notification.status = "delivered"
        # delivered_at is a server-side receipt stamp; a skewed claimed
        # fire time must not backdate/forward-date it.
        notification.delivered_at = notification.delivered_at or received_at
    if recorded_fired_at(notification) is None:
        record_event(notification, "fired", at=claimed,
                     client_id=effective_client_id, client_kind="phone",
                     provenance=provenance["provenance"],
                     fired_received_at=received_at.isoformat(),
                     fired_clock_skew_seconds=skew_seconds,
                     clock_skew=skew)
    else:
        # A second phone firing the same alert is a real duplicate the
        # user saw; record it per-client instead of dropping it.
        from app.services.reminder_reliability import client_acks

        entry = client_acks(notification).get(str(effective_client_id)) or {}
        if not entry.get("fired_at"):
            record_event(notification, "fired", at=claimed,
                         client_id=effective_client_id, client_kind="phone",
                         provenance=provenance["provenance"],
                         fired_received_at=received_at.isoformat(),
                         fired_clock_skew_seconds=skew_seconds,
                         clock_skew=skew, duplicate=True)
    db_session.add(notification)
    await record_client_sync(db_session, owner_id,
                             client_id=effective_client_id,
                             client_kind="phone",
                             provenance=provenance["provenance"], acked=True)
    await db_session.commit()
    await db_session.refresh(notification)
    return notification


class NotificationSnooze(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Exactly one of minutes / snooze_until; default 10 minutes (the
    # notification-category action). Bounded so a snooze cannot become a
    # silent long-term reschedule.
    minutes: int | None = Field(default=None, ge=1, le=7 * 24 * 60)
    snooze_until: datetime | None = None
    client_id: str | None = Field(default=None, max_length=120)
    client_kind: str | None = Field(default=None, max_length=40)
    idempotency_key: str | None = Field(default=None, max_length=200)


@router.post("/notifications/{notification_id}/snooze",
             response_model=Notification, status_code=201)
async def snooze_notification(
    notification_id: uuid.UUID,
    body: NotificationSnooze | None = None,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    owner_id = current_user.id
    return await _with_stale_retry(db_session, lambda: _snooze_notification_once(
        notification_id, body, x_api_key, db_session, owner_id))


async def _snooze_notification_once(
    notification_id: uuid.UUID,
    body: NotificationSnooze | None,
    x_api_key: str | None,
    db_session: AsyncSession,
    owner_id: uuid.UUID,
) -> Notification:
    """Snooze an alert: create a new reminder row that fires again later.

    The original row keeps its ledger (fired/dismissed/pending) and gains
    a ``snoozed`` event naming the new row; the snooze row is a normal
    reminder (schedule fetch, per-client ack, missed/presumed states all
    apply) keyed ``snooze:<original>:...`` so deadline re-ensure never
    cancels it as superseded. Snoozing a cancelled or dismissed
    reminder (work completed/moved/dismissed) is a 409 — a stale alert
    must not resurrect alerts for closed work. ``idempotency_key`` makes
    double-taps/retries safe, and a 2-minute server dedupe window covers
    double-taps that minted different keys.
    """
    from app.services.reminder_reliability import (
        mark_scheduled,
        record_event,
        resolve_ack_provenance,
    )

    body = body or NotificationSnooze()
    if body.minutes is not None and body.snooze_until is not None:
        raise HTTPException(status_code=422,
                            detail="Give minutes or snooze_until, not both")
    now = _utcnow()
    if body.snooze_until is not None:
        snooze_until = _normalize_dt(body.snooze_until)
        if snooze_until <= now:
            raise HTTPException(status_code=422, detail="snooze_until must be in the future")
        if snooze_until > now + timedelta(days=30):
            raise HTTPException(status_code=422,
                                detail="snooze_until must be within 30 days")
    else:
        snooze_until = now + timedelta(minutes=body.minutes or 10)
    if body.idempotency_key:
        existing = (await db_session.execute(select(Notification).where(
            Notification.owner_user_id == owner_id,
            Notification.idempotency_key == body.idempotency_key,
        ))).scalars().first()
        if existing is not None:
            return existing
    notification = await _owned_notification(db_session, notification_id, owner_id)
    # Dedupe window, regardless of idempotency key: two taps straddling
    # a second boundary minted different keys and two snooze rows (c3
    # disprover). A snooze of this alert created moments ago for about
    # the same time IS this snooze; return it instead of duplicating.
    recent_snooze = (await db_session.execute(select(Notification).where(
        Notification.owner_user_id == owner_id,
        Notification.payload["delivery"]["snooze_of"].as_string()
        == str(notification.id),
        Notification.status.in_(("pending", "delivered")),
        Notification.created_at >= now - timedelta(minutes=2),
        Notification.scheduled_for >= snooze_until - timedelta(minutes=2),
        Notification.scheduled_for <= snooze_until + timedelta(minutes=2),
    ).order_by(col(Notification.created_at).desc()))).scalars().first()
    if recent_snooze is not None:
        return recent_snooze
    if notification.status in {"cancelled", "failed", "dismissed"}:
        # Dismissed included: snooze-after-dismiss resurrecting an alert
        # for work the user explicitly dismissed is the same closed-work
        # resurrection as cancelled (c3 disprover).
        raise HTTPException(
            status_code=409,
            detail="Reminder is no longer active; snoozing it would alert for closed work",
        )
    if notification.commitment_id is not None:
        commitment = await db_session.get(Commitment, notification.commitment_id)
        if commitment is not None and commitment.status in {"completed", "cancelled"}:
            raise HTTPException(
                status_code=409,
                detail="Commitment is closed; snoozing would alert for finished work",
            )
    from app.services.attention import PROACTIVE_KINDS

    is_proactive = notification.kind in PROACTIVE_KINDS
    proactive_payload = dict(notification.payload or {}) if is_proactive else {}
    if is_proactive and int(proactive_payload.get("defer_count") or 0) >= 1:
        # Second defer suppresses (§4.4): drop to pull, start topic cooldown.
        # Explicit reminders keep unlimited snooze — the owner asked for those.
        from app.services.attention import defer_proactive

        suppressed, _ = await defer_proactive(
            db_session, notification, until=snooze_until,
        )
        await db_session.commit()
        await db_session.refresh(suppressed)
        return suppressed
    provenance = await resolve_ack_provenance(
        db_session, owner_id, client_id=body.client_id,
        client_kind=body.client_kind, device_api_key=x_api_key,
    )
    snoozed = Notification(
        owner_user_id=owner_id,
        commitment_id=notification.commitment_id,
        kind=notification.kind,
        idempotency_key=body.idempotency_key or f"snooze:{notification.id}:{uuid.uuid4()}",
        throttle_key=notification.throttle_key,
        channel=notification.channel,
        title=notification.title,
        body=notification.body,
        scheduled_for=snooze_until,
        deep_link=notification.deep_link,
        payload={
            "delivery": {"snooze_of": str(notification.id)},
            **({
                "defer_count": 1,
                "label": "deferred",
                "why_now": proactive_payload.get("why_now"),
                "priority": proactive_payload.get("priority"),
                "topic_key": proactive_payload.get("topic_key"),
                "expires_at": proactive_payload.get("expires_at"),
                "items": proactive_payload.get("items"),
            } if is_proactive else {}),
        },
    )
    mark_scheduled(snoozed, at=now)
    db_session.add(snoozed)
    await db_session.flush()
    if is_proactive:
        notification.payload = {
            **proactive_payload, "defer_count": 1, "label": "deferred",
            "deferred_until": snooze_until.isoformat(),
        }
        db_session.add(notification)
    record_event(notification, "snoozed", at=now,
                 client_id=provenance["client_id"],
                 client_kind=provenance["kind"],
                 provenance=provenance["provenance"],
                 snooze_notification_id=str(snoozed.id),
                 snooze_until=snooze_until.isoformat())
    db_session.add(notification)
    await db_session.commit()
    await db_session.refresh(snoozed)
    return snoozed


@router.get("/planning/profile", response_model=PlanningProfile | None)
async def get_planning_profile(
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> PlanningProfile | None:
    return (
        await db_session.execute(
            select(PlanningProfile).where(PlanningProfile.owner_user_id == current_user.id)
        )
    ).scalars().first()


@router.put("/planning/profile", response_model=PlanningProfile)
async def put_planning_profile(
    body: PlanningProfileWrite,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> PlanningProfile:
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(body.timezone)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid timezone") from exc
    if any(value < 0 or value > 1440 for value in body.daily_capacity_minutes.values()):
        raise HTTPException(status_code=400, detail="Daily capacity must be between 0 and 1440")
    if not body.preferred_block_minutes or any(
        value < 5 or value > 720 for value in body.preferred_block_minutes
    ):
        raise HTTPException(status_code=400, detail="Preferred blocks must be between 5 and 720 minutes")
    profile = await get_planning_profile(db_session, current_user)
    profile = profile or PlanningProfile(owner_user_id=current_user.id, timezone=body.timezone)
    values = body.model_dump()
    values["data"] = {**profile.data, **body.data}
    for controlled in ("note_action_policy", "deadline_reminder",
                       "personal_day", "personal_day_proposal", "language",
                       "roster", "roster_proposal"):
        if controlled in profile.data:
            values["data"][controlled] = profile.data[controlled]
        else:
            values["data"].pop(controlled, None)
    for key, value in values.items():
        setattr(profile, key, value)
    profile.updated_at = _utcnow()
    db_session.add(profile)
    await db_session.commit()
    await db_session.refresh(profile)
    return profile


class PersonalDayWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    boundary_time: str | None = Field(default=None, max_length=5)
    sleep_start: str | None = Field(default=None, max_length=5)
    sleep_end: str | None = Field(default=None, max_length=5)
    digest_offset_minutes: int | None = Field(default=None, ge=0, le=720)
    segments: list[dict] = Field(default_factory=list)
    timezone: str = Field(default="UTC", max_length=80)


def _personal_day_view(profile: PlanningProfile | None) -> dict:
    from app.services.personal_day import anchor_config, resolve_personal_day

    config = anchor_config(profile.data if profile else None)
    timezone_name = profile.timezone if profile else "UTC"
    current = resolve_personal_day(_utcnow(), timezone_name, config)
    return {
        "timezone": timezone_name,
        "anchor": config,
        "proposal": (profile.data or {}).get("personal_day_proposal")
        if profile else None,
        "current": current.as_dict(),
    }


@router.get("/planning/personal-day")
async def get_personal_day(
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Current personal day, ratified anchor, and any pending proposal."""
    profile = await get_planning_profile(db_session, current_user)
    return _personal_day_view(profile)


@router.post("/planning/personal-day/propose")
async def propose_personal_day_endpoint(
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Infer a day anchor from evidence and store it as a proposal.

    Proposing changes nothing: brief/digest keep the current anchor
    (or calendar) until the owner ratifies via PUT .../personal-day.
    """
    from app.services.personal_day import propose_personal_day

    proposal = await propose_personal_day(db_session, current_user.id)
    profile = await get_planning_profile(db_session, current_user)
    if proposal is None:
        return {**_personal_day_view(profile), "proposal": None,
                "reason": "not enough evidence yet"}
    profile = profile or PlanningProfile(
        owner_user_id=current_user.id, timezone="UTC",
    )
    profile.data = {**profile.data, "personal_day_proposal": proposal.as_dict()}
    profile.updated_at = _utcnow()
    db_session.add(profile)
    await db_session.commit()
    return _personal_day_view(profile)


@router.put("/planning/personal-day")
async def put_personal_day(
    body: PersonalDayWrite,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Ratify a personal-day anchor (one tap: accept proposal or correct it).

    With an empty body, ratifies the stored proposal as-is. The anchor
    then drives brief bucketing, digest timing, proactive cap window,
    escalation day, and sleep-window reminder protection.
    """
    from zoneinfo import ZoneInfo

    from app.services.personal_day import validate_anchor_payload

    profile = await get_planning_profile(db_session, current_user)
    payload = body.model_dump(exclude={"timezone"})
    if not payload.get("boundary_time") and not payload.get("segments"):
        proposal = (profile.data or {}).get("personal_day_proposal") if profile else None
        if not proposal:
            raise HTTPException(
                status_code=422,
                detail="boundary_time is required (no stored proposal to ratify)",
            )
        payload = {
            key: proposal.get(key)
            for key in ("boundary_time", "sleep_start", "sleep_end",
                        "confidence", "evidence")
        }
    try:
        config = validate_anchor_payload(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        ZoneInfo(body.timezone)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid timezone") from exc
    profile = profile or PlanningProfile(
        owner_user_id=current_user.id, timezone=body.timezone,
    )
    if profile.timezone != body.timezone and body.timezone != "UTC":
        profile.timezone = body.timezone
    config["ratified_at"] = _utcnow().isoformat()
    data = {**profile.data, "personal_day": config}
    data.pop("personal_day_proposal", None)
    profile.data = data
    profile.updated_at = _utcnow()
    db_session.add(profile)
    await db_session.commit()
    return _personal_day_view(profile)


@router.delete("/planning/personal-day")
async def delete_personal_day(
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Clear the anchor: back to calendar-day bucketing everywhere."""
    profile = await get_planning_profile(db_session, current_user)
    if profile is not None:
        data = dict(profile.data or {})
        data.pop("personal_day", None)
        data.pop("personal_day_proposal", None)
        profile.data = data
        profile.updated_at = _utcnow()
        db_session.add(profile)
        await db_session.commit()
    return _personal_day_view(profile)


@router.get("/planning/availability", response_model=list[AvailabilityWindow])
async def list_availability(
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[AvailabilityWindow]:
    return list(
        (
            await db_session.execute(
                select(AvailabilityWindow)
                .where(AvailabilityWindow.owner_user_id == current_user.id)
                .order_by(AvailabilityWindow.weekday, AvailabilityWindow.starts_at)
            )
        ).scalars().all()
    )


@router.post("/planning/availability", response_model=AvailabilityWindow, status_code=201)
async def create_availability(
    body: AvailabilityCreate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> AvailabilityWindow:
    if body.ends_at <= body.starts_at:
        raise HTTPException(status_code=400, detail="Availability must end after it starts")
    window = AvailabilityWindow(owner_user_id=current_user.id, **body.model_dump())
    db_session.add(window)
    await db_session.commit()
    await db_session.refresh(window)
    return window


@router.get("/commitments/{commitment_id}/breakdown", response_model=list[WorkBreakdownItem])
async def list_breakdown(
    commitment_id: uuid.UUID,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[WorkBreakdownItem]:
    if await _owned_commitment(db_session, commitment_id, current_user.id) is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    return list(
        (
            await db_session.execute(
                select(WorkBreakdownItem)
                .where(
                    WorkBreakdownItem.owner_user_id == current_user.id,
                    WorkBreakdownItem.commitment_id == commitment_id,
                )
                .order_by(WorkBreakdownItem.position)
            )
        ).scalars().all()
    )


@router.post(
    "/commitments/{commitment_id}/breakdown",
    response_model=WorkBreakdownItem,
    status_code=201,
)
async def create_breakdown(
    commitment_id: uuid.UUID,
    body: BreakdownCreate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> WorkBreakdownItem:
    if await _owned_commitment(db_session, commitment_id, current_user.id) is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    if body.parent_id is not None:
        parent = await db_session.get(WorkBreakdownItem, body.parent_id)
        if (
            parent is None
            or parent.owner_user_id != current_user.id
            or parent.commitment_id != commitment_id
        ):
            raise HTTPException(status_code=400, detail="Breakdown parent not found")
    item = WorkBreakdownItem(
        owner_user_id=current_user.id,
        commitment_id=commitment_id,
        origin="user",
        **body.model_dump(),
    )
    db_session.add(item)
    await db_session.commit()
    await db_session.refresh(item)
    return item


@router.get("/focus/active", response_model=WorkSession | None)
async def active_focus(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> WorkSession | None:
    return (await session.execute(select(WorkSession).where(
        WorkSession.owner_user_id == user.id, WorkSession.status == "running",
    ).order_by(WorkSession.started_at.desc()))).scalars().first()


@router.post("/focus/start", response_model=WorkSession, status_code=201)
async def start_focus(
    body: FocusStart,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> WorkSession:
    commitment = await _owned_commitment(db_session, body.commitment_id, current_user.id)
    if commitment is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    running = (
        await db_session.execute(
            select(WorkSession).where(
                WorkSession.owner_user_id == current_user.id,
                WorkSession.status == "running",
            )
        )
    ).scalars().first()
    if running is not None:
        raise HTTPException(status_code=409, detail="A focus session is already running")
    if body.breakdown_item_id is not None:
        item = await db_session.get(WorkBreakdownItem, body.breakdown_item_id)
        if item is None or item.owner_user_id != current_user.id or item.commitment_id != commitment.id:
            raise HTTPException(status_code=400, detail="Breakdown item not found")
    work_session = WorkSession(
        owner_user_id=current_user.id,
        commitment_id=commitment.id,
        breakdown_item_id=body.breakdown_item_id,
        planned_minutes=body.planned_minutes,
        started_at=_utcnow(),
    )
    if commitment.status not in {"planned", "in_progress"} or (commitment.data or {}).get("requires_review"):
        raise HTTPException(status_code=409, detail="Accept or resolve this commitment before starting work")
    if body.step_token:
        from app.services.next_steps import suggest_next_step

        suggestion = await suggest_next_step(db_session, commitment, body.planned_minutes)
        if suggestion["token"] != body.step_token:
            raise HTTPException(status_code=409, detail="The suggested step changed; refresh before starting")
        work_session.data = {"suggested_step": suggestion}
    linked_block = (
        await db_session.execute(
            select(PlanBlock)
            .where(
                PlanBlock.owner_user_id == current_user.id,
                PlanBlock.commitment_id == commitment.id,
                PlanBlock.status.in_(["suggested", "accepted"]),
                PlanBlock.start_at <= work_session.started_at + timedelta(minutes=30),
                PlanBlock.end_at >= work_session.started_at,
            )
            .order_by(PlanBlock.start_at)
        )
    ).scalars().first()
    if linked_block is not None:
        if linked_block.status == "suggested":
            linked_block.status = "accepted"
            linked_block.updated_at = work_session.started_at
            db_session.add(linked_block)
        work_session.data = {**work_session.data, "plan_block_id": str(linked_block.id)}
    commitment.status = "in_progress"
    commitment.updated_at = _utcnow()
    db_session.add(work_session)
    db_session.add(commitment)
    await db_session.commit()
    await db_session.refresh(work_session)
    return work_session


@router.post("/focus/{session_id}/finish", response_model=WorkSession)
async def finish_focus(
    session_id: uuid.UUID,
    body: FocusFinish,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> WorkSession:
    work_session = await db_session.get(WorkSession, session_id)
    if work_session is None or work_session.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    if work_session.status != "running":
        raise HTTPException(status_code=409, detail="Focus session has already ended")
    ended_at = _utcnow()
    work_session.ended_at = ended_at
    work_session.status = body.status
    work_session.note = body.note
    if body.suggestion_helpful is not None:
        work_session.data = {**work_session.data, "suggestion_helpful": body.suggestion_helpful}
    work_session.updated_at = ended_at
    elapsed_minutes = max(int((ended_at - work_session.started_at).total_seconds() // 60), 0)
    if elapsed_minutes > 0:
        db_session.add(
            CommitmentProgress(
                owner_user_id=current_user.id,
                commitment_id=work_session.commitment_id,
                source_type="work_session",
                source_id=work_session.id,
                origin="timer",
                confirmation_state="confirmed",
                deduplication_key=f"work_session:{work_session.id}",
                amount=elapsed_minutes,
                unit="minutes",
                note=body.note,
                confidence=1.0,
                observed_at=ended_at,
            )
        )
    if body.complete_breakdown_item and work_session.breakdown_item_id is not None:
        item = await db_session.get(WorkBreakdownItem, work_session.breakdown_item_id)
        if item is not None and item.owner_user_id == current_user.id:
            item.status = "completed"
            item.updated_at = ended_at
            db_session.add(item)
    if body.complete_commitment:
        if body.status != "completed":
            raise HTTPException(status_code=400, detail="A blocked or abandoned session cannot finish the assignment")
        commitment = await _owned_commitment(db_session, work_session.commitment_id, current_user.id)
        if commitment is not None:
            from app.services.commitments import record_outcome

            record_outcome(commitment, "finished", ended_at)
            commitment.updated_at = ended_at
            db_session.add(commitment)
            await _sync_notification(db_session, commitment)
    linked_block_id = (work_session.data or {}).get("plan_block_id")
    if linked_block_id:
        try:
            linked_block = await db_session.get(PlanBlock, uuid.UUID(str(linked_block_id)))
        except ValueError:
            linked_block = None
        if linked_block is not None and linked_block.owner_user_id == current_user.id:
            linked_block.status = "completed" if body.status == "completed" else "skipped"
            linked_block.updated_at = ended_at
            db_session.add(linked_block)
    db_session.add(work_session)
    await db_session.flush()
    await regenerate_current_plan(db_session, current_user.id, changed_at=ended_at)
    await db_session.commit()
    await db_session.refresh(work_session)
    return work_session


async def _sync_notification(session: AsyncSession, commitment: Commitment) -> None:
    await ensure_due_reminder(session, commitment, deep_link=f"lifelog://commitments/{commitment.id}")


@router.post("/commitments/{commitment_id}/outcome", response_model=Commitment)
async def report_commitment_outcome(
    commitment_id: uuid.UUID, body: CommitmentOutcome,
    session: AsyncSession = Depends(get_session), current_user: User = Depends(get_current_user),
) -> Commitment:
    from app.services.commitments import report_outcome

    record = await _owned_commitment(session, commitment_id, current_user.id)
    if record is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    if record.status == "cancelled":
        raise HTTPException(status_code=409, detail="Commitment is cancelled")
    try:
        await report_outcome(session, record, body.state, _utcnow())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.add(record)
    await _sync_notification(session, record)
    await session.commit()
    return record


async def _owned_commitment(
    session: AsyncSession,
    commitment_id: uuid.UUID,
    owner_user_id: uuid.UUID,
) -> Commitment | None:
    record = (
        await session.execute(
            select(Commitment).where(
                Commitment.id == commitment_id,
                Commitment.owner_user_id == owner_user_id,
            )
        )
    ).scalar_one_or_none()
    if record is None:
        return None
    # EV: a held/quarantined/not-mine row is not addressable through
    # detail or any sibling mutation (patch/outcome/reminder/
    # progress/breakdown/focus/keep-memory) -- 404 like a missing
    # row, so no title leaks and no generic accept can promote it
    # around the attribution decision. DELETE (forget) does not go
    # through here and stays available.
    from app.services.shared_device import surface_held_commitment_ids

    if record.id in await surface_held_commitment_ids(
            session, owner_user_id, [record]):
        return None
    return record


def _normalize_dt(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _validate_window(commitment: Commitment) -> None:
    from app.services.commitments import deadline_boundary

    try:
        if commitment.due_at and commitment.data.get("due_date"):
            raise ValueError("Specify either a due date or an exact due time")
        deadline_boundary(commitment)
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=400, detail="Invalid deadline date or timezone") from exc
    if (
        commitment.due_at is not None
        and commitment.not_before is not None
        and commitment.due_at < commitment.not_before
    ):
        raise HTTPException(status_code=400, detail="due_at must not be before not_before")
