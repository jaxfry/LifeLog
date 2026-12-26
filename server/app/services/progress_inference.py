"""Conservative, deterministic passive progress candidate generation."""


from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.files import Commitment, CommitmentProgress
from app.models.ingest import Event
from app.models.school import AcademicWork, CourseSection
from app.services.progress import propose_progress
from app.services.textnorm import tokens as text_tokens

_STOP_WORDS = {
    "about", "after", "before", "class", "document", "google", "homework", "school",
    "the", "this", "with", "worksheet",
}


async def infer_school_progress_from_event(
    session: AsyncSession,
    event: Event,
) -> CommitmentProgress | None:
    """Suggest elapsed work only when one open item is a uniquely strong lexical match."""
    if event.owner_user_id is None or event.event_type not in {"app_usage", "browsing", "document_edit"}:
        return None
    data = event.data or {}
    if data.get("source") != "activitywatch" and event.event_type != "document_edit":
        return None
    duration_seconds = _duration_seconds(event)
    if duration_seconds < 300 or duration_seconds > 14_400:
        return None
    signal = " ".join(
        str(data.get(key) or "") for key in ("app", "title", "url", "path", "document")
    )
    signal_tokens = _tokens(signal)
    if not signal_tokens:
        return None
    rows = (
        await session.execute(
            select(AcademicWork, Commitment, CourseSection)
            .join(Commitment, Commitment.id == AcademicWork.commitment_id)
            .join(CourseSection, CourseSection.id == AcademicWork.course_section_id)
            .where(
                AcademicWork.owner_user_id == event.owner_user_id,
                Commitment.status.in_(["planned", "in_progress"]),
            )
        )
    ).all()
    scored: list[tuple[float, Commitment, CourseSection, set[str]]] = []
    for _, commitment, course in rows:
        title_tokens = _tokens(commitment.title)
        distinctive = title_tokens & signal_tokens
        if not distinctive:
            continue
        title_score = len(distinctive) / max(len(title_tokens), 1)
        course_tokens = _tokens(" ".join(filter(None, [course.display_name, course.code])))
        course_bonus = 0.2 if course_tokens & signal_tokens else 0.0
        score = min(title_score + course_bonus, 1.0)
        if score >= 0.55:
            scored.append((score, commitment, course, distinctive))
    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.15):
        return None
    score, commitment, course, matched = scored[0]
    minutes = max(int(duration_seconds // 60), 1)
    return await propose_progress(
        session,
        owner_user_id=event.owner_user_id,
        commitment_id=commitment.id,
        amount=minutes,
        unit="minutes",
        origin="passive_activity",
        source_type="event",
        source_id=event.id,
        confidence=min(0.5 + score * 0.35, 0.85),
        note=(
            f"Possible work on {commitment.title} in {course.display_name}: "
            f"{minutes} minutes; matched {', '.join(sorted(matched))}."
        ),
        observed_at=event.end_time or event.start_time,
    )


def _duration_seconds(event: Event) -> float:
    if event.end_time is not None:
        return max((event.end_time - event.start_time).total_seconds(), 0.0)
    value = (event.data or {}).get("duration")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in text_tokens(value)
        if len(token) >= 3 and token not in _STOP_WORDS
    }
