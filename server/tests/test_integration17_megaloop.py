"""Integration-17 cross-wall tests (CZ1 x CZ2 regression fix).

CZ1 (identity-key dedupe at mint) and CZ2 (brief/push read provisional
obligations directly, not ask cards) each fixed half of the c8
regression from the same base. Their interaction is the risk:

- CZ1 x CZ2: suggested-without-card entries dedupe against identity
  twins (paraphrase suggested rows, a planned twin, a card twin) --
  no double brief naming, no double push, no duplicate mint when a
  restatement confirms against the suggested twin.
- CZ x CM: the push-plan scheduler discovers suggested-only owners
  and its caps/quiet hours still hold for direct suggested entries.
- CZ x CV: roster/school ratification is unaffected by direct
  suggested push; ratifying roster/school promotes nothing else.
- CZ x CP: hypothetical mints nothing; sensitive/conditional
  suggested rows never push and never enter a remote stakes prompt.
- Quarantine: a held twin suppresses its plain identity twin on
  brief/push and is never promoted by it.
- Ask caps stay <=4/30 shape under BW digest deferral while
  brief/push fire for the deferred obligation.

Synthetic only; ``now`` injected; nothing touches network/providers.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    ask_load_summary,
    charge_review_item_ask,
    record_ask_verdict,
)
from app.services.escalation import pending_escalations, sweep_inbox_escalations
from app.services.mcp_server import compile_context_brief
from app.services.push_plan_scheduler import run_push_plan_sweep
from app.services.ratification import (
    decide_ratification,
    list_ratification_proposals,
)
from app.services.school_activation import school_status
from app.services.school_support import SchoolCaptureObserver
from app.services.shape_extraction import extract_shape_proposals
from app.services.stakes_gate import (
    StakesCandidate,
    classify_stakes_candidates,
    plan_owner_pushes,
    stakes_hash,
)

ZONE = "America/Vancouver"
NOW = datetime(2027, 1, 6, 15, 0)  # naive UTC; owner-local Jan 6 07:00
DUE = date(2027, 1, 7)
GRID = "\n".join([
    "N = 19:00-07:00", "D = 07:00-19:00",
    "2027-01-04 2027-01-05 2027-01-06",
    "Robin Ashford N N OFF",
    "Sam Lee D OFF D",
])


async def _profile(session, user, *, quiet=None):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours=quiet or {}))
    await session.commit()


def _suggested(user, title, *, due=DUE, **data):
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        data={"due_date": due.isoformat(), "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "confidence_word": "high", **data})


async def _grant(session, user):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_i17",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


async def _brief_titles(session, user, now=NOW):
    brief = await compile_context_brief(
        session, await _grant(session, user), moment="wake",
        max_chars=4000, now=now)
    titles = [e.get("title") or e.get("t")
              for e in brief.get("open_commitments") or []]
    titles += [e.get("title") for e in brief.get("unaccepted_due") or []]
    return [t for t in titles if t]


async def _notifications(session, user):
    return list((await session.execute(select(Notification).where(
        Notification.owner_user_id == user.id))).scalars())


async def _commitments(session, user):
    return list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())


# ---------------------------------------------------------- CZ1 x CZ2

@pytest.mark.asyncio
@pytest.mark.integration
async def test_suggested_paraphrase_twins_name_and_push_once(
        session, mock_user):
    """Legacy duplicate suggested rows (pre-CZ1 mint): CZ2 direct
    reading must not double-name them in brief or push."""
    await _profile(session, mock_user)
    session.add_all([
        _suggested(mock_user, "Chemistry titration lab report"),
        _suggested(mock_user, "Submit Chemistry titration lab report"),
    ])
    await session.commit()

    entries = await pending_escalations(session, mock_user.id, now=NOW)
    assert len(entries) == 1, entries
    titles = await _brief_titles(session, mock_user)
    assert sum("titration" in t for t in titles) == 1, titles

    plan = await plan_owner_pushes(session, mock_user.id, now=NOW)
    members = [m for p in plan.plans for m in p.get("member_ids") or []]
    assert len([m for m in members if m.startswith("commitment:")]) == 1

    result = await sweep_inbox_escalations(session, mock_user.id, now=NOW)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert (digest.title or "").count("titration") == 1
    # Display dedupe only: no retro-merge. Integration-19 (DB):
    # the sweep now also mints ONE acceptance card for the
    # representative twin, charged once through the BW digest;
    # silence still ratifies nothing.
    rows = await _commitments(session, mock_user)
    assert len(rows) == 2
    assert all(r.status == "suggested" for r in rows)
    ledger = list((await session.execute(
        select(AskLedgerEntry))).scalars())
    assert len({e.batch_id for e in ledger}) == 1, ledger


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suggested_twin_of_planned_never_double_pushes(
        session, mock_user):
    """Planned identity twin owns the push rung; the suggested
    paraphrase twin adds neither a digest member nor a brief line."""
    await _profile(session, mock_user)
    title = "Chemistry titration lab report"
    planned = Commitment(
        owner_user_id=mock_user.id, title=title, status="planned",
        confidence=0.95,
        data={"due_date": DUE.isoformat(),
              "due_local_date": DUE.isoformat(),
              "deadline_timezone": ZONE, "user_confirmed": True,
              "stakes": {"tier": "B", "push": True,
                         "hash": stakes_hash(title, DUE.isoformat())}})
    session.add_all([
        planned,
        _suggested(mock_user, "Submit Chemistry titration lab report"),
    ])
    await session.commit()

    assert await pending_escalations(session, mock_user.id, now=NOW) == []
    titles = await _brief_titles(session, mock_user)
    assert sum("titration" in t for t in titles) == 1, titles

    result = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id],
        daily_cap=5, weekly_cap=10)
    assert result["errors"] == 0, result
    notes = await _notifications(session, mock_user)
    assert notes and all(n.kind != "inbox_escalation" for n in notes)
    assert {n.commitment_id for n in notes} == {planned.id}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_confirm_against_suggested_twin_mints_no_duplicate(
        session, mock_user):
    """Restatement confirms into the suggested-without-card twin
    (CZ1 promote), after which CZ2 direct entry is gone -- one row,
    planned, no provisional double-push."""
    from app.services.commitments import confirm_source_obligation

    await _profile(session, mock_user)
    twin = _suggested(mock_user, "Chemistry titration lab report",
                      capture_ids=[str(uuid.uuid4())])
    session.add(twin)
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=NOW, timezone=ZONE,
        text_content="Submit Chemistry titration lab report is due "
                     "January 7, 2027.")
    session.add(capture)
    await session.flush()
    quote = capture.text_content
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test", extraction_version=1,
        ontology_version="test", derivation_key=uuid.uuid4().hex,
        conclusion_confidence=0.95,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": NOW.isoformat(), "timezone": ZONE,
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": "Submit Chemistry titration lab report",
                  "intent": "obligation", "operation": "track",
                  "due_expression": "due January 7, 2027",
                  "deadline_quote": quote}})
    session.add(claim)
    await session.commit()

    record = await confirm_source_obligation(
        session, owner=mock_user.id, claim_id=claim.id)
    await session.commit()
    rows = await _commitments(session, mock_user)
    assert len(rows) == 1
    assert record.id == twin.id and record.status == "planned"
    assert await pending_escalations(session, mock_user.id, now=NOW) == []
    titles = await _brief_titles(session, mock_user)
    assert sum("titration" in t for t in titles) == 1, titles


# ------------------------------------------------------------- CZ x CM

@pytest.mark.asyncio
@pytest.mark.integration
async def test_cm_scheduler_discovers_suggested_only_owner_quiet_clamp(
        session, mock_user):
    """No card, no planned row, no pending push: the CM timer must
    still find the owner (CZ2 direct entry) and quiet hours clamp
    the digest to morning, never a night push."""
    await _profile(session, mock_user,
                   quiet={"start": "22:00", "end": "08:00"})
    row = _suggested(mock_user, "Submit overtime claim form 4")
    session.add(row)
    await session.commit()

    night = datetime(2027, 1, 7, 6, 55)  # owner-local Jan 6 23:55
    result = await run_push_plan_sweep(
        session, now=night, daily_cap=5, weekly_cap=10)
    assert result["errors"] == 0, result
    assert result["owners"] >= 1 and result["materialized"] == 1, result
    notes = await _notifications(session, mock_user)
    assert len(notes) == 1
    assert notes[0].kind == "inbox_escalation"
    # 08:00 owner-local Jan 7 == 15:00 UTC (Vancouver UTC-7 in
    # Jan 2027 tzdata); hedged, still suggested.
    assert notes[0].scheduled_for == datetime(2027, 1, 7, 15, 0)
    assert "not confirmed" in (notes[0].title or "")
    await session.refresh(row)
    assert row.status == "suggested"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cm_caps_hold_for_direct_suggested_entries(
        session, mock_user):
    """Cap 0 defers the direct suggested digest counted; cap 1
    coalesces many suggested entries into one digest fire."""
    await _profile(session, mock_user)
    for i in range(4):
        session.add(_suggested(
            mock_user, f"Submit field report bundle {i}"))
    await session.commit()

    capped = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id],
        daily_cap=0, weekly_cap=0)
    assert capped["materialized"] == 0, capped
    assert capped["deferred_reasons"], capped
    assert await _notifications(session, mock_user) == []

    allowed = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id],
        daily_cap=1, weekly_cap=1)
    assert allowed["materialized"] == 1, allowed
    notes = await _notifications(session, mock_user)
    assert len(notes) == 1 and notes[0].kind == "inbox_escalation"
    rows = await _commitments(session, mock_user)
    assert all(r.status == "suggested" for r in rows)


# ------------------------------------------------------------- CZ x CV

@pytest.mark.asyncio
@pytest.mark.integration
async def test_cz_cv_roster_and_school_ratification_unaffected(
        session, mock_user):
    """Direct suggested push neither ratifies nor buries roster/
    school proposals; ratifying them promotes nothing else."""
    await _profile(session, mock_user)
    session.add(Capture(
        user_id=mock_user.id, kind="photo", text_content=GRID,
        captured_at=datetime(2027, 1, 4, 15, 0), timezone=ZONE))
    for i, text in enumerate(
            ["homework due Friday", "quiz tomorrow",
             "assignment posted"]):
        capture = Capture(
            user_id=mock_user.id, kind="note", text_content=text,
            captured_at=datetime(2027, 1, 4, 15, 0)
            + timedelta(days=i % 2, hours=i),
            timezone=ZONE)
        session.add(capture)
        await session.flush()
        await SchoolCaptureObserver().note_context(session, capture, text)
    row = _suggested(mock_user, "Submit overtime claim form 4")
    session.add(row)
    await session.commit()

    listed = await list_ratification_proposals(session, mock_user)
    kinds = [p["kind"] for p in listed["proposals"]]
    assert "roster" in kinds and "school_activation" in kinds, kinds
    assert kinds.index("school_activation") < kinds.index("roster")

    result = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id],
        daily_cap=5, weekly_cap=10)
    assert result["errors"] == 0 and result["materialized"] == 1, result
    # Push ratified nothing: proposals still pending, row suggested.
    listed = await list_ratification_proposals(session, mock_user)
    kinds = [p["kind"] for p in listed["proposals"]]
    assert "roster" in kinds and "school_activation" in kinds, kinds
    assert (await school_status(session, mock_user.id))["state"] == \
        "proposed"
    await session.refresh(row)
    assert row.status == "suggested"

    roster = next(p for p in listed["proposals"] if p["kind"] == "roster")
    decided = await decide_ratification(
        session, mock_user, kind="roster",
        proposal_id=roster["proposal_id"], decision="right",
        value={"row_label": "Robin Ashford"})
    assert decided["applied"] is True
    school = next(
        p for p in listed["proposals"] if p["kind"] == "school_activation")
    decided = await decide_ratification(
        session, mock_user, kind="school_activation",
        proposal_id=school["proposal_id"], decision="right")
    assert decided["applied"] is True
    await session.refresh(row)
    assert row.status == "suggested"  # ratification promotes nothing else
    entries = await pending_escalations(session, mock_user.id, now=NOW)
    assert [e["title"] for e in entries] == [
        "Submit overtime claim form 4"]


# ------------------------------------------------------------- CZ x CP

class _FakeStakesClient:
    remote = True
    provider = "fake-remote"
    model = "fake"

    def __init__(self):
        self.prompts = []

    async def complete(self, prompt):
        from app.services.stakes_gate import ModelResponse

        self.prompts.append(prompt)
        return ModelResponse("[]", self.provider, self.model)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cz_cp_hypothetical_and_sensitive_no_mint_push_egress(
        session, mock_user):
    await _profile(session, mock_user)
    for text in ("If Maya owes me $50 for the deposit, that would help.",
                 "Maybe Maya owes me $50.",
                 "Maya owes me $50 if she can pay."):
        assert extract_shape_proposals(text) == [], text

    session.add_all([
        _suggested(mock_user, "Pay union dues invoice 4"),
        _suggested(mock_user, "Visa renewal appointment paperwork"),
        _suggested(mock_user, "Submit field report bundle 9",
                   modality="possible"),
    ])
    await session.commit()

    # DL: sensitive rows surface hedged to the owner, labelled
    # owner-only; the push rung is count-only (no title/category).
    entries = await pending_escalations(session, mock_user.id, now=NOW)
    assert {e["title"] for e in entries} == {
        "Pay union dues invoice 4",
        "Visa renewal appointment paperwork"}
    assert all(e["owner_only"] and not e["broadcast_safe"]
               for e in entries)
    result = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id],
        daily_cap=5, weekly_cap=10)
    assert result["materialized"] == 1, result
    notices = await _notifications(session, mock_user)
    assert len(notices) == 1, notices
    blob = f"{notices[0].title} {notices[0].body} {notices[0].payload}"
    assert "union" not in blob.casefold(), blob
    assert "visa" not in blob.casefold(), blob
    assert "private deadline" in blob, blob

    client = _FakeStakesClient()
    await classify_stakes_candidates([
        StakesCandidate(id="1", title="Pay union dues invoice 4",
                        due_date=DUE.isoformat(), status="suggested"),
        StakesCandidate(id="2", title="Visa renewal appointment paperwork",
                        due_date=DUE.isoformat(), status="suggested"),
        StakesCandidate(id="3", title="Submit payroll summary",
                        due_date=DUE.isoformat(), status="suggested"),
    ], client)
    sent = "\n".join(client.prompts).casefold()
    assert "union dues" not in sent and "visa renewal" not in sent
    assert "payroll summary" in sent  # control still classifies


# ---------------------------------------------------------- quarantine

@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_twin_suppresses_plain_twin_brief_push_promote(
        session, mock_user):
    """Legacy plain + held pair: naming the plain copy would leak
    the quarantined obligation. Neither briefs/pushes by name
    (DE/DF: the held copy may surface as a count-only push, which
    leaks no title); the held copy is never promoted by its
    twin's presence."""
    await _profile(session, mock_user)
    held = _suggested(
        mock_user, "Robin Ashford: Renew dental hygienist licence",
        attribution_pending=True, quarantined=True,
        source_capture_id=str(uuid.uuid4()))
    plain = _suggested(mock_user, "Renew dental hygienist licence")
    session.add_all([held, plain])
    await session.flush()
    card = ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=plain.id,
        title="Review discovered work: Renew dental hygienist licence",
        payload={"commitment_id": str(plain.id),
                 "due_date": DUE.isoformat()},
        consequential=True, confidence=0.95)
    session.add(card)
    await session.commit()

    assert await pending_escalations(session, mock_user.id, now=NOW) == []
    titles = await _brief_titles(session, mock_user)
    assert not any("licence" in t for t in titles), titles
    result = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id],
        daily_cap=5, weekly_cap=10)
    # DF: the scheduler now sweeps a held-only owner, so the DE
    # count-only rung materializes -- count only, no leaked title.
    assert result["materialized"] == 1, result
    notices = await _notifications(session, mock_user)
    assert len(notices) == 1, notices
    assert "1 held item due tomorrow" in (notices[0].title or "")
    blob = f"{notices[0].title} {notices[0].body} {notices[0].payload}"
    assert "licence" not in blob and "Robin" not in blob, blob
    await session.refresh(held)
    assert held.status == "suggested"
    assert (held.data or {}).get("attribution_pending") is True
    await session.refresh(card)
    assert card.status == "pending"


