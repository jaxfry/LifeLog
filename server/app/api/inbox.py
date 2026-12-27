import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.models.context import ReviewItem
from app.services.inbox import (
    bulk_accept_confident,
    bulk_confirm_duplicates,
    bulk_triage,
    decide_review_item,
    obligation_previews,
    suggest_entity_merges,
)

router = APIRouter()


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(min_length=1, max_length=50)
    # For source_obligation accepts, value may carry a correction:
    # {"due_date": "2027-01-09"} / {"due_at": iso} / {"title": str} /
    # {"deadline_timezone": str}; due_date/due_at null clears the date.
    # Unknown fields are rejected, never silently ignored.
    value: dict = Field(default_factory=dict)


class ObligationPreview(BaseModel):
    """What the system extracted, shown before the user accepts it."""

    title: str | None = None
    context: str | None = None
    quote: str | None = None
    due_phrase: str | None = None
    deadline_quote: str | None = None
    due_date: str | None = None
    due_at: str | None = None
    date_precision: Literal["date", "exact", "relative", "unknown", "none"] = "none"
    # Detailed-resolution vocabulary: past/ambiguous keep a (provisional)
    # date, conflict/unknown commit none and carry candidates/reason.
    date_status: Literal["resolved", "past", "ambiguous", "conflict", "unknown", "none"] = "none"
    flags: list[str] = Field(default_factory=list)
    date_candidates: list[str] = Field(default_factory=list)
    date_reason: str | None = None
    normalized_due_phrase: str | None = None
    confidence: float | None = None
    timezone: str | None = None
    observed_at: str | None = None
    capture_id: str | None = None
    capture_kind: str | None = None
    captured_at: str | None = None
    # Client clock ahead at capture: relative dates used server receipt.
    capture_clock_skew_seconds: int | None = None
    photo_file_id: str | None = None
    photo_download_path: str | None = None
    commitment_id: str | None = None
    # Set when this restates an open commitment: confident = accepting
    # updates that commitment's date (moved deadline); uncertain =
    # possible duplicate, flagged and never bulk-accepted/auto-merged.
    moved_deadline: dict[str, Any] | None = None
    # Same obligation pending from another source with a different date.
    pending_conflict: dict[str, Any] | None = None
    due_local_date: str | None = None
    # Ignored-Inbox escalation: "overdue" / "due_within_48h" while pending.
    escalation: str | None = None
    days_until_due: int | None = None
    source_available: bool = False
    confident: bool = False
    blockers: list[str] = Field(default_factory=list)


class InboxItemOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    kind: str
    source_type: str
    source_id: uuid.UUID
    capture_id: uuid.UUID | None = None
    life_area_id: uuid.UUID | None = None
    title: str
    summary: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    choices: list[dict[str, Any]] = Field(default_factory=list)
    consequential: bool = False
    confidence: float | None = None
    priority: str = "normal"
    expires_at: datetime | None = None
    status: str = "pending"
    decided_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    # Present only for source_obligation items.
    obligation: ObligationPreview | None = None


async def _serialize(
    session: AsyncSession, items: list[ReviewItem],
    payload_overrides: dict[uuid.UUID, dict] | None = None,
) -> list[InboxItemOut]:
    previews = await obligation_previews(session, items)
    overrides = payload_overrides or {}
    out = []
    for item in items:
        data = item.model_dump()
        if item.id in overrides:
            data["payload"] = overrides[item.id]
        out.append(InboxItemOut(**data, obligation=previews.get(item.id)))
    return out


def _digest_batch_id(item: ReviewItem) -> str | None:
    ledger = (item.payload or {}).get("ask_ledger") or {}
    if ledger.get("digest") and ledger.get("digest_batch_id"):
        return str(ledger["digest_batch_id"])
    return None


