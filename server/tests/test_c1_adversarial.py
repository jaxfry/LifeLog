"""Cycle-1 adversarial regressions: silent obligation loss must stay fixed.

Each test mirrors a probe from the lane-C adversarial report (scoped
captures, pending-vs-pending conflicts, duplicate accept-merge reminder,
restore completeness, bulk poison, delete reporting, suppression scope,
revoked-agent proposals) at the smallest seam that proves the fix.
"""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ContextLink, ReviewItem
from app.models.files import Commitment, Notification
from tests.reader_fixtures import obligation, read_batch

ZONE = "America/Vancouver"


def _today():
    return datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()


def _phrase(days: int) -> str:
    day = _today() + timedelta(days=days)
    return f"due {day.strftime('%B')} {day.day}, {day.year}"


async def _area(client: AsyncClient, name: str) -> str:
    response = await client.post("/api/v1/life-areas", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _note(client: AsyncClient, text: str, **extra) -> str:
    body = {"text": text, "timezone": ZONE, **extra}
    response = await client.post("/api/v1/captures/notes", json=body)
    assert response.status_code == 201, response.text
    return response.json()["capture"]["id"]


def _reported(quote: str, title: str, due: str) -> dict:
    return {**obligation(quote, title, due),
            "modality": "reported", "attribution": "source"}


async def _pending_obligations(client: AsyncClient) -> list[dict]:
    response = await client.get("/api/v1/inbox", params={"limit": 500})
    assert response.status_code == 200, response.text
    return [row for row in response.json() if row["kind"] == "source_obligation"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scoped_capture_obligation_reaches_owner_inbox(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    """A5: a selected_areas note's obligation is pending, not withdrawn."""
    session.add(mock_user)
    await session.commit()
    personal = await _area(async_client, "Personal")
    line = f"Personal dentist forms {_phrase(5)}"
    capture_id = await _note(
        async_client, line,
        privacy={"visibility": "selected_areas", "allowed_area_ids": [personal]},
    )
    await read_batch(session, _reported(line, "Personal dentist forms", _phrase(5)))
    items = await _pending_obligations(async_client)
    assert len(items) == 1, items
    assert items[0]["capture_id"] == capture_id
    assert items[0]["life_area_id"] == personal
    assert items[0]["obligation"]["title"] == "Personal dentist forms"
    # Accepting in scope tracks it with a reminder.
    decided = await async_client.post(
        f"/api/v1/inbox/{items[0]['id']}/decision", json={"decision": "accept"})
    assert decided.status_code == 200, decided.text
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert len(commitments) == 1 and commitments[0].status == "planned"
    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitments[0].id,
        Notification.status == "pending"))).scalars())
    assert len(notices) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_tighten_privacy_before_reading_still_surfaces_obligation(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    """A11: tightening to School before the reader runs re-queues in scope."""
    session.add(mock_user)
    await session.commit()
    school = await _area(async_client, "School")
    line = f"Tighten probe homework {_phrase(6)}"
    capture_id = await _note(async_client, line)
    patched = await async_client.patch(
        f"/api/v1/captures/{capture_id}/privacy",
        json={"visibility": "selected_areas", "allowed_area_ids": [school]})
    assert patched.status_code == 200, patched.text
    processing = patched.json()["processing"]
    assert processing["understanding"] == "pending", processing
    await read_batch(session, _reported(line, "Tighten probe homework", _phrase(6)))
    items = await _pending_obligations(async_client)
    assert len(items) == 1, items
    assert items[0]["life_area_id"] == school
    detail = await async_client.get(f"/api/v1/captures/{capture_id}")
    # Read in the new scope (not pending forever); the obligation itself
    # is the outstanding decision, surfaced as needs_review.
    assert detail.json()["processing"]["understanding"] in {"completed", "incomplete"}
    assert detail.json()["processing"]["actions"] == "needs_review"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_tighten_privacy_preserves_pending_and_accepted_items(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    """A5: privacy tightening never dismisses pending/accepted review work."""
    session.add(mock_user)
    await session.commit()
    school = await _area(async_client, "School")
    personal = await _area(async_client, "Personal")
    board_line = f"School physics worksheet {_phrase(5)}"
    board_id = await _note(async_client, board_line, life_area_ids=[school])
    personal_line = f"Personal dentist forms {_phrase(5)}"
    await _note(
        async_client, personal_line, life_area_ids=[personal],
        privacy={"visibility": "selected_areas", "allowed_area_ids": [personal]})
    await read_batch(
        session,
        _reported(board_line, "School physics worksheet", _phrase(5)),
        _reported(personal_line, "Personal dentist forms", _phrase(5)),
    )
    items = await _pending_obligations(async_client)
    assert len(items) == 2, items
    school_item = next(i for i in items if "physics" in i["title"].lower())
    decided = await async_client.post(
        f"/api/v1/inbox/{school_item['id']}/decision", json={"decision": "accept"})
    assert decided.status_code == 200, decided.text
    patched = await async_client.patch(
        f"/api/v1/captures/{board_id}/privacy",
        json={"visibility": "selected_areas", "allowed_area_ids": [school]})
    assert patched.status_code == 200, patched.text
    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "source_obligation"))).scalars())
    by_title = {row.title: row for row in rows}
    accepted = next(r for t, r in by_title.items() if "physics" in t.lower())
    pending = next(r for t, r in by_title.items() if "dentist" in t.lower())
    assert accepted.status == "accepted" and accepted.payload.get("commitment_id")
    assert pending.status == "pending"
    assert pending.payload.get("claim_id")
    assert str(pending.life_area_id) == personal
    claim = await session.get(MemoryClaim, pending.source_id)
    assert claim is not None and claim.invalidated_at is None
    assert claim.reconciliation_status not in {"rejected", "superseded"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scoped_creation_links_allowed_area_without_explicit_link(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    personal = await _area(async_client, "Personal")
    capture_id = await _note(
        async_client, "Scoped diary entry",
        privacy={"visibility": "selected_areas", "allowed_area_ids": [personal]})
    links = list((await session.execute(select(ContextLink).where(
        ContextLink.target_type == "capture",
        ContextLink.target_id == uuid.UUID(capture_id)))).scalars())
    assert {str(link.life_area_id) for link in links} == {personal}
    capture = await session.get(Capture, uuid.UUID(capture_id))
    assert capture is not None and capture.privacy["visibility"] == "selected_areas"
