# EB — nurse p2 lag: duplicate life areas, withdrawn churn, sensitive-withhold volume

Worktree `~/workspace/lifelog/mega-impl-eb`, branch `mega/impl-eb`,
base `e93515a` (integration-27). Local/synthetic, nothing pushed.
Gate **0/20** (no sim/reviewers/full suite, per lane scope).

Context: c27 typical model-on partial ~day10 p2-nurse: structure
ratified 4 (c24 det final 14), 6 withdrawn, life areas 2 (both
"Sunshine Daycare"), withheld rows 137 (synthesis 109, extract 21,
ask 5, stakes 2), queue 4 `sensitive_withheld`.

## Diagnosis

1. **Duplicate areas**: `_ratify` minted slug `<label>-<structure-id8>`
   with no same-name check, so every ratified same-label structure
   got a lookalike area. Cross-detector pairs (org_role employment +
   project, same label) never paired anywhere: reconcile near-dup
   marking and merge-adjudication pair generation both required the
   same detector, and ratified rows are never marked — so no merge
   proposal could ever surface. Worse, an accepted cross-kind merge
   crashed (`merge_entities` refuses mixed entity types) and never
   consolidated areas, so even a decided merge left duplicates.
2. **Withdrawn churn**: existence < 0.40 withdrew outright on a
   single run (score wobbles as units roll → card killed, re-proposed
   next run), with no reason recorded. The sensitive sweep also
   re-screened structures touched that same run from stored
   `top_tokens` — different inputs than the candidate screen — and
   could withdraw a just-proposed structure and destroy its label.
   `merge_candidate` stamps were wiped by the per-run pattern rebuild.
3. **Withhold volume — lexicon verdict: not over-withholding, DL
   narrowing was incomplete at packet granularity.** Nurse triggers
   are real category content (union bargaining = `politics_union`,
   medication rounds = `health`, partner = `relationship`); narrowing
   the lexicon would egress exactly what consent-off must wall
   (incl. third-party patient content). The bug: synthesis screened
   the whole evidence blob at once, so one blocked observation
   withheld the entire scope (109 rows, 2 served calls vs p1's 10),
   and every scope minted its own withheld ledger row for one
   standing consent state. Extraction (21) was already per-capture
   terminal accounting; stakes (2) already local-fallback.

## What shipped

- **Duplicate areas** (`inference.py`, `merge_adjudication.py`):
  cross-detector exact-same-label life-area kinds now pair
  (`same_label_cross_detector`) in reconcile marking and adjudication
  pair generation. `_project_life_area`: exact-identity twin reuses
  the existing area (dedupe); same name without exact identity still
  mints (never silent merge of distinct), stamps both areas
  `duplicate_name/proposal_open`, and raises ONE idempotent
  deterministic `structure_merge` card (ask-ledger `merge_split`,
  user-only; known-different never re-asked). Accepted merge now
  consolidates areas (links moved/deduped, weaker area deactivated
  + stamped, survivor inherits when it had none) and survives
  cross-kind entity types (weaker entity superseded into survivor).
- **Withdrawn churn**: `_below_floor_state` hysteresis — near-floor
  (≥0.30) first dip demotes to tentative candidate with named hold
  `below_forming_floor`; withdrawal needs a second consecutive dip
  or a deep drop, always stamping `withdrawn_reason`/`withdrawn_at`
  (also on sensitive withdrawals). Sensitive sweep skips structures
  touched this run (candidate screen already judged them with richer
  context). `merge_candidate` + `below_threshold_runs` survive the
  pattern rebuild.
- **Withhold accounting/backoff** (`memory_synthesis.py`,
  `egress_ledger.py`, `ask_pipeline.py`): synthesis partitions
  per observation — blocked items excluded + counted by category,
  rest synthesize (both transports; egress row carries
  `excluded: {sensitive:<cat>: n}`); only all-blocked scopes withhold
  whole. `record_model_withheld(aggregate_window_hours=24)` folds
  same owner/purpose/category-set withholds into one row with exact
  `aggregated_count` + `excluded_items` + owner-visible
  `withheld_reason` (closed vocabulary, never content); synthesis +
  ask checker use it. `egress_summary` now reports `withheld_rows`
  vs `withheld_calls`, `withheld_by_purpose`, `withheld_categories`,
  `withheld_excluded_items`, and a plain-language `withheld_reason`
  naming the off categories and the consent setting. Consent wall
  unchanged: blocked text never egresses in any packet (pinned by
  argv assertion in tests).

## Tests (targeted, D7)

Runner `experiment/server/.venv/bin/python -m pytest` from `server/`.

- New `tests/test_megaloop_eb_nurse_lag.py`: **7 passed** (same-name
  ratify → 2 stamped areas + 1 merge card, accept → 1 active area
  with links moved; exact-identity reuse → 1 area; cross-detector
  pair generation, nothing merged; below-floor hysteresis + reason;
  partition excludes only blocked, consent restores per category;
  partial synthesis serves rest, blocked text absent from helper
  argv, excluded accounting + summary reason; 3× all-blocked → 1
  withheld row, `aggregated_count=3`, zero helper calls).
- Neighbours: DW+DL+DK+DO **37 passed**; BO merge adjudication +
  inference precision **22 passed**.
- Ruff on touched files: 3 pre-existing findings (ask_pipeline
  typing import, egress_ledger loop-var shadow, inference SIM201),
  untouched; no new findings.

Total run: **66 passed, 0 failed**. No sim, no reviewers, no full
suite. Gate remains **0/20**.

## Residuals

- p2 ratified lag itself (4 vs 14) is only partly explained here:
  churn + withhold starvation removed, but proposal quality/ask
  conversion for nurse facets is unmeasured until the next smoke.
  Expect synthesis served calls up and withheld rows ~1/purpose/day
  on p2; duplicate "Sunshine Daycare" should surface as one merge
  card instead of standing silently.
- User-created same-name area: stamped `duplicate_name` owner-visible
  but no pair card (no second structure to merge).
- Extraction withheld rows remain per-capture (distinct terminal
  accounting, 21 in c27); aggregating them would lose per-capture
  provenance. Stakes/brief withheld rows likewise unchanged.
- Aggregated withheld row's `created_at` stays at first withhold in
  the window; count/reason are exact, recency is window-bounded.
