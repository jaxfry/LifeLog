"""Megaloop FP: brief completed-recurrence cleanliness (c34).

c34 cleanliness FAIL was completed-instance naming, in three shapes:
typical "Bring robot arm parts to Coding Club 1" named open days
6-7 (completion evidence produced no closure card) then instance 2
named days 10-13; shared "Submit Physics lab report 1" named in
missed_reminders days 7-8 while its closure verdict was pending;
cold closure cards ("Done? Stop tracking: …") riding the brief
inbox top-ask. Series identity was stem-only (subject_match drops
digits), so instance 1 and 2 were one subject to closure
retirement/tombstones, and long titles bury the instance number
past any truncation head, making 1 and 2 read identically.

FP doctrine: the completed instance is never named in a brief, on
any surface; the next recurrence names only as an evidenced
instance due after the closed one, disambiguated. Scorer unchanged.
Synthetic data only; ``now`` injected.
"""

import json
import uuid
from datetime import datetime

import pytest

from app.services.brief_quality import (
    apply_series_identity,
    series_display_title,
    series_verdict,
)
from app.services.inbox import closure_subject_match, closure_tombstone_matches

ROBOT_1 = "Bring robot arm parts to Coding Club 1"
ROBOT_2 = "Bring robot arm parts to Coding Club 2"
UNION_1 = "Prepare union bargaining notes 1"
UNION_2 = "Prepare union bargaining notes 2"


@pytest.mark.unit
def test_series_display_title_moves_discriminator_into_head():
    assert series_display_title(ROBOT_2) == \
        "Bring robot arm [2] parts to Coding Club"
    assert series_display_title(UNION_2) == \
        "Prepare union bargaining [2] notes"
    # Short titles already show their number: verbatim.
    assert series_display_title("Submit Physics lab report 2") == \
        "Submit Physics lab report 2"
    assert series_display_title("Buy lemon juice for cleaning") == \
        "Buy lemon juice for cleaning"
    # First three words intact (recognisable work), number visible
    # inside the truncation head, completed instance's head differs.
    for title in (ROBOT_2, UNION_2):
        display = series_display_title(title)
        assert display.split()[:3] == title.split()[:3]
        assert "[2]" in display[:30]
        assert display.casefold()[:30] != \
            title[:-1].casefold()[:30]


@pytest.mark.unit
def test_series_verdict_completed_never_next_only_if_future():
    closed = [(ROBOT_1, "2027-01-08")]
    # The completed instance itself, however it resurfaces.
    assert series_verdict(ROBOT_1, "2027-01-08", closed) == "suppress"
    assert series_verdict(ROBOT_1, "2027-01-20", closed) == "suppress"
    # Evidenced next recurrence due after the closed instance.
    assert series_verdict(ROBOT_2, "2027-01-15", closed) == "disambiguate"
    # Same series due no later than the closed instance is not an
    # evidenced future recurrence.
    assert series_verdict(ROBOT_2, "2027-01-08", closed) == "suppress"
    assert series_verdict(ROBOT_2, "2027-01-01", closed) == "suppress"
    # No closed sibling / unnumbered work: untouched.
    assert series_verdict(ROBOT_2, "2027-01-15", []) is None
    assert series_verdict(
        "Buy lemon juice for cleaning", "2027-01-08", closed) is None
    # Series-level (unnumbered) closure: numbered future instance
    # still names disambiguated, past instance does not.
    stem_closed = [("Prepare union bargaining notes", "2027-01-09")]
    assert series_verdict(UNION_2, "2027-01-18", stem_closed) == \
        "disambiguate"
    assert series_verdict(UNION_2, "2027-01-05", stem_closed) == "suppress"


@pytest.mark.unit
def test_apply_series_identity_drops_and_disambiguates():
    entries = [
        {"title": ROBOT_1, "due_date": "2027-01-08"},
        {"title": ROBOT_2, "due_date": "2027-01-15"},
        {"title": "Live alpha deadline", "due_date": "2027-01-15"},
    ]
    kept = apply_series_identity(entries, [(ROBOT_1, "2027-01-08")])
    assert [e["title"] for e in kept] == [
        "Bring robot arm [2] parts to Coding Club",
        "Live alpha deadline",
    ]


@pytest.mark.unit
def test_closure_matching_is_instance_aware():
    # Completing instance 1 never retires/tombstones instance 2.
    assert not closure_subject_match(ROBOT_2, ROBOT_1)
    assert closure_subject_match(ROBOT_1, ROBOT_1)
    # A restatement that dropped the number still matches.
    assert closure_subject_match(
        "Bring robot arm parts to Coding Club", ROBOT_1)
    tombstones = [{"candidate": ROBOT_1, "verb": "Done",
                   "observed_at": datetime(2027, 1, 8, 18, 30)}]
    # Next instance evidenced even before the closure announcement
    # (batch-announced series) is not suppressed by instance 1.
    assert not closure_tombstone_matches(
        tombstones, ROBOT_2, datetime(2027, 1, 6, 9, 0))
    assert closure_tombstone_matches(
        tombstones, ROBOT_1, datetime(2027, 1, 6, 9, 0))


