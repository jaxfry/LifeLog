"""PR1 canonical proposals: one identity per facet, ledger, abstain."""
import pytest

from app.services.canonical_proposals import (
    canonicalize_structures,
    core_label,
    identity_key,
)
from app.services.model_layer import (
    EvidenceItem,
    build_evidence_packet,
    build_prompt,
    validate_proposals,
)

pytestmark = pytest.mark.unit


def _s(kind, label, confidence="likely", refs=("e0001", "e0002")):
    return {"kind": kind, "label": label, "status": "current",
            "confidence": confidence, "evidence": list(refs),
            "note": "x"}


def test_core_label_strips_detector_suffixes():
    assert core_label(
        "Acme Client · Mon/Tue 19:44-23:45 · Place 6811 · Figma"
    ) == "Acme Client"
    assert core_label("Coding Club routine") == "Coding Club"
    assert core_label("Robot Arm Main") == "Robot Arm Main"


def test_cross_kind_identity_folds_to_one_proposal():
    kept, demoted = canonicalize_structures([
        _s("routine", "Acme Client · Mon/Tue 19:44-23:45 · Place 6811"),
        _s("project", "Acme Client"),
        _s("place", "Maker Coworking Space"),
        _s("role", "Maker Coworking Space"),
    ])
    labels = {(k["kind"], k["label"]) for k in kept}
    assert ("project", "Acme Client") in labels
    assert len(kept) == 2
    assert {d["reason"] for d in demoted} == {
        "duplicate_identity_folded"}


def test_people_never_fold_into_facet_or_namesake():
    assert identity_key("people", "Maya Dev") != identity_key(
        "project", "Maya Dev")
    kept, _ = canonicalize_structures([
        _s("people", "Maya Dev"), _s("people", "Maya Okafor"),
        _s("project", "Maya Dev"),
    ])
    assert len(kept) == 3


def test_texture_and_abstention_never_card():
    kept, demoted = canonicalize_structures([
        _s("place", "Place 39EB"),
        _s("people", "Lurker42"),
        _s("project", "Thin Guess", confidence="guessing"),
        _s("project", "Thin Possible", confidence="possible",
           refs=("e0001",)),
        _s("project", "Supported Possible", confidence="possible"),
    ])
    assert [k["label"] for k in kept] == ["Supported Possible"]
    reasons = {d["label"]: d["reason"] for d in demoted}
    assert reasons["Place 39EB"] == "texture_shape"
    assert reasons["Lurker42"] == "texture_shape"
    assert reasons["Thin Guess"] == "abstain_guessing"
    assert reasons["Thin Possible"] == "abstain_possible_thin"


def test_correction_ledger_sticks_and_silence_binds_nothing():
    kept, demoted = canonicalize_structures(
        [_s("routine", "Coding Club"),
         _s("project", "Physics Lab"),
         _s("project", "Robot Arm Main")],
        corrections=[
            {"kind": "project", "label": "Coding Club",
             "verdict": "accepted"},
            {"kind": "project", "label": "Physics Lab",
             "verdict": "rejected"},
            {"kind": "project", "label": "Robot Arm Main",
             "verdict": "dismissed"},
        ])
    by_label = {k["label"]: k for k in kept}
    # Accepted label/kind sticks over re-derivation's routine kind.
    assert by_label["Coding Club"]["kind"] == "project"
    # Rejected never re-proposes; dismissed (silence) still can.
    assert "Physics Lab" not in by_label
    assert "Robot Arm Main" in by_label
    assert any(d["reason"] == "correction_rejected" for d in demoted)


def test_validate_proposals_folds_cross_kind_duplicates():
    items = [EvidenceItem(
        f"src-{i}", "Acme Client work session Coding Club meeting",
        source_kind="calendar", subject_kind="self",
        occurred_at=f"2027-01-0{i}T10:00") for i in range(1, 4)]
    packet = build_evidence_packet(items, candidates=[])
    data = {"structures": [
        _s("project", "Acme Client", refs=("e0001", "e0002")),
        _s("routine", "Acme Client · Mon/Tue 19:44-23:45",
           refs=("e0002", "e0003")),
        _s("project", "Coding Club", refs=("e0001", "e0003")),
    ], "asks": [], "abstentions": []}
    result = validate_proposals(data, packet)
    assert [(p.kind, p.label) for p in result.accepted] == [
        ("project", "Acme Client"), ("project", "Coding Club")]
    assert any(d["reason"] == "duplicate_identity_folded"
               for d in result.demoted)


def test_prompt_carries_canonical_and_ledger_rules():
    packet = build_evidence_packet([], candidates=[])
    prompt = build_prompt(packet)
    assert "ONE canonical entry per facet" in prompt
    assert "correction ledger" in prompt
    assert "silence" in prompt
