"""Reader abstention surface: saved, nothing tracked — check?

The silent-abstention failure: an obligation-bearing capture is read,
the reader proposes nothing (bad quote grounding, model caution, a
harness artifact), and no card, error, or nag ever appears. The capture
looks saved; the deadline is simply not tracked.

This is the cheap safety net: when processing completes with zero
tracked obligations/claims for a capture whose text is conservatively
obligation-like, surface one quiet Inbox hint with manual-entry and
dismiss choices. Ordinary notes must not nag, so the heuristic requires
both an obligation signal and a time signal (or an explicit due/deadline
phrase with a date-ish token). Dismissal is respected for the same text;
tracked work resolves the hint.
"""

import hashlib
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment

ABSTENTION_KIND = "reader_abstention"
ABSTENTION_SOURCE_TYPE = "capture_abstention"
ABSTENTION_CHOICES = [
    {"id": "manual_entry", "label": "Type in what's owed"},
    {"id": "dismiss", "label": "Nothing to track"},
]

_DATEISH = re.compile(
    r"\b(?:mon|tue|wed|thu|fri|sat|sun)(?:day)?\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b"
    r"|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b(?:tomorrow|tonight|next week|this week|end of (?:the )?(?:day|week|month))\b",
    re.IGNORECASE,
)
_DUE_PHRASE = re.compile(
    r"\b(?:due|deadline|submit(?:ted)? by|hand in by|turn in by|expires?|"
    r"must be (?:in|done|submitted)|no later than)\b",
    re.IGNORECASE,
)
_TASK_SIGNAL = re.compile(
    r"\b(?:homework|assignment|lab report|essay|quiz|exam|midterm|final|project|"
    r"presentation|application|form|permission slip|worksheet|problem set|"
    r"reading response|submit|hand in|turn in|finish|complete|prepare|study for|"
    r"remember to|don't forget|do not forget|need to|have to|must)\b",
    re.IGNORECASE,
)


def obligation_like(text: str | None) -> bool:
    """Conservative: due-phrase + date, or task signal + date.

    "Due to the rain…" has no date-ish token; "I like chemistry" has
    neither signal; both stay quiet.
    """
    if not text or not text.strip():
        return False
    if not _DATEISH.search(text):
        return False
    return bool(_DUE_PHRASE.search(text) or _TASK_SIGNAL.search(text))


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _already_tracked(session: AsyncSession, capture: Capture) -> bool:
    """Any live commitment or pending obligation card for this capture?"""
    tracked = (await session.execute(select(Commitment.id).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.status.in_(("suggested", "planned", "in_progress")),
        Commitment.data["capture_id"].as_string() == str(capture.id),
    ).limit(1))).scalars().first()
    if tracked is not None:
        return True
    pending = (await session.execute(select(ReviewItem.id).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.capture_id == capture.id,
        ReviewItem.status == "pending",
        ReviewItem.kind != ABSTENTION_KIND,
    ).limit(1))).scalars().first()
    return pending is not None


async def maybe_surface_abstention(
    session: AsyncSession,
    capture: Capture,
    *,
    tracked_count: int,
    text: str | None = None,
) -> ReviewItem | None:
    """Surface/resolve the abstention hint for one processed capture.

    ``tracked_count`` is obligations+claims the reader produced for this
    capture. Non-zero resolves any hint. Zero plus obligation-like text
    (and nothing else tracked/pending for the capture) creates one.
    Privacy: processable captures with an owner only, same gate as loud
    failure items.
    """
    from app.services.context import capture_processable

    if capture.user_id is None or not capture_processable(capture):
        return None
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.source_type == ABSTENTION_SOURCE_TYPE,
        ReviewItem.source_id == capture.id,
    ))).scalars().first()
    if tracked_count > 0:
        if item is not None and item.status == "pending":
            item.status = "accepted"
            item.decided_at = _now()
            item.updated_at = _now()
            item.payload = {**(item.payload or {}), "resolved_by": "tracked_work"}
            session.add(item)
            await session.flush()
        return item
    body = text if text is not None else capture.text_content
    if not obligation_like(body):
        return None
    if await _already_tracked(session, capture):
        return None
    signature = hashlib.sha256((body or "").encode("utf-8")).hexdigest()[:16]
    if item is not None and item.status != "pending":
        if (item.payload or {}).get("text_signature") == signature:
            return item  # user already said nothing to track for this text
        item.status = "pending"
        item.decided_at = None
    if item is None:
        item = ReviewItem(
            user_id=capture.user_id, kind=ABSTENTION_KIND,
            source_type=ABSTENTION_SOURCE_TYPE, source_id=capture.id,
            capture_id=capture.id,
            title="Saved, nothing tracked — check?",
        )
    item.kind = ABSTENTION_KIND
    item.title = "Saved, nothing tracked — check?"
    item.summary = (
        "LifeLog read this but didn't track any obligation from it, and it "
        "looks like it may contain a deadline. The original is safe — type "
        "in what's owed, or dismiss if there's nothing to track."
    )
    item.choices = list(ABSTENTION_CHOICES)
    item.consequential = False
    item.priority = "normal"
    item.capture_id = capture.id
    item.payload = {
        **(item.payload or {}),
        "capture_id": str(capture.id),
        "text_signature": signature,
        "manual_entry_endpoint": f"/api/v1/captures/{capture.id}/manual-obligations",
        "last_seen_at": _now().isoformat(),
    }
    item.updated_at = _now()
    session.add(item)
    await session.flush()
    return item


async def resolve_abstention(session: AsyncSession, capture_id: uuid.UUID) -> bool:
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.source_type == ABSTENTION_SOURCE_TYPE,
        ReviewItem.source_id == capture_id,
        ReviewItem.status == "pending",
    ))).scalars().first()
    if item is None:
        return False
    item.status = "accepted"
    item.decided_at = _now()
    item.updated_at = _now()
    session.add(item)
    await session.flush()
    return True
