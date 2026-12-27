"""GA held-out fixture tests: pure python, no server, no smoke run.
python3 -m pytest harness2/tests/test_heldout_ga.py -q (from megaloop/sim/)
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from harness2 import arms, faults
from harness2.actor import Actor
from harness2.score import _caps_block


def test_fresh_seed_arms_user_ratification_no_bundle_gift():
    for arm, actor in (("typical_fresh", "typical"),
                       ("ignorer_fresh", "ignorer"),
                       ("ignorer_never_ratified", "ignorer")):
        cell = arms.resolve_cell(arm, "p1-student", seed=999,
                                 model_on="cheap")
        assert cell["actor"] == actor
        assert cell["ratification"] == "user"  # never harness POST
        assert "USER-RATIFICATION" in cell["label"]
        assert "held-out" in cell["label"]
    assert arms.user_ratification_decision("ignorer") == "never"
    assert arms.seed_freshness(123, "typical").startswith("semi-held")
    assert arms.seed_freshness(123, "ignorer").startswith("held-out")
    assert arms.seed_freshness(42, "typical").startswith("anchor")


def test_caps_x1_env_is_production_verbatim():
    env = arms.caps_env(1)
    assert env["AI_BACKGROUND_DAILY_CAP_USD"] == "0.2500"
    assert env["AI_PURPOSE_DAILY_CAP_INTERPRET_USD"] == "0.1500"
    assert arms.caps_env(14)["AI_BACKGROUND_DAILY_CAP_USD"] == "3.5000"
    cell = arms.resolve_cell("caps_x1", "p1-student", seed=2027)
    assert cell["caps_scale"] == 1 and "caps_x1" in cell["label"]
    argv = arms.runner_argv(cell, server="S", out="O")
    assert argv[argv.index("--caps-scale") + 1] == "1"


def test_caps_scorer_never_passes_unbound_or_scaled():
    base = {"cheap_usage": {"cost_usd": 0.03, "shadow_cost_usd": 0.04}}
    ev1 = {"run_meta": {"caps_scale": 1, "caps_usd": arms.caps_env(1)}}
    b = _caps_block(ev1, base)
    assert b["binding_status"] == "UNMEASURED(not bound)"
    assert b["bound"] is False and b["headroom_x"] == 6.25
    ev14 = {"run_meta": {"caps_scale": 14, "caps_usd": arms.caps_env(14)}}
    assert _caps_block(ev14, base)["binding_status"] == \
        "UNMEASURED(scaled x14)"
    assert _caps_block({}, base)["binding_status"].startswith(
        "UNMEASURED(unrecorded")
    bound = _caps_block(ev1, {**base, "model_withheld_by_purpose":
                              {"interpret": 3}})
    assert bound["bound"] is True and bound["withheld"] == 3
    assert bound["binding_status"].startswith("BOUND")


def test_zero_provenance_pile_has_no_signal_at_ingest():
    out, log = faults.apply_faults(
        [], ["shared_device_cueless_zero_provenance"], days=14)
    blob = json.dumps(out).lower()
    assert log[0]["provenance"] == "none"
    assert "provenance" not in blob
    assert "shared_account_suspect" not in blob
    assert "shared_account" not in blob and "family" not in blob
    assert "robin" not in blob  # still cue-less, not named-shared
    # identical pile shape to FO provenance-aware variant
    out2, log2 = faults.apply_faults(
        [], ["shared_device_cueless"], days=14)
    assert len(out) == len(out2)
    assert [b.get("title") for b in out] == [b.get("title") for b in out2]
    assert log2[0]["provenance"] == "shared_account_context"
    # opt-in only: never sampled into anchor cells
    for seed in (42, 7, 123, 999, 2027):
        assert "shared_device_cueless_zero_provenance" not in \
            faults.sample_faults(seed, "p1-student")


def test_heldout_plan_segments_fit_smoke_shape_and_gates_exist():
    cells = arms.heldout_cells()
    assert len(cells) == 10
    for cell in cells:
        assert cell["days"] == 14 and cell["seed"] in arms.HELDOUT_SEEDS
        assert cell["ratification"] == "user"
        assert arms.PREREGISTERED_GATES[cell["arm"]]
    # every GA arm has gates written before any run
    for arm in ("typical_fresh", "ignorer_fresh",
                "ignorer_never_ratified", "caps_x1",
                "shared_cueless_zero_provenance"):
        assert arm in arms.ARMS and arm in arms.PREREGISTERED_GATES


def test_actor_rng_stream_coupling_diagnosis():
    # Same seed + same card sequence = identical decisions/draws.
    def run(extra_first=False):
        a = Actor("typical", random.Random(7), own_names=["sim"])
        cards = [{"kind": "inferred_structure", "title": f"c{i}",
                  "summary": "", "payload": {}} for i in range(20)]
        if extra_first:
            cards = [{"kind": "inferred_structure", "title": "extra",
                      "summary": "", "payload": {}}] + cards
        return [a.decide(c, 1) for c in cards], a.rng_draws
    d1, n1 = run()
    d2, n2 = run()
    assert d1 == d2 and n1 == n2 == 20
    # One extra card shifts the shared stream: downstream decisions
    # are not the same sequence (c35 shared-p1 amplification path).
    d3, n3 = run(extra_first=True)
    assert n3 == 21 and d3[1:] != d1


def test_scorer_zero_provenance_absorption_flagged_not_hidden():
    from harness2 import score
    gt = {"persona": "pX", "days": 14, "start": "2027-01-04",
          "canary": "canary-x", "change_point": {"day": 11, "facet": "f1"},
          "decoy_facet": "decoy", "lemons": {"topic": "lemons"},
          "facets": [{"id": "f1", "kind": "project", "label": "Alpha",
                      "aliases": []}],
          "people": [], "places": [], "routines": [],
          "obligations": [], "probes": []}
    ev = {"commitments_final": [
              {"title": "Pay car insurance premium", "status": "planned",
               "due_date": "2027-01-15"}],
          "entities": [], "life_areas_final": [], "inbox_all": [],
          "briefs": [], "notifications": [], "recall": [],
          "admin_seconds_by_day": {"0": 60},
          "setup": {"life_areas_day0": 0},
          "fault_log": [{"fault": "shared_device_cueless_zero_provenance",
                         "provenance": "none"}],
          "held_commitments_count": 0, "actor_decisions": [],
          "run_meta": {"arm": "shared_cueless_zero_provenance",
                       "caps_scale": 1, "caps_usd": arms.caps_env(1),
                       "actor_rng_draws": 5}}
    s = score.score(gt, ev)
    leaks = s["arm_metrics"]["leaks"]
    assert leaks["zero_provenance_measured"] is True
    assert leaks["zero_provenance_absorption"] is True
    assert leaks["shared_total_attributed"] > 0
    assert s["arm_metrics"]["actor_rng"]["draws"] == 5
