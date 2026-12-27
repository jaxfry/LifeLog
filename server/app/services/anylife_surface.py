"""Owner-facing any-life surface: one honest view over impl C/D/E machinery.

Cycle 4 impl V. Personal-day proposals, commitment shapes, attribution,
open loops and voice ratification all existed as API/service machinery
with no web surface, so for the owner they effectively did not exist.
This aggregator is read-only and owner-scoped; every mutation still goes
through the original endpoints (personal-day PUT, attribution PATCH,
open-loop ratify/drop/..., shape-proposal accept below), so there is no
second decision path.

Subject walls (megaloop Y) are real partitions with recorded consent;
the payload reports the partitions and consent states as they are, plus
what is still not subject-tagged, instead of implying more wall
than exists.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.open_loops import OpenLoop
from app.models.planning import PlanningProfile
from app.services import open_loops as loops_svc
from app.services.commitment_shapes import normalize_shape_columns, shape_state
from app.services.personal_day import anchor_config, resolve_personal_day
from app.services.proposals import MAX_QUESTIONS_PER_DAY, RATIFIABLE_KINDS
from app.services.shape_extraction import extract_shape_proposals, proposal_key

_SCAN_CAPTURE_LIMIT = 50
_QUEUE_LIMIT = 20

# Shape proposals as Inbox asks (megaloop AA): capture processing
# surfaces each extracted proposal as one ReviewItem; dismissing it
# leaves that item as the tombstone, so reprocessing/rescanning never
# resurrects a proposal the owner already said no to.
SHAPE_REVIEW_KIND = "shape_proposal"
SHAPE_SOURCE_TYPE = "shape_proposal"
_SHAPE_NAMESPACE = uuid.UUID("6f1e2b3c-4d5a-4b6c-8d7e-9f0a1b2c3d4e")
_TOMBSTONE_STATUSES = ("dismissed", "rejected")


def shape_source_id(proposal_key_value: str) -> uuid.UUID:
    """Deterministic ReviewItem source id for one proposal key."""
    return uuid.uuid5(_SHAPE_NAMESPACE, proposal_key_value)


async def _shape_review_item(
    session: AsyncSession, user_id: uuid.UUID, proposal_key_value: str,
) -> ReviewItem | None:
    item = (await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == user_id,
            ReviewItem.source_type == SHAPE_SOURCE_TYPE,
            ReviewItem.source_id == shape_source_id(proposal_key_value),
        )
    )).scalars().first()
    if item is not None:
        # Tombstone checks must read committed status, not a stale
        # identity-map copy from before another session decided it.
        await session.refresh(item)
    return item


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.replace(tzinfo=UTC).isoformat() if value else None


async def _profile(session: AsyncSession, user_id: uuid.UUID) -> PlanningProfile | None:
    return (await session.execute(
        select(PlanningProfile).where(PlanningProfile.owner_user_id == user_id)
    )).scalars().first()


def _personal_day(profile: PlanningProfile | None, now: datetime) -> dict[str, Any]:
    config = anchor_config(profile.data if profile else None)
    timezone_name = profile.timezone if profile else "UTC"
    return {
        "timezone": timezone_name,
        "anchor": config,
        "proposal": (profile.data or {}).get("personal_day_proposal")
        if profile else None,
        "current": resolve_personal_day(now, timezone_name, config).as_dict(),
        # A proposal changes nothing until ratified; say it in the payload
        # so no client has to guess.
        "proposal_applied": False,
    }


async def _shaped_commitments(
    session: AsyncSession, user_id: uuid.UUID, now: datetime,
) -> dict[str, Any]:
    rows = list((await session.execute(
        select(Commitment).where(
            Commitment.owner_user_id == user_id,
            col(Commitment.status).in_(("suggested", "planned", "in_progress")),
        ).order_by(col(Commitment.created_at).desc()).limit(200)
    )).scalars())
    # EV: held/quarantined/not-mine rows never render by title on
    # the anylife surface; count-only honesty rides along.
    from app.services.shared_device import surface_held_commitment_ids

    held_ids = await surface_held_commitment_ids(session, user_id, rows)
    rows = [row for row in rows if row.id not in held_ids]
    shaped, plain = [], 0
    for row in rows:
        state = shape_state(row.data, due_at=row.due_at,
                            not_before=row.not_before, now=now)
        if state is None:
            plain += 1
            continue
        shaped.append({
            "id": str(row.id),
            "title": row.title,
            "status": row.status,
            "shape": (row.data or {}).get("shape"),
            "shape_state": state,
            "subject": (row.data or {}).get("subject"),
            "due_at": _iso(row.due_at),
            "not_before": _iso(row.not_before),
        })
    return {"shaped": shaped, "plain_due_count": plain,
            "held_commitments_count": len(held_ids)}


async def _open_loops(session: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = list((await session.execute(
        select(OpenLoop).where(
            OpenLoop.owner_user_id == user_id,
            col(OpenLoop.state).in_(loops_svc.OPEN_STATES),
        ).order_by(col(OpenLoop.opened_at))
    )).scalars())
    return [{
        "id": str(loop.id), "kind": loop.kind, "state": loop.state,
        "origin": loop.origin, "title": loop.title,
        "counterparty": loop.counterparty_label or loop.counterparty_key,
        "why_now": loop.why_now, "evidence": loop.evidence or [],
        "confidence": loop.confidence, "opened_at": _iso(loop.opened_at),
        "due_at": _iso(loop.due_at), "closure_state": loop.closure_state,
        "draft_state": loop.draft_state, "draft_text": loop.draft_text,
    } for loop in rows]


def _needs_attribution_check(capture: Capture) -> bool:
    # BX/BS row 23: owner/self with no attribution source or confidence
    # (legacy "default") queues a check -- never silently trusted.
    from app.services.shared_device import needs_attribution_check

    return needs_attribution_check(capture)


async def _subjects_and_queue(
    session: AsyncSession, user_id: uuid.UUID,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    captures = list((await session.execute(
        select(Capture).where(Capture.user_id == user_id)
        .order_by(col(Capture.captured_at).desc()).limit(1000)
    )).scalars())
    commitments = list((await session.execute(
        select(Commitment).where(Commitment.owner_user_id == user_id).limit(1000)
    )).scalars())

    subjects: dict[tuple[str, str | None], dict[str, Any]] = {}

    def bucket(kind: str, label: str | None) -> dict[str, Any]:
        key = (kind, (label or "").strip() or None)
        return subjects.setdefault(key, {
            "kind": kind, "label": key[1], "captures": 0,
            "commitments": 0, "quarantined_captures": 0,
            # Attribution label bucket; partitions are listed separately.
            "wall": "label",
        })

    queue: list[dict[str, Any]] = []
    for capture in captures:
        entry = bucket(capture.subject_kind or "unknown", capture.subject_label)
        entry["captures"] += 1
        if capture.actor_kind != "owner":
            entry["quarantined_captures"] += 1
        # CI: a deferred attribution card snoozes here too; the capture
        # itself stays quarantined, only the ask waits.
        _deferred = str((capture.context_hints or {}).get(
            "attribution_deferred_until") or "")
        if _needs_attribution_check(capture) and len(queue) < _QUEUE_LIMIT \
                and _deferred <= _now().isoformat():
            queue.append({
                "capture_id": str(capture.id),
                "kind": capture.kind,
                "captured_at": _iso(capture.captured_at),
                "snippet": " ".join((capture.text_content or
                                     capture.intent or "").split())[:160],
                "actor_kind": capture.actor_kind,
                "actor_label": capture.actor_label,
                "subject_kind": capture.subject_kind,
                "subject_label": capture.subject_label,
                "attribution_source": capture.attribution_source,
                "attribution_confidence": capture.attribution_confidence,
                "proposal": (capture.context_hints or {}).get(
                    "attribution_proposal"),
            })
    for commitment in commitments:
        subject = (commitment.data or {}).get("subject") or {}
        if subject.get("kind") and subject["kind"] != "self":
            bucket(str(subject["kind"]), subject.get("label"))["commitments"] += 1

    from app.models.subjects import Subject
    from app.services.subjects import subject_is_open

    partitions = list((await session.execute(
        select(Subject).where(Subject.owner_user_id == user_id)
        .order_by(col(Subject.created_at))
    )).scalars())
    walls = {
        "state": "enforced",
        "enforced_today": [
            "subject partitions with recorded consent; legacy grants "
            "stay self-only when a proxy partition appears",
            "subject-scoped grants, per-subject briefs and wake briefs; "
            "revoking consent seals a partition immediately",
            "other/unknown-actor captures are quarantined from the brief "
            "and from personal-day activity inference",
            "owner attribution corrections are explicit and stick",
        ],
        "not_built": [
            "web/iOS subject management UI (the API is the surface)",
        ],
        "partitions": [{
            "id": str(row.id), "slug": row.slug,
            "display_name": row.display_name, "kind": row.kind,
            "consent_status": row.consent_status,
            "open": subject_is_open(row),
        } for row in partitions],
        "subjects": sorted(subjects.values(),
                           key=lambda s: (-s["captures"], s["kind"],
                                          s["label"] or "")),
    }
    return walls, queue


async def _voice_status(
    session: AsyncSession, user_id: uuid.UUID, now: datetime,
) -> dict[str, Any]:
    from app.models.ownership import AgentAuditEvent

    grants = list((await session.execute(
        select(ClientAccessGrant).where(
            ClientAccessGrant.owner_user_id == user_id)
    )).scalars())
    ratify_grants = []
    for grant in grants:
        if "ratify" not in (grant.capabilities or []):
            continue
        active = bool(grant.is_active and grant.revoked_at is None
                      and (grant.expires_at is None or grant.expires_at > now))
        ratify_grants.append({
            "id": str(grant.id), "name": grant.name, "active": active,
            "scope": "whole_life" if grant.scope_all_areas else "scoped_areas",
            "last_used_at": _iso(grant.last_used_at),
            "expires_at": _iso(grant.expires_at),
        })

    pending = list((await session.execute(
        select(ReviewItem.kind).where(
            ReviewItem.user_id == user_id,
            ReviewItem.status == "pending",
            col(ReviewItem.kind).in_(RATIFIABLE_KINDS),
        )
    )).scalars())
    answers = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == user_id,
            col(AgentAuditEvent.action).like("ratified_%"),
            AgentAuditEvent.created_at >= now - timedelta(days=2),
        ).order_by(col(AgentAuditEvent.created_at).desc()).limit(20)
    )).scalars())
    today = now.date()
    answered_today = sum(1 for row in answers
                         if row.created_at.date() == today)
    return {
        "ratify_grants": ratify_grants,
        "any_active_ratify_grant": any(g["active"] for g in ratify_grants),
        "pending_voice_ratifiable": len(pending),
        "pending_by_kind": dict(Counter(pending)),
        "max_questions_per_day": MAX_QUESTIONS_PER_DAY,
        "answered_today_utc": answered_today,
        "last_answer": ({
            "action": answers[0].action,
            "at": _iso(answers[0].created_at),
        } if answers else None),
        "never_by_voice": (
            "Identity/consequential structure and sensitive-tier items are "
            "never ratified by voice; they stay on screen."
        ),
    }


async def _reminder_timing(
    session: AsyncSession, user_id: uuid.UUID,
    profile: PlanningProfile | None,
) -> dict[str, Any]:
    """Learned reminder timing, explained — not a settings maze.

    Shows the preset the owner chose (if any) and the timing behaviour
    taught; learning applies only while no preset was chosen, and the
    one override is choosing a preset.
    """
    from app.services.reminder_learning import learned_timing_for_owner

    chosen = (profile.data or {}).get("deadline_reminder") if profile else None
    learned = await learned_timing_for_owner(session, user_id, profile=profile)
    return {
        "preset": chosen or "standard",
        "preset_chosen": chosen is not None,
        "learned": learned.as_dict() if learned else None,
        "learned_applies": bool(learned and chosen is None),
    }


async def anylife_surface(
    session: AsyncSession, user_id: uuid.UUID,
) -> dict[str, Any]:
    from app.services.language import card_labels, resolve_language

    now = _now()
    profile = await _profile(session, user_id)
    walls, queue = await _subjects_and_queue(session, user_id)
    # DH owner tier: this surface is authenticated-owner only, so
    # held due items are named hedged ("might be yours: X, due Y
    # -- tap to decide"). Broadcast/grant/model tiers never see
    # these names (held_due_signal audience gate).
    from app.services.brief_quality import load_suppression_patterns
    from app.services.shared_device import held_due_signal

    held_due = await held_due_signal(
        session, user_id, today=now.date(),
        suppression_patterns=await load_suppression_patterns(
            session, user_id),
        audience="owner")
    language, language_source = resolve_language(
        profile.data if profile else None)
    return {
        # Per-person language: card titles render in it; the owner's
        # own titles/snippets below pass through verbatim.
        "language": language,
        "language_source": language_source,
        "labels": card_labels(language),
        "reminder_timing": await _reminder_timing(session, user_id, profile),
        "personal_day": _personal_day(profile, now),
        "commitments": await _shaped_commitments(session, user_id, now),
        "open_loops": await _open_loops(session, user_id),
        "attribution_queue": queue,
        "held_due": held_due,
        "subject_walls": walls,
        "voice_ratify": await _voice_status(session, user_id, now),
    }


async def _capture_partition_open(
    session: AsyncSession, capture: Capture,
) -> bool:
    """Shape cards/commitments inherit the capture's partition (Y x AA).

    Unknown-attribution rows belong to no partition, and a sealed
    (revoked/ended/pending) partition must not gain new cards or
    commitments. Self (NULL) and open partitions pass.
    """
    if capture.subject_id is None:
        return capture.subject_kind == "self"
    from app.services.subjects import get_subject, subject_is_open

    subject = await get_subject(session, capture.user_id, capture.subject_id)
    return subject is not None and subject_is_open(subject)


async def scan_shape_proposals(
    session: AsyncSession, user_id: uuid.UUID,
    capture_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Extract shape proposals from recent owner-actor text captures.

    Other/unknown-actor captures are quarantined here too: someone else's
    words must not mint obligations for the owner. Already-accepted
    proposals (same idempotency key on a commitment) and dismissed ones
    (ReviewItem tombstone, megaloop AA) are filtered out, so a proposal
    the owner dismissed never reappears on the next scan.
    """
    query = select(Capture).where(
        Capture.user_id == user_id, Capture.actor_kind == "owner",
        col(Capture.text_content).is_not(None),
    )
    if capture_id is not None:
        query = query.where(Capture.id == capture_id)
    captures = list((await session.execute(
        query.order_by(col(Capture.captured_at).desc())
        .limit(_SCAN_CAPTURE_LIMIT)
    )).scalars())

    existing_keys = {
        str((row.data or {}).get("shape_proposal_key"))
        for row in (await session.execute(
            select(Commitment).where(Commitment.owner_user_id == user_id)
        )).scalars()
        if (row.data or {}).get("shape_proposal_key")
    }

    tombstoned_keys = {
        str((row.payload or {}).get("proposal_key"))
        for row in (await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == user_id,
                ReviewItem.kind == SHAPE_REVIEW_KIND,
                col(ReviewItem.status).in_(_TOMBSTONE_STATUSES),
            )
        )).scalars()
        if (row.payload or {}).get("proposal_key")
    }

    proposals: list[dict[str, Any]] = []
    for capture in captures:
        if not await _capture_partition_open(session, capture):
            continue  # sealed/unknown partition: no new obligations
        for proposal in extract_shape_proposals(capture.text_content):
            key = proposal_key(capture.id, proposal["shape"],
                               proposal["evidence"])
            if key in existing_keys or key in tombstoned_keys:
                continue
            proposals.append({
                **proposal,
                "capture_id": str(capture.id),
                "captured_at": _iso(capture.captured_at),
                "subject": {"kind": capture.subject_kind,
                            "label": capture.subject_label},
                "subject_id": (str(capture.subject_id)
                               if capture.subject_id else None),
                "proposal_key": key,
            })
    return proposals


