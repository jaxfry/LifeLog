# INTEGRATION-32 — ES+ET+EU+EV

Local only, nothing pushed, synthetic only. Base `dd79131`
(integration-31, tag `candidate/2026-12-27-dd79131` unmoved).
Merged `--no-ff`: ES `89da6af` as `a737c7f`, ET `e72ea40` as
`f3f1a24`, EU `f5feba2` as `10e7209`, EV `8a81eb2` as
`cc6ab5c`; reconciliation + cross-walls `6f5487a`; this report
commit is the tip, frozen `candidate/2026-12-27-<tip>`.
Gate **0/20 honest** — no sim, no panel, targeted tests only.

Board: INTEGRATION-32 merges ES+ET+EU+EV — harness accept
ratifies again, held rows invisible on every owner surface
(recall/brief/workload/API/anylife/search/plan) with count-only
honesty, scorer dual-report reads held count from the count
surface; gate 0/20.

## Conflicts

None textual (auto-merge clean: ES×EU test file, ET×EV
search/shared_device/workload). Three semantic reconciliations
in `6f5487a`:

1. **Workload count would have read 0.** ET filtered held rows
   before EV counted them. One union block now: held set +
   `held_commitments_count`/`attribution_pending_count` computed
   pre-filter, then removed. (EV's own count test pins this.)
2. **One held set, stricter wall wins.** EV's
   `surface_held_commitment_ids` lacked ET's decided-other label
   wall (post-not_mine plain naming row would surface via
   GET /commitments/anylife/plan); ET's `held_commitment_ids`
   lacked EV's identity-twin wall (plain copy would name in
   recall deadlines). Both helpers now union: surface adds
   `decided_other_labels` (explicit-own exempt), held adds
   surface. Search keeps both filters (EV hits + ET
   partition_visible).
3. **EU strict-xfail dropped** — ET+EV flip it; test now passes
   for real + asserts `held_commitments_count == 1`. Scorer
   definition still NOT narrowed (EU verdict stands; re-audit
   only after c32 proves invisibility).

Anylife: EV shaped-list exclusion + count kept; DH owner-tier
hedged `held_due` naming also kept — DH design/tests say that
is a designed authenticated-owner decision surface (like the
attribution card), audience-gated, silence ratifies nothing;
EV itself left it untouched. Removing it would re-create
privacy-silence. DH tests green below.

Export retained pinned (EV): step-up whole-archive portability,
tombstone survives restore.

## Scorer held count (honest dual-report)

EV excludes held rows from GET /commitments, so EU's
row-derived `quarantine_held_count` would read 0 by design.
Runner now fetches `X-Held-Commitments-Count` header (primary)
+ workload `held_commitments_count` (cross-check) into evidence
(`held_commitments_count[_header|_workload]`); scorer prefers
the count surface, labels `quarantine_held_count_source`
(`count_surface` vs old-evidence `commitments_final_rows`
fallback), keeps `quarantine_held_marker_rows` separate.
Total/gate/S1 unchanged; diagnostic subtracts only marker rows
actually in the total (never the surface count, never
negative). A held count of ~2 with total 0 = quarantine
working invisibly; 0 from rows alone must never be quoted as
"nothing held".

Harness sync in-tree↔shared md5-identical: actor
`f18c3ae7…`, runner `902501ab…`, score `d42bf69f…`, tests
`0987f480…` (shared test file had lost ES's test to EU's sync;
in-tree union restored it). Smoke runs shared as-is.

## Cross-walls (`test_integration32_megaloop.py`, 4 tests)

Post-not_mine: held + plain naming twin excluded workload/
list/detail/deadlines, counts 2/0, header `2`; explicit-own
"Call Robin…" + own suggested surface everywhere. Post-mine:
returns everywhere, counts honest 0. Identity twin held in
recall. Budget `proactive_daily_cap` default 1. ES×attribution
(hostile/rubberstamp still claim, generic accept never claims
pile) pinned in harness ES/ER tests; EP floor/EQ retire pinned
by integration-31 suite, rerun green.

## Verification (targeted, touched surfaces only)

- Server int32+ET+EV+EU+int31: **22 passed**.
- Neighbors DH/ER/EM/EP/EQ/BX/AS/anylife/search/workload/
  commitments: **73 passed**; school/experience/brief: **53**.
- Harness shared: **25 passed** (ES/ER/EU/int32/ei subset 5).
- Ruff clean on touched server files; `git diff --check` clean.
  Web: EV Dashboard count prompt only, no web suite run.

## Smoke c32 must prove (manager sequences; not run here)

- Ratified/F1 recovery: typical ratified back toward 22/13,
  meanF1 toward .533/.440, life areas non-zero (ES accept live).
- Shared total leak → 0 (real total, S1 clean: brief days 0,
  recall 0, pushes 0) **and** held count honest ~2/2 from
  count surface (`quarantine_held_count_source=count_surface`,
  header≈workload) — quarantine holding, invisibly.
- Brief named recovery ≥ c30 .929/.941 territory; generic held
  prompt + count while pile pending, no Robin title/name in any
  brief payload.
- Push/dup wins hold: EP push S1 + warranted, EQ duplicate
  obligations 0/0, budget still ~1/day.
- `triage_unmapped_*` 0 or explained per kind; attribution
  door shut (not_mine chosen, zero mine for typical/diligent;
  hostile/rubberstamp still claim if run — detectors).
