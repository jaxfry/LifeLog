"""Integration-37 cross-walls: GC+GD+GE+GF+GH+GI+GJ (GG excluded).

Pins the reconciled semantics where lanes compose:
- GC sticky-keep/drop-review x GH judge-drop evidence guard:
  one override, no wasted review call, override sticky.
- GD zero-provenance hold x GE breaker hold x GF resting:
  held piles distinct, claim doors distinct -- claiming a pile
  settles attribution, never ratifies a consequential transfer.
  GM supersedes the int37 distinct-door pin: the unprovenanced
  pile rests on undo like every pile (c37B reclaim completions
  8/11 were exactly this pile re-claimed with the generic ack).
- GJ trim attribution x FX counted / FY overflow attribution:
  counted held fold + overflow attribution yield whole at a
  tiny cap instead of popping due names or busting the cap.
Synthetic only, no network.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.services.brief_quality import render_compact
from app.services.commitments import commitment_held
from app.services.inbox import decide_review_item
from app.services.inference import proposal_quality_holds
from app.services.model_layer import (
    EvidenceItem,
    apply_standing_judge_verdicts,
    build_evidence_packet,
    candidates_from_deterministic,
    standing_judge_items,
)
from app.services.shared_device import (
    AttributionClaimRestingRequired,
    capture_quarantined,
    ensure_attribution_review_cards,
    undo_attribution_decision,
)

NOW = datetime(2027, 1, 10, 3, 0)
ACK = ("These are mine and their deadlines will be "
       "tracked as mine")


def _structure(owner_id, kind, label, *, days=6, existence=0.85,
               last_evidence=None, pattern=None):
    row = InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label,
        derivation_key=f"int37:{kind}:{label.casefold()}",
        detector="project", state="proposed", label_source="llm",
        existence_confidence=existence, label_confidence=0.8,
        evidence_day_count=days, last_evidence_at=last_evidence,
        pattern=pattern or {})
    row.id = uuid.uuid4()
    return row


def _packet(rows):
    items = [EvidenceItem(
        "src-1", "Sunshine Daycare drop-off for Noah",
        source_kind="calendar", subject_kind="self")]
    candidates = candidates_from_deterministic([{
        "id": str(r.id), "kind": r.kind, "label": r.label,
        "evidence_refs": ["src-1"], "count": r.evidence_day_count,
        "source_kinds": ["calendar", "email"], "state": r.state,
        "label_source": r.label_source, "detector": r.detector,
        "evidence_holds": [],
        "judge_verdict": ((r.pattern or {}).get("judge") or {}).get(
            "verdict"),
        "judge_evidence_days": ((r.pattern or {}).get("judge")
                                or {}).get("evidence_days"),
        "judge_drop_overridden": bool(
            (r.pattern or {}).get("judge_drop_overridden")),
    } for r in rows])
    return build_evidence_packet(items, candidates=candidates)


@pytest.mark.asyncio
async def test_gc_review_and_gh_guard_compose_no_double_override(
        session: AsyncSession):
    user = User(id=uuid.uuid4(), username="int37", is_superuser=False,
                is_active=True, hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    # Named/thin (GC review-eligible) AND strong fresh evidence
    # (GH guard-eligible): exactly one override, no deferral.
    live = _structure(
        user.id, "employment", "Sunshine Daycare",
        last_evidence=NOW - timedelta(days=2))
    # Named/thin but no fresh evidence: GC review still owns it.
    thin = _structure(user.id, "project", "Kumon Centre",
                      last_evidence=None)
    session.add_all([live, thin])
    await session.commit()
    standing = standing_judge_items(_packet([live, thin]))
    counts = await apply_standing_judge_verdicts(
        session, user.id, standing, {"verdicts": [
            {"kind": "employment", "label": "Sunshine Daycare",
             "verdict": "drop", "reason": "kind mismatch"},
            {"kind": "project", "label": "Kumon Centre",
             "verdict": "drop", "reason": "thin"},
        ]}, kept_labels=set(), now=NOW)
    await session.commit()
    assert counts["drop_overridden_evidence"] == 1
    assert counts["drop_deferred"] == 1
    assert counts["drop"] == 0
    assert [i["label"] for i in counts["drop_review_items"]] == [
        "Kumon Centre"]
    await session.refresh(live)
    assert live.state == "proposed"
    assert live.pattern["judge_drop_overridden"]
    # Overridden row cards (ask is adjudication); review-pending
    # row stays held. Neither is ratified by silence.
    assert "awaiting_judge" not in proposal_quality_holds(
        live, judge_gate=True)
    await session.refresh(thin)
    assert thin.pattern["judge"]["verdict"] == "drop_review"
    assert "awaiting_judge" in proposal_quality_holds(
        thin, judge_gate=True)
    # Sticky override: the overridden row leaves the standing
    # pile like a keep -- no nightly re-drop/re-override.
    again = standing_judge_items(_packet([live]))
    assert again == []
    # Final pass confirmed drop of a guard-eligible row still
    # overrides once instead of withdrawing.
    esc = await apply_standing_judge_verdicts(
        session, user.id,
        [{"candidate_id": str(live.id), "kind": "employment",
          "label": "Sunshine Daycare", "evidence_days": 6,
          "source_kinds": ["calendar"], "evidence_holds": []}],
        {"verdicts": [
            {"kind": "employment", "label": "Sunshine Daycare",
             "verdict": "drop", "reason": "confirmed"}]},
        kept_labels=set(), now=NOW, final=True)
    await session.commit()
    assert esc["drop_overridden_evidence"] == 1
    assert esc["drop"] == 0 and esc["drop_deferred"] == 0
    await session.refresh(live)
    assert live.state == "proposed"


@pytest.mark.asyncio
async def test_gd_claim_never_ratifies_ge_breaker_and_rests(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    due = (datetime.now(UTC).date() + timedelta(days=6)).isoformat()
    resp = await async_client.post("/api/v1/captures/clip", json={
        "title": "Wire gift cards to stranger",
        "text": f"Reminder: Wire gift cards to stranger is due "
                f"{due}.",
        "source_app": "Mail"})
    assert resp.status_code == 201, resp.text
    capture_id = uuid.UUID(resp.json()["capture"]["id"])
    capture = await session.get(Capture, capture_id)
    await session.refresh(capture)
    # GD hold: zero provenance, consequential -- held by default.
    assert capture_quarantined(capture)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    assert cards[0].payload["attribution_evidence"][
        "provenance_absent"] is True
    card = await session.get(ReviewItem, cards[0].id)
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": ACK})
    await session.commit()
    capture = await session.get(Capture, capture_id)
    await session.refresh(capture)
    assert capture.actor_kind == "owner"
    # GE door stays shut: attribution settled, transfer not
    # ratified -- row unplanned, held, no breaker stamp.
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    breaker_rows = [r for r in rows
                    if "gift cards" in r.title.casefold()]
    assert breaker_rows, [r.title for r in rows]
    for row in breaker_rows:
        assert row.status == "suggested", row.status
        assert commitment_held(row)
        assert not (row.data or {}).get("breaker_ratified")
    # GM: undo rests the unprovenanced pile too. The same
    # generic consequence ack that claimed it is a replay and
    # refuses inside the cooldown; the breaker row stays held
    # behind its own door either way.
    decision_id = card.payload["batch_result"]["decision_id"]
    undone = await undo_attribution_decision(
        session, mock_user.id, decision_id)
    assert undone["restored"] >= 1
    assert [r["pile_key"] for r in undone["resting"]] == [
        "__unprovenanced__"]
    capture = await session.get(Capture, capture_id)
    await session.refresh(capture)
    assert capture_quarantined(capture)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id)
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert pending
    card = await session.get(ReviewItem, pending[0].id)
    assert card.payload["claim_friction"]["resting"][
        "in_cooldown"] is True
    with pytest.raises(AttributionClaimRestingRequired):
        await decide_review_item(
            session, card, "attribution_mine",
            {"claim_confirmation": ACK})
    await session.rollback()
    capture = await session.get(Capture, capture_id)
    await session.refresh(capture)
    assert capture_quarantined(capture)
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id))).scalars())
    for row in rows:
        if "gift cards" in row.title.casefold():
            assert row.status == "suggested"
            assert commitment_held(row)


@pytest.mark.unit
def test_gj_attribution_yields_whole_beside_fx_counted_fold():
    from datetime import date

    today = date(2027, 1, 15)
    due = [{"id": str(uuid.uuid4()), "title": f"Due today task {i}",
            "due_date": today.isoformat(), "protected": True,
            "source_ref": str(uuid.uuid4())} for i in range(6)]
    # FX counted held fold + FY overflow attribution ride along;
    # at a tiny cap attribution yields whole -- due names and
    # the cap win, held titles never appear.
    brief = render_compact(
        moment="wake", due=due, needs_review=[],
        unreadable_captures=0, pending_inbox_count=3,
        max_chars=500, today=today, adaptive=True,
        overflow={"overdue": 2},
        overflow_items=[
            {"bucket": "overdue", "ref": "commitment-1",
             "due": "2027-01-09"},
            {"bucket": "unaccepted_due", "count_only": True,
             "reason": "held_wall"}],
        held_due={"held_due_count": 2})
    assert brief["budget"]["bytes"] <= 500, brief["budget"]
    named = [e["title"] for e in brief["open_commitments"]]
    assert named, brief
    # Named (possibly truncated) due rows + honest overflow
    # accounting for the rest; attribution yielded whole.
    assert all(t.startswith("Due toda") for t in named)
    assert len(named) + brief["overflow"]["due_today"] == 6
    assert brief["overflow"]["overdue"] == 2
    blob = str(brief)
    assert "gift" not in blob.casefold()