async def accept_shape_proposal(
    session: AsyncSession, user_id: uuid.UUID, *,
    capture_id: uuid.UUID, proposal_key_value: str,
    commit: bool = True,
) -> tuple[Commitment, bool]:
    """Ratify one extracted proposal. Returns (commitment, created).

    The client names a proposal by key only; the shape is re-extracted
    from the capture server-side, so nothing the capture does not support
    can be created through this path. Re-accepting is idempotent.
    """
    capture = await session.get(Capture, capture_id)
    if capture is None or capture.user_id != user_id:
        raise LookupError("Capture not found")
    if capture.actor_kind != "owner":
        raise ValueError(
            "This capture is attributed to someone else; correct its "
            "attribution before turning it into your commitment.")
    # Partition is re-checked at ratification, not proposal time (Y x AA):
    # a subject sealed in between must not gain commitments, and a proxy
    # capture must never mint a self-partition commitment.
    subject_id: uuid.UUID | None = None
    if capture.subject_id is not None:
        from app.services.subjects import require_open_subject

        subject_id = (await require_open_subject(
            session, user_id, capture.subject_id)).id
    elif capture.subject_kind != "self":
        raise ValueError(
            "This capture's subject is unknown; correct its attribution "
            "before turning it into a commitment.")
    match = next(
        (p for p in extract_shape_proposals(capture.text_content)
         if proposal_key(capture.id, p["shape"], p["evidence"])
         == proposal_key_value),
        None,
    )
    if match is None:
        raise ValueError(
            "That proposal no longer matches this capture's text; "
            "scan again and ratify what is actually there.")

    existing = next(
        (row for row in (await session.execute(
            select(Commitment).where(Commitment.owner_user_id == user_id)
        )).scalars()
         if (row.data or {}).get("shape_proposal_key") == proposal_key_value),
        None,
    )
    item = await _shape_review_item(session, user_id, proposal_key_value)
    if item is not None and item.status in _TOMBSTONE_STATUSES:
        raise ValueError(
            "You dismissed this proposal; it stays dismissed. "
            "Capture it again if you want it tracked.")
    if existing is not None:
        await _resolve_shape_item(session, item, existing)
        if commit:
            await session.commit()
        return existing, False

    shape = dict(match["shape"])
    due_at, not_before, shape = normalize_shape_columns(
        shape, due_at=None, not_before=None, now=_now())
    # CZ1: ratifying a shape the reader already tracks (paraphrase,
    # same due + subject, or same source capture) converges on that
    # row instead of minting a twin.
    from app.services.commitments import (
        commitment_capture_ids,
        commitment_local_due_date,
        obligation_identity_match,
    )

    shape_due = due_at.date().isoformat() if due_at else None
    twin = next(
        (row for row in (await session.execute(
            select(Commitment).where(
                Commitment.owner_user_id == user_id,
                Commitment.status.in_(  # type: ignore[attr-defined]
                    ["suggested", "planned", "in_progress"])))
        ).scalars()
         if row.subject_id == subject_id
         and obligation_identity_match(
             row.title, commitment_local_due_date(row),
             match["title"], shape_due,
             shared_source=str(capture.id)
             in commitment_capture_ids(row)
             or (row.data or {}).get("shape_source_capture_id")
             == str(capture.id))),
        None,
    )
    if twin is not None:
        await _resolve_shape_item(session, item, twin)
        if commit:
            await session.commit()
        return twin, False
    commitment = Commitment(
        owner_user_id=user_id,
        subject_id=subject_id,
        title=match["title"],
        description=f"From your capture: “{match['evidence']}”",
        status="planned",
        due_at=due_at,
        not_before=not_before,
        confidence=match["confidence"],
        data={
            "shape": shape,
            "subject": {"kind": capture.subject_kind,
                        "label": capture.subject_label},
            "shape_proposal_key": proposal_key_value,
            "shape_source_capture_id": str(capture.id),
            "shape_evidence": match["evidence"],
            "shape_ratified_at": _now().isoformat(),
        },
    )
    session.add(commitment)
    await session.flush()
    await _resolve_shape_item(session, item, commitment)
    if commit:
        await session.commit()
        await session.refresh(commitment)
    return commitment, True


