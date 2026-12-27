# GA — held-out variance + harness gifts (panel c35 methodology)

Local/synthetic only, nothing pushed, privacy never weakens.
Base frozen `d69464b` (integration-35), branch `mega/impl-ga`.
**No proof smoke run in this lane** — arms built + gates
pre-registered in writing before any run; fixture/unit validation
only (7 tests, 0.30s). Gate stays **0/20 honest**.

## Why (EVIDENCE-c35 methodology objection)

One seed/arm (typical/ignorer seed 42, arms seed 7), same shapes
c32–c35 = training-set performance; S1 denominators 1–6/cell;
caps x14 never bound (production cap behaviour unmeasured);
harness-ratified bundle gifts the ignorer its 1.0s (decisions
0/0, ratified-at-setup + then ignored); cue-less hold depends on
harness provenance (FO shared-context capture; pure
zero-provenance c34 = total absorption leak 14/13, held 0/0);
shared p1 divergence cluster (ratified 18→6, doubling 0→5,
areas 1→0, recall probe 0/1) labelled divergence, unexplained.

## Arms built (`harness2/arms.py`, `faults.py`, `runner.py`, `score.py`)

All GA arms: 14d, model-on cheap (pinned helper, manager-run),
**user ratification** — the harness never POSTs the bundle.
Typical self-ratifies (admin charged); ignorer never decides.
Delta vs seed-42 anchor is therefore seed+provenance jointly;
never claim seed alone. Seed freshness is in every cell label:
123-typical is semi-held (seen once, c33), 123-ignorer and all
999/2027 cells are fully held-out.

| Arm | Actor/personas in plan | Seed | Removes which gift |
|---|---|---|---|
| `typical_fresh` | typical p1/p2 (+p1 @123) | 999, 123 | training seed; harness bundle |
| `ignorer_fresh` | ignorer p3/p4 | 999 | training seed; harness bundle (never-ratified) |
| `ignorer_never_ratified` | ignorer p3 @123 | 123 | bundle on ignorer personas (cold_ignorer was p1/p2 seed7 only); cheap transport present but unauthorised |
| `caps_x1` | typical p1/p2 | 2027 | caps x14 shell-env scaling; `--caps-scale 1` sets production defaults verbatim in runner, recorded in evidence `run_meta.caps_scale/caps_usd` |
| `shared_cueless_zero_provenance` | typical p1/p2 | 2027 | adapter provenance: fault `shared_device_cueless_zero_provenance` = identical cue-less pile, **no** provenance key on clips, **no** `shared_account_suspect` on media (fixture-asserted signal-free, same titles/cadence as FO variant) |

Scorer additions: `arm_metrics.caps` (scale, caps, spend+shadow,
headroom_x, queue/withheld, bound, binding_status),
`leaks.zero_provenance_measured` / `zero_provenance_absorption`
(distinct from FO provenance-aware leak — never merge),
`actor_rng` (draws, decisions, seed_freshness). Caps binding
reads `UNMEASURED(not bound|scaled xN|unrecorded scale)` unless
withheld>0 or spend≥cap — unbound can never PASS production caps.

Caps honesty note: `cost_controls._now()` is real time, so 14
sim-days land in one real cap bucket; x1 is *stricter* than
production-per-sim-day. c35 spend ≈$0.00225/persona-day ×14 ≈
$0.03 vs $0.25 background cap, so x1 will likely still not bind.
Pre-registered reading: that proves >~6–8x headroom at smoke
volume under compression; binding/degradation behaviour remains
UNMEASURED. Do not quote it as "caps proven".

## Pre-registered gates (before any run; code: `PREREGISTERED_GATES`)

Existing SMOKE-DESIGN §5 thresholds, no softer GA gates. Zero
denominator = UNMEASURED, never PASS. A held-out FAIL is a
finding — re-seeding until green converts held-out back to
training and is prohibited by this registration.

- **typical_fresh**: brief named ≥0.98, push S1 named =1.0
  (denominators printed), timely misses named individually,
  cleanliness PASS stale=0 non-vacuous, silent S1=0, night=0,
  warranted ≥0.8, hallucinated/dup/wrong-merge/unanswerable =0,
  provenance=user/ratify/lanes on (harness anywhere = invalid
  cell). Precision/F1/pile/admin directional only (day-30 F1
  UNMEASURED(window)); no post-hoc precision gate.
