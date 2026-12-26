"""Megaloop CYCLE6 impl AD: brief admission/trim + closure + lemons.

Sim c2 findings under repair (RESULTS-c2.md findings 4-5):
- brief due recall 0.29-0.56 at 311-391 token medians: the ancient
  overdue pile filled every slot oldest-first, due-today/tomorrow
  titles were shortened to stubs or dropped, adaptive cap hit ~1600.
- cancelled obligation stayed open in every persona/actor: the
  cancellation announcement is a statement claim with no proposed
  action, so it never reached the cancellation-card path.
- ended facet briefed 16-18d: stale overdue titles named the dead
  facet daily; ratified structures briefed until 45d dormancy.

Synthetic data only.
"""

import json
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.services.brief_quality import admit_obligations, render_compact
from app.services.inbox import (
    closure_candidate,
    decide_review_item,
    obligation_previews,
    review_source_obligation_claim,
)
from app.services.inference_wiring import brief_structure_payload
from app.services.mcp_server import compile_context_brief

NOW = datetime(2027, 1, 20, 15, 0)  # Wednesday
TODAY = NOW.date()


def _entry(title: str, due: date, *, protected: bool = True) -> dict:
    return {
        "id": str(uuid.uuid4()), "title": title, "status": "planned",
        "due_date": due.isoformat(), "due_at": None,
        "source_ref": str(uuid.uuid4()), "salience": 1.0,
        "protected": protected,
        "bucket": ("overdue" if due < TODAY else
                   "due_today" if due == TODAY else
                   "due_tomorrow" if due == TODAY + timedelta(days=1)
                   else "later"),
    }


async def _grant(session: AsyncSession, user: User) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"],
    )
    session.add(grant)
    await session.commit()
    return grant


async def _commitment(
    session: AsyncSession, user: User, title: str, due: date,
) -> Commitment:
    row = Commitment(
        owner_user_id=user.id, title=title, status="planned",
        data={"due_date": due.isoformat(), "deadline_timezone": "UTC",
              "date_status": "resolved",
              "capture_ids": [str(uuid.uuid4())]},
    )
    session.add(row)
    await session.commit()
    return row


# ------------------------------------------------------------- admission

def test_admission_names_today_tomorrow_before_ancient_pile() -> None:
    ancient = [_entry(f"Send Acme logo revision pack {i}",
                      TODAY - timedelta(days=9 + i)) for i in range(10)]
    recent = [_entry("Return library book bundle",
                     TODAY - timedelta(days=2))]
    today = [_entry("Submit Physics lab report 3", TODAY)]
    tomorrow = [_entry("Finish Calculus problem set 5",
                       TODAY + timedelta(days=1))]
    shown, overflow = admit_obligations(
        ancient + recent + today + tomorrow, TODAY, ancient_cap=0)
    titles = [e["title"] for e in shown]
    assert "Submit Physics lab report 3" in titles
    assert "Finish Calculus problem set 5" in titles
    assert "Return library book bundle" in titles
    assert not any("Acme" in t for t in titles)  # lemons: counted, not named
    assert overflow["overdue"] == 10


def test_compact_sim_shape_tokens_and_whole_titles() -> None:
    """c2 day-28 shape: ancient pile + missed detail + awaiting line."""
    due = (
        [_entry(f"Send Acme logo revision pack {i}",
                TODAY - timedelta(days=9 + i)) for i in range(10)]
        + [_entry("Submit Physics lab report 3", TODAY),
           _entry("Bring robot arm parts to Coding Club", TODAY),
           _entry("Finish Calculus problem set 5", TODAY + timedelta(days=1)),
           _entry("Pay transit pass renewal 2", TODAY + timedelta(days=1)),
           _entry("Return library book bundle", TODAY - timedelta(days=2))]
    )
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=3, max_chars=900, today=TODAY, adaptive=True,
        missed_reminders=[
            {"title": f"Missed thing {i}",
             "scheduled_for": "2027-01-19T09:00:00",
             "commitment_id": str(uuid.uuid4())} for i in range(3)],
        missed_count=14, awaiting_phone_sync_count=2,
        timezone="America/Vancouver", scope="whole_life",
    )
    titles = [e["title"] for e in brief["open_commitments"]]
    # Due today/tomorrow named whole, never stubbed.
    for expected in ("Submit Physics lab report 3",
                     "Bring robot arm parts to Coding Club",
                     "Finish Calculus problem set 5",
                     "Pay transit pass renewal 2"):
        assert expected in titles, brief
    assert not any("Acme" in t for t in titles)
    assert brief["overflow"]["overdue"] >= 10
    assert brief["budget"]["approx_tokens"] <= 300, brief["budget"]
    assert len(json.dumps(brief)) <= 1200


