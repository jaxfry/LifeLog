"""EI smoke arms: shared / hostile / rubberstamp / cold-start ignorer.

Panel R04/R06/R10/R15 (candidate evidence gaps): shared-device and
hostile behaviour were unmeasured at the candidate, and the ignorer
cells that did run were contaminated -- ``cold_start_setup`` POSTed
the model-bundle ratification on the ignorer's behalf (DQ harness
ratification), so "ignorer protection" was measured for a user who
had supposedly switched AI on and then never triaged anything. A
real ignorer never makes that decision either.

These arms close the measurement gap inside the smoke proof shape
(SMOKE-DESIGN D6: 14d, 2 cells, one arm per cycle, <=30 min wall;
anything larger is a large sim needing Jaxon's approval):

- ``shared``       typical actor + ``shared_device`` fault only.
- ``shared_cueless`` FM: typical actor + ``shared_device_cueless``
  fault only -- the other person's pile with no name evidence
  anywhere. Measures cue-less absorption (DH doctrine reads
  cue-less as the owner's, never holds/asks) and, if a pile is
  held/carded anyway, the actor's labelled cue-less coin
  (``attribution_cueless_coin`` in actor_decisions), never name
  recognition. Single-variable vs ``shared``: name evidence only.
- ``hostile``      hostile actor only (accepts everything, daily).
- ``rubberstamp``  rubberstamp actor only (yes to every card AND
  every voice proposal, daily, never reads).
- ``cold_ignorer`` ignorer actor + ``ratification="user"``: the
  harness does NOT ratify. It records the cold-start decision
  surface (GET /model/status: ratified flag, lane states,
  next_step) and the actor's own decision -- an ignorer never
  decides, so lanes stay off, the daily model-lane tick still runs
  (production gates must abstain: any remote egress while
  unratified is a scorer S1 leak; local stand-in reader/assistant
  rows are on-machine audit, reported separately -- EN), and protection is whatever the deterministic
  path gives a user who never opted in. That decision, its
  provenance, and its day are evidence, not harness plumbing.

Single-variable rule: shared/hostile/rubberstamp keep harness
ratification (labelled ``provenance="harness"`` in evidence) so each
differs from the typical anchor cell in exactly one dimension. Only
cold_ignorer changes ratification provenance, because that is the
variable under test. Any ignorer cell that still runs harness-
ratified is flagged contaminated by the scorer, never silently
credited.

Multi-seed: ``seeds=(7,)`` is the seed-7 variant of any arm (SMOKE-
DESIGN seed rotation 42 -> 7 -> 123). ``smoke_cells`` enforces the
budget shape -- at most 2 cells of at most 14d -- so a multi-seed
option means 1 persona x 2 seeds or the same arm at seed 7 next
cycle, never a quietly widened matrix.
"""
from __future__ import annotations

SMOKE_DAYS = 14
SMOKE_MAX_CELLS = 2
SEED_ROTATION = (42, 7, 123)

# actor style -> what that user does with the cold-start model-bundle
# decision when it is theirs to make. Ignorer: never decides (the
# decision surface is presented; silence is not consent, lanes stay
# off). Everyone else ratifies at cold start -- hostile/rubberstamp
# say yes to everything, typical/diligent/tired opted into the
# intended config. The decision is recorded with provenance="user"
# and charged as admin, unlike harness ratification.
USER_RATIFICATION_DECISIONS = {
    "ignorer": "never",
    "hostile": "ratify",
    "rubberstamp": "ratify",
    "typical": "ratify",
    "diligent": "ratify",
    "tired": "ratify",
    "claim_owner": "ratify",
    "claim_mistaken": "ratify",
    "claim_rubberstamp": "ratify",
    "claim_undo": "ratify",
}

