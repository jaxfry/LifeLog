# DX — DETERMINISTIC PIPELINE PERF (profile + behaviour-preserving cuts)

Worktree `mega-impl-dx`, branch `mega/impl-dx`, base `e93515a`
(integration-27). Local/synthetic, nothing pushed, no model calls
(deterministic stand-in, labelled). Gate **0/20 honest** — this lane
moves cell wall, not quality; cheap-model DJ gates remain unmeasured
until a model-on cell completes.

## Why

Smoke c27 model-on: typical p1/p2 timeout 720s at ~day11/10, ignorer
p3 timeout, p4 688s; model latency only 17–27% of wall. The
deterministic pipeline under contention is binding
(`sim/RESULTS-smoke-c27-*.md`).

## Profile (deterministic stand-in, labelled)

p1-student, 14d, seed 42, typical/typical, model off, single-stream,
server = this worktree. pyinstrument sampling (cProfile and py-spy
both distorted/killed — overhead ate the cell). Baseline wall
**287.8s** (user CPU 233s; day5 84s, day10 169s), under other-lane
contention (load ~3). Instrumented 7d cell: 85.1s, 29,027 SQL
statements, 47 sandbox subprocesses; SQL cursor time only ~21s —
the cost is query *count* (async thread-hop + ORM compile/hydration
per statement), import time, and subprocess spawns, not SQL itself.

Top hotspots (14d profile / 7d statement counts):

- Boot imports 41s/cell: litellm 15.2s, pydantic_ai 6.2s, via
  `ai_chat → assistant_context → retrieval → ai → litellm`.
- `depend()` SELECT 4,437/7d — the single most frequent statement —
  plus 1,895 INSERT+flush. SELECT-then-insert per dependency edge.
- `run_incremental_job` 43.8s: `Interpretation.model_json_schema()`
  regenerated twice per job (~6s), `_source_spans`/`_flood_selection`
  per-ref `target_visible` (recursive lineage CTE + policy select)
  *plus* a second redundant `lineage_permits(processing=True)` walk,
  `_known_context` retrieval, `_apply_proposals`.
- Sandbox normalization 23.2s: 95 `python -I` subprocess spawns/14d
  (~0.25s each, extension+SDK import per payload).
- `check_caps`: up to five `_spent()` calls = ten aggregate queries
  per model call (734 usage-sum + 735 reservation-sum statements/7d),
  each rescanning `ai_usage`.
- `count_tokens`: tiktoken encoding resolved per call (~2.7s).
- Recursive lineage CTE: 970 calls/7d, growing with history
  (upstream closure per target).

## What shipped (all behaviour-preserving, equivalence-tested)

1. **`depend()` one upsert** (`memory_dependencies.py`): single
   `INSERT ... ON CONFLICT DO NOTHING` on `uq_memory_dependency`
   (sqlite/postgres; SELECT-then-insert fallback elsewhere). Edge
   visible in-transaction exactly as after the old flush.
2. **Redundant lineage walks removed** (`incremental.py`, 3 sites:
   `record_evidence_change`, `_source_spans`, `_flood_selection`):
   `target_visible` already ran `lineage_permits(processing=False)`,
   strictly stronger than the `processing=True` walk that followed
   (private/excluded/capture/superseded verdicts are
   area-independent; processing only *relaxes* selected_areas).
3. **Bulk visibility in bundle/flood** (`incremental.py`):
   `_visible_ref_keys` groups scope refs by area and uses the
   existing equivalence-tested `visible_targets` bulk walk instead
   of a recursive CTE + policy lookup per ref.
4. **Lazy model imports** (`ai.py`): litellm/tiktoken/openai load at
   call sites / via PEP 562 `__getattr__` (test monkeypatching of
   `ai.litellm` still works — same module object). `app.main` import
   6.2s locally with litellm absent from `sys.modules`.
   `count_tokens` caches the tiktoken encoding per model.
5. **Schema/catalog caches**: Interpretation schema JSON (was twice
   per incremental job), note-reading schema prompt, tool catalog —
   all pure functions of model classes, computed once per process.
6. **`check_caps` two queries** (`cost_controls.py`):
   `_spent_slices` computes day/day-purpose/day-background/month/
   month-background (usage effective cost + live reservations) with
   conditional sums in two scans; breach order, cap names, and
   messages unchanged; no queries at all when no cap is configured.
   Preserved asymmetry: legacy NULL-surface usage counts as
   background, reservations only when explicitly background.

## Measured result

Same cell shape as baseline (p1 14d seed42 typical, deterministic
stand-in, single-stream): **287.8s → 157.9s wall (1.82x)**; user CPU
233s → 127s (1.83x, so not just lower contention — load was ~1.4
vs ~3, disclosed); day5 84→39s, day10 169→94s. 7d instrumented
midpoint: 85.1→68.4s, statements 29,027→26,207 (before bulk
visibility landed). **Score JSON identical to baseline on every key**
(inference/obligations/brief/push/recall/admin/errors/ingest/…;
only `wall_seconds` differs). Caveat: a 7d score diff earlier showed
list-ordering/place-label wobble (`street` vs `alder`) consistent
with pre-existing set-order nondeterminism; the 14d comparison was
exact.

**Target ≥2x not reached: 1.82x measured.** Honest ceiling with
behaviour-preserving, low-risk cuts; remaining wall is structural:

- `depend()` INSERTs still 12,340/14d (21% of statements). Next:
  session-scoped seen-set or `depend_many` batching — needs care
  with the three `MemoryDependency` delete sites
  (`reset_inputs`, capture_privacy, source_erase), rollback, and
  cross-session deletes; a missed edge is a privacy-invalidation
  miss, so it wants its own lane + tests.
- Recursive lineage CTE still 1,091 calls / 21.6s cursor time per
  14d from remaining single-target `target_visible` callers.
  `lineage_permits_many` seed-walk exists and is equivalence-tested
  against the CTE; delegating `lineage_permits` itself would make
  that test tautological — convert hot callers instead, or keep the
  CTE as reference and add a second oracle.
- Sandbox normalization ~23s/14d (95 spawns). Batching same-extension
  payloads into one sandbox call changes the isolation unit
  (extension sees multiple payloads of the same owner/extension in
  one process; per-item error isolation needed) — security-wall
  decision, not a perf-lane call.
- 57k statements/14d remain; per-statement async/ORM overhead is
  the floor until query count drops structurally (batching above).

Projection for c27 shape (labelled estimate, not measured): det
pipeline ~1.8x faster single-stream; under 4-stream contention with
model latency 17–27% of wall, a 720s cell that reached day10–11
should now reach ~day14 or close. Manager call: re-smoke model-on
at same shape to verify; do not claim DJ gates from this lane.

## Tests (D7 targeted only)

New `tests/test_dx_pipeline_perf.py` (5 tests): depend
idempotent/visible/guarded, `_spent_slices` == `_spent` across all
five slices incl. NULL-surface + reservation asymmetry,
count_tokens unchanged+cached, ai import does not load litellm
(subprocess), schema cache identical. Plus targeted existing:
`test_cost_controls` + new = **24 passed**;
`test_ai_service` + `test_lineage_permits_many` +
`test_incremental_intelligence` = **35 passed, 2 skipped**. Ruff
clean on touched files. No full suite (D7).

Profiling runs total ≤25min (D6): 14d baseline profile, 7d
instrumented, 7d midpoint, 14d final; two aborted profilers
(cProfile/py-spy) disclosed above.
