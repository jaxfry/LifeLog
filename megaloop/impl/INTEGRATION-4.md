# Megaloop INTEGRATION 4 — T × U × V × W

Branch `experiment/megaloop-2026-12-26`, base tip `f149694` (integration-3).
Local/synthetic only, nothing pushed. All four lanes merged; no lane dropped.

## Merges (in order)

| Lane | Commit | Merge | Notes |
|---|---|---|---|
| U antihardcode round 2 (`0b809d0`) | `5ac625e` | conflicts: `amendments.py`, `open_loops.py` | migration renumbered (below) |
| — fix | `48f28d6` | U demotion × O provenance test updates | |
| W real pollers (`0f3135e`) | `3ebe63b` | clean | Q deduped (below) |
| T tracker pixels / nav collapse (`5eb33ec`) | `7c69da6` | clean | |
| V any-life surfacing (`d66eb37`) | `9cb3284` | conflict: `Layout.jsx` | |
| — walls | `992c59a` | `tests/test_integration4_megaloop.py` (3 tests) | |
| — fix | `e61c774` | W × brief-budget trim regression | |

## Decisions the merges had to make

1. **Migration collision**: U's `054_ask_ledger_snapshot` collided with O's
   already-merged `054_ask_ledger_map_surface`. O keeps 054; U renumbered to
   **`055_ask_ledger_snapshot`, `down_revision="054"`**. `alembic heads` =
   single head `055`; pinned by test (duplicate-revision + single-head check
   over the whole versions dir).
2. **Q dedupe (W)**: W's base merge `1384107` re-merged Q (`a1193a0`), already
   in this branch via integration-3 (`7e1f065`). Git ancestry deduped it —
   W's merge brought only the 15 poller files, no Q content duplicated.
3. **U × O open loops** (the real semantic conflict): O made deterministic
   thread loops auto-applied mechanical state with ratification provenance;
   U (REAUDIT-c3 N4) demotes ask-regex thread kinds (`waiting_on_them`,
   `owe_reply`) to **proposed**. Resolution: U's demotion wins, O's machinery
   stays — thread loops are proposal-only brief asks **charged to the
   AskLedger**, provenance `proposed`, never tracked/auto-applied; only the
   owner's keep makes provenance `explicit` (ratify now sets
   `ratification="explicit"` + `ratified_by="user"` + `ratified_at`, union of
   both lanes). `confirmed_watch` still auto-ratifies as
   `structured_confirmed`. Three O-era tests updated to the stronger
   semantics (`test_open_loops.py` ×2, `test_ledger_completeness_o.py` ×1,
   renamed `test_thread_loop_is_proposal_not_auto_applied_or_user_ratified`).
   Context brief: `open_loop_count` = tracked (0 for a fresh thread loop),
   `open_loop_proposal_count` carries the proposal.
4. **Ledger union** (`amendments.py`): `record_existing_ask` takes both O's
   `batch_id` and U's `snapshot`; one row can carry batch + `surface="map"` +
   calibration snapshot, and all three survive export/restore (pinned).
5. **T × V nav** (`Layout.jsx`): T's four primary doors + closed "More"
   disclosure + no-count Inbox win; V's "Your day & loops" (`/any-life`)
   joins More. V's planning group and inbox badge dropped (badge count no
   longer exists under T).
6. **W × brief budget** (found by full suite): W's three connector keys,
   even empty, added ~95 chars of brief skeleton and pushed an explicit
   `mode=full` wake brief into compact fallback. Fix in `trim_brief`: empty
   connector sections yield (popped, no information loss) and a populated
   `connector_activity` summary yields like `activity_recent` with
   `truncated=True`, before obligations are touched.

## Verification

- **Backend full suite**: **1247 passed, 29 skipped** (7m02s), run with the
  `experiment` worktree venv (no `uv` on this box; a `/tmp` shim maps
  `uv run --no-sync python` → venv python for the one subprocess test).
  First run was 1245 passed / 2 failed: the brief-budget regression above
  (fixed, `e61c774`) and `test_lifelong_core` failing on missing `uv` binary
  (environment, not code; passes with the shim). Clean rerun after both.
- **Web full suite**: **7 files, 47 tests passed** (vitest; includes T's
  `TrackerPixels` and V's `AnyLife`; `node_modules` borrowed via symlink
  from the impl-t worktree, removed after).
- **Exit drill**: `scripts/exit_drill.py` → `ok: true` — export → restore →
  continue, forget + cascade, revoke, source-erase all true.
- **Cross-lane walls** (`test_integration4_megaloop.py`): migration chain
  single-head 055 behind O's 054; batch+map+snapshot ledger union round-trip;
  W poller credentials (Gmail/Calendar/Spotify) never in exit archive.
- Ruff clean on integration-touched files.

## Caveats

- Synthetic/mock only as scoped: W pollers are mock-verified, no live
  Gmail/Calendar/Spotify, no real-device or Postgres run (SQLite test DB;
  migration 055 not applied against Postgres here).
- Legacy ratified deterministic loops without provenance data still report
  `auto_applied_mechanical` (honest for pre-U rows); new thread loops cannot
  reach that state without an explicit keep.
- Nothing pushed; branch tip after this report is the integration-4 result.
