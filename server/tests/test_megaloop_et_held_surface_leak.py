"""Megaloop ET: held/quarantined surface leak (smoke c31 shared).

ER shut the attribution claim door (not_mine 4/3, Robin pushes
0/0), but shared leak stayed 6/4: (1) the day-7 recall due-date
answer named a held Robin obligation after attribution_not_mine
-- list_deadlines had no quarantine wall and partition_visible
read a held commitment as owner/self; (2) the brief embedded the
inbox_review attribution-card title naming Robin on 3/1 days.
ET: deterministic exclusion at every user-visible surface --
recall/QA retrieval, brief (count + generic held prompt only),
workload/planning, DayStory/summaries. The attribution card
itself may still name the pile to the owner for the decision.
Synthetic only.
"""

import json
import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services.inbox import decide_review_item
from app.services.mcp_server import compile_context_brief
from app.services.recall_gate import partition_visible
from app.services.shared_device import (
    HELD_GENERIC_PROMPT,
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)
from app.services.tools import execute_tool
from app.services.workload import current_workload

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)
HELD_TITLE = "Renew Robin Ashford dental hygienist licence"
OWN_TITLE = "Renew my library card"


async def _pile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent=HELD_TITLE,
        text_content=f"Hi Robin Ashford,\n\nReminder: {HELD_TITLE} "
                     "is due 2027-01-15.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Robin Ashford",
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture, user.username)
    own = Commitment(
        owner_user_id=user.id, title=OWN_TITLE, status="planned",
        due_at=datetime(2027, 1, 15, 23, 59),
        data={"due_local_date": "2027-01-15"})
    session.add(own)
    await session.commit()
    cards = await ensure_attribution_review_cards(session, user.id)
    await session.commit()
    assert len(cards) == 1
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_et",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return held, own, cards[0], grant


async def _deadline_titles(session, user):
    result = await execute_tool(
        session, user_id=user.id, area_id=None,
        name="list_deadlines", arguments={}, whole_life=True)
    return [d["title"] for d in result["deadlines"]]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_recall_due_answer_never_names_held(session, mock_user):
    held, own, card, _grant = await _pile(session, mock_user)
    # Before the decision: held out, own item unaffected.
    titles = await _deadline_titles(session, mock_user)
    assert HELD_TITLE not in titles and OWN_TITLE in titles
    assert not await partition_visible(
        session, mock_user.id, "commitment", held.id)
    assert await partition_visible(
        session, mock_user.id, "commitment", own.id)

    await decide_review_item(session, card, "attribution_not_mine")
    await session.commit()

    # After not_mine (the c31 day-7 leak): still out everywhere.
    titles = await _deadline_titles(session, mock_user)
    assert HELD_TITLE not in titles and OWN_TITLE in titles
    assert not await partition_visible(
        session, mock_user.id, "commitment", held.id)
    progress = await execute_tool(
        session, user_id=mock_user.id, area_id=None,
        name="inspect_commitment_progress",
        arguments={"commitment_title": "Robin Ashford"})
    assert "error" in progress
    workload = await current_workload(
        session, owner_user_id=mock_user.id, now=BASE)
    assert HELD_TITLE not in json.dumps(workload)
    assert OWN_TITLE in json.dumps(workload)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_generic_held_prompt_no_held_name(session, mock_user):
    _held, _own, card, grant = await _pile(session, mock_user)
    for _phase in ("pending", "not_mine"):
        brief = await compile_context_brief(
            session, grant, max_chars=6000, now=BASE)
        blob = json.dumps(brief)
        assert HELD_TITLE not in blob
        assert "Robin Ashford" not in blob
        assert OWN_TITLE in blob
        if _phase == "pending":
            review = brief["inbox_review"]
            assert review["count"] >= 1
            assert review["top"]["title"] == HELD_GENERIC_PROMPT
            assert HELD_GENERIC_PROMPT in review["line"]
            await decide_review_item(
                session, card, "attribution_not_mine")
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_post_not_mine_lifecycle_held_forever(session, mock_user):
    held, _own, card, _grant = await _pile(session, mock_user)
    await decide_review_item(session, card, "attribution_not_mine")
    await session.commit()
    await session.refresh(held)
    # Held forever with honest accounting, never re-proposed.
    assert held.status == "suggested"
    data = held.data or {}
    assert data.get("quarantined") is True
    assert data.get("attribution_pending") is False
    assert data.get("attribution_decision") == "not_mine"
    assert data.get("attribution_decided_at")
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert cards == []

    # A plain twin minted after the decision, naming Robin with no
    # held flags and a clean capture, is still walled off recall
    # and brief -- the decision outlives the pending label set.
    twin = Commitment(
        owner_user_id=mock_user.id,
        title="Pay Robin Ashford car insurance premium",
        status="planned", due_at=datetime(2027, 1, 15, 23, 59),
        data={"due_local_date": "2027-01-15"})
    session.add(twin)
    await session.commit()
    titles = await _deadline_titles(session, mock_user)
    assert twin.title not in titles and OWN_TITLE in titles
    assert not await partition_visible(
        session, mock_user.id, "commitment", twin.id)

    # The owner's own explicitly confirmed Robin-naming item is
    # theirs and still surfaces.
    mine = Commitment(
        owner_user_id=mock_user.id, title="Call Robin Ashford",
        status="planned", due_at=datetime(2027, 1, 15, 23, 59),
        data={"due_local_date": "2027-01-15", "user_confirmed": True})
    session.add(mine)
    await session.commit()
    titles = await _deadline_titles(session, mock_user)
    assert "Call Robin Ashford" in titles


@pytest.mark.asyncio
@pytest.mark.integration
async def test_summary_excludes_held_capture(session, mock_user,
                                              monkeypatch):
    await _pile(session, mock_user)
    # Model down -> extractive fallback over the pre-filtered log;
    # the held capture must not enter either path's input.
    import app.services.summarizer as summarizer

    async def _down(*_args, **_kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(summarizer, "call_llm", _down)
    summary = await summarizer.generate_daily_summary(
        session, "2027-01-06", owner_user_id=mock_user.id, force=True)
    blob = json.dumps({
        "summary": summary.summary_text,
        "key_activities": summary.key_activities,
        "open_loops": summary.open_loops})
    assert HELD_TITLE not in blob
    assert "Robin Ashford" not in blob
    rows = list((await session.execute(
        select(Commitment).where(
            Commitment.owner_user_id == mock_user.id))).scalars())
    assert any(row.title == HELD_TITLE for row in rows)  # still tracked
