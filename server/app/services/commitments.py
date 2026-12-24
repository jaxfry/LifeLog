import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.files import Commitment, Notification, PlanBlock
from app.models.planning import PlanningProfile


def record_outcome(commitment: Commitment, state: str, at: datetime, *, verified: bool = False) -> None:
    """Separate preparation, delivery reports, and independently verified fulfillment."""
    if state not in {"finished", "submitted", "delivered", "paid", "fulfilled"}:
        raise ValueError("Unknown commitment outcome")
    action = (commitment.data or {}).get("fulfillment_action")
    delivered_states = {"submit": "submitted", "send": "delivered", "deliver": "delivered", "pay": "paid"}
    if action and state not in {"finished", "fulfilled", delivered_states.get(action)}:
        raise ValueError("This outcome does not fulfill the required action")
    receipt = {"state": state, "observed_at": at.isoformat(), "verified": verified,
               "reported_by": "source" if verified else "user"}
    waiting = state == "finished" and bool(action)
    commitment.data = {**commitment.data, "work_state": "prepared" if waiting else "finished",
                       "fulfillment_pending": waiting, "completion_verification": receipt,
                       "completion_history": [*(commitment.data.get("completion_history") or []), receipt]}
    commitment.status = "in_progress" if waiting else "completed"
    commitment.completed_at = None if waiting else at
    commitment.updated_at = datetime.now(UTC).replace(tzinfo=None)


def reminder_time(commitment: Commitment) -> datetime | None:
    """Apply the base reminder policy while respecting an action's availability."""
    if commitment.due_at is None:
        if not (commitment.data or {}).get("due_date"):
            return None
        from datetime import date

        # This is the system's reminder time, not a claimed submission deadline.
        day = date.fromisoformat(commitment.data["due_date"])
        scheduled = datetime.combine(day, time(9), ZoneInfo(
            commitment.data.get("deadline_timezone") or "UTC"
        )).astimezone(UTC).replace(tzinfo=None)
    else:
        scheduled = commitment.due_at - timedelta(minutes=settings.DEFAULT_REMINDER_LEAD_MINUTES)
    if commitment.not_before is not None:
        scheduled = max(scheduled, commitment.not_before)
    return scheduled


async def record_schedule_change(
    session: AsyncSession, commitment: Commitment,
    previous_due_at: datetime | None, previous_not_before: datetime | None,
    *, origin: str = "user", observed_at: datetime | None = None, previous_due_date: str | None = None,
) -> None:
    """An explicit schedule edit retains the old schedule and invalidates future work blocks."""
    if ((commitment.due_at, commitment.not_before) == (previous_due_at, previous_not_before)
            and (commitment.data or {}).get("due_date") == previous_due_date):
        return
    now = datetime.now(UTC).replace(tzinfo=None)
    history = list((commitment.data or {}).get("due_history", []))
    history.append({
        "due_at": previous_due_at.isoformat() if previous_due_at else None, "due_date": previous_due_date,
        "not_before": previous_not_before.isoformat() if previous_not_before else None,
        "changed_at": now.isoformat(),
        "source": "source_update" if origin == "source" else "explicit_edit",
    })
    commitment.data = {**commitment.data, "due_history": history,
                       "user_confirmed": origin == "user",
                       "deadline_observed_at": (observed_at or now).isoformat()}
    session.add(commitment)
    await session.execute(update(PlanBlock).where(
        PlanBlock.commitment_id == commitment.id, PlanBlock.status.in_(["suggested", "accepted"]),
        PlanBlock.end_at > now,
    ).values(status="cancelled", updated_at=now))


def can_keep_as_memory(record: Commitment) -> bool:
    data = record.data or {}
    return bool(
        record.status in {"planned", "suggested"} and data.get("source") == "user_capture"
        and data.get("capture_ids") and not record.source_record_id and not data.get("independent_work")
        and not data.get("user_confirmed") and not data.get("confirmed_via") and not data.get("source_verified")
    )