def test_compact_heavy_morning_names_all_due_today_within_gate() -> None:
    titles = [
        "AP practice FRQ", "Confirm scholarship nomination interest",
        "Equilibrium worksheet", "Lab report: centripetal force",
        "PCB design draft", "Reload Compass card",
        "Submit UBC admission application", "UBC admission deadline",
    ]
    due = [_entry(t, TODAY) for t in titles]
    due += [_entry("Problem set 6.4", TODAY + timedelta(days=1))]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=3, max_chars=900, today=TODAY, adaptive=True,
    )
    named = [e["title"] for e in brief["open_commitments"]
             if e["due"] == TODAY.isoformat()]
    assert named == titles, brief
    assert brief["budget"]["bytes"] <= 1200, brief["budget"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_wake_brief_ancient_pile_counted_not_named(
    session: AsyncSession, mock_user: User,
) -> None:
    for i in range(10):
        await _commitment(session, mock_user,
                          f"Send Acme logo revision pack {i}",
                          TODAY - timedelta(days=9 + i))
    await _commitment(session, mock_user, "Submit Physics lab report 3", TODAY)
    await _commitment(session, mock_user, "Finish Calculus problem set 5",
                      TODAY + timedelta(days=1))
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, moment="wake", mode="compact", max_chars=900,
        now=NOW, timezone="UTC")
    titles = [e["title"] for e in brief["open_commitments"]]
    assert "Submit Physics lab report 3" in titles
    assert "Finish Calculus problem set 5" in titles
    assert not any("Acme" in t for t in titles)
    assert brief["overflow"]["overdue"] == 10
    assert brief["budget"]["approx_tokens"] <= 300, brief["budget"]

    full = await compile_context_brief(
        session, grant, moment="general", mode="full", max_chars=6000,
        now=NOW, timezone="UTC")
    assert not any("Acme" in line for line in full["highlights"]), \
        full["highlights"]
    assert full["counts"]["overdue"] == 10


# --------------------------------------------------------------- closure

@pytest.mark.parametrize("text,expected", [
    ("Cancelled, no longer required: Attend cancelled vendor webinar",
     ("Cancelled", "Attend cancelled vendor webinar")),
    ("This is cancelled and no longer required: "
     "Attend cancelled vendor webinar.",
     ("Cancelled", "Attend cancelled vendor webinar")),
    ("Please note: Acme rebrand project has ended. This arrangement "
     "is finished and will not continue.",
     ("Ended", "Acme rebrand project")),
    ("Completed today: Buy lemon juice for cleaning. "
     "No longer outstanding.",
     ("Done", "Buy lemon juice for cleaning")),
    ("Physics lab report has been cancelled",
     ("Cancelled", "Physics lab report")),
    # Live announcements whose title contains the word are not closures.
    ("Reminder: Attend cancelled vendor webinar is due 2027-01-15 "
     "(Friday). Please plan accordingly.", None),
    ("Attend cancelled vendor webinar", None),
    ("Coding Club meets Fridays in Room 12", None),
])
def test_closure_candidate(text: str, expected) -> None:
    assert closure_candidate(text) == expected


async def _claim(
    session: AsyncSession, user: User, *, statement: str, quote: str,
    kind: str = "statement", action: dict | None = None,
) -> MemoryClaim:
    capture = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=NOW, text_content=quote)
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9,
        data={
            "statement": statement, "quote": quote, "grounding_exact": True,
            "observed_at": NOW.isoformat(), "timezone": "UTC",
            "capture_id": str(capture.id), "observation_kind": kind,
            "proposed_action": action,
        },
    )
    session.add(claim)
    await session.commit()
    return claim