async def _resolve_shape_item(
    session: AsyncSession, item: ReviewItem | None,
    commitment: Commitment,
) -> None:
    """Accepting anywhere retires the pending Inbox card for it."""
    if item is None or item.status != "pending":
        return
    item.status = "accepted"
    item.decided_at = _now()
    item.updated_at = _now()
    item.payload = {**(item.payload or {}),
                    "commitment_id": str(commitment.id)}
    session.add(item)
    await session.flush()


async def surface_shape_proposals(
    session: AsyncSession, capture: Capture,
) -> list[ReviewItem]:
    """Capture-processing hook: extracted shapes arrive in the Inbox.

    Idempotent per proposal key: a pending card is returned as-is, a
    dismissed/rejected card is a tombstone and is never resurrected,
    and an already-accepted proposal creates nothing. Other-actor
    captures stay quarantined. Caller commits. Ask-ledger charging
    happens inside ``upsert_review_item`` (commitment class), so an
    over-budget proposal stays pending-but-invisible, not lost.
    """
    if capture.actor_kind != "owner" or not capture.text_content:
        return []
    if not await _capture_partition_open(session, capture):
        return []  # sealed/unknown partition: no evidence card surfaces
    from app.services.inbox import upsert_review_item

    accepted_keys = {
        str((row.data or {}).get("shape_proposal_key"))
        for row in (await session.execute(
            select(Commitment).where(
                Commitment.owner_user_id == capture.user_id)
        )).scalars()
        if (row.data or {}).get("shape_proposal_key")
    }
    surfaced: list[ReviewItem] = []
    for proposal in extract_shape_proposals(capture.text_content):
        key = proposal_key(capture.id, proposal["shape"],
                           proposal["evidence"])
        if key in accepted_keys:
            continue
        existing = await _shape_review_item(session, capture.user_id, key)
        if existing is not None:
            if existing.status == "pending":
                surfaced.append(existing)
            continue  # tombstone / accepted: never resurrect
        shape_type = str(proposal["shape"].get("type") or "shape")
        item = await upsert_review_item(
            session,
            user_id=capture.user_id,
            kind=SHAPE_REVIEW_KIND,
            source_type=SHAPE_SOURCE_TYPE,
            source_id=shape_source_id(key),
            title=f"Track this {shape_type.replace('_', ' ')}? "
                  f"{proposal['title']}",
            summary=proposal["evidence"],
            payload={
                "proposal_key": key,
                "capture_id": str(capture.id),
                "shape": proposal["shape"],
                "evidence": proposal["evidence"],
                "proposal_title": proposal["title"],
                "subject": {"kind": capture.subject_kind,
                            "label": capture.subject_label},
                "subject_id": (str(capture.subject_id)
                               if capture.subject_id else None),
            },
            confidence=proposal["confidence"],
            choices=[
                {"id": "accept", "label": "Track it"},
                {"id": "dismiss", "label": "Dismiss"},
            ],
            capture_id=capture.id,
        )
        surfaced.append(item)
    return surfaced


