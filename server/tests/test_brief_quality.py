"""Brief quality + lemons guard: trimming order, rejected-item exclusion,
salience decay, suppressed-topic patterns, and brief honesty.

Synthetic data only. The club-announcement scenario mirrors the simulation
eval: a rejected Coding Club obligation lingered as an "active thread".
"""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.mcp_server import compile_context_brief

TITLES = [
    "Physics problem set 7",
    "Chemistry lab report",
    "English essay draft",
    "Pre-Calc worksheet 12",
]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _grant(session: AsyncSession, user: User) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True, capabilities=["read"],
    )
    session.add(grant)
    await session.commit()
    return grant


async def _commitments(
    session: AsyncSession, user: User, *, days: list[int], titles: list[str] = TITLES,
) -> list[Commitment]:
    now = _now()
    rows = []
    for title, offset in zip(titles, days, strict=True):
        row = Commitment(
            owner_user_id=user.id, title=title, status="planned",
            data={
                "due_date": (now.date() + timedelta(days=offset)).isoformat(),
                "deadline_timezone": "America/Vancouver",
                "date_status": "resolved",
                "capture_ids": [str(uuid.uuid4())],
            },
        )
        session.add(row)
        rows.append(row)
    await session.commit()
    return rows


def _due_titles(brief: dict) -> list[str]:
    entries = brief.get("open_commitments") or []
    return [entry.get("title") or entry.get("t") for entry in entries]


# ---------------------------------------------------------------- trimming


@pytest.mark.asyncio
@pytest.mark.integration
async def test_small_budget_keeps_today_and_tomorrow_commitments(
    session: AsyncSession, mock_user: User,
) -> None:
    await _commitments(session, mock_user, days=[0, 1, 5, 9])
    now = _now()
    for i in range(4):
        session.add(Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=now - timedelta(hours=i + 1),
            text_content=f"Board note {i}: " + "details about class work. " * 6,
        ))
    await session.commit()
    grant = await _grant(session, mock_user)

    for budget in (400, 500, 800):
        brief = await compile_context_brief(
            session, grant, moment="wake", max_chars=budget,
        )
        assert len(json.dumps(brief)) <= budget, (budget, brief)
        titles = _due_titles(brief)
        assert TITLES[0] in titles, (budget, brief)
        assert TITLES[1] in titles, (budget, brief)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_trimming_drops_pull_tools_and_recent_before_commitments(
    session: AsyncSession, mock_user: User,
) -> None:
    await _commitments(session, mock_user, days=[0, 1, 5, 9])
    now = _now()
    for i in range(6):
        session.add(Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=now - timedelta(hours=i + 1),
            text_content=f"Board note {i}: " + "details about class work. " * 6,
        ))
    await session.commit()
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, moment="wake", max_chars=1200)
    assert len(json.dumps(brief)) <= 1200
    # All four obligations survive; prose/pull-tools are what got trimmed.
    assert _due_titles(brief) == TITLES
    assert brief.get("pull_tools") in ([], None)
    assert not brief.get("recent_captures")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_compact_wake_brief_is_speakable_and_small(
    session: AsyncSession, mock_user: User,
) -> None:
    rows = await _commitments(session, mock_user, days=[0, 1, 3, 6])
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=4000, mode="compact",
    )
    assert brief["mode"] == "compact"
    assert [entry["title"] for entry in brief["open_commitments"]] == TITLES
    # Source refs retained for every spoken line.
    assert all(entry["ref"] for entry in brief["open_commitments"])
    assert {entry["ref"] for entry in brief["open_commitments"]} == {
        row.data["capture_ids"][0] for row in rows
    }
    assert all(entry["due"] for entry in brief["open_commitments"])
    # Typical morning: ~100-150 tokens.
    assert brief["budget"]["approx_tokens"] <= 150, brief
    # +scope label ("whole_life") over the old 600: the coverage signal
    # is worth its ~25 chars; tokens stay within the speakable cap.
    assert len(json.dumps(brief)) <= 640


# ------------------------------------------------------- rejected / dismissed