@router.get("/inbox", response_model=list[InboxItemOut])
async def list_inbox(
    response: Response,
    status: Literal["pending", "accepted", "rejected", "dismissed"] | None = "pending",
    limit: int = Query(default=100, ge=1, le=500),
    capture_id: uuid.UUID | None = None,
    # Explicit expansion of one commitment digest card: returns its
    # members individually. User-initiated, already recorded as one card.
    digest_batch_id: uuid.UUID | None = None,
    # DP pull-expansion: decayed stale low-value cards (waiting
    # bucket) and one grouped card's members. Counts are always in
    # headers; expansion is the owner's pull, never a cap bypass
    # because there is no cap.
    include_waiting: bool = False,
    # EA: suppressed (answered/expired/stale-low-value) rows are
    # counted by reason in headers + /inbox/plan and pull-expandable
    # here -- suppression is presentation, never deletion/denial.
    include_suppressed: bool = False,
    expand_group: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[InboxItemOut]:
    if status == "pending":
        # A reminder whose time passed unsynced never fired; surface it here
        # prominently instead of letting it disappear into the schedule.
        from app.services.abstention import expire_stale_abstentions
        from app.services.escalation import sweep_inbox_escalations
        from app.services.reminder_reliability import sweep_missed_reminders

        await expire_stale_abstentions(session, user.id)
        await sweep_missed_reminders(session, user.id)
        # Unaccepted deadlines approaching due rise to high priority and
        # surface one capped digest — ignoring the Inbox cannot lose them.
        await sweep_inbox_escalations(session, user.id)
        # Sealed partitions: pending cards from a subject sealed after
        # surfacing are retired+scrubbed before anything renders, so
        # consent withdrawal never leaves titles in the owner Inbox.
        from app.services.subjects import retire_review_items_for_sealed_subjects

        await retire_review_items_for_sealed_subjects(session, user.id)
        await session.commit()
    statement = select(ReviewItem).where(ReviewItem.user_id == user.id)
    if capture_id is not None:
        statement = statement.where(ReviewItem.capture_id == capture_id)
    if status is not None:
        statement = statement.where(ReviewItem.status == status)
    items = list(
        (
            await session.execute(
                statement.order_by(
                    case(
                        (ReviewItem.priority == "high", 0),
                        (ReviewItem.priority == "normal", 1),
                        else_=2,
                    ),
                    col(ReviewItem.consequential).desc(),
                    col(ReviewItem.created_at).asc(),
                )
            )
        ).scalars().all()
    )
    if status != "pending":
        return await _serialize(session, items[:limit])
    # Ask-ledger recording gate (DG): every pending ask records
    # before visibility and surfaces -- uncapped, ranked, batched.
    # The only invisible pending cards are attribution-quarantined
    # (privacy wall). Legacy unrecorded asks record here.
    from app.services.amendments import ask_rank_key, charge_review_item_ask

    visible = []
    for item in items:
        _entry, reason = await charge_review_item_ask(session, item)
        if reason is None:
            visible.append(item)
    await session.commit()
    visible.sort(key=ask_rank_key)
    if digest_batch_id is not None:
        members = [i for i in visible
                   if _digest_batch_id(i) == str(digest_batch_id)]
        response.headers["X-Inbox-Total"] = str(len(members))
        response.headers["X-Inbox-Waiting"] = "0"
        return await _serialize(session, members)
    if capture_id is not None:
        response.headers["X-Inbox-Total"] = str(len(visible))
        response.headers["X-Inbox-Waiting"] = "0"
        return await _serialize(session, visible)
    # DP ask quality: near-duplicates dedupe and same-structure
    # decisions batch to one card (members named + expandable),
    # answered-by-data asks are suppressed counted, stale low-value
    # cards decay to waiting (count visible, pull-expandable).
    # Ranking is value x unlock. Nothing is capped: limit slices
    # the ranked front list and headers say what waits.
    from app.services.ask_quality import plan_asks
    from app.services.ask_suppression import live_decided_reasons

    # EE: already-decided resolves from live rows (payload state
    # is absent on real cards); answered verdicts ride payload
    # stamps from the nightly BR sweep.
    plan = plan_asks(
        visible,
        decided_reasons=await live_decided_reasons(
            session, user.id, visible))
    acct = plan.accounting()
    response.headers["X-Inbox-Suppressed"] = str(len(plan.suppressed))
    response.headers["X-Inbox-Decayed"] = str(
        acct["waiting_by_reason"].get("decayed", 0))
    # EA accounting headers: front/waiting/suppressed always emitted
    # together so no surface can report a front-only pile.
    response.headers["X-Inbox-Front"] = str(acct["front_cards"])
    response.headers["X-Inbox-Waiting-Cards"] = str(acct["waiting_cards"])
    response.headers["X-Inbox-Pending-Rows"] = str(acct["pending_rows"])
    # EE: checked-vs-never-checked beside suppressed (c28 read 0
    # suppressed with no checker ever running on the pile).
    response.headers["X-Inbox-Answered-Checked"] = str(
        acct["answered_checked_rows"])
    if expand_group is not None:
        for card in plan.cards + plan.waiting:
            if card.representative.id == expand_group:
                response.headers["X-Inbox-Total"] = str(card.member_count)
                response.headers["X-Inbox-Waiting"] = "0"
                return await _serialize(session, card.members)
        response.headers["X-Inbox-Total"] = "0"
        response.headers["X-Inbox-Waiting"] = "0"
        return []
    shown_cards = plan.cards[:limit]
    if include_waiting:
        shown_cards = shown_cards + plan.waiting
    overrides = {
        card.representative.id: override
        for card in shown_cards
        if (override := card.payload_override()) is not None
    }
    response.headers["X-Inbox-Total"] = str(plan.total_cards)
    response.headers["X-Inbox-Waiting"] = str(
        plan.total_cards - len(shown_cards))
    shown = [c.representative for c in shown_cards]
    if include_suppressed:
        shown = shown + list(plan.suppressed)
    return await _serialize(session, shown, overrides)


@router.get("/inbox/plan")
async def inbox_plan(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """EA ask-pile accounting: front/waiting/suppressed, emitted.

    Same planner + visibility gate as GET /inbox (attribution-
    quarantined rows excluded, as there). Evidence export and any
    client read bucket counts + member ids from here instead of
    inferring a pile from the front list alone.
    """
    from app.services.amendments import charge_review_item_ask
    from app.services.ask_quality import plan_asks
    from app.services.ask_suppression import live_decided_reasons

    items = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == user.id,
            ReviewItem.status == "pending"))).scalars().all())
    visible = []
    for item in items:
        _entry, reason = await charge_review_item_ask(session, item)
        if reason is None:
            visible.append(item)
    await session.commit()
    plan = plan_asks(
        visible,
        decided_reasons=await live_decided_reasons(
            session, user.id, visible))

    def card_out(card):
        return {
            "representative_id": str(card.representative.id),
            "title": str(card.representative.title),
            "kind": str(card.representative.kind),
            "reason": card.reason,
            "bucket_reason": card.bucket_reason,
            "member_ids": [str(m.id) for m in card.members],
            "member_source_types": [
                str(getattr(m, "source_type", "")) for m in card.members],
        }

    return {
        **plan.accounting(),
        "front": [card_out(c) for c in plan.cards],
        "waiting": [card_out(c) for c in plan.waiting],
        "suppressed": [
            {"id": str(i.id), "title": str(i.title),
             "kind": str(i.kind),
             "reason": plan.suppressed_reasons.get(str(i.id))}
            for i in plan.suppressed],
    }


class BulkAcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Omit to consider every pending source obligation (optionally one
    # capture's). Explicit ids are still confident-gated per item.
    item_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    capture_id: uuid.UUID | None = None
    limit: int = Field(default=100, ge=1, le=500)


@router.post("/inbox/bulk-accept")
async def bulk_accept_inbox(
    body: BulkAcceptRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Accept confident obligations in one decision; report every skip.

    Confident: resolved, non-past due date, no ambiguity/conflict flags,
    confidence >= 0.8 when present. Ambiguous/conflict/unknown/past/low-confidence
    items stay pending and are returned in ``skipped`` with reasons.
    """
    result = await bulk_accept_confident(
        session, user_id=user.id, item_ids=body.item_ids,
        capture_id=body.capture_id, limit=body.limit,
    )
    await session.commit()
    return result


class BulkTriageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # One daily triage action (c4): bulk-accept confident cards, and
    # only when explicitly asked group-confirm possible duplicates /
    # dismiss missed-reminder catch-ups. Defaults keep those decisions
    # visible and separate.
    confirm_duplicates: bool = False
    dismiss_missed: bool = False
    limit: int = Field(default=500, ge=1, le=500)


@router.post("/inbox/bulk-triage")
async def bulk_triage_inbox(
    body: BulkTriageRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Whole daily triage in one decision; every skip reported."""
    result = await bulk_triage(
        session, user_id=user.id, limit=body.limit,
        confirm_duplicates=body.confirm_duplicates,
        dismiss_missed=body.dismiss_missed,
    )
    await session.commit()
    return result


@router.post("/inbox/bulk-confirm-duplicates")
async def bulk_confirm_duplicates_inbox(
    body: BulkTriageRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Group-confirm every possible-duplicate card in one decision."""
    result = await bulk_confirm_duplicates(
        session, user_id=user.id, limit=body.limit)
    await session.commit()
    return result


class BulkDismissRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Hint kinds only (reader_abstention default); obligations are never
    # bulk-dismissed. Explicit ids of other kinds are skipped, reported.
    kind: str | None = None
    item_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    limit: int = Field(default=500, ge=1, le=500)


@router.post("/inbox/bulk-dismiss")
async def bulk_dismiss_inbox(
    body: BulkDismissRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Dismiss every pending abstention hint in one decision."""
    from app.services.abstention import BULK_DISMISSABLE_KINDS, bulk_dismiss_hints

    if body.kind is not None and body.kind not in BULK_DISMISSABLE_KINDS:
        raise HTTPException(
            status_code=409,
            detail=f"kind must be one of {sorted(BULK_DISMISSABLE_KINDS)}",
        )
    result = await bulk_dismiss_hints(
        session, user_id=user.id, kind=body.kind,
        item_ids=body.item_ids, limit=body.limit,
    )
    await session.commit()
    return result


@router.post("/inbox/{item_id}/decision", response_model=InboxItemOut)
async def decide_inbox_item(
    item_id: uuid.UUID,
    body: ReviewDecision,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> InboxItemOut:
    from sqlalchemy.orm.exc import StaleDataError

    # A missed-catch-up dismiss racing a fired report touches the same
    # notification ledger row; retry against fresh state so both events
    # survive instead of one overwriting the other (c4).
    owner_id = user.id  # rollback expires the ORM user; capture first
    for attempt in range(4):
        item = await session.get(ReviewItem, item_id)
        if item is None or item.user_id != owner_id:
            raise HTTPException(status_code=404, detail="Review item not found")
        try:
            await decide_review_item(session, item, body.decision, body.value)
            await session.commit()
            break
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except StaleDataError:
            await session.rollback()
            if attempt == 3:
                raise
    await session.refresh(item)
    return (await _serialize(session, [item]))[0]


@router.post("/inbox/suggestions/entity-merges", status_code=200)
async def suggest_entity_merge_reviews(
    limit: int = Query(default=25, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    suggested = await suggest_entity_merges(session, user.id, limit=limit)
    await session.commit()
    return {"suggested": suggested}
