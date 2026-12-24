"""Homework photo loop: capture -> OCR text -> extracted commitments ->
Inbox confirmation -> wake brief -> nudge.

OCR itself is the existing artifact pipeline (LLM OCR -> ContentChunk);
this module accepts OCR text (from a capture's chunks or directly) and
extracts commitments deterministically, so the loop is testable without
an LLM. Commitments are ordinary LifeLog context: Life-Area scoped via
ContextLink, citable to the source capture/photo.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ContextLink, LifeArea, ReviewItem
from app.models.files import Commitment, Notification
from app.services.client_tokens import audit

MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}

_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_MONTH_DAY = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?",
    re.IGNORECASE,
)
_DAY_MONTH = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,?\s+(\d{4}))?",
    re.IGNORECASE,
)
_WEEKDAY = re.compile(
    r"\b(?:due\s+)?(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\b", re.IGNORECASE
)
_RELATIVE = re.compile(r"\bdue\s+(today|tomorrow)\b", re.IGNORECASE)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _resolve_month_day(month: int, day: int, year: int | None, ref: datetime) -> datetime:
    candidate = datetime(year or ref.year, month, day, 23, 59)
    if year is None and candidate.date() < ref.date():
        candidate = datetime(ref.year + 1, month, day, 23, 59)
    return candidate


def parse_homework_lines(text: str, *, reference: datetime | None = None) -> list[dict]:
    """Extract {title, class_name, due_at, confidence, evidence} per line."""
    ref = reference or _utcnow()
    results: list[dict] = []
    for raw_line in text.splitlines():
        line = raw_line.strip(" -•\t")
        if len(line) < 4:
            continue
        due_at: datetime | None = None
        confidence = 0.0
        match = _ISO.search(line)
        if match:
            due_at = datetime(
                int(match.group(1)), int(match.group(2)), int(match.group(3)), 23, 59
            )
            confidence = 0.9
        if due_at is None and (match := _MONTH_DAY.search(line)):
            due_at = _resolve_month_day(
                MONTHS[match.group(1).casefold()[:3]],
                int(match.group(2)),
                int(match.group(3)) if match.group(3) else None,
                ref,
            )
            confidence = 0.85
        if due_at is None and (match := _DAY_MONTH.search(line)):
            due_at = _resolve_month_day(
                MONTHS[match.group(2).casefold()[:3]],
                int(match.group(1)),
                int(match.group(3)) if match.group(3) else None,
                ref,
            )
            confidence = 0.85
        if due_at is None and (match := _RELATIVE.search(line)):
            days = 0 if match.group(1).casefold() == "today" else 1
            due_at = (ref + timedelta(days=days)).replace(hour=23, minute=59, second=0, microsecond=0)
            confidence = 0.8
        if due_at is None and "due" in line.casefold() and (match := _WEEKDAY.search(line)):
            target = WEEKDAYS[match.group(1).casefold()[:3]]
            delta = (target - ref.weekday()) % 7 or 7
            due_at = (ref + timedelta(days=delta)).replace(
                hour=23, minute=59, second=0, microsecond=0
            )
            confidence = 0.65
        if due_at is None:
            continue
        title = re.sub(r"\bdue\b.*$", "", line, flags=re.IGNORECASE).strip(" -—–:|,")  # noqa: RUF001 (intentional dash variants in OCR text)
        title = _ISO.sub("", title).strip(" -—–:|,")  # noqa: RUF001 (intentional dash variants in OCR text)
        if not title:
            title = line
        class_name = None
        if ":" in title:
            class_name, _, rest = title.partition(":")
            class_name, title = class_name.strip(), rest.strip() or title
        elif " - " in title or " — " in title:
            parts = re.split(r"\s+[-—–]\s+", title, maxsplit=1)  # noqa: RUF001 (intentional dash variants in OCR text)
            if len(parts) == 2 and len(parts[0]) <= 40:
                class_name, title = parts[0].strip(), parts[1].strip()
        results.append(
            {
                "title": title,
                "class_name": class_name,
                "due_at": due_at,
                "confidence": confidence,
                "evidence": raw_line.strip(),
            }
        )
    return results


async def ingest_homework_ocr(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    ocr_text: str,
    capture_id: uuid.UUID | None = None,
    area_slug: str | None = "school",
    reference: datetime | None = None,
) -> list[Commitment]:
    """Create suggested commitments + Inbox review items from OCR text."""
    capture = None
    if capture_id is not None:
        capture = await session.get(Capture, capture_id)
        if capture is None or capture.user_id != user_id:
            raise ValueError("capture not found")
    area = None
    if area_slug:
        area = (
            await session.execute(
                select(LifeArea).where(
                    LifeArea.user_id == user_id, LifeArea.slug == area_slug
                )
            )
        ).scalars().first()
    created: list[Commitment] = []
    for item in parse_homework_lines(ocr_text, reference=reference):
        commitment = Commitment(
            owner_user_id=user_id,
            title=item["title"],
            description=f"Homework for {item['class_name']}" if item["class_name"] else "Homework",
            status="suggested",
            due_at=item["due_at"],
            confidence=item["confidence"],
            data={
                "kind": "homework",
                "class_name": item["class_name"],
                "evidence": item["evidence"],
                "source_capture_id": str(capture_id) if capture_id else None,
                "requires_review": True,
            },
        )
        session.add(commitment)
        await session.flush()
        if area is not None:
            session.add(
                ContextLink(
                    life_area_id=area.id,
                    target_type="commitment",
                    target_id=commitment.id,
                    source="homework_ingest",
                    confidence=item["confidence"],
                )
            )
        session.add(
            ReviewItem(
                user_id=user_id,
                kind="homework_commitment",
                source_type="commitment",
                source_id=commitment.id,
                capture_id=capture_id,
                life_area_id=area.id if area else None,
                title=f"Homework due {item['due_at'].date()}: {item['title']}",
                summary=item["evidence"],
                payload={
                    "class_name": item["class_name"],
                    "due_at": item["due_at"].isoformat(),
                    "evidence": item["evidence"],
                },
                choices=[{"id": "accept"}, {"id": "reject"}],
                consequential=True,
                confidence=item["confidence"],
            )
        )
        created.append(commitment)
    await audit(
        session, user_id=user_id, actor="agent", action="homework.ingest",
        detail={"created": len(created), "capture_id": str(capture_id) if capture_id else None},
    )
    await session.flush()
    return created


async def schedule_homework_nudge(
    session: AsyncSession, commitment: Commitment, *, lead_hours: int = 24
) -> Notification | None:
    if commitment.due_at is None:
        return None
    note = Notification(
        owner_user_id=commitment.owner_user_id,
        commitment_id=commitment.id,
        channel="in_app",
        title=f"Due soon: {commitment.title}",
        body=f"{commitment.title} is due {commitment.due_at.isoformat()}",
        scheduled_for=commitment.due_at - timedelta(hours=lead_hours),
        payload={"type": "homework_nudge"},
    )
    session.add(note)
    await session.flush()
    return note


async def deliver_due_notifications(
    session: AsyncSession, *, user_id: uuid.UUID, now: datetime | None = None
) -> list[Notification]:
    """Real outbox delivery for the in_app channel.

    Other channels (push/email/webhook) are adapters behind this seam:
    they consume pending Notification rows and mark them delivered/failed.
    """
    now = now or _utcnow()
    rows = (
        await session.execute(
            select(Notification).where(
                Notification.owner_user_id == user_id,
                Notification.status == "pending",
                Notification.scheduled_for <= now,
            )
        )
    ).scalars().all()
    for note in rows:
        if note.channel == "in_app":
            note.status = "delivered"
            note.delivered_at = now
            note.attempts += 1
            session.add(note)
    await session.flush()
    return [n for n in rows if n.status == "delivered"]


async def deliver_all_due_notifications(
    session: AsyncSession, *, now: datetime | None = None
) -> int:
    """Scheduler entry point: automatic reminder delivery for every user.

    This closes the homework-loop gap where accepting a deadline scheduled
    a reminder that nothing ever delivered.
    """
    now = now or _utcnow()
    rows = (
        await session.execute(
            select(Notification).where(
                Notification.status == "pending",
                Notification.scheduled_for <= now,
                Notification.channel == "in_app",
            )
        )
    ).scalars().all()
    for note in rows:
        note.status = "delivered"
        note.delivered_at = now
        note.attempts += 1
        session.add(note)
    await session.flush()
    return len(rows)
