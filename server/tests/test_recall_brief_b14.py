"""B14: due-today chat recall + wake-brief default size + bulk proof.

Wave-2 sim: chat "whats due today" 0/14, recall 28/59 -> 22/59 with
``output_validation`` on the misses, brief median ~919 tok despite a
~131-tok compact shape existing. Mechanism: the extractive assistant seam
quotes multi-line search excerpts verbatim; the citation validator splits
on newlines, so uncited excerpt fragments trigger ModelRetry until the run
dies as output_validation, and the generic fallback excerpts only [S#]
sources — the exact list_deadlines result never surfaces. The B8
deterministic deadline lookup only ran when no model was configured.

These tests pin the product fix: plain deadline questions are answered by
the deterministic local-date lookup (no LLM, citations intact), any
deadline-shaped question that fails validation/usage still falls back to
that exact list, wake/morning briefs default to compact, and bulk accept
collapses a sim-like 57-obligation Inbox to one action.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services import intelligence

ZONE = "America/Vancouver"
# 2027-01-04 04:30 UTC is still Sunday 2027-01-03 20:30 in Vancouver:
# owner-local "today" must be Jan 3, not the UTC date Jan 4.
EVENING_UTC = datetime(2027, 1, 4, 4, 30, tzinfo=UTC)
LOCAL_TODAY = date(2027, 1, 3)  # Sunday


def _freeze_evening(monkeypatch: pytest.MonkeyPatch) -> None:
    real = intelligence.datetime

    class Frozen(real):  # type: ignore[valid-type,misc]
        @classmethod
        def now(cls, tz=None):
            return EVENING_UTC.astimezone(tz) if tz else EVENING_UTC.replace(tzinfo=None)

    monkeypatch.setattr(intelligence, "datetime", Frozen)


def _commitment(user: User, title: str, due: date | None) -> Commitment:
    data: dict = {"deadline_timezone": ZONE, "date_status": "resolved",
                  "capture_ids": [str(uuid.uuid4())]}
    if due is not None:
        data["due_date"] = due.isoformat()
    return Commitment(owner_user_id=user.id, title=title, status="planned", data=data)


async def _seed_week(session: AsyncSession, user: User) -> None:
    rows = [
        ("Lab safety sheet signed", LOCAL_TODAY),               # Sun Jan 3
        ("Reading pp.112-118", LOCAL_TODAY + timedelta(days=1)),  # Mon Jan 4
        ("Mole worksheet", LOCAL_TODAY + timedelta(days=3)),      # Wed Jan 6
        ("Equilibrium lab report", LOCAL_TODAY + timedelta(days=5)),  # Fri Jan 8
        ("Sorting lab", LOCAL_TODAY + timedelta(days=6)),         # Sat Jan 9
        ("Unit 5 quiz review", LOCAL_TODAY + timedelta(days=8)),  # Mon Jan 11
        ("Overdue permission form", LOCAL_TODAY - timedelta(days=2)),
        ("Dateless chore", None),
    ]
    for title, due in rows:
        session.add(_commitment(user, title, due))
    await session.commit()


def _broken_model(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Extractive-seam stand-in: always answers with an uncited assertion."""
    calls = [0]

    async def model_fn(messages, info):
        calls[0] += 1
        return ModelResponse(parts=[TextPart(
            "Your Lab safety sheet signed was due and you completed it yesterday."
        )])

    monkeypatch.setattr(
        intelligence, "_configured_model",
        lambda role=None: (FunctionModel(model_fn), "test", "extractive"),
    )
    monkeypatch.setattr(intelligence, "_assistant_model_settings", lambda: {})
    monkeypatch.setattr(intelligence, "ensure_ai_budget", AsyncMock())
    monkeypatch.setattr("app.core.lifecycle_lock.lock_memory", AsyncMock())
    return calls