async def _obligation_claim(
    session: AsyncSession, user: User, *, statement: str, status: str,
) -> ReviewItem:
    now = _now()
    capture = Capture(user_id=user.id, kind="photo", status="ready", captured_at=now)
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        data={
            "statement": statement, "quote": statement, "grounding_exact": True,
            "observed_at": now.isoformat(), "capture_id": str(capture.id),
            "subject": {"name": statement[:40]},
            "proposed_action": {
                "title": statement, "intent": "obligation", "operation": "track",
                "due_expression": None, "deadline_quote": None,
            },
        },
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, capture_id=capture.id,
        title=f"Track this obligation? {statement}", summary=statement,
        payload={"claim_id": str(claim.id)}, status=status,
        choices=[{"id": "accept", "label": "Track obligation"},
                 {"id": "reject", "label": "Keep as memory"}],
    )
    session.add(item)
    await session.commit()
    return item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rejected_club_announcement_never_resurfaces_in_brief(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.inbox import decide_review_item

    await _commitments(session, mock_user, days=[1], titles=[TITLES[0]])
    # Decided through the real Inbox path...
    item = await _obligation_claim(
        session, mock_user,
        statement="Coding Club meets Fridays in Room 12", status="pending",
    )
    await decide_review_item(session, item, "reject")
    await session.commit()
    # ...and a pre-existing rejected/dismissed pair (decided before any fix,
    # so no marker exists on the claim) must not resurface either.
    await _obligation_claim(
        session, mock_user,
        statement="Chess Club sign-up sheet is on the door", status="rejected",
    )
    await _obligation_claim(
        session, mock_user,
        statement="Robotics Club bake sale on Thursday", status="dismissed",
    )
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    surfaced = json.dumps({
        "headline": brief.get("headline"),
        "highlights": brief.get("highlights"),
        "active_threads": brief.get("active_threads"),
        "open_commitments": brief.get("open_commitments"),
    })
    assert "Coding Club" not in surfaced
    assert "Chess Club" not in surfaced
    assert "Robotics Club" not in surfaced
    assert TITLES[0] in surfaced


# ------------------------------------------------------------------ salience


def test_salience_decays_with_age_and_relevance_extends_life() -> None:
    from app.services.brief_quality import (
        capture_salience,
        commitment_salience,
        thread_salience,
    )

    now = datetime(2026, 12, 25, 7, 0)
    fresh = thread_salience(now - timedelta(days=1), now=now)
    week = thread_salience(now - timedelta(days=7), now=now)
    month = thread_salience(now - timedelta(days=30), now=now)
    assert fresh > week > month
    # A changed / open-question thread stays salient longer than a plain one.
    plain_14d = thread_salience(now - timedelta(days=14), now=now)
    changed_14d = thread_salience(
        now - timedelta(days=14), now=now, has_change=True, information_gap=True,
    )
    assert changed_14d > plain_14d

    assert capture_salience(now - timedelta(hours=2), now=now) > capture_salience(
        now - timedelta(days=10), now=now,
    )

    # Approaching deadlines gain salience; far/dateless ones are quieter.
    today = commitment_salience(due_date=now.date(), now=now)
    tomorrow = commitment_salience(due_date=now.date() + timedelta(days=1), now=now)
    next_week = commitment_salience(due_date=now.date() + timedelta(days=7), now=now)
    far = commitment_salience(due_date=now.date() + timedelta(days=60), now=now)
    overdue = commitment_salience(due_date=now.date() - timedelta(days=2), now=now)
    assert overdue >= today > tomorrow > next_week > far
    assert commitment_salience(due_date=None, now=now) < tomorrow


@pytest.mark.asyncio
@pytest.mark.integration
async def test_old_plain_threads_decay_out_of_brief(
    session: AsyncSession, mock_user: User,
) -> None:
    now = _now()

    async def thread(statement: str, age_days: int) -> None:
        claim = MemoryClaim(
            owner_user_id=mock_user.id, kind="classification", predicate="reading.statement",
            extractor="test", extraction_version=1, ontology_version="test",
            derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
            data={
                "statement": statement,
                "observed_at": (now - timedelta(days=age_days)).isoformat(),
                "subject": {"name": statement[:40]},
            },
        )
        session.add(claim)

    await thread("Guitar practice went well today", age_days=1)
    await thread("Old camping trip planning notes", age_days=40)
    await session.commit()
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=6000, now=now,
    )
    titles = [t["title"] + t["summary"] for t in brief["active_threads"]]
    assert any("Guitar" in t for t in titles)
    assert not any("camping" in t for t in titles)


