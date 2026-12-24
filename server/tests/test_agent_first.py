"""Agent-first layer: brief, tokens, homework loop, lemons, proactive, portability."""

import uuid
from datetime import datetime, timedelta

import pytest

from app.models.claims import MemoryClaim
from app.models.context import ContextLink, LifeArea, ReviewItem
from app.models.files import Commitment, Notification
from app.services.agent_tools import execute_general_tool
from app.services.brief import compile_brief, estimate_tokens, salience
from app.services.client_tokens import (
    authenticate_client_token,
    create_client_token,
    granted_area_ids,
    revoke_client_token,
)
from app.services.homework import (
    deliver_due_notifications,
    ingest_homework_ocr,
    parse_homework_lines,
)
from app.services.inbox import decide_review_item
from app.services.portability import export_user_data, forget_target
from app.services.proactive import run_daily_proactive

NOW = datetime(2026, 12, 24, 7, 0, 0)


async def _area(session, user, slug="school"):
    area = LifeArea(user_id=user.id, slug=slug, name=slug.title())
    session.add(area)
    await session.flush()
    return area


async def _commitment(session, user, title, due_days=1, area=None):
    c = Commitment(
        owner_user_id=user.id, title=title, status="planned",
        due_at=NOW + timedelta(days=due_days),
    )
    session.add(c)
    await session.flush()
    if area is not None:
        session.add(ContextLink(
            life_area_id=area.id, target_type="commitment", target_id=c.id
        ))
        await session.flush()
    return c


@pytest.mark.unit
def test_parse_homework_lines():
    text = (
        "Physics 12: Lab report due Jan 9\n"
        "English essay - due tomorrow\n"
        "Math problem set due 2027-01-12\n"
        "Random whiteboard scribble\n"
        "Chem quiz due Friday\n"
    )
    items = parse_homework_lines(text, reference=datetime(2026, 12, 24, 12, 0))
    titles = [i["title"] for i in items]
    assert "Lab report" in titles
    assert items[0]["class_name"] == "Physics 12"
    assert items[0]["due_at"].month == 1 and items[0]["due_at"].year == 2027
    assert len(items) == 4


@pytest.mark.unit
def test_salience_decays():
    fresh = salience(confidence=0.9, learned_at=NOW, now=NOW)
    old = salience(confidence=0.9, learned_at=NOW - timedelta(days=90), now=NOW)
    assert fresh > 0.25 > old


async def test_brief_scoping_budget_and_lemons(session, mock_user):
    school = await _area(session, mock_user, "school")
    await _commitment(session, mock_user, "Physics lab", area=school)
    await _commitment(session, mock_user, "Secret dentist", area=None)
    lemon = MemoryClaim(
        owner_user_id=mock_user.id, kind="attribute", predicate="has_no_lemons",
        value={"text": "no lemons for microwave cleaning"}, extractor="test",
        extraction_version=1, ontology_version="1", derivation_key=uuid.uuid4().hex,
        reconciliation_status="accepted", quality_score=0.95, learned_at=NOW,
    )
    session.add(lemon)
    await session.commit()

    owner = await compile_brief(session, user_id=mock_user.id, moment="wake", now=NOW)
    assert owner["ambient"]["due_count"] == 2
    assert owner["estimated_tokens"] <= owner["token_budget"] == 800
    assert estimate_tokens(owner) <= 800

    scoped = await compile_brief(
        session, user_id=mock_user.id, moment="wake", now=NOW,
        area_ids=[school.id], data_classes=["commitments"],
    )
    titles = [d["title"] for d in scoped["due_soon"]]
    assert titles == ["Physics lab"]  # unlinked commitment invisible to scoped client
    assert scoped["facts"] == []  # data class not granted

    await execute_general_tool(
        session, user_id=mock_user.id, actor="agent", name="suppress_fact",
        args={"pattern": "lemons", "reason": "stop bringing this up"},
    )
    await session.commit()
    after = await compile_brief(session, user_id=mock_user.id, moment="wake", now=NOW)
    assert all("lemon" not in f["text"].casefold() for f in after["facts"])


