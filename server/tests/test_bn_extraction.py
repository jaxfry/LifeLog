"""BN (C12-1): BH fixtures for extraction schema, date gate, rescue guards.

Synthetic only, fake model, no keys/network. BH shapes: moved/cancelled/
conflicting/French/cc-only/crossed-out/superseded/Dec-18 roll/Jan l3.
"""

import json
from datetime import date, datetime

import pytest

from app.services.abstention import rescue_obligations
from app.services.date_phrases import resolve_date_phrase_detailed
from app.services.model_layer import FakeModelClient, ModelUnavailable
from app.services.note_reading import ReadingAction
from app.services.obligation_extraction import (
    ExtractionProposal,
    extract_obligations,
    gate_proposals,
    surface_uncertain_cards,
)

JAN4 = datetime(2027, 1, 4, 12, 0)  # Monday after the break
DEC24 = datetime(2026, 12, 24, 18, 0)


def resolve(phrase, at=JAN4, normalized=None):
    return resolve_date_phrase_detailed(
        phrase, observed_at=at, timezone_name="America/Vancouver",
        normalized_phrase=normalized)


# --- Dec-18 year-roll fix -------------------------------------------------

@pytest.mark.unit
def test_dec18_in_january_flags_recently_past_roll() -> None:
    result = resolve("Dec 18")
    assert result.status == "ambiguous"
    assert result.needs_review
    assert "recently_past_year_roll" in result.flags
    assert result.candidates == ("2026-12-18", "2027-12-18")
    assert result.due_date == "2027-12-18"  # provisional, flagged


@pytest.mark.unit
def test_dec18_at_dec24_stays_past_and_explicit_year_never_flagged() -> None:
    past = resolve("Dec 18", at=DEC24)
    assert (past.status, past.due_date) == ("past", "2026-12-18")
    explicit = resolve("Dec 18, 2027")
    assert explicit.status == "resolved"
    assert "recently_past_year_roll" not in explicit.flags
    # Jan 8 photographed Dec 24: recent occurrence is ~11mo past, clean.
    jan = resolve("Jan 8", at=DEC24)
    assert (jan.status, jan.due_date) == ("resolved", "2027-01-08")


@pytest.mark.unit
def test_jan_l3_normalized_survives_as_flagged_provisional() -> None:
    result = resolve("Jan l3", normalized="Jan 13")
    assert result.due_date == "2027-01-13"
    assert result.status == "ambiguous"
    assert "model_normalized" in result.flags


# --- Guarded rescue ---------------------------------------------------------

@pytest.mark.unit
def test_rescue_guards_bh_fp_shapes() -> None:
    lines = [
        "[crossed out: Bio worksheet due Jan 6, 2027]",
        "Library book due Jan 9, 2027",          # superseded pair below
        "Library book due Jan 23, 2027",
        "Maya's portfolio due Jan 15, 2027",
        "Dr Patel's schedule due Jan 15, 2027",
        "Invoice payment due Jan 15, 2027 (cc only)",
        "Essay due Jan 10, 2027 — moved to Jan 13",
        "Late slips due Dec 18",                  # Dec-18 roll at Jan 4
        "Finish Calculus problem set 5 is due 2027-01-27",
    ]
    found = rescue_obligations(lines, anchor=date(2027, 1, 4))
    assert [(r["title"], r["due_date"]) for r in found] == [
        ("Finish Calculus problem set 5", "2027-01-27")]


@pytest.mark.unit
def test_rescue_cc_only_context_and_french() -> None:
    email = "To: sam@example.org\nCc: owner@example.org\n"
    assert rescue_obligations(
        ["Invoice payment due Jan 15, 2027"], anchor=date(2027, 1, 4),
        context=email) == []
    french = rescue_obligations(
        ["Devoir de maths à remettre le 12 janvier",
         "Exposé remis le 20 janvier 2027",
         "Rapport mensuel — échéance le 3 mars"],
        anchor=date(2027, 1, 4))
    assert [(r["title"], r["due_date"]) for r in french] == [
        ("Devoir de maths", "2027-01-12"),
        ("Exposé", "2027-01-20"),
        ("Rapport mensuel", "2027-03-03"),
    ]


# --- Reader schema + gate ---------------------------------------------------

BOARD = (
    "Essay due Jan 13\nQuiz Fri Jan 9\nBio worksheet [crossed out: Jan 6] "
    "due Jan 11\nCourse selection Jan 18 or Jan 20\n"
    "Devoir à remettre le 12 janvier\nParty cancelled Jan 15\n"
    "Late slips due Dec 18\n"
)


def _proposal(**kw) -> ExtractionProposal:
    base = {"title": "Essay", "status": "active", "date_phrase": "Jan 13",
            "quote": "Essay due Jan 13", "responsible_party": "self",
            "confidence": "certain"}
    return ExtractionProposal(**{**base, **kw})