# ------------------------------------------------------------ ask caps

@pytest.mark.asyncio
@pytest.mark.integration
async def test_ask_caps_hold_under_digest_deferral_while_brief_push_fire(
        session, mock_user):
    """BW steady budget exhausted: deferred card + suggested twins
    brief/push hedged once, ledger stays at 3 cards (<=4/30 shape)."""
    await _profile(session, mock_user)
    mock_user.created_at = NOW - timedelta(days=270)
    session.add(mock_user)
    await session.commit()
    for day in (0, 10, 20):
        at = NOW + timedelta(days=day)
        item = ReviewItem(
            user_id=mock_user.id, kind="source_obligation",
            source_type="memory_claim", source_id=uuid.uuid4(),
            title=f"Digest filler {day}",
            payload={"due_date": (at + timedelta(days=4)).date().isoformat()},
            consequential=True, confidence=0.9)
        session.add(item)
        await session.flush()
        entry, reason = await charge_review_item_ask(session, item, now=at)
        assert entry is not None, reason
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=item.id, verdict="ratified",
            now=at + timedelta(hours=1))
    await session.commit()
    at = NOW + timedelta(days=30)
    due = (at + timedelta(days=1)).date()

    session.add_all([
        _suggested(mock_user, "Chemistry titration lab report", due=due),
        _suggested(mock_user, "Submit Chemistry titration lab report",
                   due=due),
    ])
    card = ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=uuid.uuid4(),
        title="Review discovered work: Chemistry titration lab report",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.95)
    session.add(card)
    await session.flush()
    entry, reason = await charge_review_item_ask(session, card, now=at)
    assert entry is None and reason == "commitment_monthly_cap"
    await session.commit()

    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert ask_load_summary(ledger)["cards"] == 3
    assert ask_load_summary(ledger)["cards"] <= 4

    entries = await pending_escalations(session, mock_user.id, now=at)
    assert sum("titration" in e["title"] for e in entries) == 1, entries
    titles = await _brief_titles(session, mock_user, now=at)
    assert sum("titration" in t for t in titles) == 1, titles
    result = await sweep_inbox_escalations(session, mock_user.id, now=at)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert (digest.title or "").count("titration") == 1
    await session.refresh(card)
    assert card.status == "pending"  # deferral never ratifies
