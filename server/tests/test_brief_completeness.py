"""Brief completeness + deadline recall: counts, due overflow, scoping.

Mirrors the lived-sim baseline failures (pending_inbox_count=0 with items
pending, due-today present 22/41, recall 28/59) on the wave-2 base and pins
the deterministic fixes: accurate scoped counts, protected due lines that
are never silently dropped (overflow is counted out loud), owner-local
today/tomorrow, and a deadline tool that can answer "due today" exactly.

Synthetic data only; ``now`` is injected (2027-01-04 15:00 UTC = 07:00
America/Vancouver, so owner-local today is 2027-01-04).
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services.context import link_target, set_policy
from app.services.mcp_server import compile_context_brief
from app.services.tools import execute_tool

NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; 07:00 in Vancouver
TODAY = date(2027, 1, 4)


async def _profile(session: AsyncSession, user: User, tz: str = "America/Vancouver") -> None:
    session.add(PlanningProfile(owner_user_id=user.id, timezone=tz))
    await session.commit()


async def _grant(
    session: AsyncSession, user: User, areas: list[LifeArea] | None = None,
) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=areas is None,
        area_ids=[str(area.id) for area in areas or []],
    )
    session.add(grant)
    await session.commit()
    return grant


async def _area(session: AsyncSession, user: User, slug: str) -> LifeArea:
    area = LifeArea(user_id=user.id, slug=slug, name=slug.title())
    session.add(area)
    await session.commit()
    return area


def _commitment(
    user: User, title: str, *, due: date | None = None, due_at: datetime | None = None,
    data: dict | None = None,
) -> Commitment:
    payload = {"deadline_timezone": "America/Vancouver", "date_status": "resolved",
               "capture_ids": [str(uuid.uuid4())]}
    if due is not None:
        payload["due_date"] = due.isoformat()
    payload.update(data or {})
    return Commitment(owner_user_id=user.id, title=title, status="planned",
                      due_at=due_at, data=payload)


async def _pending(
    session: AsyncSession, user: User, *, kind: str = "source_obligation",
    capture: Capture | None = None, life_area_id: uuid.UUID | None = None,
    title: str = "Track this?",
) -> ReviewItem:
    item = ReviewItem(
        user_id=user.id, kind=kind,
        source_type=("capture_failure" if kind == "capture_processing_failure"
                     else "capture" if capture else "memory_claim"),
        source_id=capture.id if capture else uuid.uuid4(),
        capture_id=capture.id if capture else None,
        life_area_id=life_area_id, title=title, status="pending",
    )
    session.add(item)
    await session.flush()
    return item


async def _capture(session: AsyncSession, user: User, text: str = "board") -> Capture:
    capture = Capture(user_id=user.id, kind="photo", status="ready",
                      captured_at=NOW - timedelta(hours=2), text_content=text,
                      timezone="America/Vancouver")
    session.add(capture)
    await session.flush()
    return capture


# ------------------------------------------------------------ pending counts


@pytest.mark.asyncio
@pytest.mark.integration
async def test_pending_count_accurate_beyond_100_full_and_compact(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    for i in range(105):
        await _pending(session, mock_user, title=f"Item {i}")
    capture = await _capture(session, mock_user)
    await _pending(session, mock_user, kind="capture_processing_failure",
                   capture=capture, title="Couldn't read this photo")
    await session.commit()
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, max_chars=6000, now=NOW)
    assert brief["pending_inbox_count"] == 106
    assert brief["unreadable_captures"] == 1

    compact = await compile_context_brief(
        session, grant, max_chars=4000, mode="compact", now=NOW,
    )
    assert compact["pending_inbox_count"] == 106
    assert compact["unreadable_captures"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_pending_count_scoped_by_capture_anchor_without_leak(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    school = await _area(session, mock_user, "school")
    personal = await _area(session, mock_user, "personal")

    school_cap = await _capture(session, mock_user, "school board")
    await link_target(session, school.id, "capture", school_cap.id)
    # Capture-linked item with no life_area_id tag (the sim shape): the
    # School grant must still count it, Personal must not.
    await _pending(session, mock_user, capture=school_cap, title="School item")
    await _pending(session, mock_user, kind="capture_processing_failure",
                   capture=school_cap, title="Unreadable school photo")

    personal_cap = await _capture(session, mock_user, "dentist note")
    await link_target(session, personal.id, "capture", personal_cap.id)
    await set_policy(session, mock_user.id, "capture", personal_cap.id,
                     visibility="selected_areas", allowed_area_ids=[personal.id])
    await _pending(session, mock_user, capture=personal_cap, title="Personal item")

    private_cap = await _capture(session, mock_user, "private note")
    await link_target(session, school.id, "capture", private_cap.id)
    await set_policy(session, mock_user.id, "capture", private_cap.id,
                     visibility="private")
    await _pending(session, mock_user, capture=private_cap, title="Private item")

    # Tag-only item (no capture anchor) counts for its tagged area.
    await _pending(session, mock_user, life_area_id=school.id, title="Tagged school")
    await session.commit()

    school_brief = await compile_context_brief(
        session, await _grant(session, mock_user, [school]), max_chars=6000, now=NOW,
    )
    assert school_brief["pending_inbox_count"] == 3  # school + unreadable + tagged
    assert school_brief["unreadable_captures"] == 1

    personal_brief = await compile_context_brief(
        session, await _grant(session, mock_user, [personal]), max_chars=6000, now=NOW,
    )
    assert personal_brief["pending_inbox_count"] == 1
    assert personal_brief["unreadable_captures"] == 0

    # Whole-life: selected-areas and private anchors stay out (same rule as
    # commitments), and the area-tagged item is scoped to School — whole-life
    # counts untagged items only, matching current_workload pending_decisions
    # (merge c55602e semantics; brief and Today must never disagree).
    whole = await compile_context_brief(
        session, await _grant(session, mock_user), max_chars=6000, now=NOW,
    )
    assert whole["pending_inbox_count"] == 2
    assert whole["unreadable_captures"] == 1


# ------------------------------------------------------------- due completeness


@pytest.mark.asyncio
@pytest.mark.integration
async def test_all_due_today_shown_beyond_old_cap_of_eight(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    titles = [f"Due today {i:02d}" for i in range(10)]
    for title in titles:
        session.add(_commitment(mock_user, title, due=TODAY))
    session.add(_commitment(mock_user, "Overdue lab", due=TODAY - timedelta(days=2)))
    session.add(_commitment(mock_user, "Tomorrow quiz", due=TODAY + timedelta(days=1)))
    for i in range(5):
        session.add(_commitment(mock_user, f"Far {i}", due=TODAY + timedelta(days=20 + i)))
    await session.commit()
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, max_chars=6000, now=NOW)
    shown = [entry["title"] for entry in brief["open_commitments"]]
    assert set(titles) <= set(shown), shown
    assert shown[0] == "Overdue lab"  # overdue, then today, then tomorrow
    assert shown.index("Tomorrow quiz") > max(shown.index(t) for t in titles)
    assert brief["counts"]["due_today"] == 10
    assert brief["counts"]["overdue"] == 1
    assert brief["counts"]["due_tomorrow"] == 1
    assert brief["counts"]["open_commitments"] == 17

    compact = await compile_context_brief(
        session, grant, max_chars=4000, mode="compact", now=NOW,
    )
    compact_titles = [entry["title"] for entry in compact["open_commitments"]]
    assert set(titles) <= set(compact_titles), compact_titles
    assert compact["pending_inbox_count"] == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_many_due_today_overflow_is_counted_not_silent(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    for i in range(20):
        session.add(_commitment(mock_user, f"Due today {i:02d}", due=TODAY))
    await _pending(session, mock_user)
    await session.commit()
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, max_chars=6000, now=NOW)
    shown_today = [e for e in brief["open_commitments"] if e["due_date"] == TODAY.isoformat()]
    assert brief["counts"]["due_today"] == 20
    assert len(shown_today) + brief["overflow"]["due_today"] == 20
    assert brief["overflow"]["due_today"] > 0
    assert any("more due today" in line for line in brief["highlights"])

    # Tiny compact budget: lines may drop, the count may not.
    compact = await compile_context_brief(
        session, grant, max_chars=500, mode="compact", now=NOW,
    )
    assert len(json.dumps(compact)) <= 500
    assert compact["pending_inbox_count"] == 1
    shown = len(compact["open_commitments"])
    assert shown + compact["overflow"]["due_today"] == 20
    assert "more due today" in compact["overflow_line"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_needs_review_total_beyond_cap_is_counted(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    for i in range(11):
        session.add(_commitment(
            mock_user, f"Ambiguous {i}", due=TODAY + timedelta(days=1),
            data={"date_status": "ambiguous", "date_flags": ["ambiguous"],
                  "date_needs_review": True, "original_due_phrase": "due 1/5"},
        ))
    await session.commit()
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, max_chars=6000, now=NOW)
    assert brief["needs_review_count"] == 11
    assert any("11 obligations need review" in line for line in brief["highlights"])

    compact = await compile_context_brief(
        session, grant, max_chars=600, mode="compact", now=NOW,
    )
    assert compact["needs_review_count"] == 11


@pytest.mark.asyncio
@pytest.mark.integration
async def test_today_tomorrow_use_owner_local_date(
    session: AsyncSession, mock_user: User,
) -> None:
    # 2027-01-05 04:30 UTC is still 2027-01-04 evening in Vancouver:
    # Jan 5 is tomorrow (not today), Jan 6 is neither.
    await _profile(session, mock_user)
    session.add(_commitment(mock_user, "Due Jan 4", due=date(2027, 1, 4)))
    session.add(_commitment(mock_user, "Due Jan 5", due=date(2027, 1, 5)))
    session.add(_commitment(mock_user, "Due Jan 6", due=date(2027, 1, 6)))
    await session.commit()
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=datetime(2027, 1, 5, 4, 30),
    )
    assert brief["counts"]["due_today"] == 1
    assert brief["counts"]["due_tomorrow"] == 1
    assert brief["counts"]["overdue"] == 0


# ------------------------------------------------------------------ recall


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_deadlines_local_date_window_complete_and_sorted(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(_commitment(mock_user, "Today B", due=TODAY))
    session.add(_commitment(mock_user, "Today A", due=TODAY))
    session.add(_commitment(mock_user, "Tomorrow", due=TODAY + timedelta(days=1)))
    session.add(_commitment(mock_user, "Yesterday", due=TODAY - timedelta(days=1)))
    # Timed: 2027-01-05 01:00 UTC = 2027-01-04 17:00 Vancouver -> due today.
    session.add(_commitment(mock_user, "Timed today",
                            due_at=datetime(2027, 1, 5, 1, 0), data={"due_date": None}))
    session.add(_commitment(mock_user, "Dateless wonder"))
    session.add(_commitment(
        mock_user, "Ambiguous today", due=TODAY,
        data={"date_status": "ambiguous", "date_needs_review": True,
              "original_due_phrase": "due 1/4"},
    ))
    await session.commit()

    result = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="list_deadlines",
        arguments={"due_date_from": "2027-01-04", "due_date_until": "2027-01-04",
                   "timezone": "America/Vancouver", "limit": 100},
    )
    titles = [row["title"] for row in result["deadlines"]]
    assert set(titles) == {"Today A", "Today B", "Timed today", "Ambiguous today"}
    assert result["total_matching"] == 4
    assert result["truncated"] is False
    assert result["dateless_count"] == 1
    ambiguous = next(r for r in result["deadlines"] if r["title"] == "Ambiguous today")
    assert ambiguous["date_needs_review"] is True
    assert ambiguous["original_due_phrase"] == "due 1/4"
    assert ambiguous["source_ref"]
    # Sorted by due date then title within the day.
    assert titles.index("Today A") < titles.index("Today B")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_deadlines_aware_window_and_visibility(
    session: AsyncSession, mock_user: User,
) -> None:
    school = await _area(session, mock_user, "school")
    visible = _commitment(mock_user, "School essay", due=TODAY)
    private = _commitment(mock_user, "Private diary deadline", due=TODAY)
    selected = _commitment(mock_user, "Personal deadline", due=TODAY)
    session.add_all([visible, private, selected])
    await session.commit()
    await link_target(session, school.id, "commitment", visible.id)
    await set_policy(session, mock_user.id, "commitment", private.id, visibility="private")
    personal = await _area(session, mock_user, "personal")
    await link_target(session, personal.id, "commitment", selected.id)
    await set_policy(session, mock_user.id, "commitment", selected.id,
                     visibility="selected_areas", allowed_area_ids=[personal.id])
    await session.commit()

    # Aware datetimes (what an LLM naturally emits) must not crash or shift.
    result = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="list_deadlines",
        arguments={
            "due_from": datetime(2027, 1, 4, 0, 0, tzinfo=UTC),
            "due_until": datetime(2027, 1, 4, 23, 59, tzinfo=UTC),
            "limit": 100,
        },
    )
    assert [row["title"] for row in result["deadlines"]] == ["School essay"]

    scoped = await execute_tool(
        session, user_id=mock_user.id, area_id=personal.id, name="list_deadlines",
        arguments={"limit": 100},
    )
    assert [row["title"] for row in scoped["deadlines"]] == ["Personal deadline"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_lexical_search_scores_before_cutting_candidates(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.retrieval import retrieve, upsert_search_document

    for i in range(30):
        capture = await _capture(session, mock_user, f"homework filler note {i}")
        await upsert_search_document(
            session, source_type="capture", source_id=capture.id, title=f"Note {i}",
            content=f"homework filler note {i}", occurred_at=NOW,
            metadata={"owner_user_id": str(mock_user.id)},
        )
    exact = await _capture(session, mock_user, "homework zebraquark deadline Friday")
    await upsert_search_document(
        session, source_type="capture", source_id=exact.id, title="Zebraquark",
        content="homework zebraquark deadline Friday", occurred_at=NOW,
        metadata={"owner_user_id": str(mock_user.id)},
    )
    await session.commit()

    hits = await retrieve(
        session, "homework zebraquark", limit=2, user_id=mock_user.id,
        require_owner_metadata=True, allow_semantic=False,
    )
    assert hits and hits[0].source_id == exact.id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_no_llm_deadline_question_gets_exact_fallback(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zoneinfo import ZoneInfo

    from app.services import intelligence
    from app.services.model_router import ModelConfigurationError

    today_local = datetime.now(UTC).astimezone(ZoneInfo("America/Vancouver")).date()
    session.add(_commitment(mock_user, "Physics problem set", due=today_local))
    session.add(_commitment(mock_user, "Dateless chore"))
    await session.commit()

    def no_model(role=None):
        raise ModelConfigurationError("no deployment (test)")

    monkeypatch.setattr(intelligence, "_configured_model", no_model)
    result = await intelligence.run_interactive_assistant(
        session=session, user_id=mock_user.id, area_id=None, scope_name="Whole life",
        timezone="America/Vancouver", history=[], message="whats due today",
    )
    # B14: plain deadline questions are deterministic lookups, complete
    # even with no model configured (was incomplete/model_unavailable).
    assert result.incomplete is False
    assert result.limitation is None
    assert "Physics problem set" in result.response
    assert today_local.isoformat() in result.response
    assert "no recorded date" in result.response
    assert result.citations and result.citations[0]["id"].startswith("T")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_deadlines_respects_suppressed_topics(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.models.brief import SuppressedTopic

    session.add(SuppressedTopic(owner_user_id=mock_user.id, pattern="lemons"))
    session.add(_commitment(mock_user, "Buy lemons", due=TODAY))
    session.add(_commitment(mock_user, "Physics homework", due=TODAY))
    await session.commit()
    result = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="list_deadlines",
        arguments={"limit": 100},
    )
    assert [row["title"] for row in result["deadlines"]] == ["Physics homework"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_visibility_matches_per_item_target_visible(
    session: AsyncSession, mock_user: User,
) -> None:
    """visible_targets must never widen target_visible, lineage included."""
    from app.models.intelligence import MemoryDependency
    from app.services.context import target_visible, visible_targets

    school = await _area(session, mock_user, "school")
    personal = await _area(session, mock_user, "personal")
    targets: list[tuple[str, uuid.UUID]] = []

    async def commitment(title: str) -> Commitment:
        row = _commitment(mock_user, title, due=TODAY)
        session.add(row)
        await session.flush()
        targets.append(("commitment", row.id))
        return row

    plain = await commitment("Plain")
    await link_target(session, school.id, "commitment", plain.id)
    private = await commitment("Private")
    await link_target(session, school.id, "commitment", private.id)
    await set_policy(session, mock_user.id, "commitment", private.id, visibility="private")
    selected = await commitment("Selected personal")
    await link_target(session, school.id, "commitment", selected.id)
    await link_target(session, personal.id, "commitment", selected.id)
    await set_policy(session, mock_user.id, "commitment", selected.id,
                     visibility="selected_areas", allowed_area_ids=[personal.id])
    # Derived from an excluded capture: lineage must block everywhere.
    excluded_cap = await _capture(session, mock_user, "excluded source")
    excluded_cap.privacy = {"excluded": True}
    derived = await commitment("Derived from excluded")
    await link_target(session, school.id, "commitment", derived.id)
    session.add(MemoryDependency(
        owner_user_id=mock_user.id, source_type="capture", source_id=excluded_cap.id,
        target_type="commitment", target_id=derived.id,
    ))
    await session.commit()

    for areas in (None, [school.id], [personal.id], [school.id, personal.id]):
        bulk = await visible_targets(
            session, user_id=mock_user.id, targets=targets, area_ids=areas,
        )
        expected = set()
        for target_type, target_id in targets:
            for area_id in (areas if areas is not None else [None]):
                if await target_visible(
                    session, user_id=mock_user.id, target_type=target_type,
                    target_id=target_id, area_id=area_id,
                ):
                    expected.add((target_type, target_id))
                    break
        assert bulk == expected, (areas, bulk, expected)
