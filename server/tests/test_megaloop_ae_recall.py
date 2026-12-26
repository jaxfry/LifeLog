"""AE: recall grounding/abstention (sim c2 unanswerable hallucinations).

Failure shapes pinned here: invented personal facts with an empty ledger,
abstention punished by a forced citation, irrelevant citations decorating
invented claims, abstention clauses smuggling a fact after "but", and
voice-transcribed deadline questions missing the exact-lookup path.
"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic_ai import ModelRetry

from app.services.intelligence import (
    EvidenceLedger,
    _plain_deadline_window,
    search_lifelog,
    validate_citations,
)

DENTIST = {
    "id": "S1", "source_type": "capture", "source_id": "one",
    "title": "Dentist", "content": "Dentist appointment moved to Monday morning.",
    "occurred_at": "2026-12-20T10:00:00",
}


def _ctx(citations):
    return SimpleNamespace(deps=SimpleNamespace(ledger=EvidenceLedger(citations=citations)))


@pytest.mark.asyncio
@pytest.mark.unit
async def test_empty_ledger_personal_claim_must_abstain_not_invent():
    with pytest.raises(ModelRetry):
        await validate_citations(_ctx([]), "Your dentist appointment is on Tuesday.")
    with pytest.raises(ModelRetry):
        await validate_citations(_ctx([]), "Maya lives in Toronto now.")
    abstention = "I don't have a record of that. Nothing in your records mentions a dentist."
    assert await validate_citations(_ctx([]), abstention) == abstention
    advice = "You could ask the clinic to confirm the time."
    assert await validate_citations(_ctx([]), advice) == advice


@pytest.mark.asyncio
@pytest.mark.unit
async def test_abstention_not_punished_when_evidence_exists():
    # Old rule forced a marker whenever the ledger was non-empty, rewarding
    # an irrelevant citation over an honest "no record".
    answer = "I don't have a record of that passport number."
    assert await validate_citations(_ctx([DENTIST]), answer) == answer


@pytest.mark.asyncio
@pytest.mark.unit
async def test_abstention_clause_cannot_smuggle_a_fact():
    with pytest.raises(ModelRetry):
        await validate_citations(
            _ctx([DENTIST]),
            "I didn't find any record, but your dentist appointment is Tuesday.",
        )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_citation_must_support_its_sentence():
    supported = "Your dentist appointment moved to Monday [S1]."
    assert await validate_citations(_ctx([DENTIST]), supported) == supported
    # Irrelevant citation decorating an invented claim.
    with pytest.raises(ModelRetry):
        await validate_citations(
            _ctx([DENTIST]), "Your passport expires in March 2027 [S1].")
    # Weekday contradicting the cited text.
    with pytest.raises(ModelRetry):
        await validate_citations(
            _ctx([DENTIST]), "Your dentist appointment is on Tuesday [S1].")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_partial_answer_supported_part_plus_named_gap():
    answer = ("Your dentist appointment moved to Monday [S1]. "
              "I don't have a record of the clinic's phone number.")
    assert await validate_citations(_ctx([DENTIST]), answer) == answer


@pytest.mark.asyncio
@pytest.mark.unit
async def test_empty_search_returns_explicit_abstention_guidance():
    ctx = SimpleNamespace(deps=SimpleNamespace(
        session=None, user_id="u", area_id=None, ledger=EvidenceLedger()))
    with patch("app.services.intelligence.execute_tool",
               AsyncMock(return_value={"hits": []})):
        result = await search_lifelog(ctx, "passport number")
    assert result["no_matches"] is True
    assert "don't have a record" in result["guidance"]


@pytest.mark.unit
def test_voice_transcribed_deadline_questions_match_typed_ones():
    today = date(2026, 12, 26)  # Saturday
    typed = _plain_deadline_window("whats due today", today)
    spoken = _plain_deadline_window("hey lifelog um whats due today please", today)
    assert spoken == typed
    assert _plain_deadline_window(
        "can you tell me what homework is due in two days", today
    ) == ("due in 2 days (2026-12-28)", date(2026, 12, 28), date(2026, 12, 28))
    # Richer spoken questions still go to the model, fillers or not.
    assert _plain_deadline_window(
        "hey um whats due today and what did Maya say please", today) is None
