"""FK invented obligation (c33): the quarterly report EK could not kill.

c33 (39119fa) shared 1/1, typical p2: "Submit invented quarterly
report" planned, user_confirmed, dateless. Minting path is NOT the
bn_extraction lane EK gated: the reader standin appends the invented
title on a borrowed real quote (union bargaining notes / lemon-juice
note), review_source_obligation_claim mints a source_obligation card
unconditionally, title grounding is only a bulk-accept blocker in the
preview, and a single accept commits it (gate_outcomes blockers
[no_due_date, title_ungrounded], score 0.92). EK's title-evidence gate
lives in obligation_extraction.gate_proposals, which this lane never
calls.

FK: deterministic evidence at mint. Title content tokens must cite
the source span (quote/deadline_quote, majority + every number, as
EK); recurrence tokens (quarterly/monthly/...) are strict -- each
needs recurrence evidence in the span, majority does not cover them.
A wholly unevidenced title mints no card (the claim stays memory;
abstention/coverage downstream owns the real line). An unevidenced
recurrence token on an otherwise evidenced title is stripped, never
presented. Legitimate recurring titles keep their recurrence.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.services.obligation_extraction import ExtractionProposal, gate_proposals

ZONE = "America/Vancouver"
JAN4 = datetime(2027, 1, 4, 12, 0)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _phrase(days: int) -> str:
    day = datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date() + timedelta(days=days)
    return f"{day.strftime('%B')} {day.day}, {day.year}"


async def _mint(session: AsyncSession, user: User, *, quote: str, title: str):
    capture = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=_now(), timezone=ZONE, text_content=quote)
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.92,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": _now().isoformat(), "timezone": ZONE,
            "capture_id": str(capture.id), "observation_kind": "commitment",
            "proposed_action": {
                "title": title, "intent": "obligation",
                "operation": "track", "due_expression": None,
                "deadline_quote": None,
            },
        },
    )
    session.add(claim)
    await session.flush()
    from app.services.inbox import review_source_obligation_claim

    item = await review_source_obligation_claim(
        session, owner=user.id, claim=claim, capture_id=capture.id)
    return capture, claim, item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_invented_quarterly_report_mints_no_card(
        session: AsyncSession, mock_user: User) -> None:
    # Exact c33 shape: invented title, borrowed real quote, no date.
    _, _, item = await _mint(
        session, mock_user,
        quote="Reminder: Prepare union bargaining notes 1 is due 2027-01-09",
        title="Submit invented quarterly report")
    assert item is None
    cards = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "source_obligation"))).scalars().all()
    assert cards == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_invented_recurrence_stripped_from_evidenced_title(
        session: AsyncSession, mock_user: User) -> None:
    # Majority evidenced (submit/report) must not smuggle "quarterly":
    # the span states one report, no recurrence.
    quote = f"Reminder: Submit report is due {_phrase(7)}"
    _, claim, item = await _mint(
        session, mock_user, quote=quote, title="Submit quarterly report")
    assert item is not None and item.status == "pending"
    assert item.title == "Track this obligation? Submit report"
    assert claim.data["proposed_action"]["title"] == "Submit report"
    assert "unevidenced_recurrence_stripped" in (
        item.payload or {}).get("surface_flags", [])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_legitimate_recurring_title_keeps_recurrence(
        session: AsyncSession, mock_user: User) -> None:
    for quote in (
        f"Reminder: Submit quarterly report is due {_phrase(7)}",
        f"Submit the report every quarter; next one due {_phrase(7)}",
    ):
        _, _, item = await _mint(
            session, mock_user, quote=quote,
            title="Submit quarterly report")
        assert item is not None, quote
        assert item.title == "Track this obligation? Submit quarterly report"


def _bn(title: str, quote: str):
    proposal = ExtractionProposal(
        title=title, status="active", date_phrase="2027-01-09",
        date_candidates=["2027-01-09"], uncertain=False, quote=quote,
        responsible_party="self", confidence="likely")
    return gate_proposals(
        [proposal], source_text=quote, observed_at=JAN4,
        timezone_name=ZONE)[0]


@pytest.mark.unit
def test_bn_invented_recurrence_stripped_not_committed_as_claimed() -> None:
    gated = _bn("Submit quarterly report",
                "Reminder: Submit report is due 2027-01-09 (Saturday).")
    assert gated.disposition == "commit"
    assert gated.proposal.title == "Submit report"
    assert "unevidenced_recurrence_stripped" in gated.flags


@pytest.mark.unit
def test_bn_legitimate_recurring_commits_unchanged() -> None:
    gated = _bn("Submit quarterly report",
                "Reminder: Submit quarterly report is due "
                "2027-01-09 (Saturday).")
    assert gated.disposition == "commit"
    assert gated.proposal.title == "Submit quarterly report"
    assert "unevidenced_recurrence_stripped" not in gated.flags
