# EI — shared/hostile/cold-start smoke arms (harness)

Branch `mega/impl-ei`, base `56c3169` (integration-28), local/
synthetic/no-push. Inputs: panel R04/R06/R10/R15 — shared-device
and hostile behaviour unmeasured at candidate; ignorer cells
harness-ratified (DQ bundle POST on the ignorer's behalf), so
ignorer protection was measured for a user who had switched AI on
and then never triaged. Gate honest **0/20** — harness only, no
sim run, no product code touched.

Board: EI adds shared/hostile/rubberstamp/cold_ignorer smoke arms
(14d, 2 cells, seed7 option, budget-guarded) — cold ignorer runs
WITHOUT harness ratification, user decision measured, scorer wires
doubling/leaks/protection + contamination gate; harness 21/21.

## Arms (`megaloop/sim/harness2/arms.py`, SMOKE-DESIGN §10)

Single-variable vs the typical anchor, inside the ≤30min smoke
shape (14d, 2 cells, one arm per cycle; `smoke_cells` raises past
2 cells/14d instead of widening smoke — a 2-persona × 2-seed
matrix is a large sim under D6):

- `shared`: typical actor + `--faults shared_device` only.
  Caveat: `--faults` replaces the sampled fault set, so the cell
  carries shared-device instead of the sampled trio.
- `hostile` / `rubberstamp`: actor only (rubberstamp = daily yes
  to cards AND voice; hostile = daily yes to cards).
- `cold_ignorer`: ignorer + `--ratification user`. The harness
  does NOT POST `/model/ratification`. It records the cold-start
  decision surface (GET `/model/status`: presented/next_step, lane
  states, ratified flag) and the actor's own decision — ignorer =
  never decides, lanes stay off, label gains
  `USER-NEVER-RATIFIED`, and the daily model-lane tick still runs
  as the leak probe (production gates must abstain). Non-ignorer
  user-mode actors ratify at cold start, admin-charged
  (read+tap), provenance `user`.
- Multi-seed: seed rotation 42 → 7 → 123 per arm; `seeds=(7,)`
  × 2 personas or `seeds=(42, 7)` × 1 persona.

`--arm` sets actor/faults/ratification/days defaults in the
runner; explicit flags win. `--ratification harness` (default,
DQ behaviour) is now labelled `provenance="harness"` in
setup/model_on/run_meta evidence.

## Scorer (`score.py` `arm_metrics`, every cell)

- **Doubling**: duplicate proposals / obligations / commitment
  instances / inbox cards (kind+title; recurring same-title cards
  can false-positive — report-only, examples capped) / same-day
  duplicate named pushes, plus total.
- **Leaks**: shared-device markers (mirror `faults.SHARED_MARKERS`)
  per surface — structures, ratified structures, commitments,
  entities, life areas, brief days, pushes, recall answers.
  Inbox attribution cards naming the other person are correct
  quarantine, counted separately, never leaks. Plus canary,
  unratified model calls (fake calls + ask checker + egress;
  UNMEASURED when ratified or model-off), ratified-unmatched
  (hostile surface), wrong merges, decoy. Shared commitment/
  ratified leak and unratified calls enter the silent ledger S1;
  other shared attribution S2.
- **Protection**: S1 silent, brief/push named recall with
  denominators, counted-timely beside (never inside) named,
  warranted precision, night pushes, effective recall,
  provisional-briefed count, pending final.
- **Ratification**: provenance/decision/presented/day/lanes +
  `harness_ratified_ignorer_contamination`. New gates (UNMEASURED
  unless exercised): shared leaks = 0, unratified model calls = 0,
  ignorer not harness-ratified. Old-shape ignorer evidence now
  FAILs the contamination gate instead of being silently credited.
- `rigor.py`: `smoke_cells()` expansion, arm/ratification/model-on
  pass-through in `run_cell`, arm metrics in `headline()`.

## Tests

Harness tests **21/21** (19 existing + 2 EI: arm shapes/budget
guard/seed7/argv; scorer leaks/doubling/protection/contamination
incl. unratified-call S1 and old-shape contamination FAIL). Run
against an overlay of the shared `megaloop/sim/harness2` tree with
EI files on top (worktree tracks only the harness subset; no
pytest in VM, direct runner). `py_compile` clean; runner `--help`
shows `--arm`/`--ratification`. No sim run (per lane scope), no
full suite, product code untouched.

## Manager steps / smoke command

Sync to shared tree first (DJ/DQ pattern): `harness2/arms.py`
(new) + `runner.py` + `score.py` + `rigor.py` +
`tests/test_harness2.py` + `SMOKE-DESIGN.md`. Then per arm,
sequential arms, 2-stream, frozen candidate:

```
cd ~/workspace/lifelog/megaloop/sim
timeout 720 <venv>/python -m harness2.runner persona \
  --persona <p> --days 14 --seed 42 \
  --arm <shared|hostile|rubberstamp|cold_ignorer> \
  --model-on cheap --fireworks-helper <chat.py> \
  --server runs/.tmp/<candidate>-server \
  --out runs/smoke-<candidate>-<arm>
```

Seed-7 turn: same with `--seed 7`. Expectation to verify, not
assumed: cold_ignorer lanes_enabled=0 and unratified_model_calls=0
(any nonzero is a real egress-gate finding, S1 in scorer); shared
leak total 0 with quarantine cards present; hostile/rubberstamp
ratified_unmatched + doubling are the numbers the panel lacked.
