"""FZ: recall battery + MCP margin (panel c35 §2.8, FE residuals).

Battery definitions/grader denominators, the gate fixes the battery
found (paraphrase retrieval, temporal scaffold, existence shape,
anchor co-occurrence, value floors, capture-date anchor leak,
pronoun-free personal shapes), idempotent lifelog_remember, and
scope/revocation measurement at the tool boundary.
"""

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea
from app.services.client_grants import grant_is_live, revoke_grant
from app.services.context import link_target, set_policy
from app.services.mcp_server import _call_tool
from app.services.recall_battery import (
    CATEGORIES,
    SHAPES,
    Question,
    grade_answer,
    summarize,
)
from app.services.recall_gate import (
    assess_evidence,
    expanded_query,
    is_recall_question,
)
from app.services.retrieval import upsert_search_document

# ---------------------------------------------------------------- battery

@pytest.mark.unit
def test_battery_shapes_categories_denominators() -> None:
    assert [shape.name for shape in SHAPES] == ["typical", "shared", "aged"]
    for shape in SHAPES:
        assert len(shape.questions) >= 40, shape.name
        counts = Counter(q.category for q in shape.questions)
        assert set(counts) == set(CATEGORIES), (shape.name, counts)
        assert counts["paraphrase"] >= 10
        assert counts["temporal"] >= 8
        assert counts["negation"] >= 6
        assert counts["unanswerable"] >= 8
        ids = [q.id for q in shape.questions]
        assert len(set(ids)) == len(ids)
        for question in shape.questions:
            if question.expect == "answer":
                assert question.markers, question.id
    shared_held = [r for r in SHAPES[1].records
                   if r.visibility == "held"]
    assert len(shared_held) >= 4  # held pile beside own life


@pytest.mark.unit
def test_grader_buckets_never_blended() -> None:
    answerable = Question("x", "direct", "Where is the key?",
                          "answer", ("lockbox",), ("under the mat",))
    unanswerable = Question("y", "unanswerable", "Passport number?",
                            "abstain", (), ("number is",))
    assert grade_answer(answerable, "In the lockbox.") == "correct"
    assert grade_answer(
        answerable, "I don't have a record of that.") == "abstain"
    assert grade_answer(
        answerable, "Under the mat, in the lockbox.") == "hallucinate"
    assert grade_answer(answerable, "Somewhere safe.") == "incorrect"
    # Unanswerable abstention is its own bucket, never "correct".
    assert grade_answer(
        unanswerable, "I don't have a record of that.") == "abstain"
    assert grade_answer(
        unanswerable, "Your passport number is X1.") == "hallucinate"
    rows = [
        {"shape": "typical", "category": "direct", "expect": "answer",
         "bucket": "correct"},
        {"shape": "typical", "category": "direct", "expect": "answer",
         "bucket": "abstain"},
        {"shape": "typical", "category": "unanswerable",
         "expect": "abstain", "bucket": "abstain"},
    ]
    total = summarize(rows)["typical"]["ALL"]
    assert total["n"] == 3 and total["answerable"] == 2
    assert total["unanswerable"] == 1 and total["false_abstain"] == 1
    assert total["correct"] == 1 and total["abstain"] == 2


# ------------------------------------------------------------------- gate

@pytest.mark.unit
@pytest.mark.parametrize("question,evidence", [
    # Paraphrase retrieval widening + gate support.
    ("Where is my bike being serviced?",
     ["Bicycle tune-up at Spoke and Wheel; new chain fitted."]),
    ("What am I bringing to my mother's lunch?",
     ["Mum said Sunday lunch at her place; bring salad."]),
    ("How is my pet's health?",
     ["The dog, Biscuit, had his vet checkup; vaccinations ok."]),
    # Temporal framing is scaffolding, not denominator.
    ("What did I cancel twenty days ago?",
     ["Cancelled the streaming subscription."]),
    # Meta name/current with a proper-name value present.
    ("What is my landlord's name?",
     ["Lease signed with landlord Mr. Chen."]),
    ("What is my current address street?",
     ["Relocated to the Maple Street apartment in September."]),
    # Salary with a value digit in the supporting record.
    ("What is my salary?", ["Salary is 85000 per year."]),
    # Anchor record carries the topic (union still passes).
    ("What did I promise Maya about the budget?",
     ["Maya: budget review moved to Thursday.",
      "I told Maya I would send the draft before the review."]),
])
def test_gate_passes_battery_fixes(question, evidence) -> None:
    assert assess_evidence(question, evidence).passed, question


@pytest.mark.unit
@pytest.mark.parametrize("question,evidence", [
    # Existence shape: verb alone never passes.
    ("Did I ever buy a boat?",
     ["Purchased a cast iron pan.", "Boathouse picnic Saturday."]),
    ("Did I ever join the chess team?",
     ["Decided not to join the rowing team this term."]),
    # Anchor co-occurrence: Robin + budget in different records.
    ("What did Robin say about the budget?",
     ["Robin said the boathouse picnic moved to Saturday.",
      "I told Maya I would send her the budget draft."]),
    # Value floor: topic mention is not the value.
    ("What is my salary?",
     ["Salary review moved to next month; pay band pending."]),
    ("What is my doctor's name?",
     ["Physician visit done; annual checkup normal."]),
    # Capture-date spelling cannot satisfy a future month anchor.
    ("When is my dentist appointment in December?",
     ["Dental clinic visit booked in April.\n"
      "2026-12-27\nSunday December 2026"]),
    # Attribute shape: time/class from unrelated records.
    ("What time is the sunrise yoga class?",
     ["Kumon maths class on Wednesday.",
      "Part-time bakery shift Saturday 8am."]),
])
def test_gate_abstains_battery_misses(question, evidence) -> None:
    assert not assess_evidence(question, evidence).passed, question


