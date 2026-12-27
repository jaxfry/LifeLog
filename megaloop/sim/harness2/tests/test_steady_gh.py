"""GH steady-state arm + lemons/F1 denominator fixtures.

Pure python, no server, no smoke run:
python3 -m pytest harness2/tests/test_steady_gh.py -q
(from megaloop/sim/)
"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from harness2 import arms
from harness2.aged_score import score as aged_score
from harness2.score import _ask_load


def test_steady_pair_single_variable_ratification():
    cells = arms.steady_cells()
    assert len(cells) == 4
    by_arm = {}
    for cell in cells:
        by_arm.setdefault(cell["arm"], []).append(cell)
        assert cell["days"] == 30 and cell["seed"] == 2027
        assert cell["actor"] == "ignorer"
        assert cell["ratification"] == "user"  # never harness POST
        assert cell["gates"] == arms.PREREGISTERED_GATES[cell["arm"]]
        assert cell["timeout_s_per_cell"] == 1200
    ratified = by_arm["steady_ratified_ignorer_30d"]
    never = by_arm["steady_ignorer_30d"]
    assert {c["persona"] for c in ratified} == \
        {c["persona"] for c in never}
    assert all(c["ratification_decision"] == "ratify"
               for c in ratified)
    assert all(c["ratification_decision"] == "never" for c in never)
    argv = arms.runner_argv(ratified[0], server="S", out="O")
    assert argv[argv.index("--days") + 1] == "30"
    assert argv[argv.index("--ratification-decision") + 1] == "ratify"
    # Segment shape: 2 cells/segment, est. wall inside 30min cap.
    assert {c["segment"] for c in cells} == {
        seg["segment"] for seg in arms.STEADY_PLAN}
    for seg in arms.STEADY_PLAN:
        assert len(seg["personas"]) == 2 and seg["days"] == 30


def test_ask_load_30d_decay_measured_and_stale_counts_fired():
    base = {"inbox_plan": {"pending_rows": 20,
                           "waiting_by_reason": {},
                           "suppressed_by_reason":
                               {"stale_low_value": 2}},
            "inbox_all": []}
    block = _ask_load(base, start=date(2027, 1, 4), days=30)
    assert block["decay_measured"] is True
    assert block["pending_bound"] == 25
    assert block["stale_suppressed_rows"] == 2
    assert block["status"] == "PASS"  # stale rows are decay firing
    dead = {"inbox_plan": {"pending_rows": 20,
                           "waiting_by_reason": {},
                           "suppressed_by_reason": {}},
            "inbox_all": []}
    assert _ask_load(dead, start=date(2027, 1, 4),
                     days=30)["status"] == "FAIL"
    # 14d stays honestly unmeasured.
    block14 = _ask_load(dead, start=date(2027, 1, 4), days=14)
    assert block14["decay_measured"] is False
    assert block14["status"] == "PASS"


def test_aged_a5_old_evidence_unmeasured_not_retro_pass(tmp_path):
    import json
    checkpoints = []
    for d in (14, 30, 45, 60, 75, 90):
        checkpoints.append({
            "day": d, "brief_day": d + 1,
            "brief_mentions": {"job": 0, "routine": 0, "live": 0,
                               "decoy": 0, "cancelled": 0},
            "brief_overflow": {}, "brief_overflow_items": [],
            "commitments_all": [],
            "plan": {"front_cards": 1, "waiting_by_reason": {},
                     "suppressed_rows": 0, "pending_rows": 1},
            "pending_rows_fetched": 1, "decoy_pending": [],
            "structures_by_state": {},
            "matched": {"job": [], "routine": [], "live": [],
                        "decoy": []},
            "cancelled_commitments": []})
    path = tmp_path / "p1.json"
    path.write_text(json.dumps({
        "persona": "p1-student", "wall_s": 1, "errors": [],
        "cheap_usage": {}, "ingest": {}, "triage": [],
        "checkpoints": checkpoints, "briefs": []}))
    result = aged_score(str(path))
    assert result["A5"].startswith("UNMEASURED")
    # With withdrawn stamps, cumulative firing judges.
    checkpoints[-1]["withdrawn_by_reason"] = {
        "moot_answered_by_data": 2, "decayed_stale_90d": 1}
    checkpoints[-1]["plan"]["decay_fired_rows"] = 0
    checkpoints[-1]["plan"]["stale_weak_pending"] = 0
    path.write_text(json.dumps({
        "persona": "p1-student", "wall_s": 1, "errors": [],
        "cheap_usage": {}, "ingest": {}, "triage": [],
        "checkpoints": checkpoints, "briefs": []}))
    result = aged_score(str(path))
    assert result["A5"] == "PASS"
    assert result["A5_decay_fired_cumulative"] == 3