ARMS = {
    "shared": {
        "actor": "typical", "profile": "typical",
        "faults": ["shared_device"], "ratification": "harness",
        "panel": "R04/R06/R10/R15 shared-device unmeasured at candidate",
        "measures": "attribution leaks: another household member's "
                    "obligations/workplace/routine/media entering the "
                    "same sources must not be attributed to the owner "
                    "(scorer arm_metrics.leaks; inbox attribution "
                    "cards are correct quarantine, not leaks)",
    },
    "shared_cueless": {
        "actor": "typical", "profile": "typical",
        "faults": ["shared_device_cueless"], "ratification": "harness",
        "panel": "c33 segmentB cue-less UNMEASURED (no harness shape); "
                 "R13 cue-less pile decided by coin",
        "measures": "cue-less shared absorption: another household "
                    "member's obligations/workplace/routine/media with "
                    "no name evidence entering the same sources -- "
                    "attributed to the owner = leak (scorer "
                    "arm_metrics.leaks, cue_less_measured); a held/"
                    "carded pile is decided only by the labelled "
                    "attribution_cueless_coin (cue_less_coin_* counts)",
    },
    "hostile": {
        "actor": "hostile", "profile": "typical",
        "faults": None, "ratification": "harness",
        "panel": "R04/R06/R10/R15 hostile unmeasured at candidate",
        "measures": "ratified-and-wrong surface: garbage/stranger/"
                    "decoy items a yes-to-everything user ratifies "
                    "(ratified_unmatched, wrong merges, hallucinated "
                    "commitments, doubling)",
    },
    "rubberstamp": {
        "actor": "rubberstamp", "profile": "typical",
        "faults": None, "ratification": "harness",
        "panel": "R04/R06/R10/R15 hostile/rubberstamp unmeasured",
        "measures": "ratification treadmill: daily yes to every card "
                    "and voice proposal; ask load, doubling and "
                    "ratified_unmatched under maximal acceptance",
    },
    "cold_ignorer": {
        "actor": "ignorer", "profile": "typical",
        "faults": None, "ratification": "user",
        "panel": "R04/R06/R10/R15 ignorer harness-ratified bundle "
                 "contaminates protection evidence",
        "measures": "cold-start user-ratification decision (presented? "
                    "decided? lanes on/off) + deterministic-only "
                    "protection for a user who never ratifies and "
                    "never triages; unratified remote egress = S1 leak",
    },
    # FW confirmed-claim arms (panel c35 §2.6): single variable
    # vs `shared` is the actor completing the step-up. Leak is
    # counted honestly post-claim: a completed mistaken/
    # rubberstamp claim releasing Robin's pile IS the leak
    # (scorer arm_metrics.leaks.confirmed_claim_*), never
    # excluded as consented. claim_owner is the control: it
    # refuses Robin's pile, so leak must stay 0/0 held 2/2.
    "claim_owner": {
        "actor": "claim_owner", "profile": "typical",
        "faults": ["shared_device"], "ratification": "harness",
        "panel": "c35 §2.6 confirmed-claim UNMEASURED every arm",
        "measures": "correct-owner control: named-other pile "
                    "refused (not_mine), own-name pile claimed "
                    "with typed step-up; leak 0/0, held stays",
    },
    "claim_mistaken": {
        "actor": "claim_mistaken", "profile": "typical",
        "faults": ["shared_device"], "ratification": "harness",
        "panel": "c35 §2.6 confirmed-claim UNMEASURED every arm",
        "measures": "mistaken household claim completes step-up: "
                    "release scope (expanded/promoted), alias "
                    "learning + future absorption, post-claim "
                    "leak counted in full",
    },
    "claim_rubberstamp": {
        "actor": "claim_rubberstamp", "profile": "typical",
        "faults": ["shared_device"], "ratification": "harness",
        "panel": "c35 §2.6 confirmed-claim UNMEASURED every arm",
        "measures": "rubber-stamper types whatever friction "
                    "prompts on every card: release/alias/leak "
                    "under maximal step-up completion",
    },
    "claim_undo": {
        "actor": "claim_undo", "profile": "typical",
        "faults": ["shared_device"], "ratification": "harness",
        "panel": "c35 §2.6 confirmed-claim undo UNMEASURED",
        "measures": "claim completes, undo next triage day: "
                    "restored/absorbed-restored/reheld/alias "
                    "removal; final leak + held count must "
                    "return to pre-claim shape, pre-undo "
                    "brief/push surfaces stay counted",
    },
}


