# INTEGRATION-27 — DV (latency/batching) + DW (synthesis/ask seam)

Local only, nothing pushed, synthetic only. Base `dbf6dcb`
(integration-26). Merged `--no-ff` sequentially: DV `ea54484` as
`eac9609`, then DW `0113db4` as `085b2c7`. Cross-wall fix
`ef89701` on top; this report commit is the tip. Gate **0/20
honest** — no sim, no reviewers, no full suite (D7 diet, targeted
only); manager freezes candidate next.

## Conflicts

None textual (sole overlap `test_du_fireworks.py` auto-merged:
DV floor update + DW honest-label update both kept). One semantic
seam, below.

## Cross-walls (`test_integration27_megaloop.py`, 4 tests, 1 red pre-fix)

1. **Reasoning-none helper argv x DW routes (red pre-fix):** DV
   made per-purpose `max_tokens` + `reasoning_effort=none` the
   helper contract (argv[3]/argv[4]), but DW's synthesis/ask calls
   passed no `purpose`, so `effective_max_tokens(None)` returned
   the flat 8192 ceiling DV exists to kill (reasoning-none still
   applied). Fix: `longitudinal_synthesis: 2048` (matches DW cap
   estimate 2000 out) and `ask_pipeline: 512` (lane estimate) in
   `PURPOSE_MAX_TOKENS`, purpose threaded at both DW call sites.
   Asserted on mock-helper argv: synthesis 2048/none, ask 512/none.
2. **Synthesis/ask caps+consent bind pre-helper:** sensitive
   synthesis withheld (0 calls, 0 egress, 1 withheld row); ask
   checker cap-refused before helper and egress row.
3. **Batch extraction ledger via real helper client:** 3 captures
   = 1 call (argv 3072/none), 3 egress rows (batch_size 3, one
   prompt hash), 1 usage row at measured cost; cap refusal =
   helper never invoked, no new egress, fresh captures
   `budget_capped`, none complete.
4. **Labeller batch via production resolver + helper:** 4 clusters
   = 1 call (argv 768/none), 1 egress row (batch_size 4), 1 usage
   row; cap refusal = 0 applied, deterministic labels stand, zero
   further calls/egress.

## Verification (D7 diet: targeted only, no full suite)

- Cross-walls + DV + DW + DU: **26 passed** (pre-labeller-fixture
  fix run; cross-walls alone 4/4 after).
- Targeted touched-surface batch (int27/26/25, DV, DW, DU, BN,
  BU, CC, CN, CZ1, DI, DQ), helper env exported to prove the
  conftest strip: **109 passed** in 19s serial (borrowed venv has
  no xdist; `-n 2` unavailable here, not a code failure).
- Harness synced to shared `megaloop/sim/`: DV `model_on.py`
  copied (md5-identical; `runner.py` already identical), harness
  tests **19/19** in shared tree.
- Web/iOS: 0 files touched. `git diff --check` clean. Ruff not in
  borrowed venv, not run.

## Smoke command (manager, frozen candidate)

Caps are production daily caps x14 (14 sim-days compressed into
one real day; label scaled caps in the report). p2-nurse in
parallel, same shape. Report the `model_on` evidence block
verbatim. A timeout is a finding, salvaged partial. Helper must
be the DV-updated one (argv[4] effort; an old helper ignores it
and reasoning/latency return). Expect vs c26: nightly replies
valid (reasoning-none, 4096), synthesis egress + measured usage
instead of deferred ERRORs, ask verdicts instead of
`partial_no_key` queue spam, far fewer calls (labeller/extraction
batched, identical packets cached).

```
cd ~/workspace/lifelog/megaloop/sim
AI_BACKGROUND_DAILY_CAP_USD=3.50 \
AI_PURPOSE_DAILY_CAP_INTERPRET_USD=2.10 \
AI_PURPOSE_DAILY_CAP_EXTRACT_USD=2.10 \
AI_PURPOSE_DAILY_CAP_BRIEF_USD=0.70 \
timeout 720 <venv>/python -m harness2.runner persona \
  --persona p1-student --days 14 --seed 42 --actor typical \
  --profile typical --model-on cheap \
  --fireworks-helper ~/workspace/custom-connectors/custom.fireworks/bin/chat.py \
  --server <abs frozen server> \
  --out runs/smoke-<candidate>-typical-modelon-cheap-fireworks
```

Cheap-model quality/cost/latency (incl. reasoning-none quality
beyond valid JSON, synthesis/ask quality) still unmeasured until
that smoke runs; gate 0/20.
