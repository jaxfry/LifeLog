import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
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

CommitmentStatus = Literal["suggested", "planned", "in_progress", "completed", "cancelled"]


class CommitmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    description: str | None = None
    status: CommitmentStatus = "planned"
    due_at: datetime | None = None
    not_before: datetime | None = None
    data: dict = Field(default_factory=dict)
    fulfillment_action: Literal["submit", "send", "pay", "deliver"] | None = None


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
    preset: Literal["standard", "instructions", "previous_morning", "previous_evening", "same_morning"]
    timezone: str = Field(default="UTC", max_length=80)


@router.get("/commitments/reminder-default")
async def get_reminder_default(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    profile = await session.scalar(select(PlanningProfile).where(PlanningProfile.owner_user_id == user.id))
    return {"preset": profile.data.get("deadline_reminder", "standard") if profile else "standard"}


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
    profile.data = {**profile.data, "deadline_reminder": body.preset}
    session.add(profile)
    await session.commit()
    return {"preset": body.preset}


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
    daily_capacity_minutes: int = Field(default=120, ge=15, le=1440)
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
    planned_minutes: int | None = Field(default=25, ge=1, le=720)
    step_token: str | None = Field(default=None, min_length=64, max_length=64)


class FocusFinish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "blocked", "abandoned"] = "completed"
    note: str | None = Field(default=None, max_length=4000)
    complete_breakdown_item: bool = False
    complete_commitment: bool = False
    suggestion_helpful: bool | None = None


