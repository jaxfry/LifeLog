# DQ — MODEL-ON MEASUREMENT PATH

Worktree `mega-impl-dq`, base `935a1f0` (integration-24/c24 candidate).
Local/synthetic only, nothing pushed, no real key, no egress, no sim
run, no full suite. Gate **0/20 honest**.

Panel #1 objection: intended config never run — smoke c24 ran DI
OFF-BY-DEFAULT, labeller never injected (R17), memory synthesis
env-only default-off, cheap model unmeasured, arm-B packs unrun
c17–c24. DQ builds the path; it does not claim the measurement.

## What shipped

1. **Harness ratified-DI option** (`megaloop/sim/harness2/model_on.py`
   + `runner.py --model-on off|fake|cheap`, default `off`):
   - `off`: OFF-BY-DEFAULT label in evidence/score/report; all
     provider keys cleared pre-import (a stray manager-shell key can
     no longer egress from a synthetic cell — c24 runner cleared
     general keys but not `DEEPSEEK_API_KEY`).
   - `fake`: ratification call at cold start (`POST
     /api/v1/model/ratification`, all lanes asserted enabled or the
     cell fails), synthetic `FakeCheapClient` at the model points —
     nightly adjudication (echoes L2 seed, abstains merges),
     extraction (abstains), stakes (tier B), brief phrasing,
     structure labeller, ask checker, memory synthesis — via the
     production factories/entries, daily 23:50 tick (production
     cron/interval compressed, labelled). Ratification/walls/ledger/
     caps all bind; only transport is fake. Label:
     `MODEL-ON-RATIFIED/FAKE-CLIENT (…NOT cheap-model quality)`.
   - `cheap`: ratified + real configured model, keys from environment
     only (refuses to start labelled-cheap with no DeepSeek key;
     value never printed), nothing injected. Only mode whose quality
     numbers are cheap-model numbers. Reader/assistant stand-ins
     remain in all modes (`standin_reader_assistant: true`).
   - Evidence carries mode+label, lane enablement/source/state,
     egress/complete/queue/withheld counts by purpose, fake calls by
     purpose, `label_source=llm` count. DJ scorer/gates unchanged.
   - Arm-B c24 protocol (`megaloop/sim/ARM-B-C24.md`): p1/p2 typical,
     p3/p4 ignorer, 14d seed 42, frontier-labelled, worker prompt +
     `validate_arm_b_response` schema = exactly what
     `experimental/scorer.py` reads (scorer-ready), pack build =
     manager step in shared tree.
2. **Labeller wired in production** (R17): `surface_proposals`
   default (`labeller=None`, every production caller — nightly,
   triggers, `/inference/run`, worker, inbox) resolves
   `resolve_production_labeller`: nightly-adjudication lane enabled
   for the owner + configured client, else deterministic. Callable =
   injected, `False` = forced deterministic. Cap-check before
   egress-ledger row (`structure_labelling` purpose), strict JSON
   parse, sensitive/user-named never reach it (existing request
   builder). No caller injects anything anymore; none needs to.
3. **Memory synthesis in the bundle**: sixth lane
   `memory_synthesis`, flag `AUTOMATIC_MEMORY_SYNTHESIS_ENABLED`
   tri-state (unset=auto). Default-on after ratification like DI
   lanes, per-lane switch, env hard-off wins. Consent scope: an old
   five-lane ratification does **not** silently gain synthesis
   (`not_in_ratified_bundle`); re-ratify or explicit lane switch-on.
   Consolidation resolves per owner (unratified scopes stay pending,
   wider fetch so they cannot starve enabled owners); status shows
   the lane with general-provider egress text and per-lane
   `model_configured` — DeepSeek key no longer readies ask/synthesis
   (`partial_no_key` overall, DI pin updated).

## How the next smoke runs model-on ≤30 min

Manager first syncs `runner.py` + `model_on.py` +
`tests/test_harness2.py` to the shared `megaloop/sim/` tree (DJ
pattern; DQ touched only the worktree copies). Then, per arm-cycle
(SMOKE-DESIGN §7 budget unchanged):

```
# freeze candidate, manifest, BOARD (2m) as SMOKE-DESIGN §6
timeout 720 <venv>/python -m harness2.runner persona \
  --persona p1-student --days 14 --seed 42 --actor typical \
  --profile typical --model-on fake \
  --server <abs frozen server> --out runs/smoke-<candidate>-typical-modelon-fake
# p2-nurse in parallel; arm-B packs p1/p2 in parallel (ARM-B-C24.md)
# score + report (8m): DJ gates + model_on evidence block verbatim
```

Fake adds ~no wall (in-process scripted client; c24 cells were
484–537s). That run proves intended-config wiring/ask-load/ledger.
Cheap quality run is the identical command with `--model-on cheap`
and keys in env — wall is now a measurement (extraction ≤50
captures/day sweep, labeller ≤12/day, nightly/stakes/phrase/ask
1/day, synthesis ≤20 scopes/day; caps may `budget_cap`, counted in
evidence). Per-cell `timeout 720` and 35-min lane kill stand: a
cheap cell that times out is a finding, salvaged partial, never
relaunched bigger. Ignorer cycle = p3/p4 + their packs, same shape.

## Tests (targeted only)

- New `server/tests/test_dq_model_on.py`: **7 passed** (production
  labeller ratified/unratified/env-hard-off, synthesis bundle +
  consent scope + switch, consolidation per-owner gating, status
  honesty).
- Neighbours: DI defaults 8 + DK gates 10 + CC usability 13
  (2 pins updated: six lanes, `partial_no_key`), connected
  longitudinal-synthesis 2 — **all passed** after pin updates.
- Harness pure checks (labels, fake shapes, arm-B validator):
  passed by direct import; full `harness2/tests` (18 incl. 3 new DQ)
  runs in the shared tree after manager sync — not run here, no sim.
- `py_compile` runner/model_on clean. No ruff in bf venv.

## Residuals / honest limits

- Cheap-model quality still unmeasured — DQ makes it runnable and
  labelled, it does not run it (no key/egress in this lane).
- Fake echo precision mirrors the deterministic seed by construction;
  never cite it as model quality. Extraction fake abstains, so
  extraction-card paths are unit-covered, not smoke-covered, in fake.
- Arm-B pack build (14d L3/L1/L2/questions) is a manager/shared-tree
  step; protocol + prompt + validator + scorer command are ready,
  packs themselves not built here.
- Synthesis/ask general-provider quality and cost remain whatever
  provider is configured; status now says so per lane instead of
  collapsing into the DeepSeek key flag.
- Ratification export/import still unchecked (DI residual, now six
  lanes + scope list in audit detail).