async def _ask(session: AsyncSession, user: User, message: str):
    return await intelligence.run_interactive_assistant(
        session=session, user_id=user.id, area_id=None, scope_name="Whole life",
        timezone=ZONE, history=[], message=message,
    )


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    ("question", "present", "absent"),
    [
        ("whats due today", ["Lab safety sheet signed", "2027-01-03"],
         ["Reading pp.112-118", "Sorting lab"]),
        ("what's due tomorrow?", ["Reading pp.112-118", "2027-01-04"],
         ["Lab safety sheet signed"]),
        ("whats due this week", ["Lab safety sheet signed", "Equilibrium lab report"],
         ["Unit 5 quiz review"]),
        ("whats due friday", ["Equilibrium lab report", "2027-01-08"],
         ["Sorting lab"]),
        ("whats due monday", ["Reading pp.112-118", "2027-01-04"],
         ["Unit 5 quiz review"]),
        ("whats due this weekend", ["Lab safety sheet signed"],
         ["Sorting lab", "Reading pp.112-118"]),
        ("whats still open after today", ["Reading pp.112-118", "Sorting lab"],
         ["Lab safety sheet signed", "Overdue permission form"]),
        ("whats still open", ["Lab safety sheet signed", "Sorting lab"],
         []),
        ("whats overdue", ["Overdue permission form"], ["Lab safety sheet signed"]),
    ],
)
async def test_plain_deadline_questions_exact_without_llm(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
    question: str, present: list[str], absent: list[str],
) -> None:
    _freeze_evening(monkeypatch)
    calls = _broken_model(monkeypatch)
    await _seed_week(session, mock_user)

    result = await _ask(session, mock_user, question)

    assert calls[0] == 0, "plain deadline question must not need the LLM"
    assert result.incomplete is False
    assert result.limitation is None
    for needle in present:
        assert needle in result.response, (question, result.response)
    for needle in absent:
        assert needle not in result.response, (question, result.response)
    assert result.citations and result.citations[0]["id"].startswith("T")
    assert f"[{result.citations[0]['id']}]" in result.response
    assert "no recorded date" in result.response  # dateless honesty kept


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nothing_due_today_says_nothing_with_local_date(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_evening(monkeypatch)
    _broken_model(monkeypatch)
    session.add(_commitment(mock_user, "Future essay", LOCAL_TODAY + timedelta(days=4)))
    await session.commit()

    result = await _ask(session, mock_user, "whats due today")

    assert "Nothing" in result.response
    assert "2027-01-03" in result.response
    assert "Future essay" not in result.response


@pytest.mark.asyncio
@pytest.mark.integration
async def test_complex_question_still_goes_to_model(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_evening(monkeypatch)
    calls = [0]

    async def model_fn(messages, info):
        calls[0] += 1
        return ModelResponse(parts=[TextPart("I can help with that.")])

    monkeypatch.setattr(
        intelligence, "_configured_model",
        lambda role=None: (FunctionModel(model_fn), "test", "extractive"),
    )
    monkeypatch.setattr(intelligence, "_assistant_model_settings", lambda: {})
    monkeypatch.setattr(intelligence, "ensure_ai_budget", AsyncMock())
    monkeypatch.setattr("app.core.lifecycle_lock.lock_memory", AsyncMock())
    await _seed_week(session, mock_user)

    result = await _ask(
        session, mock_user,
        "whats due today and what did Maya say about the calculator",
    )
    assert calls[0] >= 1
    assert result.response == "I can help with that."


@pytest.mark.asyncio
@pytest.mark.integration
async def test_validation_failure_on_deadline_question_falls_back_exact(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-plain deadline question + extractive validation death -> exact list."""
    _freeze_evening(monkeypatch)
    _broken_model(monkeypatch)
    await _seed_week(session, mock_user)

    result = await _ask(
        session, mock_user,
        "Tell me about my deadlines and whether the lab sheet is among them",
    )
    assert result.incomplete is True
    assert result.limitation == "output_validation"
    assert "Lab safety sheet signed" in result.response
    assert "2027-01-03" in result.response


@pytest.mark.unit
def test_budget_fallback_includes_list_deadlines_tool_result() -> None:
    ledger = intelligence.EvidenceLedger()
    marker = ledger.add_tool("list_deadlines", {"label": "due today"}, {
        "deadlines": [{"title": "Lab safety sheet signed", "due_date": "2027-01-03"}],
        "dateless_count": 1, "truncated": False, "total_matching": 1,
    })
    text = intelligence._budget_limited_response(ledger, "output_validation")
    assert "Lab safety sheet signed" in text
    assert f"[{marker}]" in text


# ---------------------------------------------------------------- brief size


async def _issue_grant(async_client: AsyncClient) -> dict:
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Solace", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert issued.status_code == 201, issued.text
    return {"Authorization": f"Bearer {issued.json()['token']}"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_wake_brief_defaults_compact_full_still_available(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(PlanningProfile(owner_user_id=mock_user.id, timezone=ZONE))
    today = datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()
    for i in range(8):
        session.add(_commitment(mock_user, f"Homework item {i} with a longish title",
                                today + timedelta(days=i % 3)))
    for i in range(6):
        session.add(Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=datetime.now(UTC).replace(tzinfo=None),
            text_content=f"Recent note {i} " + "with plenty of ambient detail. " * 8,
            timezone=ZONE,
        ))
    await session.commit()
    headers = await _issue_grant(async_client)

    wake = await async_client.get("/api/v1/clients/brief?moment=wake", headers=headers)
    assert wake.status_code == 200, wake.text
    brief = wake.json()
    assert brief["mode"] == "compact"
    assert brief["open_commitments"], "due lines must survive the compact default"
    assert "pending_inbox_count" in brief
    wake_tokens = brief["budget"]["approx_tokens"]
    # Megaloop c4/AP: this fixture (3 due today + 3 tomorrow) is the
    # shape that overflowed tomorrow at the old 900-char cap and held
    # due recall at 0.71-0.95. The gate is median <=300 tok; a heavy
    # morning may spend up to that ceiling to name tomorrow whole.
    assert wake_tokens <= 300, brief
    named = [e["title"] for e in brief["open_commitments"]]
    assert sum("Homework item" in t for t in named) >= 6, brief

    morning = await async_client.get(
        "/api/v1/clients/brief?moment=morning", headers=headers)
    assert morning.json()["mode"] == "compact"

    full = await async_client.get(
        "/api/v1/clients/brief?moment=wake&mode=full", headers=headers)
    assert full.status_code == 200, full.text
    assert full.json()["mode"] == "full"
    assert full.json()["headline"]
    assert len(json.dumps(full.json())) > len(json.dumps(brief))

    general = await async_client.get(
        "/api/v1/clients/brief?moment=general", headers=headers)
    assert general.json()["mode"] == "full"


@pytest.mark.unit
def test_default_brief_mode_resolution() -> None:
    from app.services.mcp_server import default_brief_mode

    assert default_brief_mode("wake", None) == "compact"
    assert default_brief_mode("morning", None) == "compact"
    assert default_brief_mode("wake", "full") == "full"
    assert default_brief_mode("general", None) == "full"
    assert default_brief_mode("general", "compact") == "compact"
    # Explicit budget, no mode: caller wants the full brief at that size.
    assert default_brief_mode("wake", None, 3000) == "full"


# ---------------------------------------------------------------- bulk proof


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_accept_57_sim_like_obligations_one_action(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    today = datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()
    now = datetime.now(UTC).replace(tzinfo=None)
    for i in range(57):
        due = today + timedelta(days=1 + (i % 14))
        title = f"Sim homework obligation {i}"
        phrase = f"due {due.strftime('%B')} {due.day}, {due.year}"
        quote = f"{title} {phrase}."
        capture = Capture(user_id=mock_user.id, kind="photo", status="ready",
                          captured_at=now, timezone=ZONE)
        session.add(capture)
        await session.flush()
        claim = MemoryClaim(
            owner_user_id=mock_user.id, kind="commitment", predicate="obligation",
            extractor="test", extraction_version=1, ontology_version="test",
            derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
            data={
                "quote": quote, "grounding_exact": True,
                "observed_at": now.isoformat(), "timezone": ZONE,
                "capture_id": str(capture.id),
                "proposed_action": {
                    "title": title, "context": "Physics", "intent": "obligation",
                    "operation": "track", "due_expression": phrase,
                    "deadline_quote": quote,
                },
            },
        )
        session.add(claim)
        await session.flush()
        session.add(ReviewItem(
            user_id=mock_user.id, kind="source_obligation",
            source_type="memory_claim", source_id=claim.id,
            capture_id=capture.id, title=f"Track this obligation? {title}",
            summary=quote, payload={"claim_id": str(claim.id)},
            consequential=True,
            choices=[{"id": "accept", "label": "Track obligation"},
                     {"id": "reject", "label": "Keep as memory"}],
        ))
    await session.commit()

    # One admin action for the whole sim-like backlog.
    response = await async_client.post("/api/v1/inbox/bulk-accept", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["accepted"]) == 57, body
    assert body["skipped"] == [] and body["failed"] == []

    commitments = list((await session.execute(
        select(Commitment).where(Commitment.owner_user_id == mock_user.id)
    )).scalars())
    assert len(commitments) == 57
    pending = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == mock_user.id, ReviewItem.status == "pending")
    )).scalars())
    assert pending == []
