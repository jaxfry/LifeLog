"""GI: expanded recall probes >=20/cell, knowability, buckets.

Pure-python: python3 -m pytest harness2/tests/test_recall_probes_gi.py
(from megaloop/sim/, shared harness synced) -- in-tree fallback
loads recall_probes by path and skips persona counts if the
shared world/personas modules are absent.
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    from harness2 import recall_probes as rp
except ImportError:  # in-tree partial harness
    _spec = importlib.util.spec_from_file_location(
        "recall_probes",
        Path(__file__).resolve().parents[1] / "recall_probes.py")
    rp = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(rp)


def _gt():
    return {
        "obligations": [
            {"id": f"ob-{i}", "title": f"Task {i}", "announce_day": i,
             "due_day": i + 5, "due_date": f"2027-01-{10 + i:02d}",
             "status": "open", "cancelled_day": None}
            for i in range(8)] + [
            {"id": "ob-x", "title": "Cancelled thing", "announce_day": 6,
             "due_day": 11, "due_date": "2027-01-15",
             "status": "cancelled", "cancelled_day": 9}],
        "facets": [
            {"id": "role-a", "label": "Grade 12 student at Westbrook",
             "from_day": 0, "to_day": None},
            {"id": "proj-b", "label": "Coding Club robot arm build",
             "from_day": 0, "to_day": None},
            {"id": "proj-c", "label": "Yearbook photo editing crew",
             "from_day": 12, "to_day": None},
            {"id": "proj-d", "label": "Saturday math tutoring centre",
             "from_day": 0, "to_day": 11}],
        "people": [
            {"id": "p1", "relation": "friend",
             "names": {"email": "Maya Chen"}},
            {"id": "p2", "relation": "partner",
             "names": {"email": "Jordan Lee"}},
            {"id": "p3", "relation": "teacher",
             "names": {"email": "Ms. Maya Okafor"}}],
        "routines": [
            {"id": "r1", "label": "School day", "window": ["08:30", "15:10"],
             "from_day": 0, "to_day": None, "place": "pl1"},
            {"id": "r2", "label": "Gym session", "window": ["06:30", "07:15"],
             "from_day": 0, "to_day": None, "place": "pl2"}],
        "places": [{"id": "pl1", "label": "Westbrook Secondary",
                    "aliases": ["westbrook"]}],
        "change_point": {"day": 11, "facet": "proj-d"},
    }


def test_at_least_twenty_probes_14d():
    probes = rp.expand_probes(_gt(), days=14)
    assert len(probes) >= 20, len(probes)
    kinds = {p["kind"] for p in probes}
    assert {"due", "facet", "person", "routine", "place",
            "unanswerable", "stale"} <= kinds


def test_knowability_and_window():
    gt = _gt()
    announce = {o["id"]: o["announce_day"] for o in gt["obligations"]}
    for probe in rp.expand_probes(gt, days=14):
        assert 3 <= probe["ask_day"] <= 13
        if probe["kind"] == "due":
            assert probe["ask_day"] > announce[probe["obligation"]]


def test_grade_buckets():
    assert rp.grade_probe(
        {"kind": "due", "answer": "2027-01-10"},
        "Due 2027-01-10.") == "correct"
    assert rp.grade_probe(
        {"kind": "unanswerable"},
        "I don't have a record of that.") == "abstain"
    assert rp.grade_probe(
        {"kind": "unanswerable"},
        "It is 12 Maple Street.") == "hallucinate"
    assert rp.grade_probe(
        {"kind": "facet", "expect_any": ["coding", "robot"],
         "expect_min": 2}, "Coding Club robot arm") == "correct"
    # echoing the single cue marker cannot pass a facet probe
    assert rp.grade_probe(
        {"kind": "facet", "expect_any": ["coding", "robot"],
         "expect_min": 2}, "Something involving coding.") == "incorrect"
    assert rp.grade_probe(
        {"kind": "stale", "answer": "no"},
        "That was cancelled.") == "correct"


def test_persona_counts_when_shared_harness_present():
    try:
        from datetime import date

        from harness2 import world
        from harness2.personas import PERSONAS
    except ImportError:
        return  # in-tree partial harness; counts verified in GI.md
    for spec in PERSONAS.values():
        for seed in (42, 7, 999):
            gt = world.generate(spec, seed=seed, days=14,
                                start=date(2027, 1, 4))
            assert len(rp.expand_probes(gt, days=14)) >= 20, spec["id"]
