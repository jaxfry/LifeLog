"""First-use behavior, isolated from pilot records and external providers."""

import asyncio
import uuid
from datetime import date

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.planning import PlanningProfile
from app.models.school import AcademicTerm, AcademicWork, CourseSection
from app.services import school

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def test_first_assignment_needs_only_title_and_preserves_full_instructions(
    async_client,
    session,
    mock_user,
) -> None:
    session.add(mock_user)
    await session.commit()
    instructions = "Read every instruction; write an outline, then upload to Teams.\n" * 250
    response = await async_client.post(
        "/api/v1/school/work",
        json={
            "title": "First actual assignment",
            "description": instructions,
            "timezone": "America/Vancouver",
        },
    )
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["commitment"]["description"] == instructions
    assert result["course"]["display_name"] == "General schoolwork"
    assert result["academic_work"]["estimate_min_minutes"] is None
    assert (await session.execute(select(PlanningProfile))).scalars().all() == []
    term = (await session.execute(select(AcademicTerm))).scalars().one()
    assert term.data == {"calendar_filing_bucket": True}
    assert "recording_permission_acknowledged" not in term.data
    assert (await async_client.get("/api/v1/school/terms")).status_code == 200
    # A second assignment reuses grouping without asking the user to maintain it.
    second = await async_client.post("/api/v1/school/work", json={"title": "Another obligation"})
    assert second.status_code == 201, second.text
    assert second.json()["course"]["id"] == result["course"]["id"]
    assert len((await session.execute(select(AcademicTerm))).scalars().all()) == 1


async def test_inline_course_reuse_and_explicit_course_selection(async_client, session, mock_user) -> None:
    session.add(mock_user)
    await session.commit()
    first = await async_client.post(
        "/api/v1/school/work",
        json={
            "title": "Physics worksheet",
            "course_name": "Physics 12",
        },
    )
    assert first.status_code == 201, first.text
    course_id = first.json()["course"]["id"]
    for fields in ({"course_name": "Physics 12"}, {"course_section_id": course_id}):
        response = await async_client.post("/api/v1/school/work", json={"title": "Next worksheet", **fields})
        assert response.status_code == 201, response.text
        assert response.json()["course"]["id"] == course_id
    assert len((await session.execute(select(CourseSection))).scalars().all()) == 1
    duplicate = await async_client.post("/api/v1/school/courses", json={"display_name": "Physics 12"})
    assert duplicate.status_code == 400
    assert len((await session.execute(select(AcademicWork))).scalars().all()) == 3


async def test_inline_setup_rolls_back_and_rejects_foreign_terms(async_client, session, mock_user) -> None:
    session.add(mock_user)
    foreign = User(id=uuid.uuid4(), username="other-first-use", hashed_password="unused")
    session.add(foreign)
    await session.commit()
    term = await school.create_term(
        session,
        owner_user_id=foreign.id,
        name="Other term",
        starts_on=date(2026, 1, 1),
        ends_on=date(2026, 12, 31),
        timezone="UTC",
    )
    term_id = str(term.id)
    await session.commit()
    for fields in ({"term_id": term_id}, {"timezone": "Invalid/Zone"}, {"course_name": "!!!"}):
        response = await async_client.post("/api/v1/school/work", json={"title": "Must not save", **fields})
        assert response.status_code == (404 if "term_id" in fields else 400), response.text
    assert (
        not (await session.execute(select(AcademicTerm).where(AcademicTerm.owner_user_id == mock_user.id)))
        .scalars()
        .all()
    )
    assert not (await session.execute(select(AcademicWork))).scalars().all()


async def test_failed_assignment_does_not_leave_first_use_containers(
    async_client, session, mock_user, monkeypatch
) -> None:
    session.add(mock_user)
    await session.commit()

    async def reject(*args, **kwargs) -> None:
        raise ValueError("Simulated failure after course creation")

    monkeypatch.setattr(school, "create_academic_work", reject)
    response = await async_client.post("/api/v1/school/work", json={"title": "Will fail", "course_name": "Physics"})
    assert response.status_code == 400
    assert not (await session.execute(select(AcademicTerm))).scalars().all()
    assert not (await session.execute(select(CourseSection))).scalars().all()


async def test_school_feature_flag_does_not_require_area_creation(
    async_client, session, mock_user, monkeypatch
) -> None:
    from app.core.config import settings
    from app.models.context import LifeArea

    session.add(mock_user)
    await session.commit()
    monkeypatch.setattr(settings, "SCHOOL_ENABLED", False)
    response = await async_client.get("/api/v1/features")
    assert response.status_code == 200
    assert response.json() == {"school": False}
    assert not (await session.execute(select(LifeArea))).scalars().all()


async def test_concurrent_first_assignments_share_one_course_on_postgres(session, mock_user) -> None:
    from tests.conftest import TestAsyncSessionLocal, test_engine

    if test_engine.dialect.name != "postgresql":
        pytest.skip("Transaction advisory locks require PostgreSQL")
    session.add(mock_user)
    await session.commit()
    owner = mock_user.id

    async def create_one(title: str) -> uuid.UUID:
        async with TestAsyncSessionLocal() as independent:
            course = await school.resolve_manual_course(independent, owner_user_id=owner, course_name="Physics")
            await school.create_academic_work(
                independent, owner_user_id=owner, course_section_id=course.id, title=title
            )
            await independent.commit()
            return course.id

    ids = await asyncio.gather(create_one("A"), create_one("B"))
    assert ids[0] == ids[1]
    assert len((await session.execute(select(AcademicTerm))).scalars().all()) == 1
    assert len((await session.execute(select(CourseSection))).scalars().all()) == 1
    assert len((await session.execute(select(AcademicWork))).scalars().all()) == 2