async def _seed_brief(session, mock_user):
    from app.models.client_grants import ClientAccessGrant
    from app.models.context import ReviewItem
    from app.models.files import Commitment, Notification
    from app.models.planning import PlanningProfile

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        quiet_hours={}))
    robot_done = Commitment(
        owner_user_id=mock_user.id, title=ROBOT_1, status="completed",
        due_at=datetime(2027, 1, 8, 23, 59),
        data={"due_date": "2027-01-08"})
    robot_next = Commitment(
        owner_user_id=mock_user.id, title=ROBOT_2, status="planned",
        due_at=datetime(2027, 1, 15, 23, 59),
        data={"due_date": "2027-01-15"})
    physics = Commitment(
        owner_user_id=mock_user.id,
        title="Submit Physics lab report 1", status="planned",
        due_at=datetime(2027, 1, 9, 23, 59),
        data={"due_date": "2027-01-09"})
    session.add_all([robot_done, robot_next, physics])
    await session.flush()
    # Closure verdict pending for physics 1 (shared c34 shape), its
    # missed reminder still in the reliability pile, and a live ask
    # that should own the brief top instead of the closure card
    # (cold c34 shape).
    session.add(ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="commitment", source_id=physics.id,
        title="Done? Stop tracking: Submit Physics lab report 1",
        summary="Completed today: Submit Physics lab report 1.",
        payload={"cancellation": {
            "commitment_id": str(physics.id),
            "title": physics.title, "due_date": "2027-01-09"}},
        status="pending"))
    session.add(ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="commitment", source_id=robot_next.id,
        title="Track this obligation? Live alpha deadline",
        summary="Live alpha deadline is due 2027-01-15.",
        payload={"obligation_title": "Live alpha deadline",
                 "due_date": "2027-01-15"},
        status="pending"))
    session.add(Notification(
        owner_user_id=mock_user.id, commitment_id=physics.id,
        kind="commitment_due", title="Submit Physics lab report 1",
        scheduled_for=datetime(2027, 1, 9, 16, 0), status="pending",
        payload={}))
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="fp-test", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_completed_instance_never_named_next_disambiguated(
    session, mock_user,
) -> None:
    from app.services.mcp_server import compile_context_brief

    grant = await _seed_brief(session, mock_user)
    brief = await compile_context_brief(
        session, grant, moment="morning", max_chars=8000,
        now=datetime(2027, 1, 14, 15, 0))  # owner-local Jan 14 07:00
    assert "error" not in brief, brief
    blob = json.dumps(brief, default=str)
    # Completed instance and closure-pending instance: nowhere --
    # not open, not missed, not inbox top, not highlights.
    assert ROBOT_1 not in blob
    assert "Submit Physics lab report 1" not in blob
    assert "Done? Stop tracking" not in blob
    # Next recurrence names as itself, disambiguated, due tomorrow;
    # the raw long title (instance number buried) does not ride.
    assert ROBOT_2 not in blob
    open_titles = [e["title"] for e in brief.get("open_commitments", [])]
    assert "Bring robot arm [2] parts to Coding Club" in open_titles
    assert brief["counts"]["open_commitments"] == 1
    # Missed reliability count keeps the number, naming does not.
    assert brief["reminder_sync"]["missed_count"] >= 1
    assert brief.get("missed_reminders") == []
    # Brief top is the live ask; closure card still counted.
    top = (brief.get("inbox_review") or {}).get("top")
    assert top and "Live alpha deadline" in top["title"], brief.get(
        "inbox_review")
    assert brief["inbox_review"]["count"] >= 2


@pytest.mark.asyncio
@pytest.mark.integration
async def test_explicit_completion_governs_despite_due_expression(
    session, mock_user,
) -> None:
    """Typical c34 robot-1 shape: reader read the completion email
    as completed but attached the instance's due date; no closure
    card was minted and the brief named it open for days."""
    from app.models.captures import Capture
    from app.models.claims import MemoryClaim
    from app.models.files import Commitment
    from app.services.inbox import review_source_obligation_claim

    row = Commitment(
        owner_user_id=mock_user.id, title=ROBOT_1, status="planned",
        data={"due_date": "2027-01-08", "deadline_timezone": "UTC",
              "date_status": "resolved"})
    session.add(row)
    await session.flush()
    quote = f"Completed today: {ROBOT_1}. No longer outstanding."
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 8, 18, 30), text_content=quote)
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test", extraction_version=1,
        ontology_version="test", derivation_key=uuid.uuid4().hex,
        reconciliation_status="accepted", conclusion_confidence=0.9,
        data={
            "statement": quote, "quote": quote, "grounding_exact": True,
            "observed_at": "2027-01-08T18:30:00", "timezone": "UTC",
            "capture_id": str(capture.id),
            "observation_kind": "commitment",
            "proposed_action": {
                "title": ROBOT_1, "intent": "completed",
                "operation": "finished",
                "due_expression": "2027-01-08",
                "deadline_quote": quote,
            },
        })
    session.add(claim)
    await session.commit()

    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim)
    assert item is not None
    assert item.payload["cancellation"]["commitment_id"] == str(row.id)