async def keep_as_memory(session: AsyncSession, owner: uuid.UUID, identifier: uuid.UUID) -> Commitment | None:
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, owner)
    record = (await session.execute(select(Commitment).where(
        Commitment.id == identifier, Commitment.owner_user_id == owner,
    ).with_for_update().execution_options(populate_existing=True))).scalars().first()
    if record is None or (record.status == "cancelled" and record.data.get("kept_as_memory")):
        return record
    if not can_keep_as_memory(record):
        raise ValueError("This task has changed. Open it before making a correction.")
    record.status = "cancelled"
    record.data = {**record.data, "kept_as_memory": True}
    record.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(record)
    await ensure_due_reminder(session, record)
    return record


async def _retire_open_decisions(session: AsyncSession, record: Commitment, now: datetime) -> None:
    from app.models.context import ReviewItem

    await session.execute(update(ReviewItem).where(
        ReviewItem.user_id == record.owner_user_id, ReviewItem.status == "pending",
        or_(
            and_(ReviewItem.source_type.in_(["quick_intake", "memory_reading"]),
                 ReviewItem.payload["existing_commitment_id"].as_string() == str(record.id)),
            and_(ReviewItem.kind.in_(["commitment_acceptance", "commitment_update"]),
                 ReviewItem.payload["commitment_id"].as_string() == str(record.id)),
        ),
    ).values(status="dismissed", decided_at=now, updated_at=now).execution_options(synchronize_session="fetch"))


async def ensure_due_reminder(
    session: AsyncSession, commitment: Commitment, *, kind: str = "commitment_due",
    deep_link: str | None = None, payload: dict | None = None,
) -> Notification | None:
    """One current deadline reminder, adjusted before quiet hours instead of after the deadline."""
    await session.flush()
    fresh = (await session.execute(select(Commitment).where(Commitment.id == commitment.id)
                                   .with_for_update(key_share=True)
                                   .execution_options(populate_existing=True))).scalars().first()
    if fresh is None:
        return None
    commitment = fresh
    scheduled = reminder_time(commitment)
    terminal = commitment.status in {"completed", "cancelled"}
    if (
        scheduled is None or terminal or commitment.status == "suggested"
        or (commitment.data or {}).get("requires_review")
    ):
        await session.execute(update(Notification).where(
            Notification.commitment_id == commitment.id, Notification.status == "pending",
        ).values(status="cancelled"))
        if terminal:
            now = datetime.now(UTC).replace(tzinfo=None)
            await _retire_open_decisions(session, commitment, now)
            await session.execute(update(PlanBlock).where(
                PlanBlock.commitment_id == commitment.id, PlanBlock.status.in_(["suggested", "accepted"]),
                PlanBlock.end_at > now,
            ).values(status="cancelled", updated_at=now))
        return None
    if (commitment.data or {}).get("auto_activated") and not (commitment.data or {}).get("explicit_reminder_requested"):
        return None
    deadline_key = commitment.due_at.isoformat() if commitment.due_at else (
        f"date:{commitment.data['due_date']}:{commitment.data.get('deadline_timezone') or 'UTC'}"
    )
    key = f"due:{commitment.id}:{deadline_key}"
    legacy_keys = [key, f"commitment:{commitment.id}:due:{deadline_key}",
                   f"schoolwork:{commitment.id}:due:{deadline_key}"]
    reminders = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.kind.in_(["reminder", "commitment_due", "schoolwork_due"]),
    ).order_by(Notification.created_at, Notification.id))).scalars())
    matching = [item for item in reminders if item.idempotency_key in legacy_keys or (
        item.idempotency_key is None and item.scheduled_for == scheduled
    )]
    previous = next((item for item in matching if item.status in {"delivered", "dismissed"}), None) or next(
        (item for item in matching if item.idempotency_key == key), None
    ) or next(iter(matching), None)
    for item in reminders:
        if item.id != (previous.id if previous else None) and item.status == "pending":
            item.status = "cancelled"
            session.add(item)
    if previous is not None and previous.status in {"delivered", "dismissed"}:
        await session.flush()
        return previous
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == commitment.owner_user_id,
    ))).scalars().first()
    quiet = profile.quiet_hours if profile else {}
    if quiet.get("start") and quiet.get("end"):
        zone = ZoneInfo(profile.timezone)
        local = scheduled.replace(tzinfo=UTC).astimezone(zone)
        start, end = time.fromisoformat(quiet["start"]), time.fromisoformat(quiet["end"])
        current = local.time()
        in_quiet = current >= start or current < end if start > end else start <= current < end
        if in_quiet:
            day = local.date() - timedelta(days=1 if start > end and current < end else 0)
            scheduled = (datetime.combine(day, start, tzinfo=zone) - timedelta(minutes=1))
            scheduled = scheduled.astimezone(UTC).replace(tzinfo=None)
    if commitment.not_before and scheduled < commitment.not_before:
        if previous is not None and previous.status == "pending":
            previous.status = "cancelled"
            session.add(previous)
        await session.flush()
        return None
    notification = previous or Notification(
        owner_user_id=commitment.owner_user_id, commitment_id=commitment.id, kind=kind,
        idempotency_key=key, throttle_key=f"commitment:{commitment.id}", scheduled_for=scheduled,
        title=commitment.title, body=commitment.description, deep_link=deep_link, payload=payload or {},
    )
    notification.status = "pending"
    if previous is not None and previous.idempotency_key != key and not any(
        item.idempotency_key == key for item in reminders
    ):
        notification.idempotency_key = key
    notification.scheduled_for = scheduled
    notification.title, notification.body = commitment.title, commitment.description
    notification.kind = kind
    notification.deep_link = deep_link or notification.deep_link
    notification.payload = {**notification.payload, **(payload or {})}
    session.add(notification)
    await session.flush()
    return notification