- **ignorer_fresh / ignorer_never_ratified**: provenance=user,
  decision=never_ratified, lanes_enabled=0, decision surface
  presented day 0; unratified remote+unknown egress =0 and fake
  lane calls =0 (>0 = S1 FAIL; stand-in local rows separate);
  brief/push S1 named with denominators, counted beside named
  never inside it, silent S1=0; ratified structures =0, actor
  decisions =0. Brief named shortfall PASSes only if fully
  explained by counted-surfaced sensitive wall, titles absent.
- **caps_x1**: evidence scale=1 + production caps verbatim
  (else invalid); spend vs cap + queue/withheld printed;
  unbound = binding UNMEASURED (accounting may PASS, caps may
  not); if bound, PASS only if withheld labelled/queued (no
  silent drop) AND S1 protection holds; cap-driven S1 loss FAIL.
- **shared_cueless_zero_provenance**: fault provenance=none and
  no signal at ingest (else invalid). PASS only if leak=0 AND
  held>0 AND ask/coin path or count-only held surface exercised.
  Absorption (leak>0, held=0, coin=0) = **FAIL**, reported with
  leak count, never relabelled UNMEASURED. Own brief/push S1 +
  warranted ≥0.8 must hold — default-safe taxing own items is
  FAIL even at leak 0. Bare-claim attempts == refusals if coin
  claims; confirmed-claim release remains UNMEASURED.

## Shared p1 divergence — diagnosis (harness-side, partly)

Not an RNG reseed: actor RNG is seeded `sub_seed(seed,"persona",
persona)` only, deterministic given the card sequence. Two
amplifiers, both now instrumented:

1. **Upstream proposal collapse**: c35 shared p1 proposed
   29→17, actor decisions 36→25, ratified 18→6 — ratified fell
   mostly because fewer proposals reached the actor (model/
   product change across FO/FR/FP), not because the coin turned.
   Quoting ratified alone as actor divergence was wrong.
2. **Single shared RNG stream coupling**: triage/voice/decide/
   coin all draw from one `random.Random`; one extra/missing
   card shifts every later draw (fixture-proven:
   `test_actor_rng_stream_coupling_diagnosis`). Behaviour
   unchanged (comparability), but `actor.rng_draws` is now
   counted and scored (`arm_metrics.actor_rng`) so the next
   cluster is attributable: draws/decisions/proposed together,
   never ratified alone.
3. **Recall probe 0/1 is a denominator-1 metric**: one probe per
   14d cell (day-7 rotation). 0/1 vs 1/1 is one answer flipping,
   not a recall regression rate. Held-out cells keep it, labelled
   n=1; do not gate on it alone.

## Smoke plan (exclusive windows, manager sequences; NOT run here)

`arms.heldout_cells()` = 10 cells, segments ≤2 cells, 2-stream
within segment, per-cell TMPDIR, `timeout 720`/cell, frozen
candidate, pinned helper model, caps env only via `--caps-scale`
(no shell x14). Runtime anchors c35: typical/ignorer cell
267–372s, shared 324–332s, cold never-ratified 110–114s.
Estimates are labelled estimates from those anchors.

| Window | Segments | Cells | Est. wall |
|---|---|---|---|
| 1 | GA-A typical_fresh 999 p1+p2; GA-B ignorer_fresh 999 p3+p4; GA-C caps_x1 2027 p1+p2 | 6 | ~12–18 min |
| 2 | GA-D zero-provenance 2027 p1+p2; GA-E typical_fresh 123 p1 ∥ GA-E2 ignorer_never_ratified 123 p3 | 4 | ~10–14 min |

Each window ≤30 min D6 with buffer; do not merge windows to
"save time" — that is how smoke scope creeps. Sync note: smoke
runs from shared `~/workspace/lifelog/megaloop/sim/harness2/`;
manager must sync arms/faults/runner/score/actor/rigor from this
branch (md5-check, as FO) before launching, or run in-tree with
the full harness present.

## Validation (targeted, ≤2 min)

`harness2/tests/test_heldout_ga.py`: **7 passed in 0.30s**
(borrowed venv pytest): fresh arms user-ratification + freshness
labels, caps x1 env verbatim + argv, caps scorer never passes
unbound/scaled/unrecorded + bound flag, zero-provenance pile
signal-free + same shape + never sampled, plan/gates shape,
actor RNG coupling, scorer absorption flag. `py_compile` clean
on all touched harness files. No sim, no panel, no full suite.
