"""Integration-39 cross-walls: PR1 canonical proposals x GG brief.

Lane tests pin each lane alone; these pin the seams:
- PR1 x GG promotion: digest batching runs before dedupe in
  plan_asks, so a same-identity twin inside a digest group must
  not be promoted into a second front card (the duplicate
  surface PR1 folds at proposal time); a distinct due-soon
  member still promotes (GG intact).
- PR1 x GG brief admission: canonical fold shrinks proposal
  surfaces while due-today/tomorrow brief/provisional naming is
  cap-exempt -- neither drop compounds the other.
- Held-pile wall x re-derivation: attribution-weak (held pile)
  and sensitive evidence never enter the packet the canonical
  prompt re-derives from; own evidence does.
- Silence never ratifies: dismissed correction binds nothing in
  canonicalize, rejected never returns, accepted sticks --
  beside GG promotion (presentation never ratifies either).
Synthetic only.
"""

import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.ask_quality import plan_asks
from app.services.brief_quality import (
    admit_obligations,
    select_unaccepted_shown,
)
from app.services.canonical_proposals import canonicalize_structures
from app.services.model_layer import (
    EvidenceItem,
    build_evidence_packet,
    build_prompt,
    validate_proposals,
)

pytestmark = pytest.mark.unit
TODAY = date(2027, 1, 14)


def _digest_item(title, due, created):
    return SimpleNamespace(
        id=uuid.uuid4(), kind="source_obligation", title=title,
        payload={"due_date": due, "ask_ledger": {
            "digest": True, "digest_batch_id": "batch-39"}},
        confidence=0.8, consequential=True, priority="normal",
        created_at=created, expires_at=None,
        source_type="memory_claim", source_id=None)


def test_gg_promotion_never_resurrects_canonical_twin():
    now = datetime(2027, 1, 15, 12, 0)
    rep = _digest_item(
        "Track this obligation? Submit overtime claim form 2",
        "2027-01-16", datetime(2027, 1, 10, 12, 0))
    twin = _digest_item(
        "Track this obligation? Submit overtime claim form 2",
        "2027-01-16", datetime(2027, 1, 10, 13, 0))
    distinct = _digest_item(
        "Track this obligation? Pay daycare invoice 2",
        "2027-01-17", datetime(2027, 1, 10, 14, 0))
    plan = plan_asks([rep, twin, distinct], now=now)
    promoted = [c for c in plan.cards if c.reason == "promoted_due"]
    # Distinct due-soon member promotes; the twin stays grouped
    # with its representative -- one front card per identity.
    assert [c.representative.title for c in promoted] == [
        distinct.title]
    front_titles = [c.representative.title for c in plan.cards]
    assert front_titles.count(rep.title) == 1
    assert plan.accounting()["accounted_rows"] == 3


def test_canonical_fold_and_brief_admission_compose():
    items = [EvidenceItem(
        f"src-{i}", "Acme Client work session Coding Club meeting",
        source_kind="calendar", subject_kind="self",
        occurred_at=f"2027-01-0{i}T10:00") for i in range(1, 4)]
    packet = build_evidence_packet(items, candidates=[])
    result = validate_proposals({"structures": [
        {"kind": "project", "label": "Acme Client",
         "status": "current", "confidence": "likely",
         "evidence": ["e0001", "e0002"], "note": "x"},
        {"kind": "routine",
         "label": "Acme Client · Mon/Tue 19:44-23:45",
         "status": "current", "confidence": "likely",
         "evidence": ["e0002", "e0003"], "note": "x"},
    ], "asks": [], "abstentions": []}, packet)
    assert [(p.kind, p.label) for p in result.accepted] == [
        ("project", "Acme Client")]
    # Brief side: 13 due-tomorrow lines all name (GG exemption),
    # 7 due-soon provisionals all name, ancient never does.
    entries = [{"id": uuid.uuid4().hex,
                "title": f"Due tomorrow task {i}",
                "due_date": (TODAY + timedelta(days=1)).isoformat(),
                "status": "planned"} for i in range(13)]
    shown, overflow = admit_obligations(entries, TODAY)
    assert len(shown) == 13
    assert not overflow.get("due_tomorrow")
    provisional = [{"title": f"Provisional {i}",
                    "days_until_due": i % 2} for i in range(7)]
    provisional.append({"title": "Ancient", "days_until_due": -9})
    titles = [e["title"] for e in select_unaccepted_shown(provisional)]
    assert len(titles) == 7 and "Ancient" not in titles


def test_held_and_sensitive_evidence_never_enters_packet():
    items = [
        EvidenceItem("own-1", "Coding Club robot arm build session",
                     source_kind="calendar", subject_kind="self",
                     occurred_at="2027-01-10T10:00"),
        EvidenceItem("held-1", "Harborview Dental Studio shift",
                     source_kind="capture", subject_kind="self",
                     occurred_at="2027-01-10T11:00",
                     attribution_weak=True),
        EvidenceItem("sens-1", "Prepare union bargaining notes",
                     source_kind="capture", subject_kind="self",
                     occurred_at="2027-01-10T12:00",
                     sensitive_category="politics_union"),
    ]
    packet = build_evidence_packet(items, candidates=[])
    prompt = build_prompt(packet)
    assert "Coding Club" in prompt
    assert "Harborview" not in prompt
    assert "union bargaining" not in prompt.casefold()


def test_silence_binds_nothing_rejected_sticks():
    def s(kind, label):
        return {"kind": kind, "label": label, "status": "current",
                "confidence": "likely",
                "evidence": ["e0001", "e0002"], "note": "x"}

    kept, demoted = canonicalize_structures(
        [s("project", "Robot Arm Main"),
         s("project", "Physics Lab"),
         s("routine", "Coding Club")],
        corrections=[
            {"kind": "project", "label": "Robot Arm Main",
             "verdict": "dismissed"},
            {"kind": "project", "label": "Physics Lab",
             "verdict": "rejected"},
            {"kind": "project", "label": "Coding Club",
             "verdict": "accepted"},
        ])
    by_label = {k["label"]: k for k in kept}
    assert "Robot Arm Main" in by_label  # silence ratifies/rejects not
    assert "Physics Lab" not in by_label
    assert by_label["Coding Club"]["kind"] == "project"
    assert any(d["reason"] == "correction_rejected" for d in demoted)
