# DW — SYNTHESIS/ASK SEAM (helper routing + abstain-once)

Worktree `mega-impl-dw`, base `dbf6dcb` (integration-26).
Local/synthetic, nothing pushed. Gate **0/20 honest** — seam fixed
and mock-proven; cheap-model synthesis/ask quality still unmeasured
until the model-on smoke re-runs.

## Disease

Smoke (helper-only config): synthesis-deferred ERRORs 110/126
typical, 106/57 ignorer; summarization role unconfigured; ask
`partial_no_key` queued repeatedly. Cause: ask/synthesis were
general-provider-only lanes (DU residual), so every scope raised,
logged ERROR+traceback, retried in 1h, forever.

## What shipped

- **Helper routing**: synthesis (`memory_synthesis`) and the ask
  answered-checker (`ask_pipeline`) now run via
  `FireworksHelperModelClient` when `FIREWORKS_HELPER_PATH` is
  configured — pinned model, router refused, served-model verified
  by the client. General provider remains the fallback when no
  helper; neither configured = typed abstention, no silent reroute.
- **Walls binding on both**: sensitive-consent screen before egress
  (blocked = withheld ledger row, zero helper calls), nested caps
  before the egress-ledger row (cap refusal = no call, no egress
  row), content-free egress ledger before the call, measured
  cost/latency/served-model usage after. Synthesis keeps the
  deterministic exact-quote/hypothesis grounding gate on both
  transports; at most one repair attempt for an
  unparseable/ungrounded reply, transport failure abstains at once.
- **Abstain once, bounded queue**: known abstentions
  (unconfigured / budget cap / sensitive withheld / transport down /
  unusable reply) defer scopes with backoff (6h unconfigured+cap,
  24h withheld, 1h→24h doubling otherwise), one WARNING and one
  `model_queue` row per owner/reason/24h
  (`record_model_queue_once`, also used by ask generation — pending
  counts no longer inflate nightly). No ERROR/traceback for known
  abstentions; real bugs still ERROR, also backed off. Unconfigured
  scopes abstain before minting derivation attempts. A clean model
  completion records `model_run_complete` and clears the
  paused/queued label; deterministic summaries never claim it.
- **Honest labels**: `lane_model_configured` counts the helper for
  ask/synthesis, so helper-only config no longer reads
  `partial_no_key`; egress text names the pinned helper; ask queue
  reason names the abstention class (`model_unconfigured`, …)
  instead of generic unavailable. DU test updated to the new truth.

## Tests (targeted mock only, no sim, no full suite)

- New `server/tests/test_dw_synthesis_seam.py`: **8 passed**
  (pinned routing + ledger + measured usage; sensitive withheld and
  caps-before-call with zero helper invocations; one-repair bound;
  ask checker routing + unconfigured label; 3-scope unconfigured
  sweep = 0 ERROR, 1 warning, 1 queue row, 6h backoff, no attempts;
  helper consolidation completes + clears label; transport failure
  backs off without ERROR/retry; queue-once dedupe).
- Neighbours: DU+DQ+DI+BU+integration-13 **36 passed**;
  connected-intelligence+DW **13 passed** (injected-model seam
  preserved via construction probe); integration-25+CN **21
  passed**; durable-scope+CC in the same run as connected (17
  passed, 2 connected failures pre-probe-fix, then green above).
- Ruff on touched files: 2 pre-existing findings (ask_pipeline
  typing import, model_status import blank line), untouched.

## Residuals

- Synthesis/ask quality+cost on the pinned model unmeasured —
  next model-on smoke is the measurement; expect synthesis egress
  + measured usage rows and ask verdicts instead of deferred ERRORs.
- Prompt travels as helper argv (DU residual, unchanged);
  synthetic smoke only until a stdin-capable helper exists.
- Backoff means a newly configured transport is picked up within
  6h for already-deferred scopes (status label says why meanwhile).