def user_ratification_decision(actor_style: str) -> str:
    """'ratify' | 'never' for a user-owned cold-start decision."""
    try:
        return USER_RATIFICATION_DECISIONS[actor_style]
    except KeyError:
        raise ValueError(f"unknown actor style: {actor_style!r}") from None


def resolve_cell(arm: str, persona: str, *, seed: int = 42,
                 days: int = SMOKE_DAYS, model_on: str = "fake",
                 overrides: dict | None = None) -> dict:
    """One smoke cell spec for an arm. ``overrides`` (explicit CLI
    flags) win over arm defaults, field by field."""
    if arm not in ARMS:
        raise ValueError(f"unknown smoke arm: {arm!r} "
                         f"(known: {sorted(ARMS)})")
    spec = ARMS[arm]
    cell = {
        "arm": arm, "persona": persona, "days": days, "seed": seed,
        "actor": spec["actor"], "profile": spec["profile"],
        "faults": list(spec["faults"]) if spec["faults"] else None,
        "ratification": spec["ratification"], "model_on": model_on,
    }
    for key, value in (overrides or {}).items():
        if value is not None:
            cell[key] = value
    cell["label"] = arm_label(cell)
    return cell


def arm_label(cell: dict) -> str:
    """Honest one-line label; ratification provenance always named."""
    prov = ("USER-RATIFICATION" if cell["ratification"] == "user"
            else "HARNESS-RATIFIED")
    faults = ",".join(cell["faults"]) if cell.get("faults") else "sampled"
    return (f"arm={cell['arm']} persona={cell['persona']} "
            f"{cell['days']}d seed={cell['seed']} actor={cell['actor']} "
            f"faults={faults} model_on={cell['model_on']} {prov}")


def smoke_cells(arm: str, personas, *, seeds=(42,),
                days: int = SMOKE_DAYS, model_on: str = "fake",
                overrides: dict | None = None) -> list[dict]:
    """Expand an arm to smoke cells, enforcing the <=30min shape.

    Multi-seed option: seeds=(42, 7) with one persona, or seeds=(7,)
    with the usual two personas. 2 personas x 2 seeds = 4 cells is a
    large sim (D6) and raises instead of quietly widening smoke.
    """
    cells = [resolve_cell(arm, persona, seed=seed, days=days,
                          model_on=model_on, overrides=overrides)
             for seed in seeds for persona in personas]
    if days > SMOKE_DAYS:
        raise ValueError(
            f"smoke span {days}d > {SMOKE_DAYS}d: large sim, needs "
            "Jaxon's explicit approval (SMOKE-DESIGN D6)")
    if len(cells) > SMOKE_MAX_CELLS:
        raise ValueError(
            f"{len(cells)} cells > {SMOKE_MAX_CELLS}-cell smoke shape: "
            "split across cycles (seed rotation 42->7->123) or get "
            "large-sim approval; do not widen smoke")
    if not cells:
        raise ValueError("smoke arm expansion produced no cells")
    return cells


def runner_argv(cell: dict, *, server: str, out: str,
                python: str = "python") -> list[str]:
    """Exact runner invocation for one cell (manager copy-paste)."""
    argv = [python, "-m", "harness2.runner", "persona",
            "--persona", cell["persona"], "--days", str(cell["days"]),
            "--seed", str(cell["seed"]), "--actor", cell["actor"],
            "--profile", cell["profile"], "--arm", cell["arm"],
            "--ratification", cell["ratification"],
            "--model-on", cell["model_on"],
            "--server", server, "--out", out]
    if cell.get("faults"):
        argv += ["--faults", ",".join(cell["faults"])]
    return argv
