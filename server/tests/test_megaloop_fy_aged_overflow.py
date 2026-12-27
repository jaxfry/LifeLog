"""FY aged anonymous overflow + A7 p2 + A1 late decay (panel c35).

1. Overflow attribution: p1 "+1 more overdue" counted every brief
   d15-91, anonymous/unattributable in evidence for four
   candidates. Trace: p1's only commitment is the triage-accepted
   "Bring your notes to the Saturday robotics build session" card;
   ancient-overdue admission counted it with no ref anywhere in
   the brief payload. Every counted row now carries
   overflow_items {ref, bucket, due, status} (openable/dismissible
   by id, never a spoken stale title); held/sensitive counts are
   labelled count-only privacy-wall markers.
2. A7 p2 never structured: sparse clip-only life merges to 5
   units, so every facet phrase tripped detect_projects' >60%
   glue guard; detectors proposed only people. Glue now needs a
   real denominator and proper-named recurring phrases are
   identity evidence.
3. A1 p1 late decay: model-minted ratified chess carried no
   cadence (flat 45d) and reference lagged latest evidence, so a
   weekly routine stayed ratified to d60, dormant d75, withdrawn
   d90. Cadence derives from mention days; was-ratified dormant
   rows are never withdrawn by screens/sweeps.
"""

from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.inference import InferredStructure
from app.services.brief_quality import (
    OVERFLOW_ITEMS_CAP,
    admit_obligations_attributed,
    render_compact,
    trim_brief,
)
from app.services.inference import run_inference

DAY0 = datetime(2027, 1, 4, 13, 0)
TODAY = date(2027, 1, 19)  # aged brief day 15


def day(n):
    return DAY0 + timedelta(days=n)


def _entry(i, due, title=None, status="planned"):
    return {
        "id": f"commitment-{i}",
        "title": title or f"Obligation {i}",
        "status": status,
        "due_date": due,
        "bucket": "overdue" if due < TODAY.isoformat() else "later",
        "source_ref": f"capture-{i}",
    }


@pytest.mark.unit
def test_ancient_overflow_is_attributed_to_source_row():
    # Aged p1 shape: sole accepted commitment, ancient overdue.
    robotics = _entry(
        1, "2027-01-09",
        title="Bring your notes to the Saturday robotics build "
              "session at Westbrook")
    shown, overflow, items = admit_obligations_attributed(
        [robotics], TODAY, ancient_cap=0)
    assert shown == []
    assert overflow == {"overdue": 1}
    assert items == [{
        "bucket": "overdue", "ref": "commitment-1",
        "due": "2027-01-09",
    }]
    # Attribution without stale naming: no title rides the count.
    assert "robotics" not in str(items).casefold()


@pytest.mark.unit
def test_compact_brief_carries_attribution_and_held_marker():
    brief = render_compact(
        moment="wake", due=[], needs_review=[],
        unreadable_captures=0, pending_inbox_count=7, max_chars=900,
        overflow={"overdue": 1, "unaccepted_due": 2},
        overflow_items=[{
            "bucket": "overdue", "ref": "commitment-1",
            "due": "2027-01-09"}],
        today=TODAY, adaptive=True,
        held_due={"count": 2, "window": "due_soon",
                  "message": "2 held items due soon"},
        unaccepted_due=[], unaccepted_due_count=0)
    assert brief["overflow"]["overdue"] == 1
    assert brief["overflow_line"].startswith("+1 more overdue")
    items = brief["overflow_items"]
    assert {"bucket": "overdue", "ref": "commitment-1",
            "due": "2027-01-09"} in items
    # Held count is labelled count-only, never anonymous, no ref.
    held = [i for i in items if i.get("count_only")]
    assert held == [{
        "bucket": "unaccepted_due", "count_only": 2,
        "reason": "held_wall"}]
    assert brief["budget"]["bytes"] <= 900


@pytest.mark.unit
def test_overflow_items_cap_is_labelled_not_silent():
    entries = [_entry(i, "2027-01-01") for i in range(30)]
    _shown, overflow, items = admit_obligations_attributed(
        entries, TODAY, ancient_cap=0)
    assert overflow == {"overdue": 30}
    listed = [i for i in items if "ref" in i]
    unlisted = [i for i in items if "unlisted" in i]
    assert len(listed) == OVERFLOW_ITEMS_CAP
    assert unlisted == [{
        "bucket": "overdue", "unlisted": 30 - OVERFLOW_ITEMS_CAP,
        "reason": "cap"}]


@pytest.mark.unit
def test_trim_counted_line_stays_attributed():
    brief = {
        "moment": "morning", "mode": "full", "language": "en",
        "open_commitments": [
            {**_entry(i, "2027-02-01", title=f"Far obligation {i} "
                     + "x" * 120), "bucket": "later"}
            for i in range(6)],
        "needs_review": [], "unaccepted_due": [],
        "pending_inbox_count": 0, "overflow": {}, "highlights": ["hi"],
        "summary": {}, "counts": {},
    }
    trimmed = trim_brief(brief, 900, today=TODAY)
    assert trimmed is not None
    counted = sum(trimmed["overflow"].values())
    items = trimmed["overflow_items"]
    assert counted == len([i for i in items if "ref" in i])
    assert all(i["ref"].startswith("commitment-") for i in items)