# --------------------------------------------------------------- suppression


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suppressed_topic_hidden_from_brief_and_recall_until_revoked(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    from app.services.retrieval import upsert_search_document
    from app.services.tools import execute_tool

    now = _now()
    lemons = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=now - timedelta(hours=1),
        text_content="Buy lemons to clean the microwave.",
    )
    session.add(lemons)
    await session.flush()
    await upsert_search_document(
        session, source_type="capture", source_id=lemons.id, title="Note",
        content=lemons.text_content, occurred_at=lemons.captured_at,
        metadata={"owner_user_id": str(mock_user.id)},
    )
    await _commitments(
        session, mock_user, days=[1, 2],
        titles=["Buy lemons for science fair", TITLES[0]],
    )
    grant = await _grant(session, mock_user)

    created = await async_client.post(
        "/api/v1/brief/suppressions",
        json={"pattern": "lemons", "reason": "stop mentioning lemons"},
    )
    assert created.status_code == 201, created.text
    suppression_id = created.json()["id"]

    listed = await async_client.get("/api/v1/brief/suppressions")
    assert listed.status_code == 200
    assert [row["pattern"] for row in listed.json()] == ["lemons"]

    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert "lemons" not in json.dumps(brief).casefold()
    assert TITLES[0] in _due_titles(brief)

    recall = await execute_tool(
        session, user_id=mock_user.id, area_id=None,
        name="search_memories", arguments={"query": "lemons microwave"},
    )
    assert not any(
        "lemons" in (hit["title"] + hit["content"]).casefold()
        for hit in recall.get("hits", [])
    )

    # Revocable: deleting the suppression brings the topic back.
    deleted = await async_client.delete(f"/api/v1/brief/suppressions/{suppression_id}")
    assert deleted.status_code == 204, deleted.text
    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert "lemons" in json.dumps(brief).casefold()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suppression_is_scoped_to_owner(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    other = User(
        id=uuid.uuid4(), username="other", is_superuser=False, is_active=True,
        hashed_password="x",
    )
    session.add(other)
    await session.commit()
    from app.models.brief import SuppressedTopic

    session.add(SuppressedTopic(owner_user_id=other.id, pattern="Physics"))
    await session.commit()
    await _commitments(session, mock_user, days=[1], titles=[TITLES[0]])
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert TITLES[0] in _due_titles(brief)
    # The owner's list does not show (or allow deleting) the stranger's rule.
    listed = await async_client.get("/api/v1/brief/suppressions")
    assert listed.json() == []


# ------------------------------------------------------------------- honesty


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ambiguous_and_past_obligations_need_review_not_headline(
    session: AsyncSession, mock_user: User,
) -> None:
    now = _now()
    ambiguous = Commitment(
        owner_user_id=mock_user.id, title="English essay", status="planned",
        data={
            "due_date": (now.date() + timedelta(days=1)).isoformat(),
            "deadline_timezone": "America/Vancouver",
            "date_status": "ambiguous", "date_flags": ["ambiguous", "ambiguous_numeric"],
            "date_needs_review": True, "original_due_phrase": "due 1/9",
        },
    )
    past = Commitment(
        owner_user_id=mock_user.id, title="Quiz corrections", status="planned",
        data={
            "due_date": (now.date() - timedelta(days=2)).isoformat(),
            "deadline_timezone": "America/Vancouver",
            "date_status": "past", "date_flags": ["past"], "date_needs_review": True,
        },
    )
    session.add_all([ambiguous, past])
    await _commitments(session, mock_user, days=[3], titles=[TITLES[0]])
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert _due_titles(brief) == [TITLES[0]]
    review_titles = [entry["title"] for entry in brief["needs_review"]]
    assert set(review_titles) == {"English essay", "Quiz corrections"}
    assert all(entry["reason"] for entry in brief["needs_review"])
    headline_block = json.dumps([brief.get("headline"), brief.get("highlights")])
    assert "English essay" not in headline_block
    assert "Quiz corrections" not in headline_block


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unreadable_capture_count_is_surfaced(
    session: AsyncSession, mock_user: User,
) -> None:
    now = _now()
    capture = Capture(user_id=mock_user.id, kind="photo", status="failed", captured_at=now)
    session.add(capture)
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="capture_processing_failure",
        source_type="capture_failure", source_id=capture.id, capture_id=capture.id,
        title="Couldn't read this photo", status="pending",
    ))
    await _commitments(session, mock_user, days=[1], titles=[TITLES[0]])
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, moment="wake", max_chars=6000)
    assert brief["unreadable_captures"] == 1
    assert any("couldn't be read" in line for line in brief["highlights"])

    compact = await compile_context_brief(
        session, grant, moment="wake", max_chars=4000, mode="compact",
    )
    assert compact["unreadable_captures"] == 1


@pytest.mark.unit
def test_compact_protected_lines_outrank_redundant_counts() -> None:
    """Counts that duplicate another field yield before a protected due line.

    needs_review_count restates overflow["needs_review"] once detail is
    trimmed, and unreadable_captures is a subset of pending_inbox_count.
    Together they cost ~50 chars; at max_chars=500 counts displaced a
    commitment in the night-run harness (2 shown + overflow vs 3 before
    counts never yielded). Here at 625 the old order showed 2 protected
    lines plus both redundant counts; yielding them shows all 3.
    Trust-critical counts never yield: pending_inbox_count, missed_count,
    and overflow dict + spoken line (the only signal more obligations
    exist than are shown).
    """
    from datetime import date

    from app.services.brief_quality import render_compact

    due = [
        {"title": title, "due_date": "2026-12-25", "id": str(uuid.uuid4()),
         "protected": True}
        for title in TITLES[:3]
    ]
    brief = render_compact(
        moment="2026-12-24T18:00:00Z", due=due, needs_review=[],
        unreadable_captures=1, pending_inbox_count=3,
        needs_review_count=2, overflow={"due_tomorrow": 1},
        today=date(2026, 12, 24), max_chars=625,
    )
    assert len(json.dumps(brief)) <= 625
    assert len(brief["open_commitments"]) == 3
    # Trust-critical counts survive; only the redundant restatements yield.
    assert brief["pending_inbox_count"] == 3
    assert brief["overflow"] == {"due_tomorrow": 1, "needs_review": 2}
    assert "more due tomorrow" in brief["overflow_line"]
    assert "needs_review_count" not in brief
    # unreadable_captures yields only when it would displace a protected
    # line; internal "protected" trim markers no longer eat wire budget,
    # so at 625 all 3 lines and this count fit together.
    assert brief.get("unreadable_captures", 1) == 1
