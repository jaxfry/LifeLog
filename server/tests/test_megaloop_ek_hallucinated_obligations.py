"""EK hallucinated obligations (c29 model-on evidence).

c28 (56c3169): bn_extraction committed 0 in all 4 cells; hallucinated/
stranger 0/1 typical, 0/0 ignorer. c29 (47f2663): EC redaction-tolerant
grounding let the reader lane commit 20 suggested obligations, 10 of
them scorer-hallucinated (2/5 typical, 1/3 ignorer; the extra p2 FP is
the pre-existing confirmed_source "Submit invented quarterly report"):

- 5 numeral-stripped duplicates of real obligations (quote carries
  "Pay daycare invoice 1", title drops the distinguishing number, so
  obligation_identity_match -- numbers must agree -- sees no twin).
- 5 recurring-calendar routines extracted as obligations (Gym before
  school, Saturday tutoring shift, Coach soccer practice, Daycare
  drop-off x2 dateless duplicates), quotes grounded verbatim.

Grounding was right; the commit gate never checked that the *title*
is evidenced by its quote, that a recurring routine is not an
obligation, or that a dateless exact-title twin already exists. These
tests pin those gates plus hallucinated-quote shapes the loosened
grounding must still card. Genuine obscured commits stay suggested.
Synthetic only.
"""

import json
import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.model_layer import FakeModelClient
from app.services.model_wiring import run_capture_extraction
from app.services.obligation_extraction import (
    ExtractionProposal,
    gate_proposals,
)

JAN4 = datetime(2027, 1, 4, 12, 0)  # Monday
SOURCE = (
    "Reminder: Pay daycare invoice 1 is due 2027-01-08 (Friday). "
    "Please plan accordingly.\n"
    "Reminder: Submit Physics lab report 1 is due 2027-01-09 "
    "(Saturday). Please plan accordingly.\n"
    "Gym before school 06:30 - 07:10 Recurring calendar event.\n"
    "Daycare drop-off for Noah 07:00 - 07:30 Recurring calendar event.\n"
    "Saturday gym session 06:30 - 07:10 Recurring calendar event.\n"
)


def _proposal(**kw) -> ExtractionProposal:
    base = {
        "title": "Pay daycare invoice 1", "status": "active",
        "date_phrase": "[phone] (Friday)",
        "date_candidates": ["2027-01-08"], "uncertain": False,
        "quote": "Reminder: Pay daycare invoice 1 is due [phone] "
                 "(Friday). Please plan accordingly.",
        "responsible_party": "self", "confidence": "likely",
    }
    return ExtractionProposal(**{**base, **kw})


def _gate(proposal, source=SOURCE):
    return gate_proposals(
        [proposal], source_text=source, observed_at=JAN4,
        timezone_name="America/Vancouver")[0]


@pytest.mark.unit
def test_genuine_obscured_still_commits() -> None:
    gated = _gate(_proposal(
        status="uncertain", uncertain=True,
        flag_reason="Date phrase is redacted/ambiguous "
                    "('[phone] (Friday)'); no resolvable date."))
    assert gated.disposition == "commit"
    assert gated.committed_due_date == "2027-01-08"
    assert "redaction_uncertainty_resolved_by_gate" in gated.flags


@pytest.mark.unit
def test_numeral_stripped_title_completed_from_quote() -> None:
    # c29 shape: reader drops the distinguishing instance number its
    # own quote carries. The gate completes the title from evidence
    # (never invents) so identity matching can see the tracked twin.
    gated = _gate(_proposal(title="Pay daycare invoice"))
    assert gated.disposition == "commit"
    assert gated.proposal.title == "Pay daycare invoice 1"
    assert "title_completed_from_quote" in gated.flags
    # Same through the obscured-uncertainty path (Sign Ella / Book Noah).
    gated = _gate(_proposal(
        title="Pay daycare invoice", status="uncertain", uncertain=True,
        flag_reason="date phrase is redacted/illegible ([phone])"))
    assert gated.disposition == "commit"
    assert gated.proposal.title == "Pay daycare invoice 1"


@pytest.mark.unit
def test_invented_title_with_real_quote_cards() -> None:
    # Quote grounds verbatim, title is invented: grounding the quote
    # alone must not commit a title the quote does not evidence.
    gated = _gate(_proposal(title="Submit invented quarterly report"))
    assert gated.disposition == "card_uncertain"
    assert "title_not_evidenced_by_quote" in gated.flags
    assert gated.committed_due_date is None


@pytest.mark.unit
def test_generic_quote_hallucination_shapes_card() -> None:
    # Placeholder hides the invented obligation; surviving segments
    # are generic reminder boilerplate that grounds anywhere.
    for quote in (
        "Reminder: [phone] is due [phone] (Friday). "
        "Please plan accordingly.",
        "is due [phone] (Friday)",
        "[phone] (Friday)",
    ):
        gated = _gate(_proposal(
            title="Submit invented quarterly report", quote=quote))
        assert gated.disposition == "card_uncertain", quote
    # Invented distinguishing number: quote evidences instance 1.
    gated = _gate(_proposal(title="Pay daycare invoice 2"))
    assert gated.disposition == "card_uncertain"
    assert "title_not_evidenced_by_quote" in gated.flags


