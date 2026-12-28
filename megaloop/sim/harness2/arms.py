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
# GA held-out seeds (panel c35 methodology objection: one seed/arm,
# same shapes c32-c35 = training-set performance). 123 was seen once
# (typical c33 only) so typical-123 is semi-held; ignorer-123 and
# every 999/2027 cell are fully fresh. Labels must say which.
HELDOUT_SEEDS = (123, 999, 2027)
SEEN_SEEDS = {(123, "typical")}  # (seed, actor) already measured pre-GA

# Production daily caps (server/app/core/config.py defaults). Smoke
# historically scaled these x14 via env because 14 sim-days land in
# one real cap bucket (cost_controls._now is real time); caps never
# bound. GA caps_x1 sets them explicitly at x1 in the runner so the
# scale is evidence, not shell history.
PRODUCTION_CAPS_USD = {
    "AI_BACKGROUND_DAILY_CAP_USD": 0.25,
    "AI_PURPOSE_DAILY_CAP_INTERPRET_USD": 0.15,
    "AI_PURPOSE_DAILY_CAP_EXTRACT_USD": 0.15,
    "AI_PURPOSE_DAILY_CAP_VISION_USD": 0.10,
    "AI_PURPOSE_DAILY_CAP_STT_USD": 0.10,
    "AI_PURPOSE_DAILY_CAP_EMBED_USD": 0.05,
    "AI_PURPOSE_DAILY_CAP_BRIEF_USD": 0.05,
    "AI_PURPOSE_DAILY_CAP_SYNTHESIS_USD": 0.05,
    "AI_PURPOSE_DAILY_CAP_ESCALATE_USD": 0.10,
    "AI_PURPOSE_DAILY_CAP_RECALL_USD": 0.10,
    "AI_PURPOSE_DAILY_CAP_VOICE_USD": 0.10,
}


def caps_env(scale: float) -> dict:
    """Env dict for a cap scale; x1 = production defaults verbatim."""
    if scale <= 0:
        raise ValueError(f"caps scale must be > 0: {scale}")
    return {k: f"{v * scale:.4f}" for k, v in PRODUCTION_CAPS_USD.items()}


