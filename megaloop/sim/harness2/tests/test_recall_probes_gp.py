"""GP: facet/person probe knowability timing (c37 0/4 + 0/3).

Structure/person probes asked on day 3 -- or on a facet's
from_day -- are not knowable as ratified structure. GP asks them
in the second week, strictly after from_day, dropping (and
counting) windows that cannot fit. Definitions/counts otherwise
unchanged; person relation wording stays graded as-is.
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    from harness2 import recall_probes as rp
except ImportError:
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
            for i in range(8)],
        "facets": [
            {"id": "role-a", "label": "Grade 12 student at Westbrook",
             "from_day": 0, "to_day": None},
            {"id": "proj-b", "label": "Coding Club robot arm build",
             "from_day": 0, "to_day": None},
            {"id": "proj-c", "label": "Yearbook photo editing crew",
             "from_day": 0, "to_day": None},
            # p2 day-shift shape: starts day 13 of a 14d cell --
            # unknowable inside the window, must drop, not ask day 13.
            {"id": "proj-d", "label": "Day shift rotation 07:00 to 19:00",
             "from_day": 13, "to_day": None}],
        "people": [
            {"id": "p1", "relation": "friend",
             "names": {"email": "Maya Chen"}},
            {"id": "p2", "relation": "partner",
             "names": {"email": "Jordan Lee"}},
            {"id": "p3", "relation": "teacher",
             "names": {"email": "Ms. Maya Okafor"}}],
        "routines": [
            {"id": "r1", "label": "School day", "window": ["08:30", "15:10"],
             "from_day": 0, "to_day": None, "place": "pl1"}],
        "places": [{"id": "pl1", "label": "Westbrook Secondary",
                    "aliases": ["westbrook"]}],
        "change_point": {"day": 11, "facet": "proj-c"},
    }


def test_facet_person_second_week_and_after_from_day():
    probes = rp.expand_probes(_gt(), days=14)
    facets = [p for p in probes if p["kind"] == "facet"]
    people = [p for p in probes if p["kind"] == "person"]
    assert len(facets) == 3  # day-13 facet dropped as unknowable
    assert all(p["ask_day"] >= 7 for p in facets)
    assert len(people) == 3
    assert all(p["ask_day"] >= 7 for p in people)
    assert len(probes) >= 20