@pytest.mark.unit
def test_stitched_quote_across_reminders_cards() -> None:
    # Segments in order but stitched from two different reminders:
    # the Saturday belongs to the lab report, not the invoice.
    gated = _gate(_proposal(
        date_phrase="[phone] (Saturday)",
        date_candidates=["2027-01-09"],
        quote="Pay daycare invoice 1 is due [phone] (Saturday). "
              "Please plan accordingly."))
    assert gated.disposition == "card_uncertain"
    assert "ungrounded_quote" in gated.flags


@pytest.mark.unit
def test_recurring_routine_cards_not_commits() -> None:
    for title, quote, phrase, candidates in (
        ("Gym before school",
         "Gym before school [phone]:30 - 07:10 "
         "Recurring calendar event.", None, []),
        ("Daycare drop-off for Noah",
         "Daycare drop-off for Noah [phone]:00 - 07:30 "
         "Recurring calendar event.", None, []),
        # Weekday lifted from the routine's own name is not a due date.
        ("Saturday gym session",
         "Saturday gym session [phone]:30 - 07:10 "
         "Recurring calendar event.", "Saturday", ["2027-01-09"]),
    ):
        gated = _gate(_proposal(
            title=title, quote=quote, date_phrase=phrase,
            date_candidates=candidates,
            flag_reason="undated" if phrase is None else None))
        assert gated.disposition == "card_uncertain", title
        assert "recurring_routine_not_obligation" in gated.flags
    # A specific due item inside a recurring event still commits.
    source = SOURCE + (
        "Coding Club 15:30 - 16:30 Recurring calendar event. "
        "Bring robot arm parts, due 2027-01-08 (Friday).\n")
    gated = _gate(_proposal(
        title="Bring robot arm parts",
        quote="Coding Club [phone]:30 - 16:30 Recurring calendar "
              "event. Bring robot arm parts, due [phone] (Friday)."),
        source=source)
    assert gated.disposition == "commit"
    assert gated.committed_due_date == "2027-01-08"


@pytest.mark.unit
def test_paraphrase_title_still_commits() -> None:
    # Morphology paraphrase evidenced by the quote is not invention.
    source = ("Soccer practice coaching 17:00 - 18:30. "
              "Bring snack roster, due 2027-01-08 (Friday).\n")
    gated = _gate(_proposal(
        title="Coach soccer practice",
        quote="Soccer practice coaching [phone]:00 - 18:30. "
              "Bring snack roster, due [phone] (Friday)."),
        source=source)
    assert gated.disposition == "commit"


async def _user(session) -> User:
    user = User(username=f"ek-{uuid.uuid4().hex[:8]}",
                hashed_password="synthetic")
    session.add(user)
    await session.flush()
    return user


async def _capture(session, user, text) -> Capture:
    capture = Capture(
        user_id=user.id, kind="note", captured_at=JAN4,
        timezone="America/Vancouver", text_content=text,
        subject_kind="self", status="ready")
    session.add(capture)
    await session.flush()
    return capture


@pytest.mark.asyncio
async def test_completed_title_dedupes_against_tracked_twin(
        session) -> None:
    # The c29 duplicate: confirmed twin "Pay daycare invoice 1" already
    # tracked; reader proposes the numeral-stripped title. No second
    # commitment, and no junk card either -- already tracked.
    user = await _user(session)
    session.add(Commitment(
        owner_user_id=user.id, title="Pay daycare invoice 1",
        status="planned", data={"due_date": "2027-01-08",
                                "source": "confirmed_source"}))
    await session.flush()
    capture = await _capture(session, user, SOURCE)
    payload = {"obligations": [{
        "title": "Pay daycare invoice", "status": "active",
        "date_phrase": "[phone] (Friday)",
        "date_candidates": ["2027-01-08"], "uncertain": False,
        "quote": "Reminder: Pay daycare invoice 1 is due [phone] "
                 "(Friday). Please plan accordingly.",
        "responsible_party": "self", "confidence": "likely"}]}
    result = await run_capture_extraction(
        session, capture, client=FakeModelClient(json.dumps(payload)),
        now=JAN4)
    await session.commit()
    assert result["suggested_created"] == 0
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())
    assert [c.title for c in commitments] == ["Pay daycare invoice 1"]


@pytest.mark.asyncio
async def test_dateless_exact_title_twin_not_recommitted(session) -> None:
    # Daycare drop-off x2 in c29: dateless identity required a shared
    # source, so the second capture minted a duplicate. An undated
    # genuine obligation commits suggested once; the exact-title
    # dateless twin is already tracked, not a second obligation.
    user = await _user(session)
    session.add(Commitment(
        owner_user_id=user.id, title="Renew library card",
        status="suggested",
        data={"due_date": None, "source": "bn_extraction"}))
    await session.flush()
    text = "Note to self: renew library card sometime soon.\n"
    capture = await _capture(session, user, text)
    payload = {"obligations": [{
        "title": "Renew library card", "status": "active",
        "date_phrase": None, "date_candidates": [], "uncertain": False,
        "flag_reason": "undated",
        "quote": "renew library card sometime soon",
        "responsible_party": "self", "confidence": "likely"}]}
    result = await run_capture_extraction(
        session, capture, client=FakeModelClient(json.dumps(payload)),
        now=JAN4)
    await session.commit()
    assert result["suggested_created"] == 0
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())
    assert len(commitments) == 1
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id))).scalars())
    assert cards == []