async def action_policy(session: AsyncSession, owner_user_id: object) -> str:
    """Owner policy for turning explicit, grounded note obligations into work."""
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_user_id,
    ))).scalars().first()
    value = profile.data.get("note_action_policy", "automatic") if profile else "automatic"
    return value if value in {"automatic", "review", "off"} else "review"


async def confirm_source_obligation(
    session: AsyncSession, *, owner: uuid.UUID, claim_id: uuid.UUID, area_id: uuid.UUID | None = None,
) -> Commitment:
    """Explicit Inbox confirmation of a grounded third-party obligation.

    This operation can track work, never infer an outcome or silently choose
    between ambiguous existing obligations. It uses current source permissions.
    """
    from app.core.lifecycle_lock import lock_memory
    from app.models.claims import MemoryClaim
    from app.services.context import copy_context, copy_policy, target_visible
    from app.services.date_phrases import resolve_obligation_deadline
    from app.services.note_reading import ReadingAction
    from app.services.reading_memory import _link_claim_to_commitment

    await lock_memory(session, owner)
    claim = await session.get(MemoryClaim, claim_id)
    if (claim is None or claim.owner_user_id != owner or claim.invalidated_at
            or claim.reconciliation_status in {"rejected", "superseded"}
            or not claim.data.get("grounding_exact")
            or not await target_visible(session, user_id=owner, target_type="memory_claim",
                                        target_id=claim_id, area_id=area_id)):
        raise ValueError("The supporting source is no longer available")
    proposal = ReadingAction.model_validate(claim.data.get("proposed_action") or {})
    if proposal.intent != "obligation" or proposal.operation != "track":
        raise ValueError("This proposal cannot authorize a state change")
    if claim.canonical_target_type == "commitment" and claim.canonical_target_id:
        existing = await session.get(Commitment, claim.canonical_target_id)
        if existing and existing.owner_user_id == owner:
            return existing
    wanted = commitment_identity_tokens(proposal.title)
    candidates = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner, Commitment.status.in_(["planned", "in_progress"]),
    ))).scalars())
    matches = [row for row in candidates if commitment_identity_tokens(row.title) == wanted
               and await target_visible(session, user_id=owner, target_type="commitment",
                                         target_id=row.id, area_id=area_id)]
    if len(matches) > 1:
        raise ValueError("Several existing obligations match; choose their identity before confirming")
    created = not matches
    record = matches[0] if matches else Commitment(owner_user_id=owner, title=proposal.title,
        status="planned", data={"auto_activated": True, "user_confirmed": True, "source": "confirmed_source"})
    observed_at = datetime.fromisoformat(claim.data["observed_at"])
    timezone_name = claim.data.get("timezone") or "UTC"
    due_at, due_date, precision = resolve_obligation_deadline(
        proposal.due_expression, observed_at=observed_at, timezone_name=timezone_name,
        evidence_quote=proposal.deadline_quote,
    )
    # A confirmation links support to independent existing work. Field changes
    # require the existing deadline/outcome workflows, rather than overwriting it.
    if created:
        record.due_at = due_at
        record.description = claim.data.get("quote")
        record.data = {**record.data, "due_date": due_date, "date_precision": precision,
                       "deadline_timezone": timezone_name, "observed_at": observed_at.isoformat(),
                       "fulfillment_action": proposal.fulfillment_action}
    session.add(record)
    await session.flush()
    await _link_claim_to_commitment(session, claim, record)
    if created:
        await copy_context(session, from_type="memory_claim", from_id=claim.id,
                           to_type="commitment", to_id=record.id)
        await copy_policy(session, user_id=owner, from_type="memory_claim", from_id=claim.id,
                          to_type="commitment", to_id=record.id)
        from app.models.captures import Capture
        from app.services import capture_hooks

        capture_id = claim.data.get("capture_id")
        capture = await session.get(Capture, uuid.UUID(capture_id)) if capture_id else None
        if capture and capture.user_id == owner:
            record.data = {**record.data, "capture_ids": [str(capture.id)]}
            context = await capture_hooks.note_context(session, capture,
                f"{record.title}\n{proposal.context or ''}\n{claim.data.get('quote') or ''}")
            await capture_hooks.attach_task(session, capture, record, context)
        from app.services.planning import regenerate_current_plan

        await regenerate_current_plan(session, owner)
    return record