def _clip(session, owner, d, title, text):
    capture = Capture(
        user_id=owner, kind="note", status="ready", captured_at=day(d),
        intent=title, text_content=text,
        context_hints={"source_app": "Mail"})
    session.add(capture)
    return capture


def _p2_clips(session, owner, days):
    for d in days:
        date_s = (datetime(2027, 1, 4) + timedelta(days=d)) \
            .date().isoformat()
        _clip(session, owner, d, f"Elmwood Clinic update {date_s}",
              "From: Paula Desai <paula@example.org>\n"
              "Subject: Elmwood Clinic update\n\n"
              f"Confirming your shift at Elmwood Clinic on {date_s}. "
              "You work the counter at Elmwood Clinic and report to "
              "Paula Desai. See you there. - Paula Desai")
        _clip(session, owner, d, f"Pottery Class update {date_s}",
              "From: Jonas Weber <jonas@example.org>\n"
              "Subject: Pottery Class update\n\n"
              f"Reminder: our weekly pottery class meets this week "
              f"({date_s}) at Kiln House. Jonas Weber is bringing "
              "the clay. You attend pottery class every week. "
              "- Jonas Weber")
        _clip(session, owner, d, f"St Mary Hospital update {date_s}",
              "From: Fatima Noor <fatima@example.org>\n"
              "Subject: St Mary Hospital update\n\n"
              f"Your night shift at St Mary Hospital on {date_s}. "
              "Fatima Noor is on the same rotation at St Mary "
              "Hospital with you. - Fatima Noor")
        _clip(session, owner, d, f"Birdwatching League update {date_s}",
              "From: Greta Lind <greta@example.org>\n"
              "Subject: Birdwatching League update\n\n"
              f"The birdwatching league society met on {date_s}. "
              "Greta Lind says you joined the birdwatching league "
              "society this term and attend its meetings. "
              "- Greta Lind")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a7_p2_live_anchor_structures_from_sparse_clips(
        session, mock_user):
    # Aged p2 shape, deterministic detectors only (no model): the
    # live anchor must at least structure as a proposal the owner
    # can ratify -- it was absent for four candidates.
    _p2_clips(session, mock_user.id, (0, 2, 4, 7, 10))
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=day(14), labeller=False)
    await session.commit()
    rows = list((await session.execute(
        select(InferredStructure))).scalars())
    labels = {r.label.casefold(): r for r in rows}
    live = [r for label, r in labels.items()
            if "st mary hospital" in label]
    assert live, f"live anchor never structured: {sorted(labels)}"
    assert live[0].state in {"proposed", "candidate"}
    # Neighbour facets structure too; people still form.
    assert any("elmwood clinic" in label for label in labels)
    assert any("pottery" in label for label in labels)
    assert any(r.kind == "person" for r in rows)


def _ratified(owner, label, **kw):
    return InferredStructure(
        owner_user_id=owner, kind="project", label=label,
        derivation_key=f"model:{label.casefold()}",
        detector="model_layer", detector_version=1, state="ratified",
        label_source="user", existence_confidence=0.9,
        last_evidence_at=day(10),
        pattern={"was_ratified": True,
                 "ratified_at": day(11).isoformat()},
        created_at=day(11), updated_at=day(11), **kw)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a1_weekly_routine_decays_on_derived_cadence(
        session, mock_user):
    chess = _ratified(mock_user.id, "Chess Club")
    session.add(chess)
    for d in (0, 2, 4, 7, 10):
        date_s = (datetime(2027, 1, 4) + timedelta(days=d)) \
            .date().isoformat()
        _clip(session, mock_user.id, d, f"Chess Club update {date_s}",
              "From: Felix Tran <felix@example.org>\n"
              "Subject: Chess Club update\n\n"
              f"Reminder: our weekly chess club meets this week "
              f"({date_s}) at Alder Hall. Felix Tran is bringing "
              "the boards. You attend chess club every week. "
              "- Felix Tran")
    await session.commit()
    # Checkpoint d45: silent since d10. Cadence-relative threshold
    # (derived, ~2.5d gaps -> 14d floor) decays it well before the
    # preregistered d60 bound; flat 45d kept it ratified to d60+.
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=day(45), labeller=False)
    await session.commit()
    await session.refresh(chess)
    assert chess.state == "dormant"
    # Cadence present (detector touch post-glue-fix, or derived
    # from mention days for labels detectors never phrase-match).
    assert chess.pattern.get("cadence_days")
    assert (chess.pattern or {}).get("was_ratified") is True
    # Silence to d90: still dormant, never withdrawn/unratified.
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=day(90), labeller=False)
    await session.commit()
    await session.refresh(chess)
    assert chess.state == "dormant"
    assert (chess.pattern or {}).get("was_ratified") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_was_ratified_dormant_survives_sensitive_sweep(
        session, mock_user):
    # A ratified structure with a sensitive-sounding label, gone
    # dormant: screens must not withdraw/relabel the user verdict.
    row = _ratified(mock_user.id, "Therapy Group")
    row.state = "dormant"
    row.pattern = {**row.pattern, "dormant_since": day(10).isoformat()}
    session.add(row)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=day(90), labeller=False)
    await session.commit()
    await session.refresh(row)
    assert row.state == "dormant"
    assert row.label == "Therapy Group"