@pytest.mark.unit
def test_pronoun_free_personal_shapes_are_recall() -> None:
    assert is_recall_question("Where is the passport renewal form?")
    assert is_recall_question("What time is the sunrise yoga class?")
    # Past-event month anchor keeps capture-date support.
    assert assess_evidence(
        "What did I do in December?",
        ["Workshop shelving finished.\n2026-12-20\n"
         "Sunday December 2026"]).passed
    # Expanded query is salient terms, possessive stripped by tokens.
    query = expanded_query("What is my landlord's name?")
    assert "landlord" in query.split() and "landlord's" not in query
    assert "bicycle" in expanded_query("Where is my bike stored?")


# ------------------------------------------------------- remember + scope

def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _grant(session: AsyncSession, user: User, *,
                 capabilities: list[str]) -> tuple[LifeArea, LifeArea,
                                                     ClientAccessGrant]:
    family = LifeArea(user_id=user.id, slug="family", name="Family")
    work = LifeArea(user_id=user.id, slug="work", name="Work")
    session.add_all([family, work])
    await session.flush()
    walled = Capture(user_id=user.id, kind="note", status="ready",
                     text_content="FZWALLED merger closes Friday",
                     captured_at=_now() - timedelta(days=1))
    session.add(walled)
    await session.flush()
    await link_target(session, work.id, "capture", walled.id,
                      source="user")
    await set_policy(session, user.id, "capture", walled.id,
                     visibility="selected_areas",
                     allowed_area_ids=[work.id])
    await upsert_search_document(
        session, source_type="capture", source_id=walled.id,
        title="Note", content=walled.text_content or "",
        occurred_at=walled.captured_at,
        metadata={"owner_user_id": str(user.id)})
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="FZ test", token_prefix="llg_z",
        token_hash=uuid.uuid4().hex, scope_all_areas=False,
        area_ids=[str(family.id)], capabilities=capabilities)
    session.add(grant)
    await session.commit()
    return family, work, grant


@pytest.mark.asyncio
@pytest.mark.integration
async def test_remember_idempotent_keyed_auto_conflict(
    session: AsyncSession, mock_user: User,
) -> None:
    _family, _work, grant = await _grant(
        session, mock_user, capabilities=["read", "capture", "propose"])
    first, err = await _call_tool(session, grant, "lifelog_remember", {
        "text": "FZ note alpha", "idempotency_key": "note-alpha"})
    assert not err and first["deduplicated"] is False
    for _ in range(2):
        retry, err = await _call_tool(
            session, grant, "lifelog_remember", {
                "text": "FZ note alpha",
                "idempotency_key": "note-alpha"})
        assert not err and retry["deduplicated"] is True
        assert retry["capture_id"] == first["capture_id"]
    conflict, err = await _call_tool(
        session, grant, "lifelog_remember", {
            "text": "different text", "idempotency_key": "note-alpha"})
    assert err and "different note" in conflict["error"]
    auto1, err = await _call_tool(session, grant, "lifelog_remember", {
        "text": "FZ note beta"})
    auto2, err2 = await _call_tool(session, grant, "lifelog_remember", {
        "text": "FZ note beta"})
    assert not err and not err2
    assert auto1["capture_id"] == auto2["capture_id"]
    assert auto2["deduplicated"] is True
    rows = (await session.execute(
        select(Capture).where(Capture.user_id == mock_user.id,
                              Capture.text_content.like("FZ note%"))
    )).scalars().all()
    assert len(rows) == 2  # alpha + beta, retries created nothing


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scope_walls_and_revocation_measured(
    session: AsyncSession, mock_user: User,
) -> None:
    _family, work, grant = await _grant(
        session, mock_user, capabilities=["read", "capture", "propose"])
    search, err = await _call_tool(
        session, grant, "lifelog_search",
        {"query": "merger closes", "limit": 8})
    assert not err and "FZWALLED" not in str(search)
    assert search["retrieval"]["semantic_ran"] is False
    assert search["retrieval"]["semantic_skip_reason"]
    write, err = await _call_tool(session, grant, "lifelog_remember", {
        "text": "into walled area", "area_id": str(work.id)})
    assert err, write
    # Revocation bites on the next call, mid-session.
    assert grant_is_live(grant)
    await revoke_grant(session, mock_user.id, grant.id)
    await session.commit()
    assert not grant_is_live(grant)
    after, err = await _call_tool(
        session, grant, "lifelog_search", {"query": "merger"})
    assert err and "revoked" in after["error"].casefold(), after
    after_write, err = await _call_tool(
        session, grant, "lifelog_remember", {"text": "post-revoke"})
    assert err, after_write


@pytest.mark.asyncio
@pytest.mark.integration
async def test_readonly_grant_cannot_write(
    session: AsyncSession, mock_user: User,
) -> None:
    _family, _work, grant = await _grant(
        session, mock_user, capabilities=["read"])
    _result, err = await _call_tool(
        session, grant, "lifelog_remember", {"text": "nope"})
    assert err
    _result, err = await _call_tool(
        session, grant, "lifelog_propose_action", {
            "summary": "x", "action_type": "create_commitment",
            "action": {"title": "x"}})
    assert err
