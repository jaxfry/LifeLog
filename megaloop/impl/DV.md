# DV — MODEL-ON LATENCY / CALL COUNT

Worktree `mega-impl-dv`, base `dbf6dcb` (integration-26).
Local/synthetic, helper-only, pinned
`accounts/fireworks/models/deepseek-v4p1-flash-1214`. No sim, no
full suite (per lane scope).

## Probe (live, synthetic only, cost labelled)

Tiny prompt, max 512: baseline 1.34s/29 reasoning tok; 
`reasoning_effort="none"` 1.01s/**0 reasoning tok**, content valid;
`"low"` 1.76s/21 tok. Synthetic nightly packet (120 evidence items,
8.4k chars): baseline max 8192 = **31.2s, finish=length, truncated
JSON, 6939 reasoning tok, $0.0054** (the c26 empty-content failure,
reproduced); none/max 4096 = **3.45s, valid JSON, 10 structures,
649 out tok, $0.00086**; low/max 4096 = 10.2s, valid, $0.0019.
End-to-end through updated helper+client: 1.5s, $0.0000055.
Total probe spend ≈ $0.0083. Quality at effort-none beyond
valid-JSON/structure count is unmeasured — smoke decides.

## What shipped

- **Reasoning off by default**: `FIREWORKS_REASONING_EFFORT=none`
  (validated none|low|medium|high, bad value refused). Helper
  takes effort as argv[4] + temperature 0; updated live helper
  (`~/workspace/custom-connectors/custom.fireworks/bin/chat.py`)
  and repo copy `scripts/fireworks_chat.py`. An old helper ignores
  argv[4] (reasoning stays on) — update it or latency returns.
  Reasoning-on restores the 2000 max_tokens floor.
- **Per-purpose budgets** (`model_layer.PURPOSE_MAX_TOKENS`, purpose
  threaded through every cheap lane; purpose-less injected fakes
  still work via signature dispatch): nightly 4096, extraction
  1536, extraction-batch 3072, labeller 768, stakes 768, brief
  1024 — all under the configured 8192 ceiling, was flat 8192.
  DeepSeek-direct also sends the budget (its reasoning switch is
  unverified, not sent).
- **Labeller batched**: up to 12 waiting clusters = **1 call**
  (one egress/usage row), was up to 12 sequential. Lone request
  keeps the single prompt/path. Injected single labellers run at
  bounded concurrency 4. Already model-labelled clusters are
  skipped (was re-labelled every surface run).
- **Extraction batched**: sweep prepares/walls each capture as
  before, then **1 call per ≤8 same-owner captures**
  (`bn-extraction-batch-v1`); egress row per capture with the
  actual batch prompt hash before the call, usage recorded once.
  Quote/date grounding re-checked per capture, so cross-capture
  bleed downgrades to a card; a dropped index queues, never
  completes empty. Lone capture keeps the single path.
- **Identical-packet caches** (zero calls, zero egress rows):
  nightly packet hash + prompt version already completed →
  `status=cached`; brief admitted set unchanged (title|due hash +
  prompt version) → lines revalidated locally, `model_cached`.
  Stakes/extraction dedupe already existed.
- Harness fake answers both batch shapes; purposes recorded on
  fake clients + Fireworks `calls` metadata.

## Target arithmetic (estimate, not a measured cell)

14d persona, reasoning-none latencies from probe: nightly
14×3.5s ≈ 49s, stakes 14×~1s, brief mostly cached, extraction
batches ~14×1.5s, labeller batches a few×1.5s → **≈90s model
time, under the 180s target**, vs c26 ~136 calls/19 persona-days
at p50 3.15s/p95 11s sequential with ~half the nightly replies
empty. Call count also drops: labeller ≤12→1 per surface run,
extraction ≤8→1 per sweep chunk, cached nights/briefs → 0.

## Tests (mock + probes above)

- `tests/test_dv_latency.py` (8): effort/budget reach helper,
  reasoning-on floor + bad effort refused, nightly packet cache,
  labeller batch/skip/concurrency bound, batch grounding +
  dropped-index queue, sweep batching + per-capture ledger,
  brief cache.
- Affected suites green: DV+DU 14, BU/DQ/DI/BN/BQ/BF/AQ 71,
  CC+CZ1 26. DU floor test updated for reasoning-off default.
- Harness2 tests cannot collect in this worktree (partial tree:
  `faults/renderers/standins/world` absent, pre-existing); fake
  batch shapes verified by direct import instead.
