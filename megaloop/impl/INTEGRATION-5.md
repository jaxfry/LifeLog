# Megaloop INTEGRATION 5 — impl-x lineage perf

Branch `experiment/megaloop-2026-12-26`, base tip `ed858e9` (integration-4,
T × U × V × W). Local/synthetic only, nothing pushed.

## Merge

| Lane | Commit | Merge | Notes |
|---|---|---|---|
| X lineage perf (`0605307`) | `c7b64fd` | clean, no file overlap with T/U/V/W | migration renumbered (below) |

X replaces per-target upstream-closure walks (`lineage_permits`, O(history)
each via known-context edges, quadratic drains) with restriction-seeded
bulk verdicts (`lineage_permits_many`): enumerate blocking seeds
(private/excluded/selected policies, unprocessable/missing captures,
superseded events), propagate to descendants grouped by kind. Callers
rewired: `assistant_context.current_user_context`, `note_reading`
known-context, `processing_coverage.day_report`. Seed set cached per owner
keyed by a trigger-maintained epoch on Postgres; uncached exact path
elsewhere (SQLite tests exercise the exact path).

## Decisions the merge had to make

1. **Migration collision**: X's `055_lineage_perf` collided with U's
   already-merged `055_ask_ledger_snapshot`. U keeps 055; X renumbered to
   **`056_lineage_perf`, `down_revision="055"`**, and the three in-code
   "migration 055" references (model docstring, `_lineage_epoch`, cache
   disable comment) updated to 056. `alembic heads` = single head `056`;
   pinned by tests (duplicate-revision + single-head over the whole
   versions dir, chain 054 → 055 → 056).
2. **Integration-4 head pin moved**: `test_integration4_megaloop.py`'s
   chain test now asserts head `056` (its 054/055 assertions unchanged);
   renamed `test_migration_chain_single_head_behind_o_054`.
3. **`LineageEpoch` exported** from `app.models` (`__init__` import +
   `__all__`), like `AskLedgerEntry`, so table registration is explicit
   for `create_all`/exit-drill completeness. It is a derived
   restriction-cache epoch, not user data: deliberately **not** in the
   exit archive (export is an explicit table list; pinned by test).
4. **Cross-lane walls** (`tests/test_integration5_megaloop.py`, 3 tests):
   migration chain single-head 056 behind U's 055; bulk verdicts through
   `current_user_context(enforce_policy=True)` still exclude a declaration
   whose source capture is private, and its descendant reading does not
   permit; `lineage_epochs` never in the exit archive.

No semantic conflict with T/U/V/W: X's base was integration-3 (`f149694`)
and none of its 9 files were touched by the integration-4 lanes. Remaining
per-target `lineage_permits` callers (question recall, intake, incremental,
school recaps) are single-target checks, unchanged.

## Verification

- **Targeted**: integration-4 + integration-5 walls + X equivalence tests:
  **8 passed**. Ruff clean on all merge-touched files.
- **Backend full suite**: **1251 passed, 29 skipped, 1 failed** (22m16s;
  experiment-worktree venv + `/tmp` `uv` shim, as integration-4). The one
  failure is `test_lifelong_core`'s subprocess probe exceeding its 45s
  timeout on this heavily loaded box (wall ≫ CPU throughout: suite 22m vs
  integration-4's 7m). Not an X regression: the probe
  (`tests/probes/core_without_school.py`) **passes functionally** run
  directly at this tip (67s wall, ~15s CPU) and also exceeds 45s at the
  pre-X integration-4 tip `ed858e9` (78s wall, PASS). Count check:
  1247 (integration-4) + 2 (X) + 3 (integration-5 walls) = 1252 =
  1251 passed + 1 timeout.
- **Web full suite**: **7 files, 47 tests passed** (vitest;
  `node_modules` borrowed via symlink from the impl-t worktree, removed
  after; X touches no web code).
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0, `ok: true` —
  export → restore → continue, forget + cascade, revoke, source-erase
  all true.
- **Bench** (`server/scripts/bench_lineage.py`, synthetic SQLite,
  latest-20 verdicts/job; absolute times inflated ~3–7× by box load —
  X's own run had N=1000 old 176s → new 10ms — ratios and flatness are
  the signal):

  | N | old unrestricted | new unrestricted | old private@capture0 | new private@capture0 |
  |---|---|---|---|---|
  | 250 | 20.2s | 74.6ms | 21.0s | 113ms |
  | 500 | 91.8s | 81.0ms | 97.3s | 304ms |
  | 1000 | 448.9s | 75.0ms | 449.2s | 1095ms |
  | 2000 | — | 89.3ms | — | 1029ms |
  | 4000 | — | 89.0ms | — | 2499ms |

  Unrestricted per-job cost is flat in history size (~6000× at N=1000);
  restricted cost scales with the restricted subgraph only (~410× at
  N=1000), verdicts identical (`all_permit`/`any_permit` match old).

## Caveats

- Synthetic/mock only as scoped: no Postgres run, so migration 056's
  epoch triggers and the seed cache are **not exercised** here — SQLite
  takes the uncached exact path, and equivalence tests pin that path
  against per-target `lineage_permits` (cycles, erased/other-owner
  captures, selected-area intersections). Trigger/cache correctness on
  Postgres remains to be proven on a real DB before this ships.
- The `test_lifelong_core` 45s probe timeout will keep flaking on a
  loaded box until the timeout or box load changes; it is not gated on
  this merge.
- Nothing pushed; branch tip after this report is the integration-5
  result.