async def dismiss_shape_proposal(
    session: AsyncSession, user_id: uuid.UUID, *,
    capture_id: uuid.UUID, proposal_key_value: str,
) -> ReviewItem:
    """Dismiss one proposal and leave a tombstone (caller commits).

    Works whether or not capture processing already surfaced an Inbox
    card: dismissing from the scan UI writes the same tombstone, so
    neither rescan nor reprocessing brings the proposal back.
    """
    capture = await session.get(Capture, capture_id)
    if capture is None or capture.user_id != user_id:
        raise LookupError("Capture not found")
    match = next(
        (p for p in extract_shape_proposals(capture.text_content)
         if proposal_key(capture.id, p["shape"], p["evidence"])
         == proposal_key_value),
        None,
    )
    if match is None:
        raise ValueError(
            "That proposal no longer matches this capture's text; "
            "scan again and dismiss what is actually there.")
    item = await _shape_review_item(session, user_id, proposal_key_value)
    if item is not None and item.status == "accepted":
        raise ValueError(
            "This proposal was already accepted and is being tracked; "
            "cancel the commitment instead of dismissing the proposal.")
    if item is None:
        item = ReviewItem(
            user_id=user_id,
            kind=SHAPE_REVIEW_KIND,
            source_type=SHAPE_SOURCE_TYPE,
            source_id=shape_source_id(proposal_key_value),
            title=f"Track this? {match['title']}",
            summary=match["evidence"],
            payload={
                "proposal_key": proposal_key_value,
                "capture_id": str(capture.id),
                "shape": match["shape"],
                "evidence": match["evidence"],
                "proposal_title": match["title"],
            },
            confidence=match["confidence"],
            choices=[
                {"id": "accept", "label": "Track it"},
                {"id": "dismiss", "label": "Dismiss"},
            ],
            capture_id=capture.id,
        )
    item.status = "dismissed"
    item.decided_at = _now()
    item.updated_at = _now()
    item.payload = {**(item.payload or {}),
                    "dismissed_via": "shape_proposal_dismiss"}
    session.add(item)
    await session.flush()
    return item