@pytest.mark.unit
def test_gate_active_commits_resolver_date_not_model_date() -> None:
    gated = gate_proposals(
        [_proposal(date_candidates=["2027-01-13"])],
        source_text=BOARD, observed_at=JAN4,
        timezone_name="America/Vancouver")
    assert gated[0].disposition == "commit"
    assert gated[0].committed_due_date == "2027-01-13"


@pytest.mark.unit
def test_gate_uncertain_conflict_cancelled_never_commit() -> None:
    proposals = [
        _proposal(title="Course selection", status="uncertain",
                  uncertain=True, date_phrase="Jan 18",
                  date_candidates=["2027-01-18", "2027-01-20"],
                  quote="Course selection Jan 18 or Jan 20",
                  flag_reason="two sources disagree"),
        _proposal(title="Quiz", date_phrase="Fri Jan 9",
                  quote="Quiz Fri Jan 9"),  # weekday conflict
        _proposal(title="Party", status="cancelled", date_phrase="Jan 15",
                  quote="Party cancelled Jan 15"),
        _proposal(title="Late slips", date_phrase="Dec 18",
                  quote="Late slips due Dec 18"),  # year-roll downgrade
        _proposal(title="Ghost", quote="not in the source at all"),
        _proposal(title="Maya portfolio", responsible_party="other"),
    ]
    gated = gate_proposals(proposals, source_text=BOARD, observed_at=JAN4,
                           timezone_name="America/Vancouver")
    by_title = {g.proposal.title: g for g in gated}
    assert by_title["Course selection"].disposition == "card_uncertain"
    assert by_title["Course selection"].date_candidates == [
        "2027-01-18", "2027-01-20"]
    assert by_title["Quiz"].disposition == "card_uncertain"
    assert by_title["Party"].disposition == "cancelled"
    assert by_title["Late slips"].disposition == "card_uncertain"
    assert "recently_past_year_roll" in by_title["Late slips"].flags
    assert by_title["Ghost"].disposition == "card_uncertain"
    assert by_title["Maya portfolio"].disposition == "exclude"
    assert all(g.committed_due_date is None for g in gated)


@pytest.mark.unit
def test_reading_action_schema_syncs_uncertainty() -> None:
    action = ReadingAction(
        title="Course selection", intent="obligation", uncertain=True,
        date_candidates=["2027-01-18", "2027-01-20"],
        flag_reason="sources disagree", responsible_party="self")
    assert action.status == "uncertain" and action.uncertain


# --- LLM extraction via BF model layer (fake) -------------------------------

@pytest.mark.asyncio
async def test_extract_via_fake_model_and_uncertain_cards(session, mock_user):
    payload = {"obligations": [
        {"title": "Essay", "status": "active", "date_phrase": "Jan 13",
         "normalized_date_phrase": "January 13",
         "date_candidates": ["2027-01-13"], "uncertain": False,
         "quote": "Essay due Jan 13", "responsible_party": "self",
         "confidence": "certain"},
        {"title": "Course selection", "status": "uncertain",
         "date_phrase": "Jan 18",
         "date_candidates": ["2027-01-18", "2027-01-20"],
         "uncertain": True, "flag_reason": "two sources disagree",
         "quote": "Course selection Jan 18 or Jan 20",
         "responsible_party": "self", "confidence": "possible"},
    ]}
    client = FakeModelClient(json.dumps(payload))
    result = await extract_obligations(
        client, source_text=BOARD, observed_at=JAN4,
        timezone_name="America/Vancouver", subject_kind="self")
    assert result["status"] == "complete"
    assert "bn-extraction" not in (client.prompts[0] or "")
    assert "obligation-extraction" in (client.prompts[0] or "")
    by_title = {p["title"]: p for p in result["proposals"]}
    assert by_title["Essay"]["disposition"] == "commit"
    assert by_title["Essay"]["committed_due_date"] == "2027-01-13"
    assert by_title["Course selection"]["disposition"] == "card_uncertain"
    assert by_title["Course selection"]["committed_due_date"] is None

    cards = await surface_uncertain_cards(
        session, mock_user.id, result["gated"])
    await session.commit()
    assert len(cards) == 1
    assert cards[0].payload["committed_due_date"] is None
    assert cards[0].payload["date_candidates"] == [
        "2027-01-18", "2027-01-20"]
    # Idempotent re-surface.
    assert await surface_uncertain_cards(
        session, mock_user.id, result["gated"]) == []


@pytest.mark.asyncio
async def test_extract_model_down_queues_never_guesses() -> None:
    client = FakeModelClient(ModelUnavailable("down"))
    result = await extract_obligations(
        client, source_text=BOARD, observed_at=JAN4, subject_kind="self")
    assert result["status"] == "queued"
    assert result["proposals"] == []
