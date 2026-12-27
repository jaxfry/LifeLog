# DU — FIREWORKS MODEL-ON ADAPTER

Worktree `mega-impl-du`, base `14a2720` (integration-25).
Local/synthetic, nothing pushed. Gate **0/20 honest** — adapter
built and probe-verified; cheap-model quality still unmeasured
until the smoke below runs.

## What shipped

- **Product client** `server/app/services/fireworks_client.py`:
  `FireworksHelperModelClient` (ModelClient protocol, `remote=True`)
  calling only the operator-configured Secure Vault helper
  subprocess (`FIREWORKS_HELPER_PATH`); raw key never in process,
  env, argv, or ledger. Pinned
  `accounts/fireworks/models/deepseek-v4p1-flash-1214`
  ($0.15/$0.60 per 1M); `auto`/router refused at construction and
  served-model mismatch/missing raises `ModelUnavailable` — no
  router reply can be labelled pinned-cheap. `max_tokens` floor
  2000 (default 8192; reasoning burns it). Parses
  content/usage/provider-reported cost (computed at pinned rates
  if unreported)/latency/served-model into `ModelResponse`.
  Helper missing/nonzero/timeout/bad JSON/empty content all
  abstain loudly via `ModelUnavailable` (existing queue/banner
  paths); no silent retry, no provider fallback.
- **Clean seam**: `default_model_client()` prefers a configured
  helper over DeepSeek-direct, so nightly adjudication, capture
  extraction, stakes, brief phrasing, and the DQ production
  labeller all run Fireworks with zero caller changes.
  `key_configured`/status name the fireworks transport honestly;
  ask/synthesis remain general-provider lanes (`partial_no_key`
  when none configured, never silently rerouted).
- **Walls/ledger/caps unchanged and binding**: ratification,
  packet walls, sensitive-consent screening (tested: sensitive
  capture withheld, zero helper calls, zero egress rows without
  consent), egress-ledger row before every call, nested caps
  checked before the ledger row (tested: cap refusal = no helper
  invocation, no egress row, `budget_cap` queue row). Fireworks
  pre-flight estimates price at pinned rates, not cheap shadow.
  Measured cost/latency/served-model land on `AIUsage` rows
  (`pricing=measured`); caps enforce max(cost, shadow) as always.
- **Harness**: `--model-on cheap --fireworks-helper <chat.py>`
  (pinned `--fireworks-model` default). All provider keys cleared
  pre-import — helper subprocess is the only egress. Label:
  `MODEL-ON-RATIFIED/CHEAP-REAL (fireworks/accounts/fireworks/
  models/deepseek-v4p1-flash-1214; pinned, no auto router; …)`.
  Evidence gains `cheap_usage` (calls, tokens, measured cost,
  shadow cost, latency total/max, served models). Legacy
  DeepSeek-direct cheap path unchanged when no helper is given.
  Test conftest strips `FIREWORKS_HELPER_PATH` so a manager shell
  can never turn unit tests into live egress.

## Live probe (synthetic, labelled cost)

Two tiny synthetic probes, total **$0.0000609**:

1. Helper direct: served `deepseek-v4p1-flash-1214`, 51 in /
   21 out, usage.cost $0.00002025.
2. Through `FireworksHelperModelClient`: content
   `{"probe":"ok","synthetic":true,"lane":"DU"}`, served
   `deepseek-v4p1-flash-1214`, 55 in / 54 out, cost $0.00004065,
   latency 1485 ms, max_tokens 8192.

## Tests (targeted only, no sim, no full suite)

- New `server/tests/test_du_fireworks.py`: **6 passed** (parse/
  floor, computed cost, loud failures, transport precedence +
  status honesty, sensitive wall + ledger + measured usage,
  caps-before-call).
- Neighbours DQ+DI: **15 passed**.
- Harness pure checks (transport/label) pass by direct import;
  full `harness2/tests` runs in the shared tree after manager
  sync (worktree harness2 copy is partial, as in DQ).

## Exact smoke command for manager

Sync `runner.py` + `model_on.py` + `tests/test_harness2.py` to
shared `megaloop/sim/`; freeze a candidate containing DU as
`--server`. Caps below are production daily caps ×14: the cell
compresses 14 sim-days into one real day, so unscaled caps would
bind as a 1-day cap on a 14-day cell. Scaled caps preserve
per-sim-day cap semantics and still bind; label them in the
report. Drop the env prefix to measure unscaled-cap behaviour
instead (expect `budget_cap` queue rows late in the cell).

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

p2-nurse in parallel, same shape. Report the `model_on` evidence
block verbatim (label, lanes, egress/queue counts, `cheap_usage`
measured cost/latency/served models). A timeout is a finding,
salvaged partial, never relaunched bigger.

## Residuals

- Ask/synthesis quality/cost on Fireworks unmeasured — they are
  general-provider lanes and abstain in this config.
- Prompt travels as helper argv (helper interface); synthetic
  smoke only. A stdin-capable helper would remove argv exposure
  before any real-data use.
- Per-call subprocess + reasoning latency at extraction volume
  (≤50/day) is the smoke's wall-time measurement, not yet known.
