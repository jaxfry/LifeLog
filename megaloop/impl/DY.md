# DY — INTERPRET CALL-COUNT (batch / cache / dedupe)

Worktree `mega-impl-dy`, base `e93515a` (integration-27).
Local/synthetic only, no push, no live probe (mock-only lane; the
mechanisms are deterministic). Gate **0/20 honest**.

Context: c27 model-on cells 72–75 calls, interpret 46–48 of them.
Extraction/labeller already batched (DV); incremental interpretation
still ran once per event-hour DirtyScope.

## What shipped

- **Per-batch coalescing** (`queue_mature_scopes`): plain event-hour
  scopes that mature into the same drain merge into one run when
  owner + privacy fingerprint (area/sensitivity at record time) +
  exact area set all match. Caps: ≤24 source refs, ≤72h occurred
  span; overflow stays pending for the next drain. Whole-document
  and explicitly requested reconsideration scopes never merge.
  Merged-away scopes resolve into the primary (refs kept for audit,
  source→primary dependency rows added, so privacy invalidation
  reaches the batch; a cancelled primary requeues its full ref list,
  no source lost). Grounding unchanged: bundle items keep
  span_id/source_id/authorship, proposals still quote-grounded per
  capture, one reading per capture.
- **Identical-content cache**: bundle fingerprint over evidence
  text + occurrence window + source type + authorship (row ids
  stripped). A completed, fully-processed prior run with the same
  fingerprint, privacy key, and area closes the scope with zero
  calls / zero egress / zero usage (`coverage=cached`, capture
  reading completed). Same words on a different day hash differently
  and re-read (new occurrence). Pre-DY runs carry no key, never hit.
- **No-op skip**: a scope whose sources are all covered by a prior
  processed run's source set closes as `already_interpreted`, same
  zero-call contract. Requested/whole-document scopes excluded from
  both skips; cache check runs before budget gates (a hit spends
  nothing, so it must not defer behind a cap).
- **Sensitive split**: bundle items are screened per item before
  the prompt is built. A blocked item (remote provider, category
  without consent) is withheld per capture — `model_withheld` ledger
  row targeted at the capture, reading status `withheld`, never in
  the prompt — instead of poisoning the whole batch at the
  AccountedModel choke point (which remains the backstop for
  known-context/user-context text; that path still raises
  `SensitiveEgressBlocked` uncaught, pre-existing). Local providers
  are not screened out. Partially withheld batches report
  `coverage=incomplete` + `withheld_items`, and never satisfy the
  cache/no-op keys for a full bundle.
- **Per-capture egress ledger**: a batched call writes one
  `model_egress` row per capture actually in the prompt (shared
  packet hash, `batch_size`, target capture id), the DV extraction
  contract, via `AccountedModel(egress_targets=...)` +
  `record_model_egress(batch_size/target_*)`. Withheld/deferred
  captures get no egress row. Usage stays one row per actual
  request; caps/consent gates unchanged and bind before the call
  (cap refusal defers the whole batch intact, obligation preserved).

## Expected effect (estimate, not a measured cell)

Interpret runs collapse from one-per-hour-bucket to
one-per-drain-per-privacy-scope (sim drains 3×/day), plus each
avoided run also avoids its tool-call/validation follow-up
requests. Realtime single captures are unchanged (no added quiet
delay — homework-photo latency untouched); the win is drain,
backlog, and import traffic, which is the c27 shape. Cache/no-op
only fire on duplicate ingestion and recovery requeues. Cheap-model
quality of larger bundles (proposals per run, output budget shared)
is unmeasured until the next smoke; bundle char cap still defers
overflow spans rather than truncating.

## Tests (D7 diet: targeted only, no full suite)

- `tests/test_dy_interpret_batch.py` (6): 3 hour-buckets → 1 job /
  1 call / 3 readings / 3 egress rows (one hash, batch_size 3) /
  1 usage row; privacy scopes never merge or mix; identical-content
  cache (0 calls/egress, different-day re-reads); already-interpreted
  subset no-op; sensitive item withheld per capture, batch proceeds
  without it in the prompt; cap refuses batch pre-call/pre-egress
  with obligation intact.
- Affected suites: incremental + DV + integration27 **41 passed,
  2 skipped**; CN egress + DL sensitive **24 passed**. Borrowed
  venv (mega-impl-bf), serial. `git diff --check` clean.