@router.get("/commitments", response_model=list[Commitment])
async def list_commitments(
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
    return (
        await db_session.execute(statement.offset(pagination.offset).limit(pagination.limit))
    ).scalars().all()


@router.post("/commitments", response_model=Commitment, status_code=201)
async def create_commitment(
    body: CommitmentCreate,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Commitment:
    commitment = Commitment(
        owner_user_id=current_user.id,
        title=body.title,
        description=body.description,
        status=body.status,
        due_at=_normalize_dt(body.due_at),
        not_before=_normalize_dt(body.not_before),
        data={**body.data, "fulfillment_action": body.fulfillment_action or body.data.get("fulfillment_action")},
    )
    _validate_window(commitment)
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
        if key in {"due_date", "deadline_timezone"}:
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

    if await _owned_commitment(db_session, commitment_id, current_user.id) is None:
        raise HTTPException(status_code=404, detail="Commitment not found")
    rows = list((await db_session.execute(select(Notification).where(
        Notification.owner_user_id == current_user.id,
        Notification.commitment_id == commitment_id,
        Notification.kind.in_(REMINDER_KINDS),
    ).order_by(col(Notification.created_at).asc()))).scalars())
    summary = commitment_reminder_summary(rows)
    sync = await client_sync_state(db_session, current_user.id)
    return {"commitment_id": str(commitment_id), **summary,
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
    if commitment.status in {"suggested", "planned"}:
        commitment.status = "in_progress"
        commitment.updated_at = _utcnow()
        db_session.add(commitment)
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
    statement = statement.order_by(col(Notification.scheduled_for).asc())
    return (
        await db_session.execute(statement.offset(pagination.offset).limit(pagination.limit))
    ).scalars().all()


@router.get("/notifications/schedule", response_model=list[Notification])
async def device_schedule(
    client_id: str | None = None,
    db_session: AsyncSession = Depends(get_session), current_user: User = Depends(get_current_user),
) -> list[Notification]:
    """The next device queue, including future alerts previously handed to a phone.

    A fetch is recorded per client, but fetching is not syncing: an alert only
    counts as on the phone when the client acks it after scheduling it
    locally (``POST /notifications/{id}/delivered`` or ``/synced``).
    """
    from sqlalchemy import or_

    from app.services.notifications import cancel_suppressed_class_reminders
    from app.services.reminder_reliability import record_client_sync

    await cancel_suppressed_class_reminders(db_session, owner_user_id=current_user.id)
    active = select(Commitment.id).where(
        Commitment.owner_user_id == current_user.id, Commitment.status.in_(["planned", "in_progress"]),
    )
    rows = list(await db_session.scalars(select(Notification).where(
        Notification.owner_user_id == current_user.id, outstanding_notifications(),
        or_(Notification.commitment_id.is_(None), Notification.commitment_id.in_(active)),
    ).order_by(Notification.scheduled_for, Notification.id).limit(48)))
    await record_client_sync(db_session, current_user.id, client_id=client_id,
                             fetched=True, pending_count=len(rows))
    await db_session.commit()
    return rows


class NotificationAck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str | None = Field(default=None, max_length=120)
    fired_at: datetime | None = None


@router.get("/notifications/ledger")
async def notification_ledger(
    commitment_id: uuid.UUID | None = None,
    state: str | None = None,
    limit: int = 100,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Queryable per-reminder lifecycle: scheduled -> synced -> fired/missed.

    Includes cancelled and dismissed reminders — nothing disappears silently.
    """
    from app.services.reminder_reliability import (
        REMINDER_KINDS,
        client_sync_state,
        ledger_entry,
    )

    statement = select(Notification).where(
        Notification.owner_user_id == current_user.id,
        Notification.kind.in_(REMINDER_KINDS),
    )
    if commitment_id is not None:
        statement = statement.where(Notification.commitment_id == commitment_id)
    rows = list((await db_session.execute(
        statement.order_by(col(Notification.created_at).desc())
        .limit(max(1, min(limit, 500)))
    )).scalars())
    entries = [ledger_entry(row) for row in reversed(rows)]
    if state:
        entries = [entry for entry in entries if entry["state"] == state]
    sync = await client_sync_state(db_session, current_user.id)
    return {**sync, "reminders": entries,
            "missed": [entry for entry in entries if entry["state"] == "missed"],
            "awaiting_phone_sync": [
                entry for entry in entries if entry["state"] == "awaiting_phone_sync"
            ]}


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
    from app.services.reminder_reliability import record_event

    notification = await _owned_notification(db_session, notification_id, current_user.id)
    if notification.status != "dismissed":
        notification.status = "dismissed"
        notification.dismissed_at = _utcnow()
        record_event(notification, "dismissed")
        db_session.add(notification)
        await db_session.commit()
        await db_session.refresh(notification)
    return notification


async def _ack_synced(
    session: AsyncSession, notification: Notification, owner: uuid.UUID,
    client_id: str | None,
) -> Notification:
    """Client scheduled this alert locally: the phone provably has it now."""
    from app.services.reminder_reliability import record_client_sync, record_event, synced_at

    if notification.status in {"cancelled", "dismissed", "failed"}:
        # Acking a dead reminder must not record a phone sync that never
        # happened (it would falsify last_phone_sync_at in the brief).
        raise HTTPException(status_code=409, detail="Reminder is no longer active")
    if notification.status == "pending":
        notification.status = "delivered"
        notification.delivered_at = _utcnow()
        record_event(notification, "synced", client_id=client_id)
        session.add(notification)
    elif notification.status == "delivered" and synced_at(notification) is None:
        record_event(notification, "synced", client_id=client_id)
        session.add(notification)
    await record_client_sync(session, owner, client_id=client_id, acked=True)
    await session.commit()
    await session.refresh(notification)
    return notification


@router.post("/notifications/{notification_id}/delivered", response_model=Notification)
async def mark_notification_delivered(
    notification_id: uuid.UUID,
    body: NotificationAck | None = None,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    """Legacy iOS ack: sent right after scheduling locally, i.e. synced.

    The name is kept for client compatibility; it has never meant the user
    saw the alert. ``/synced`` is the honest alias, ``/fired`` reports firing.
    """
    notification = await _owned_notification(db_session, notification_id, current_user.id)
    return await _ack_synced(db_session, notification, current_user.id,
                             body.client_id if body else None)


@router.post("/notifications/{notification_id}/synced", response_model=Notification)
async def mark_notification_synced(
    notification_id: uuid.UUID,
    body: NotificationAck | None = None,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    notification = await _owned_notification(db_session, notification_id, current_user.id)
    return await _ack_synced(db_session, notification, current_user.id,
                             body.client_id if body else None)


@router.post("/notifications/{notification_id}/fired", response_model=Notification)
async def mark_notification_fired(
    notification_id: uuid.UUID,
    body: NotificationAck | None = None,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Notification:
    """Client reports the local alert actually fired (closes the ledger)."""
    from app.services.reminder_reliability import record_client_sync, record_event

    notification = await _owned_notification(db_session, notification_id, current_user.id)
    if notification.status in {"cancelled", "dismissed"}:
        raise HTTPException(status_code=409, detail="Reminder is no longer active")
    fired_at = _normalize_dt(body.fired_at) if body and body.fired_at else _utcnow()
    if fired_at > _utcnow() + timedelta(minutes=5):
        raise HTTPException(status_code=422, detail="fired_at is in the future")
    if notification.status == "pending":
        notification.status = "delivered"
        notification.delivered_at = notification.delivered_at or fired_at
    if not (notification.payload or {}).get("delivery", {}).get("fired_at"):
        record_event(notification, "fired", at=fired_at,
                     client_id=body.client_id if body else None)
    db_session.add(notification)
    await record_client_sync(db_session, current_user.id,
                             client_id=body.client_id if body else None, acked=True)
    await db_session.commit()
    await db_session.refresh(notification)
    return notification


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
    for controlled in ("note_action_policy", "deadline_reminder"):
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

        suggestion = await suggest_next_step(db_session, commitment, body.planned_minutes or 25)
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
    return (
        await session.execute(
            select(Commitment).where(
                Commitment.id == commitment_id,
                Commitment.owner_user_id == owner_user_id,
            )
        )
    ).scalar_one_or_none()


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