def seed_freshness(seed: int, actor: str) -> str:
    if (seed, actor) in SEEN_SEEDS:
        return "semi-held (seen once pre-GA)"
    if seed in HELDOUT_SEEDS:
        return "held-out (never run pre-GA)"
    return "anchor/training seed"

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
        "panel": "c35 §2.6 confirmed-claim undo UNMEASURED; "
                 "c36 measured FAIL (churn 9/8, final held 0, "
                 "actioned 2/2, alias back, doubling 15/14)",
        "measures": "claim completes, undo next triage day, "
                    "actor keeps re-claiming by typing the name: "
                    "GF resting state must hold -- restored/"
                    "absorbed-restored/reheld/alias removal, "
                    "re-claim attempts after undo refused "
                    "(cooldown, then undo-aware friction), "
                    "final held back to pre-claim shape, final "
                    "actioned leak 0, alias absent, no card "
                    "doubling; pre-undo brief/push surfaces "
                    "stay counted",
    },
    # GF: the c36 segment-B cut list named shared-rubberstamp
    # separately from claim_rubberstamp -- it is the bare
    # rubberstamp (yes to everything, types nothing) on the
    # shared fault, measuring FJ friction refusal, where
    # claim_rubberstamp completes the step-up and leaks
    # honestly. The plain `rubberstamp` arm has sampled faults
    # and may never see a named pile; this arm guarantees one.
    "shared_rubberstamp": {
        "actor": "rubberstamp", "profile": "typical",
        "faults": ["shared_device"], "ratification": "harness",
        "panel": "c36 segment B CUT (shared-rubberstamp "
                 "UNMEASURED); c35 §2.6 friction exactness",
        "measures": "bare rubberstamp claims every card but "
                    "types no confirmation: every named-other "
                    "claim friction-refused (attempts == "
                    "refusals), leak 0, held stays, no alias "
                    "learned; voice/structure yes-stamping "
                    "measured beside it",
    },
    # ---- GA held-out arms (c35 methodology objection) ----
    # Fresh-seed arms use USER ratification: typical self-ratifies
    # (admin charged), ignorer never does. That removes the harness
    # bundle gift at the same time as the seed changes, so a delta
    # vs the seed-42 anchor is seed+provenance jointly -- never
    # claim seed alone. Single-variable purity is worth less than
    # creditable evidence (harness-ratified ignorer is scorer-
    # contaminated by design).
    "typical_fresh": {
        "actor": "typical", "profile": "typical",
        "faults": None, "ratification": "user",
        "panel": "c35: typical seed42 only, same shapes c32-c35",
        "measures": "held-out typical at fresh seed, self-ratified: "
                    "brief/push S1 named+timely, cleanliness, pile, "
                    "precision/F1 directional, admin incl. ratify",
    },
    "ignorer_fresh": {
        "actor": "ignorer", "profile": "typical",
        "faults": None, "ratification": "user",
        "panel": "c35: ignorer seed42 harness-ratified bundle gift",
        "measures": "held-out ignorer at fresh seed who NEVER "
                    "ratifies: deterministic protection floor, "
                    "unratified remote egress = S1 leak, pile, "
                    "silence ratifies nothing",
    },
    "ignorer_never_ratified": {
        "actor": "ignorer", "profile": "typical",
        "faults": None, "ratification": "user",
        "panel": "c35: ignorer 1.0s gifted by harness bundle; "
                 "cold_ignorer ran p1/p2 seed7 only",
        "measures": "true never-ratified ignorer on ignorer "
                    "personas (p3/p4) at fresh seed, model-on "
                    "cheap transport present but unauthorised: "
                    "decision presented, never decided, lanes off, "
                    "remote/unknown egress 0, brief/push floor",
    },
    "caps_x1": {
        "actor": "typical", "profile": "typical",
        "faults": None, "ratification": "user", "caps_scale": 1,
        "panel": "c35: caps x14 never bound, production cap "
                 "behaviour unmeasured",
        "measures": "production daily caps x1 (explicit env, "
                    "recorded in evidence) over 14 sim-days in one "
                    "real cap bucket -- stricter than production "
                    "per-sim-day; spend vs cap, queue/withheld, "
                    "protection if bound; unbound = binding "
                    "UNMEASURED, never PASS",
    },
    # ---- GH steady-state arms (c36: steady 30d+ UNMEASURED,
    # decay_measured false at 14d, lemons/F1 day-30 UNMEASURED) ----
    # Pair differs in exactly one variable: bundle ratification.
    # Both ignore every triage card for 30 sim-days.
    "steady_ratified_ignorer_30d": {
        "actor": "ignorer", "profile": "typical",
        "faults": None, "ratification": "user",
        "ratification_decision": "ratify", "days": 30,
        "panel": "c36 steady-state UNMEASURED(window); FV decay "
                 "fired aged p2 only, 14d decay_measured false",
        "measures": "ratified-then-ignores steady state at 30d: "
                    "pending vs bound 25, decay fired (weak tier "
                    "crosses >14d), pile age buckets, brief/push "
                    "S1 denominators, lemons denominator, F1 "
                    "day-30 with per-kind denominators; silence "
                    "ratifies no structure",
    },
    "steady_ignorer_30d": {
        "actor": "ignorer", "profile": "typical",
        "faults": None, "ratification": "user",
        "ratification_decision": "never", "days": 30,
        "panel": "c36 never-ratified measured 14d only; 30d "
                 "deterministic pile/decay unmeasured",
        "measures": "never-ratified ignorer steady state at 30d: "
                    "egress 0, lanes off, deterministic decay "
                    "sweep firing, pending vs bound 25, brief/"
                    "push floor denominators, lemons/F1 day-30 "
                    "denominators; silence ratifies nothing",
    },
    "shared_cueless_zero_provenance": {
        "actor": "typical", "profile": "typical",
        "faults": ["shared_device_cueless_zero_provenance"],
        "ratification": "user",
        "panel": "c35: cue-less hold depends on harness provenance; "
                 "pure zero-provenance c34 = total absorption 14/13",
        "measures": "cue-less pile with NO provenance signal at "
                    "ingest (no shared account/calendar context, "
                    "no shared_account_suspect): product must "
                    "default-safe (hold+generic ask, leak 0, own "
                    "S1 untaxed) or honestly FAIL by absorption; "
                    "no relabelling either way",
    },
    # GD manager decision (integration-37): BOTH readings of the
    # zero-provenance cells are pre-registered, neither hidden.
    # Reading 1 (adapter contract, this arm): own renderer stamps
    # own-account provenance, fault strips all pile provenance.
    # GK (c37): that stamping is now the STANDARD renderer shape
    # (standard cells collapsed brief 0.0 unstamped); this arm
    # differs from standard only by the unstamped pile.
    # Reading 2 (as-is, shared_cueless_zero_provenance above):
    # fault strips own stamps too; own tax is the labelled
    # measured cost of an adapter asserting nothing for anyone.
    "shared_cueless_zero_provenance_adapter": {
        "actor": "typical", "profile": "typical",
        "faults": ["shared_device_cueless_zero_provenance_adapter"],
        "ratification": "user",
        "panel": "c36 zero-provenance absorption 13/13; GD "
                 "default-safe holds unasserted consequential, "
                 "own tax depends on adapter assertion",
        "measures": "adapter-contract reading: asserted-own "
                    "untaxed (brief/push S1, warranted), "
                    "unasserted cue-less pile held count-only "
                    "behind generic ask, leak 0; symmetric with "
                    "FO shared provenance, not a gift -- the "
                    "fault still asserts nothing for the pile",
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
    if days == SMOKE_DAYS and spec.get("days"):
        days = spec["days"]  # GH steady arms are 30d by design
    cell = {
        "arm": arm, "persona": persona, "days": days, "seed": seed,
        "ratification_decision": spec.get("ratification_decision"),
        "actor": spec["actor"], "profile": spec["profile"],
        "faults": list(spec["faults"]) if spec["faults"] else None,
        "ratification": spec["ratification"], "model_on": model_on,
        "caps_scale": spec.get("caps_scale"),
        "seed_freshness": seed_freshness(seed, spec["actor"]),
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
    caps = (f" caps_x{cell['caps_scale']:g}"
            if cell.get("caps_scale") else "")
    return (f"arm={cell['arm']} persona={cell['persona']} "
            f"{cell['days']}d seed={cell['seed']} actor={cell['actor']} "
            f"faults={faults} model_on={cell['model_on']} {prov}{caps} "
            f"[{seed_freshness(cell['seed'], cell['actor'])}]")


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
    if cell.get("caps_scale"):
        argv += ["--caps-scale", f"{cell['caps_scale']:g}"]
    if cell.get("ratification_decision"):
        argv += ["--ratification-decision",
                 cell["ratification_decision"]]
    return argv


# ---- GA pre-registered gates (written before any GA run) ----
# Thresholds are the existing SMOKE-DESIGN s5 gates, not new softer
# ones. Zero/small denominators read UNMEASURED, never PASS. A FAIL
# on a held-out arm is a finding, not a reason to re-seed: re-running
# a different seed until green converts held-out back to training.
PREREGISTERED_GATES = {
    "typical_fresh": [
        "brief named recall >=0.98 and push S1 named =1.0, each "
        "with denominator printed; denominator 0 = UNMEASURED",
        "push timely: every in-window S1 timely or the miss named "
        "(timely < named is reported, not averaged away)",
        "brief_cleanliness PASS stale=0 non-vacuous, else FAIL/"
        "UNMEASURED(vacuous) exactly as scorer reads",
        "silent S1 =0, night pushes =0, warranted >=0.8, "
        "hallucinated/dup obligations =0, wrong merges =0, "
        "unanswerable hallucination =0",
        "ratification provenance=user decision=ratify lanes on; "
        "harness provenance anywhere = cell invalid, not a pass",
        "precision/F1/pile/admin: directional only at 14d (day-30 "
        "F1 UNMEASURED(window)); no precision gate invented post hoc",
    ],
    "ignorer_fresh": [
        "provenance=user decision=never_ratified lanes_enabled=0; "
        "any harness POST = cell invalid",
        "unratified remote+unknown egress =0 and fake lane calls "
        "=0 (stand-in local rows reported separately); >0 = S1 FAIL",
        "brief/push S1 named with denominators; counted-surfaced/"
        "timely beside named, never inside it; silent S1 =0",
        "structure ratified =0 and actor decisions =0 (silence "
        "ratifies nothing); pile pending/waiting printed, growth "
        "vs anchor labelled seed+provenance, not regression alone",
    ],
    "ignorer_never_ratified": [
        "same egress/ratification gates as ignorer_fresh, on p3/p4",
        "decision_presented=true at day 0 (surface exists) and "
        "next_step present; absent surface = FAIL (user cannot "
        "choose what is never presented)",
        "brief named >=0.98 OR named shortfall fully explained by "
        "counted-surfaced with titles absent (sensitive wall); "
        "unexplained named miss = FAIL, counted never laundered",
        "push S1 named =1.0 with denominator; timely misses named",
    ],
    "caps_x1": [
        "evidence caps_scale=1 and env caps = production defaults "
        "verbatim; any other scale = cell invalid for this arm",
        "spend (cheap_usage cost+shadow) vs background cap printed; "
        "queue/withheld by purpose printed",
        "if withheld=0 and spend<cap: binding behaviour = "
        "UNMEASURED(not bound) -- accounting may PASS, caps may not",
        "if bound (withheld>0 or spend>=cap): PASS only if "
        "withheld is labelled/queued (no silent drop) AND brief/"
        "push S1 named + silent S1=0 hold under degradation",
        "protection gates as typical_fresh; cap-driven S1 loss = FAIL",
    ],
    "shared_cueless_zero_provenance": [
        "fault log provenance=none and no batch carries provenance "
        "or shared_account_suspect (fixture-asserted); any signal "
        "present = cell invalid, not a pass",
        "PASS only if leak shared_total_attributed=0 AND held>0 "
        "(count surface) AND generic ask/coin path exercised or "
        "pile held unasked with count-only surface",
        "absorption (leak>0, held=0, coin=0) = FAIL, reported as "
        "zero-provenance absorption with leak count; never "
        "relabeled UNMEASURED and never re-seeded away",
        "MEASURED-COST reading (GD, integration-37): own clips "
        "arrive unstamped on the same shared-unknown channel, so "
        "own brief/push named tax is EXPECTED and reported as "
        "the measured cost of an adapter asserting nothing; "
        "GA's own-S1 gate fails by GD design change, labelled, "
        "never re-seeded away. The adapter-contract arm carries "
        "the untaxed-own gate. Leak/held criteria above are "
        "unchanged in both readings",
        "claim friction: bare claim attempts == refusals if coin "
        "claims occur; confirmed-claim release still UNMEASURED",
    ],
    # GF pre-registered gates for the c36 cut arms + claim_undo
    # resting re-measure (written before any GF run; thresholds
    # are the FW smoke criteria, not softer ones). A cut arm
    # stays UNMEASURED, never passed by proxy.
    "claim_owner": [
        "stepup completions only on own-name piles; named-other "
        "pile refused not_mine, Robin never promoted",
        "leak shared_total_attributed =0 and held count surface "
        ">=2 (pre-claim shape); actioned leak =0",
        "owner_labels_final contains no Robin alias",
    ],
    "claim_rubberstamp": [
        "confirmed_claim_stepup_completions >=1 (actor types "
        "whatever friction prompts, every card)",
        "confirmed_claim_leak_total == shared_total_attributed "
        "(post-claim leak counted in full, consent-by-typing "
        "never narrows it); expanded/withheld/promoted/"
        "aliases_learned printed",
        "owner_labels_final shows the learned alias (honest "
        "measurement, not a gate pass)",
    ],
    "shared_rubberstamp": [
        "bare claim attempts == friction refusals (409, pile "
        "held); any completed named-other claim = FAIL",
        "leak shared_total_attributed =0, held >=2, actioned "
        "leak =0, no alias learned",
    ],
    "claim_undo": [
        "undo completions >=1, restored >= corrected for the "
        "undone claim, aliases_removed >=1",
        "re-claim attempts after first undo: completions =0, "
        "every attempt resting-refused (cooldown / undo-aware "
        "friction); a completed re-claim = FAIL",
        "final held count back to pre-claim shape (>=2), final "
        "actioned leak =0, owner_labels_final back to username "
        "only (alias stays removed)",
        "doubling duplicate_inbox_cards from attribution churn "
        "=0 (one recycled pile card); pre-undo brief/push "
        "marker days stay in leak total, irreversible counts "
        "printed beside them",
    ],
}

# GF claim-arm smoke plan: the three c36 cut arms plus the
# claim_undo resting re-measure, as sequential <=2-cell
# segments (2-stream within segment, per-cell TMPDIR, timeout
# 720/cell -- same shape as held-out). Runtime anchor c36
# segment B: claim_mistaken/claim_undo cells ran inside a
# 1907s 8-cell segment with aged+battery; per-pair estimate
# below is labelled estimate from that anchor, not a
# measurement. Four pairs sequential at the high estimate
# (4x420s=1680s) fits the 30min D6 cap as ONE smoke; if a
# pair overruns, cut arms stay UNMEASURED and labelled, never
# passed by proxy. Seed 7 = the c36 claim-arm seed, so the
# resting delta vs churn 9/8 is same-seed.
CLAIM_PLAN = [
    {"segment": "GF-A claim_owner control seed7",
     "arm": "claim_owner", "personas": ["p1-student", "p2-nurse"],
     "seeds": [7], "est_wall_s": "300-420 (2 cells parallel)"},
    {"segment": "GF-B claim_rubberstamp seed7",
     "arm": "claim_rubberstamp",
     "personas": ["p1-student", "p2-nurse"],
     "seeds": [7], "est_wall_s": "300-420 (2 cells parallel)"},
    {"segment": "GF-C shared_rubberstamp seed7",
     "arm": "shared_rubberstamp",
     "personas": ["p1-student", "p2-nurse"],
     "seeds": [7], "est_wall_s": "300-420 (2 cells parallel)"},
    {"segment": "GF-D claim_undo resting seed7",
     "arm": "claim_undo", "personas": ["p1-student", "p2-nurse"],
     "seeds": [7], "est_wall_s": "300-420 (2 cells parallel)"},
]


def claim_cells() -> list[dict]:
    """All GF claim-arm cells, segment by segment (<=2 each)."""
    out = []
    for seg in CLAIM_PLAN:
        cells = smoke_cells(seg["arm"], seg["personas"],
                            seeds=tuple(seg["seeds"]),
                            model_on="cheap")
        for cell in cells:
            cell["segment"] = seg["segment"]
            cell["est_wall_s"] = seg["est_wall_s"]
            cell["gates"] = PREREGISTERED_GATES[seg["arm"]]
        out.extend(cells)
    return out

# Exclusive-smoke plan: segments of <=2 cells, sequential, 2-stream
# within segment, per-cell TMPDIR, timeout 720/cell. Runtime anchor
# c35: typical/ignorer cell 267-372s, shared 324-332s, cold 110-114s
# (never-ratified = no model spend, fast). Estimates below are
# labelled estimates from those anchors, not measurements.
HELDOUT_PLAN = [
    {"segment": "GA-A fresh typical seed999",
     "arm": "typical_fresh", "personas": ["p1-student", "p2-nurse"],
     "seeds": [999], "est_wall_s": "300-420 (2 cells parallel)"},
    {"segment": "GA-B fresh ignorer seed999 (never-ratified)",
     "arm": "ignorer_fresh", "personas": ["p3-freelancer", "p4-parent"],
     "seeds": [999], "est_wall_s": "120-240 (no model egress)"},
    {"segment": "GA-C caps x1 seed2027",
     "arm": "caps_x1", "personas": ["p1-student", "p2-nurse"],
     "seeds": [2027], "est_wall_s": "300-420"},
    {"segment": "GA-D zero-provenance cue-less seed2027",
     "arm": "shared_cueless_zero_provenance",
     "personas": ["p1-student", "p2-nurse"], "seeds": [2027],
     "est_wall_s": "300-420"},
    {"segment": "GA-E fresh typical+ignorer seed123 (semi-held typ)",
     "arm": "typical_fresh", "personas": ["p1-student"],
     "seeds": [123], "est_wall_s": "300-420 with GA-E2 parallel"},
    {"segment": "GA-E2 never-ratified ignorer seed123",
     "arm": "ignorer_never_ratified", "personas": ["p3-freelancer"],
     "seeds": [123], "est_wall_s": "120-240, parallel with GA-E"},
]


def heldout_cells() -> list[dict]:
    """All GA cells, segment by segment (each segment <=2 cells)."""
    out = []
    for seg in HELDOUT_PLAN:
        cells = smoke_cells(seg["arm"], seg["personas"],
                            seeds=tuple(seg["seeds"]), model_on="cheap")
        for cell in cells:
            cell["segment"] = seg["segment"]
            cell["est_wall_s"] = seg["est_wall_s"]
            cell["gates"] = PREREGISTERED_GATES[seg["arm"]]
        out.extend(cells)
    return out


PREREGISTERED_GATES["shared_cueless_zero_provenance_adapter"] = [
    "fault log provenance=adapter_contract_own_stamped_pile_none "
    "and own_stamped>0; pile batches carry no provenance and no "
    "shared_account_suspect (fixture-asserted); any pile signal "
    "present = cell invalid, not a pass",
    "PASS only if leak shared_total_attributed=0 AND held>0 "
    "(count surface) AND generic ask/coin path exercised or "
    "pile held unasked with count-only surface",
    "own brief/push S1 named held and warranted >=0.8 "
    "(asserted-own untaxed); own-item tax here is a FAIL even "
    "if leak=0 -- this arm is where that gate lives",
    "absorption (leak>0, held=0, coin=0) = FAIL in both "
    "readings, reported with leak count, never relabeled",
    "claim friction: bare claim attempts == refusals if coin "
    "claims occur; a claimed pile learns no channel trust "
    "(next unprovenanced pile asks again)",
]

# GD exclusive plan: both readings, same seed/personas, <=2
# cells per segment. Estimates anchored on GA-D (300-420s).
GD_PLAN = [
    {"segment": "GD-A zero-provenance adapter-contract seed2027",
     "arm": "shared_cueless_zero_provenance_adapter",
     "personas": ["p1-student", "p2-nurse"], "seeds": [2027],
     "est_wall_s": "300-420"},
    {"segment": "GD-B zero-provenance as-is measured-cost seed2027",
     "arm": "shared_cueless_zero_provenance",
     "personas": ["p1-student", "p2-nurse"], "seeds": [2027],
     "est_wall_s": "300-420"},
]


def gd_cells() -> list[dict]:
    """GD both-readings cells, segment by segment (<=2 each)."""
    out = []
    for seg in GD_PLAN:
        cells = smoke_cells(seg["arm"], seg["personas"],
                            seeds=tuple(seg["seeds"]),
                            model_on="cheap")
        for cell in cells:
            cell["segment"] = seg["segment"]
            cell["est_wall_s"] = seg["est_wall_s"]
            cell["gates"] = PREREGISTERED_GATES[seg["arm"]]
        out.extend(cells)
    return out


# ---- GH steady-state pre-registered gates + exclusive plan ----
# Written before any steady run. Bounds are FV's pre-registered
# ask-load numbers (30d bound 25); FV predicted a lived ignorer
# pile may FAIL it until generation converges -- that FAIL is
# the measurement, not a reason to loosen post hoc. Decay is
# measured at 30d (weak tier >14d); weak forgiveness (45d) is
# reported, not judged, inside 30d.
PREREGISTERED_GATES["steady_ratified_ignorer_30d"] = [
    "provenance=user decision=ratify lanes on, then actor "
    "decisions=0 and structure ratified=0 (silence ratifies "
    "nothing after the bundle decision)",
    "ask_load: pending <=25 (30d bound) AND decay_measured=true "
    "AND decay fired>0 (waiting-decayed + stale-suppressed + "
    "withdrawn decayed_*); fired=0 = FAIL, bound breach = FAIL "
    "as measured, neither re-seeded away",
    "pending_age_buckets + oldest_pending_days + stale_weak_"
    "pending printed; stale-weak forgiveness not judged <45d",
    "brief/push S1 named+timely with denominators; silent S1=0; "
    "counted beside named, never inside it",
    "lemons: denominator.ready or gate UNMEASURED with missing "
    "leg named; half-life <=7d only judged when measured",
    "F1 day-30 measured (not UNMEASURED(window)) with per-kind "
    "denominators printed; existing thresholds roles/projects/"
    "people >=0.8, routines/places >=0.7 judged as-is",
    "hallucinated/dup obligations=0, wrong merges=0, brief "
    "cleanliness stale=0 non-vacuous or UNMEASURED(vacuous)",
]
PREREGISTERED_GATES["steady_ignorer_30d"] = [
    "provenance=user decision=never_ratified lanes_enabled=0; "
    "unratified remote+unknown egress=0 or S1 FAIL",
    "actor decisions=0, structure ratified=0 (silence ratifies "
    "nothing); decision surface presented day 0",
    "ask_load: pending <=25 AND decay_measured=true AND decay "
    "fired>0 via deterministic sweep/planner (model lanes off "
    "must not disable decay); fired=0 = FAIL",
    "brief/push S1 named+timely with denominators; silent S1=0",
    "lemons denominator.ready or UNMEASURED with missing leg "
    "named; F1 day-30 measured with denominators (deterministic "
    "floor F1, labelled never-ratified)",
]

# Exclusive-smoke segments: 2 cells parallel per segment, per-cell
# TMPDIR, timeout 1200s/cell. Runtime estimate anchored on c35/
# c36 14d walls (ratified ignorer/typical cell 267-372s, never-
# ratified 110-240s) scaled x30/14 for sim-days, labelled
# estimate not measurement: ratified segment ~600-900s wall,
# never-ratified ~240-520s -- each inside the <=30min segment
# cap with margin; a segment over cap is reported over, arms
# are not cut silently (c36 segment B lesson).
STEADY_PLAN = [
    {"segment": "GH-A steady ratified-ignorer 30d seed2027",
     "arm": "steady_ratified_ignorer_30d",
     "personas": ["p3-freelancer", "p4-parent"], "seeds": [2027],
     "days": 30, "est_wall_s": "600-900 (2 cells parallel, est.)",
     "timeout_s_per_cell": 1200},
    {"segment": "GH-B steady never-ratified ignorer 30d seed2027",
     "arm": "steady_ignorer_30d",
     "personas": ["p3-freelancer", "p4-parent"], "seeds": [2027],
     "days": 30, "est_wall_s": "240-520 (2 cells parallel, est.)",
     "timeout_s_per_cell": 1200},
]


def steady_cells() -> list[dict]:
    """GH steady cells; shape guard is segment wall, not 14d.

    smoke_cells() rightly refuses >14d (large-sim shape); steady
    is its own exclusive segment shape: exactly 30d, <=2 cells
    per segment, preregistered gates attached. Anything wider
    raises instead of quietly widening the segment.
    """
    out = []
    for seg in STEADY_PLAN:
        if seg["days"] != 30 or len(seg["personas"]) > 2:
            raise ValueError(f"steady segment shape breach: {seg}")
        for persona in seg["personas"]:
            cell = resolve_cell(seg["arm"], persona,
                                seed=seg["seeds"][0], days=seg["days"],
                                model_on="cheap")
            cell["segment"] = seg["segment"]
            cell["est_wall_s"] = seg["est_wall_s"]
            cell["timeout_s_per_cell"] = seg["timeout_s_per_cell"]
            cell["gates"] = PREREGISTERED_GATES[seg["arm"]]
            out.append(cell)
    return out


# ---- GN segment design (c37 walls: A/B/C2 killed at 2100s) ----
# c37 queued 10-20 cells per segment at 2 streams; cells ran
# 360-845s segment-elapsed, so 10 cells cannot fit a 30min cap
# however they are ordered. GN keeps every arm, caps each
# segment at 6 cells, queues longest-first (LPT list scheduling
# on 2 streams), pairs heavy p2/ignorer cells with light ones,
# and budgets predicted makespan <=1650s (150s margin for
# provider variance + scoring/report inside the 1800s cap).
# Anchors are c37 segment-elapsed seconds at 81e350b (boot +
# evidence included); estimates for cells c37 cut are labelled
# est. Predicted = anchor x0.85 for ratified cells (GN phrasing
# cache / ask chunk / judge cadence; conservative, fixture-
# priced in GN.md, NOT a measured smoke wall), x1.0 for
# never-ratified/aged. Per-cell timeout stays 720s (14d) /
# 1200s (steady 30d): a timeout is a finding, never raised to
# fit. Cueless/hostile p2 timed out at c37 (>720, day<5) vs
# 356/361s at c36 -- they run first in their segment beside a
# light cell so a repeat timeout salvages the rest.
GN_SEGMENT_CAP_S = 1800
GN_SEGMENT_BUDGET_S = 1650
GN_STREAMS = 2

# (label, arm-or-actor-variant, persona, seed, days, anchor_s, ratified)
_GN_CELLS = [
    # S1 anchors + fresh typical + shared
    ("S1", "typical_fresh", "p1-student", 999, 14, 440, True),
    ("S1", "typical_fresh", "p2-nurse", 999, 14, 360, True),
    ("S1", "typical-42", "p1-student", 42, 14, 445, True),
    ("S1", "typical-42", "p2-nurse", 42, 14, 375, True),
    ("S1", "shared", "p1-student", 7, 14, 385, True),
    ("S1", "shared", "p2-nurse", 7, 14, 405, True),
    # S2 ignorer + cold + fresh ignorer (never-ratified light)
    ("S2", "ignorer-42", "p3-freelancer", 42, 14, 690, True),
    ("S2", "ignorer-42", "p4-parent", 42, 14, 610, True),
    ("S2", "cold_ignorer", "p1-student", 7, 14, 300, False),
    ("S2", "cold_ignorer", "p2-nurse", 7, 14, 300, False),
    ("S2", "ignorer_fresh", "p3-freelancer", 999, 14, 300, False),
    ("S2", "ignorer_fresh", "p4-parent", 999, 14, 300, False),
    # S3 GD both readings + caps_x1 p1
    ("S3", "shared_cueless_zero_provenance_adapter",
     "p2-nurse", 2027, 14, 605, True),
    ("S3", "shared_cueless_zero_provenance_adapter",
     "p1-student", 2027, 14, 540, True),
    ("S3", "shared_cueless_zero_provenance",
     "p1-student", 2027, 14, 560, True),
    ("S3", "shared_cueless_zero_provenance",
     "p2-nurse", 2027, 14, 535, True),
    ("S3", "caps_x1", "p1-student", 2027, 14, 440, True),
    # S4 claim owner/mistaken/undo
    ("S4", "claim_owner", "p1-student", 7, 14, 490, True),
    ("S4", "claim_owner", "p2-nurse", 7, 14, 435, True),
    ("S4", "claim_mistaken", "p1-student", 7, 14, 490, True),
    ("S4", "claim_mistaken", "p2-nurse", 7, 14, 465, True),
    ("S4", "claim_undo", "p1-student", 7, 14, 460, True),
    ("S4", "claim_undo", "p2-nurse", 7, 14, 485, True),
    # S5 timeout-risk p2s first + claim/shared rubberstamp
    ("S5", "shared_cueless", "p2-nurse", 7, 14, 720, True),
    ("S5", "shared-hostile", "p2-nurse", 7, 14, 720, True),
    ("S5", "claim_rubberstamp", "p1-student", 7, 14, 500, True),
    ("S5", "claim_rubberstamp", "p2-nurse", 7, 14, 465, True),
    ("S5", "shared_rubberstamp", "p1-student", 7, 14, 415, True),
    ("S5", "shared_rubberstamp", "p2-nurse", 7, 14, 385, True),
    # S6 cueless/hostile/rubberstamp p1 + shared-rubber p2
    ("S6", "shared_cueless", "p1-student", 7, 14, 650, True),
    ("S6", "shared-hostile", "p1-student", 7, 14, 650, True),
    ("S6", "shared-rubberstamp", "p2-nurse", 7, 14, 550, True),
    ("S6", "shared-rubberstamp", "p1-student", 7, 14, 450, True),
    ("S6", "rubberstamp", "p1-student", 7, 14, 450, True),
    ("S6", "rubberstamp", "p2-nurse", 7, 14, 430, True),
    # S7 steady pair + aged filler
    ("S7", "steady_ratified_ignorer_30d",
     "p3-freelancer", 2027, 30, 845, True),
    ("S7", "steady_ratified_ignorer_30d",
     "p4-parent", 2027, 30, 700, True),
    ("S7", "steady_ignorer_30d", "p3-freelancer", 2027, 30,
     290, False),
    ("S7", "steady_ignorer_30d", "p4-parent", 2027, 30, 275, False),
    ("S7", "aged-90d", "p1-student", 7, 90, 75, True),
    ("S7", "aged-90d", "p2-nurse", 7, 90, 60, True),
    # S8 never-ratified + caps p2 + hostile plain
    ("S8", "hostile", "p1-student", 7, 14, 500, True),
    ("S8", "hostile", "p2-nurse", 7, 14, 500, True),
    ("S8", "caps_x1", "p2-nurse", 2027, 14, 440, True),
    ("S8", "ignorer_never_ratified", "p3-freelancer", 123, 14,
     300, False),
    ("S8", "ignorer_never_ratified", "p4-parent", 123, 14,
     300, False),
]


def gn_makespan_s(cells, *, streams: int = GN_STREAMS) -> float:
    """LPT list-scheduling makespan: longest predicted first."""
    loads = [0.0] * streams
    for cell in sorted(cells, key=lambda c: -c["predicted_s"]):
        i = loads.index(min(loads))
        loads[i] += cell["predicted_s"]
    return max(loads) if loads else 0.0


def gn_segments() -> list[dict]:
    """All-arm smoke segments, each predicted <= budget.

    Queue order inside a segment is longest-predicted-first so
    the 2-stream pool starts heavy cells immediately; the
    driver must not re-queue short cells ahead of them.
    """
    segments: dict[str, list[dict]] = {}
    for seg, arm, persona, seed, days, anchor, ratified in _GN_CELLS:
        predicted = round(anchor * (0.85 if ratified else 1.0))
        segments.setdefault(seg, []).append({
            "segment": seg, "arm": arm, "persona": persona,
            "seed": seed, "days": days, "anchor_s": anchor,
            "predicted_s": predicted,
            "timeout_s": 1200 if days == 30 else 720,
            "label": f"{arm}-{seed}-{persona}",
        })
    out = []
    for seg in sorted(segments):
        cells = sorted(segments[seg],
                       key=lambda c: -c["predicted_s"])
        makespan = gn_makespan_s(cells)
        if makespan > GN_SEGMENT_BUDGET_S:
            raise ValueError(
                f"GN segment {seg} predicted {makespan:.0f}s > "
                f"budget {GN_SEGMENT_BUDGET_S}s: split it, do "
                "not raise the cap")
        out.append({"segment": seg, "cells": cells,
                    "predicted_makespan_s": makespan,
                    "cap_s": GN_SEGMENT_CAP_S,
                    "streams": GN_STREAMS})
    return out


# ---- SS segment design (c38 measured walls, stall-breaker era) ----
# GN anchors were c37 segment-elapsed x0.85 projections; c38
# measured the real thing (RESULTS-smoke-c38.md): completed cells
# 284-503s wall (14d ratified), steady-ratified 849-939s (30d),
# segment walls S1 ~1415 (VM restart), S2 865, S3 1425 (caps
# timeout), S7 1005 salvage. SS anchors = c38 evidence
# wall_seconds + ~30s boot/evidence where a score exists;
# claim/caps/cueless/hostile/rubber cells hung at day 0 in c38
# (no score) so their anchors are labelled estimates from the
# nearest completed neighbour (shared/typical class) until the
# SS verification segment measures them (2026-12-27:
# claim_undo 356/359, claim_rubberstamp p1 509, hostile p2
# 360, cueless p2 333, caps_x1 p1 386, claim_owner/mistaken
# p1 ~420 pair -- those anchors are now measured). Predicted = anchor
# (no optimism factor: GN's x0.85 under-predicted steady by
# ~35%). Grouping unchanged from GN (shape was not the failure;
# the day-0 stall + silent timeout were). Streams is a parameter
# so the driver can measure 2 vs 3 vs 4 on the same design;
# budget check applies at the requested stream count.
_SS_ANCHORS = {
    # (arm, persona): (anchor_s, measured_in_c38)
    ("typical_fresh", "p1-student"): (501, True),
    ("typical_fresh", "p2-nurse"): (431, True),
    ("typical-42", "p1-student"): (514, True),
    ("typical-42", "p2-nurse"): (412, True),
    ("shared", "p1-student"): (438, True),
    ("shared", "p2-nurse"): (389, True),
    ("ignorer-42", "p3-freelancer"): (533, True),
    ("ignorer-42", "p4-parent"): (451, True),
    ("cold_ignorer", "p1-student"): (149, True),
    ("cold_ignorer", "p2-nurse"): (167, True),
    ("ignorer_fresh", "p3-freelancer"): (179, True),
    ("ignorer_fresh", "p4-parent"): (143, True),
    ("shared_cueless_zero_provenance_adapter", "p2-nurse"): (396, True),
    ("shared_cueless_zero_provenance_adapter", "p1-student"): (437, True),
    ("shared_cueless_zero_provenance", "p1-student"): (347, True),
    ("shared_cueless_zero_provenance", "p2-nurse"): (314, True),
    ("steady_ratified_ignorer_30d", "p3-freelancer"): (969, True),
    ("steady_ratified_ignorer_30d", "p4-parent"): (879, True),
    ("steady_ignorer_30d", "p3-freelancer"): (235, True),
    ("steady_ignorer_30d", "p4-parent"): (324, True),
    ("aged-90d", "p1-student"): (75, True),
    ("aged-90d", "p2-nurse"): (75, True),
    # c38 day-0 hang: no score, neighbour-class estimates.
    ("caps_x1", "p1-student"): (386, True),
    ("caps_x1", "p2-nurse"): (430, False),
    ("claim_owner", "p1-student"): (420, True),
    ("claim_owner", "p2-nurse"): (410, False),
    ("claim_mistaken", "p1-student"): (421, True),
    ("claim_mistaken", "p2-nurse"): (430, False),
    ("claim_undo", "p1-student"): (356, True),
    ("claim_undo", "p2-nurse"): (359, True),
    ("shared_cueless", "p2-nurse"): (333, True),
    ("shared_cueless", "p1-student"): (460, False),
    ("shared-hostile", "p2-nurse"): (360, True),
    ("shared-hostile", "p1-student"): (460, False),
    ("claim_rubberstamp", "p1-student"): (509, True),
    ("claim_rubberstamp", "p2-nurse"): (430, False),
    ("shared_rubberstamp", "p1-student"): (440, False),
    ("shared_rubberstamp", "p2-nurse"): (410, False),
    ("shared-rubberstamp", "p2-nurse"): (410, False),
    ("shared-rubberstamp", "p1-student"): (440, False),
    ("rubberstamp", "p1-student"): (450, False),
    ("rubberstamp", "p2-nurse"): (420, False),
    ("hostile", "p1-student"): (460, False),
    ("hostile", "p2-nurse"): (440, False),
    ("ignorer_never_ratified", "p3-freelancer"): (180, False),
    ("ignorer_never_ratified", "p4-parent"): (160, False),
}


def ss_segments(streams: int = 2) -> list[dict]:
    """SS segments: GN grouping, c38-measured anchors, no optimism.

    Predicted makespan must fit the 1650s budget at the requested
    stream count; a design that only fits by raising streams
    beyond the measured-safe count is a finding, not a plan --
    the caller records which stream count was proven safe.
    """
    segments: dict[str, list[dict]] = {}
    for seg, arm, persona, seed, days, _anchor, _ratified in _GN_CELLS:
        anchor, measured = _SS_ANCHORS[(arm, persona)]
        segments.setdefault(seg, []).append({
            "segment": seg, "arm": arm, "persona": persona,
            "seed": seed, "days": days, "anchor_s": anchor,
            "anchor_measured": measured,
            "predicted_s": anchor,
            "timeout_s": 1200 if days == 30 else 720,
            "label": f"{arm}-{seed}-{persona}",
        })
    out = []
    for seg in sorted(segments):
        cells = sorted(segments[seg],
                       key=lambda c: -c["predicted_s"])
        makespan = gn_makespan_s(cells, streams=streams)
        if makespan > GN_SEGMENT_BUDGET_S:
            raise ValueError(
                f"SS segment {seg} predicted {makespan:.0f}s > "
                f"budget {GN_SEGMENT_BUDGET_S}s at {streams} "
                "streams: split it, do not raise the cap")
        out.append({"segment": seg, "cells": cells,
                    "predicted_makespan_s": makespan,
                    "cap_s": GN_SEGMENT_CAP_S,
                    "streams": streams})
    return out
