"""AS: recall abstention gate (sim c5 unanswerable hallucinations 2/persona).

AE validated after phrasing; AS gates before it. Pinned here: absent
people/dates/events, near-miss entities, sealed-partition leakage via
abstention wording, hedged excerpt dumps, voice parity, and a fake model
that hallucinates on every call — the system still abstains.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.services import intelligence, subjects as subj
from app.services.intelligence import EvidenceLedger, validate_citations
from app.services.recall_gate import (
    assess_evidence,
    canonical_abstention,
    is_recall_question,
)
from app.services.retrieval import upsert_search_document
from app.services.voice_ask import voice_ask

MAYA = "Maya moved to Vancouver in March. Maya starts the new job Monday."


@pytest.mark.unit
@pytest.mark.parametrize(
    ("question", "evidence", "passed"),
    [
        # Absent person / event / attribute: no evidence at all.
        ("When did I last see Zorblax?", [], False),
        ("What is my passport number?", ["Passport photo taken at the studio."], False),
        ("When is my anniversary dinner with Maya?", [MAYA], False),
        # Near-miss entity: right person, wrong city / wrong month.
        ("When did Maya move to Toronto?", [MAYA], False),
        ("Did Maya move in April?", [MAYA], False),
        ("When did Maya move to Vancouver?", [MAYA], True),
        # Near-miss date anchor.
        ("What did I do on 2026-03-04?", ["Dentist visit 2026-03-05 Wednesday March"], False),
        ("What did I do in March?", ["Dentist visit 2026-03-05 Wednesday March"], True),
        # Answerable two-term recall needs both terms.
        ("When is my dentist appointment?",
         ["Dentist appointment moved to Monday morning."], True),
        ("When is my dentist appointment?", ["Dentist office called."], False),
    ],
)
def test_evidence_threshold(question, evidence, passed):
    assert assess_evidence(question, evidence).passed is passed


@pytest.mark.unit
@pytest.mark.parametrize(
    ("question", "recall"),
    [
        ("When did I last see Maya?", True),
        ("What did Maya say about the trip?", True),
        ("When does Maya's passport expire?", True),
        ("How do I renew my passport?", False),
        ("Should I call Maya?", False),
        ("Remind me to call Maya tomorrow", False),
        ("Can you plan my week?", False),
        ("What is the capital of France?", False),
        ("Tell me about my deadlines and whether the lab sheet is among them", False),
    ],
)
def test_recall_shape(question, recall):
    assert is_recall_question(question) is recall


@pytest.mark.unit
def test_abstention_wording_is_not_an_oracle():
    # One wording for absent, suppressed, sealed, out-of-scope: it names
    # the corpus searched, echoes no question terms, and never hints
    # that hidden records exist.
    text = canonical_abstention("What is Zorblax's secret feeding schedule?")
    assert text.startswith("I don't have a record of that.")
    assert "searched your saved records in this scope" in text
    for leak in ("Zorblax", "secret", "sealed", "hidden", "suppressed",
                 "exists", "partition", "permission"):
        assert leak not in text


@pytest.mark.asyncio
@pytest.mark.unit
async def test_recall_validator_rejects_short_hedged_answers():
    ctx = SimpleNamespace(deps=SimpleNamespace(
        ledger=EvidenceLedger(citations=[]), recall_question=True))
    for invented in ("Last Tuesday.", "Probably Toronto.", "In March, I think."):
        with pytest.raises(ModelRetry):
            await validate_citations(ctx, invented)
    abstention = canonical_abstention("When did I last see Maya?")
    assert await validate_citations(ctx, abstention) == abstention


@pytest.mark.unit
def test_recall_fallback_quotes_cited_or_abstains_never_dumps():
    ledger = EvidenceLedger()
    ledger.add_source({
        "source_type": "capture", "source_id": "one",
        "content": "Dentist appointment moved to Monday morning.",
        "occurred_at": "2026-12-20T10:00:00",
    })
    quoted = intelligence._budget_limited_response(
        ledger, "output_validation", "When is my dentist appointment?")
    assert quoted.startswith("From your records:") and "[S1]" in quoted
    assert "possible matches" not in quoted and "excerpts" not in quoted
    # Near-miss evidence in the ledger still abstains, no excerpt dump.
    abstained = intelligence._budget_limited_response(
        ledger, "output_validation", "When is my passport renewal?")
    assert abstained.startswith("I don't have a record of that.")
    assert "Dentist" not in abstained


async def _seed(session: AsyncSession, owner: User, text: str, **kwargs) -> Capture:
    cap = Capture(user_id=owner.id, kind="note", status="ready",
                  captured_at=datetime.now(UTC).replace(tzinfo=None),
                  text_content=text, **kwargs)
    session.add(cap)
    await session.commit()
    await upsert_search_document(
        session, source_type="capture", source_id=cap.id, title="note",
        content=text, occurred_at=cap.captured_at,
        metadata={"owner_user_id": str(owner.id)})
    await session.commit()
    return cap


def _hallucinating_model(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls = [0]

    async def model_fn(messages, info):
        calls[0] += 1
        return ModelResponse(parts=[TextPart(
            "Zorblax visited you last Tuesday and Maya moved to Toronto "
            "in April. Your passport number is 123456789.")])

    monkeypatch.setattr(
        intelligence, "_configured_model",
        lambda role=None: (FunctionModel(model_fn), "test", "hallucinator"))
    monkeypatch.setattr(intelligence, "_assistant_model_settings", lambda: {})
    monkeypatch.setattr(intelligence, "ensure_ai_budget", AsyncMock())
    monkeypatch.setattr("app.core.lifecycle_lock.lock_memory", AsyncMock())
    return calls


async def _ask(session: AsyncSession, owner: User, message: str):
    return await intelligence.run_interactive_assistant(
        session=session, user_id=owner.id, area_id=None,
        scope_name="Whole life", timezone="UTC", history=[],
        message=message, assemble_context=True)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_fake_model_hallucinating_still_abstains(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    await _seed(session, mock_user, MAYA)
    calls = _hallucinating_model(monkeypatch)
    for question in (
        "When did I last see Zorblax?",          # absent person
        "When did Maya move to Toronto?",        # near-miss entity
        "What is my passport number?",           # absent attribute
        "What did I do on 2026-03-04?",          # absent date
    ):
        result = await _ask(session, mock_user, question)
        assert result.response == canonical_abstention(question), question
        assert result.limitation == "no_record"
        assert result.citations == []
    # The gate runs before phrasing: the hallucinator was never called.
    assert calls[0] == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_gate_pass_then_hallucination_falls_back_to_cited_quote(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    await _seed(session, mock_user,
                "Dentist appointment moved to Monday morning.")
    calls = _hallucinating_model(monkeypatch)
    result = await _ask(session, mock_user, "When is my dentist appointment?")
    assert calls[0] >= 1  # evidence cleared the gate, model phrased
    # …but its invention never surfaces: cited quote or abstention only.
    assert "Zorblax" not in result.response
    assert "123456789" not in result.response
    assert ("Dentist appointment moved to Monday" in result.response
            or result.response.startswith("I don't have a record of that."))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sealed_partition_abstention_matches_absent(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    baby = await subj.create_subject(
        session, owner_user_id=mock_user.id, display_name="Baby", kind="household",
        consent_basis="guardian", consent_note="parent recorded")
    await session.commit()
    await _seed(session, mock_user, "Babytoken feeding log entry.",
                subject_id=baby.id, subject_kind="other",
                subject_label="Baby", attribution_source="explicit")
    _hallucinating_model(monkeypatch)
    question = "What is my babytoken feeding log?"
    open_result = await _ask(session, mock_user, question)
    assert "Babytoken" in open_result.response or open_result.citations

    await subj.revoke_consent(
        session, owner_user_id=mock_user.id, subject_id=baby.id)
    await session.commit()
    sealed = await _ask(session, mock_user, question)
    # Byte-identical to a truly absent record: no oracle via wording,
    # citations, or limitation.
    assert sealed.response == canonical_abstention(question)
    assert sealed.citations == [] and sealed.limitation == "no_record"
    assert "Babytoken" not in sealed.response

    voice = await voice_ask(session, mock_user.id, question=question)
    assert voice["abstained"] is True
    assert voice["spoken_text"] == sealed.response
    assert voice["citations"] == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_voice_near_miss_abstains_same_gate(
        session: AsyncSession, mock_user: User) -> None:
    await _seed(session, mock_user, MAYA)
    near = await voice_ask(
        session, mock_user.id, question="When did Maya move to Toronto?")
    assert near["abstained"] is True
    assert near["spoken_text"] == canonical_abstention(
        "When did Maya move to Toronto?")
    hit = await voice_ask(
        session, mock_user.id, question="When did Maya move to Vancouver?")
    assert hit["abstained"] is False
    assert "Vancouver" in hit["spoken_text"]