@pytest.mark.asyncio
@pytest.mark.integration
async def test_statement_cancellation_closes_tracked_obligation(
    session: AsyncSession, mock_user: User,
) -> None:
    row = await _commitment(session, mock_user,
                            "Attend cancelled vendor webinar",
                            TODAY + timedelta(days=2))
    claim = await _claim(
        session, mock_user,
        statement="Cancelled, no longer required: "
                  "Attend cancelled vendor webinar",
        quote="cancelled and no longer required: "
              "Attend cancelled vendor webinar",
    )
    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim)
    assert item is not None
    assert item.payload["cancellation"]["commitment_id"] == str(row.id)
    await session.commit()

    # Preview renders the tracked work, not source-unavailable; the
    # closure card is not an unaccepted deadline for escalation.
    previews = await obligation_previews(session, [item], now=NOW)
    assert previews[item.id]["source_available"] is True
    assert previews[item.id]["title"] == "Attend cancelled vendor webinar"
    from app.services.escalation import escalation_entries
    assert escalation_entries([item], previews, now=NOW, today=TODAY) == []

    await decide_review_item(session, item, "accept")
    await session.commit()
    await session.refresh(row)
    assert row.status == "cancelled"

    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, moment="wake", mode="compact", max_chars=900,
        now=NOW, timezone="UTC")
    assert "Attend cancelled vendor webinar" not in [
        e["title"] for e in brief["open_commitments"]]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_live_announcement_with_cancelled_in_title_still_tracks(
    session: AsyncSession, mock_user: User,
) -> None:
    await _commitment(session, mock_user, "Attend cancelled vendor webinar",
                      TODAY + timedelta(days=2))
    quote = ("Reminder: Attend cancelled vendor webinar is due "
             f"{(TODAY + timedelta(days=2)).isoformat()} (Friday).")
    claim = await _claim(
        session, mock_user, statement=quote, quote=quote, kind="commitment",
        action={"title": "Attend cancelled vendor webinar",
                "intent": "obligation", "operation": "track",
                "due_expression": (TODAY + timedelta(days=2)).isoformat(),
                "deadline_quote": quote},
    )
    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim)
    assert item is not None
    # A restatement/moved-deadline card, never a cancellation card.
    assert not (item.payload or {}).get("cancellation"), item.payload


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_without_tracked_match_makes_no_card(
    session: AsyncSession, mock_user: User,
) -> None:
    claim = await _claim(
        session, mock_user,
        statement="Cancelled: Underwater basket weaving final",
        quote="Cancelled: Underwater basket weaving final",
    )
    assert await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim) is None


# ---------------------------------------------------- structure lemons

def _structure(user: User, label: str, **kw) -> InferredStructure:
    return InferredStructure(
        owner_user_id=user.id, kind=kw.pop("kind", "project"), label=label,
        state="ratified", existence_confidence=0.9, label_confidence=0.9,
        derivation_key=uuid.uuid4().hex, detector="test",
        pattern=kw.pop("pattern", {"was_ratified": True}), **kw)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_structure_evidence_staleness_exclusion(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add_all([
        _structure(mock_user, "Acme rebrand project",
                   last_evidence_at=NOW - timedelta(days=16)),
        _structure(mock_user, "Nova packaging project",
                   last_evidence_at=NOW - timedelta(days=2)),
        _structure(mock_user, "Ended client project",
                   last_evidence_at=NOW - timedelta(days=1),
                   valid_until=NOW - timedelta(days=1)),
        _structure(mock_user, "Announced ended project",
                   last_evidence_at=NOW - timedelta(days=1),
                   pattern={"was_ratified": True,
                            "ended_announced_at": NOW.isoformat()}),
        _structure(mock_user, "Confirmed quiet project",
                   last_evidence_at=NOW - timedelta(days=30),
                   pattern={"was_ratified": True,
                            "dormant_confirmed_at":
                                (NOW - timedelta(days=1)).isoformat()}),
    ])
    await session.commit()
    payload = await brief_structure_payload(session, mock_user.id, now=NOW)
    assert [row["label"] for row in payload] == [
        "Nova packaging project", "Confirmed quiet project"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ended_announcement_stamps_structure_out_of_brief(
    session: AsyncSession, mock_user: User,
) -> None:
    structure = _structure(mock_user, "Acme rebrand project",
                           last_evidence_at=NOW - timedelta(days=1))
    session.add(structure)
    await session.commit()
    claim = await _claim(
        session, mock_user,
        statement="Please note: Acme rebrand project has ended. "
                  "This arrangement is finished and will not continue.",
        quote="Acme rebrand project has ended",
    )
    assert await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim) is None
    await session.commit()
    await session.refresh(structure)
    assert structure.state == "ratified"  # state waits for user verdict
    assert (structure.pattern or {}).get("ended_announced_at")
    assert await brief_structure_payload(
        session, mock_user.id, now=NOW) == []