def deadline_boundary(commitment: Commitment) -> datetime | None:
    """Internal exclusive calendar-day boundary, never an asserted submission time."""
    if commitment.due_at is not None:
        return commitment.due_at
    data = commitment.data or {}
    if not data.get("due_date"):
        return None
    from datetime import date

    day = date.fromisoformat(data["due_date"]) + timedelta(days=1)
    return datetime.combine(day, time(), ZoneInfo(data.get("deadline_timezone") or "UTC")).astimezone(
        UTC
    ).replace(tzinfo=None)


async def reconcile_reading_commitment(
    session: AsyncSession, *, capture: object, reading: object, claim: object,
    proposal: dict, force_review: bool = False, approved: bool = False,
) -> Commitment | None:
    """Apply one grounded proposal to the shared commitment table, atomically.

    The reader proposes meaning; this service owns policy, identity, temporal
    ordering, privacy, deduplication, and fulfillment. No model changes state.
    """
    import re

    from app.core.lifecycle_lock import lock_memory
    from app.models.planning import WorkBreakdownItem
    from app.services.context import copy_context, copy_policy
    from app.services.date_phrases import resolve_obligation_deadline
    from app.services.inbox import upsert_review_item
    from app.services.intake import _utcnow
    from app.services.reading_memory import _link_claim_to_commitment

    await lock_memory(session, capture.user_id)
    policy = await action_policy(session, capture.user_id)
    if policy == "off" and not approved:
        return None
    title = proposal["title"].strip()
    due_at, due_date, precision = resolve_obligation_deadline(
        proposal.get("due_expression"), observed_at=capture.captured_at,
        timezone_name=capture.timezone or "UTC",
    )
    # Late imports preserve history; they cannot assert that old work is still open.
    now = _utcnow()
    if (capture.captured_at < now - timedelta(days=90)
            and (due_at is None or due_at < now)
            and (due_date is None or due_date < now.date().isoformat())):
        return None

    matches = await matching_capture_commitments(
        session, capture=capture, title=title, claim=claim, context=proposal.get("context"),
    )
    if len(matches) > 1:
        active = [candidate for candidate in matches if candidate.status in {"suggested", "planned", "in_progress"}]
        if len(active) == 1:
            matches = active
    record = matches[0] if len(matches) == 1 else None
    operation = proposal.get("operation", "track")
    outcome_requested = operation != "track" or proposal.get("intent") == "completed"
    if outcome_requested:
        if operation == "track" or proposal.get("intent") != "completed" or record is None:
            return None
        observed = record.data.get("observed_at")
        if capture.captured_at < (datetime.fromisoformat(observed) if observed else record.created_at):
            return None
    resolved_again = bool(record and record.status in {"completed", "cancelled"})
    if resolved_again and capture.captured_at <= (record.completed_at or record.updated_at):
        return record  # Old evidence cannot reopen completed work.
    if resolved_again and outcome_requested:
        return record  # Repeated completion reports never create another occurrence.
    if record is not None and str(reading.id) in record.data.get("action_reading_ids", []):
        return record
    changed_deadline = bool(record and proposal.get("due_expression") and (
        record.due_at != due_at or (record.data or {}).get("due_date") != due_date
    ))
    existing_observed = (record.data or {}).get("deadline_observed_at") if record else None
    older = bool(existing_observed and capture.captured_at < datetime.fromisoformat(existing_observed))
    if older and changed_deadline:
        return record
    requires_review = (
        force_review or outcome_requested or resolved_again or policy == "review" or len(matches) > 1
        or (bool(proposal.get("due_expression")) and precision == "unknown")
        or (changed_deadline and not older)
    )
    if requires_review and not approved:
        # Identical proposals in the same scope share one pending decision.
        from app.models.context import ReviewItem
        from app.services.context import target_visible

        single = sum(bool(item.get("action")) for item in reading.observations) == 1
        payload = {"reading_id": str(reading.id), "capture_id": str(capture.id)}
        if single:
            from app.services.derivations import fingerprint

            identity = fingerprint({"proposal": proposal, "due": str(due_at or due_date),
                                    "target": str(record.id) if record else None,
                                    "quote": claim.data.get("quote"), "privacy": capture.privacy})
            prior = await session.scalar(select(ReviewItem).where(
                ReviewItem.user_id == capture.user_id, ReviewItem.kind == "note_actions",
                ReviewItem.status == "pending", ReviewItem.payload["proposal_id"].as_string() == identity,
            ))
            if prior and await target_visible(session, user_id=capture.user_id, area_id=None,
                                               target_type="capture", target_id=prior.capture_id):
                claim.data = {**claim.data, "action_review_id": str(prior.id)}
                session.add(claim)
                return record
            payload.update(proposal_id=identity, existing_commitment_id=str(record.id) if record else None,
                           previous_due_date=record.data.get("due_date") if record else None,
                           previous_due_at=record.due_at.isoformat() if record and record.due_at else None)

        item = await upsert_review_item(
            session, user_id=capture.user_id, kind="note_actions", source_type="memory_reading",
            source_id=reading.id, capture_id=capture.id, title="Review actions from your note",
            summary="\n".join([
                "Review these grounded proposals. Existing manually entered task details stay authoritative.",
                *[f"- {item['action']['title']}: {item['action'].get('operation', 'track')}; "
                  f"deadline: {item['action'].get('due_expression') or 'not stated'}. "
                  f"Evidence: {item.get('quote', '')}"
                  for item in reading.observations if item.get("action")],
            ]),
            consequential=True, priority="normal", confidence=claim.conclusion_confidence,
            payload=payload,
            choices=[{"id": "accept", "label": "Confirm reported outcomes and track clear proposals"},
                     {"id": "reject", "label": "Keep as memory"}],
        )
        claim.data = {**claim.data, "action_review_id": str(item.id)}
        session.add(claim)
        return record
    if outcome_requested:
        applied = record.data.get("outcome_claim_ids", [])
        if str(claim.id) not in applied and record.status not in {"completed", "cancelled"}:
            if record.data.get("completion_capture_id") != str(capture.id):
                await report_outcome(session, record, operation, capture.captured_at)
                await ensure_due_reminder(session, record)
            record.data = {**record.data, "outcome_claim_ids": [*applied, str(claim.id)]}
            session.add(record)
        claim.data = {**claim.data, "independent_target": True}
        await _link_claim_to_commitment(session, claim, record)
        return record
    if resolved_again:
        # An owner-approved new occurrence retains the prior completed history.
        record = None
    created = record is None
    if record is not None and not (record.data or {}).get("capture_ids") and not record.data.get("auto_activated"):
        # An independently entered task is not disposable derived data. Attach
        # support without overwriting its explicit fields or inheriting a new
        # source's privacy/deletion dependencies. Conflicting dates stay reviewable.
        claim.data = {**claim.data, "independent_target": True}
        await _link_claim_to_commitment(session, claim, record)
        return record
    if created:
        record = Commitment(owner_user_id=capture.user_id, title=title, status="planned", data={})
        session.add(record)
        await session.flush()
    previous_due, previous_not_before = record.due_at, record.not_before
    previous_due_date = (record.data or {}).get("due_date")
    data = dict(record.data or {})
    if not older and proposal.get("due_expression") and not (approved and precision == "unknown"):
        record.due_at = due_at
        data.update(due_date=due_date, date_precision=precision,
                    deadline_timezone=capture.timezone or "UTC",
                    original_due_phrase=proposal["due_expression"],
                    deadline_observed_at=capture.captured_at.isoformat())
    independent = bool(not created and not data.get("capture_ids") and not data.get("auto_activated"))
    data.update(
        capture_ids=sorted(set(data.get("capture_ids", [])) | {str(capture.id)}),
        source="user_capture" if created else data.get("source", "user_capture"),
        source_verified=data.get("source_verified", False), auto_activated=data.get("auto_activated", created),
        independent_work=data.get("independent_work", independent),
        action_reading_ids=sorted(set(data.get("action_reading_ids", [])) | {str(reading.id)}),
        observed_at=max(data.get("observed_at") or "", capture.captured_at.isoformat()),
    )
    if created:
        data["action_context"] = proposal.get("context")
        data["evidence_span_id"] = str(reading.evidence_span_id)
    if approved:
        data["user_confirmed"] = True
    if proposal.get("reminder_quote"):
        data["explicit_reminder_requested"] = True
    if independent:
        data.pop("capture_ids", None)
    if proposal.get("fulfillment_action") and not data.get("fulfillment_action"):
        data["fulfillment_action"] = proposal["fulfillment_action"]
    record.data = data
    if created:
        record.description = claim.data.get("quote")
        record.confidence = claim.conclusion_confidence
    record.updated_at = now
    session.add(record)
    await session.flush()
    await _link_claim_to_commitment(session, claim, record)
    # Claim-backed copies give the existing deletion/privacy lifecycle an exact edge.
    await copy_context(session, from_type="capture", from_id=capture.id,
                       to_type="commitment", to_id=record.id)
    await copy_policy(session, user_id=capture.user_id, from_type="memory_claim", from_id=claim.id,
                      to_type="commitment", to_id=record.id)
    steps = list(record.data.get("action_steps", []))
    existing_steps = list((await session.execute(select(WorkBreakdownItem).where(
        WorkBreakdownItem.commitment_id == record.id,
    ))).scalars())
    for step in proposal.get("steps", []):
        if any(re.findall(r"\w+", part.title.casefold()) == re.findall(r"\w+", step["title"].casefold())
               for part in existing_steps if part.status != "cancelled"):
            continue
        part = WorkBreakdownItem(
            owner_user_id=capture.user_id, commitment_id=record.id, title=step["title"],
            position=len(existing_steps), estimated_minutes=0, origin="note_reader",
        )
        session.add(part)
        await session.flush()
        existing_steps.append(part)
        from app.services.memory_dependencies import depend

        await depend(session, capture.user_id, "memory_claim", claim.id, "work_breakdown_item", part.id)
        steps.append({"id": str(part.id), "quote": step["quote"], "claim_id": str(claim.id),
                      "capture_id": str(capture.id), "phase": step["phase"], "estimated_minutes_known": False})
    record.data = {**record.data, "action_steps": steps}
    session.add(record)
    if not created:
        await record_schedule_change(session, record, previous_due, previous_not_before,
                                     origin="user" if approved else "capture", observed_at=capture.captured_at,
                                     previous_due_date=previous_due_date)
    if record.data.get("explicit_reminder_requested") or (not created and not record.data.get("auto_activated")):
        await ensure_due_reminder(session, record)
    await session.flush()
    return record