async def test_client_token_revocation_makes_stranger(session, mock_user):
    school = await _area(session, mock_user, "school")
    await _commitment(session, mock_user, "Physics lab", area=school)
    await session.commit()
    token, raw = await create_client_token(
        session, user_id=mock_user.id, name="solace",
        area_slugs=["school", "nonexistent"], data_classes=["commitments"],
    )
    await session.commit()
    assert token.area_slugs == ["school"]  # unowned area not granted
    authed = await authenticate_client_token(session, raw)
    assert authed is not None
    brief = await compile_brief(
        session, user_id=mock_user.id, moment="wake", now=NOW,
        area_ids=await granted_area_ids(session, authed),
        data_classes=list(authed.data_classes),
    )
    assert brief["due_soon"][0]["title"] == "Physics lab"
    await revoke_client_token(session, user_id=mock_user.id, token_id=token.id)
    await session.commit()
    assert await authenticate_client_token(session, raw) is None


async def test_homework_loop_end_to_end(session, mock_user):
    await _area(session, mock_user, "school")
    await session.commit()
    created = await ingest_homework_ocr(
        session, user_id=mock_user.id,
        ocr_text="Physics 12: Lab report due Dec 26\nEnglish: Essay due Dec 27",
        reference=NOW,
    )
    await session.commit()
    assert len(created) == 2
    assert all(c.status == "suggested" for c in created)

    from sqlmodel import select

    items = (
        await session.execute(
            select(ReviewItem).where(ReviewItem.kind == "homework_commitment")
        )
    ).scalars().all()
    assert len(items) == 2
    # Accept first with a correction, reject second.
    await decide_review_item(session, items[0], "accept", {"title": "Physics lab report"})
    await decide_review_item(session, items[1], "reject", {})
    await session.commit()
    await session.refresh(created[0])
    assert created[0].status == "planned"
    assert created[0].title == "Physics lab report"

    brief = await compile_brief(session, user_id=mock_user.id, moment="wake", now=NOW)
    assert [d["title"] for d in brief["due_soon"]] == ["Physics lab report"]

    notes = (
        await session.execute(select(Notification))
    ).scalars().all()
    assert len(notes) == 1  # nudge scheduled on accept
    delivered = await deliver_due_notifications(
        session, user_id=mock_user.id, now=NOW + timedelta(days=2)
    )
    assert len(delivered) == 1 and delivered[0].status == "delivered"


async def test_proactive_bounded_and_export_forget(session, mock_user):
    c = await _commitment(session, mock_user, "Physics lab")
    await session.commit()
    assert (await run_daily_proactive(
        session, user_id=mock_user.id, now=NOW, enabled=False
    ))["acted"] is False
    first = await run_daily_proactive(
        session, user_id=mock_user.id, now=NOW, enabled=True
    )
    await session.commit()
    assert first["acted"] is True
    second = await run_daily_proactive(
        session, user_id=mock_user.id, now=NOW, enabled=True
    )
    assert second == {"acted": False, "reason": "already_acted_today"}

    exported = await export_user_data(session, user_id=mock_user.id)
    assert exported["format"] == "lifelog-export-v1"
    assert [x["title"] for x in exported["commitments"]] == ["Physics lab"]

    result = await forget_target(
        session, user_id=mock_user.id, target_type="commitment", target_id=c.id
    )
    await session.commit()
    assert result["forgotten"] is True
    exported = await export_user_data(session, user_id=mock_user.id)
    assert exported["commitments"] == []


async def test_brief_endpoint_token_flow(async_client, mock_user, session):
    school = await _area(session, mock_user, "school")
    await _commitment(session, mock_user, "Physics lab", area=school)
    await session.commit()
    created = await async_client.post(
        "/api/v1/client-tokens",
        json={"name": "solace", "area_slugs": ["school"],
              "data_classes": ["commitments"]},
    )
    assert created.status_code == 201, created.text
    raw = created.json()["token"]
    brief = await async_client.get(
        "/api/v1/brief?moment=wake", headers={"X-Client-Token": raw}
    )
    assert brief.status_code == 200, brief.text
    assert brief.json()["due_soon"][0]["title"] == "Physics lab"
    token_id = created.json()["id"]
    revoked = await async_client.delete(f"/api/v1/client-tokens/{token_id}")
    assert revoked.status_code == 200
    stranger = await async_client.get(
        "/api/v1/brief?moment=wake", headers={"X-Client-Token": raw}
    )
    assert stranger.status_code == 401