async def report_outcome(
    session: AsyncSession, record: Commitment, state: str, at: datetime,
) -> None:
    """User-reported preparation and delivery update the shared work steps too."""
    from app.models.planning import WorkBreakdownItem

    record_outcome(record, state, at, verified=False)
    parts = list((await session.execute(select(WorkBreakdownItem).where(
        WorkBreakdownItem.commitment_id == record.id, WorkBreakdownItem.status != "cancelled",
    ))).scalars())
    phases = {step["id"]: step.get("phase") for step in record.data.get("action_steps", [])}
    for part in parts:
        is_delivery = phases.get(str(part.id)) == "fulfill"
        if state != "finished" or not is_delivery:
            part.status = "completed"
            part.updated_at = at
            session.add(part)
    session.add(record)


def commitment_identity_tokens(value: str) -> tuple[str, ...]:
    """Mechanical title equivalence preserves word order, verbs and all languages."""
    import re
    import unicodedata

    return tuple(re.findall(r"\w+|[^\w\s]", unicodedata.normalize("NFC", value.casefold())))


async def matching_capture_commitments(
    session: AsyncSession, *, capture: object, title: str, claim: object, context: str | None,
) -> list[Commitment]:
    """An explicit reader reference or exact normalized title can identify work."""
    from app.models.claims import MemoryClaim
    from app.models.context import MemoryPolicy
    from app.services.context import target_visible

    def signature(policy: object | None) -> tuple:
        return (getattr(policy, "visibility", "global"),
                tuple(sorted(str(value) for value in getattr(policy, "allowed_area_ids", []))),
                (getattr(policy, "sensitivity", None) or "normal"))

    source_policy = (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == capture.user_id, MemoryPolicy.target_type == "capture",
        MemoryPolicy.target_id == capture.id,
    ))).scalars().first()
    policies = {policy.target_id: policy for policy in (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == capture.user_id, MemoryPolicy.target_type == "commitment",
    ))).scalars()}
    area = (source_policy.allowed_area_ids or [None])[0] if source_policy else None
    if area is not None:
        from uuid import UUID

        area = UUID(str(area))
    cited = None
    if claim.data.get("relation") == "duplicates" and claim.data.get("related_reading_id"):
        prior = await session.scalar(select(MemoryClaim).where(
            MemoryClaim.owner_user_id == capture.user_id, MemoryClaim.invalidated_at.is_(None),
            MemoryClaim.data["reading_id"].as_string() == claim.data["related_reading_id"],
            MemoryClaim.data["observation_index"].as_integer() == claim.data["related_observation_index"],
            MemoryClaim.canonical_target_type == "commitment",
        ))
        if prior and await target_visible(session, user_id=capture.user_id, target_type="memory_claim",
                                          target_id=prior.id, area_id=area):
            cited = prior.canonical_target_id
    wanted = commitment_identity_tokens(title)
    matches = []
    records = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
    ).order_by(Commitment.created_at, Commitment.id))).scalars()
    for candidate in records:
        if candidate.data.get("source_withdrawn") or signature(policies.get(candidate.id)) != signature(source_policy):
            continue
        if not await target_visible(session, user_id=capture.user_id, target_type="commitment",
                                    target_id=candidate.id, area_id=area):
            continue
        if cited == candidate.id:
            return [candidate]
        existing_context = candidate.data.get("action_context")
        if context and existing_context and context.casefold() != existing_context.casefold():
            continue
        if wanted and commitment_identity_tokens(candidate.title) == wanted:
            matches.append(candidate)
    return matches
