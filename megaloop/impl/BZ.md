# BZ — parent project collapse + lemons (cycle15, sim c7 finding 2)

2026-12-26. Worktree `mega-impl-bz` @8f9207f (integration-14),
local/synthetic only, no push. Inputs: sim RESULTS-c7, impl AQ/BO/BQ,
c5 vs c7 p4-parent evidence/briefs/score JSON.

## Diagnosis: who caused what

Timeline first: c7 code under test is 653a412 (integration-11).
AQ is inside it; **BO and BQ merged after c7** (integration-12), so
neither caused the c7 regression. They matter because they set the
current ceiling the fix must respect: BO similarity -> candidate pair
capped tentative until adjudication (model default-off), BQ lemons
gate + cached stakes tier (also default-off/unclassified).

Parent c5 -> c7 evidence:

- Project tp1 was "Brightbuild Renovation Quote" (ratified, lq .87,
  sources activitywatch+sim.banking, 11 days); "Soccer"/"Ella" were
  capture-only token projects. In c7 Brightbuild and Soccer are
  absent entirely (not even candidate/withdrawn), Ella is candidate
  lq .5 `single_source_anchor_tentative`, Hartman Dental remains the
  ratified project fp. fp3/fn2.
- AQ mechanisms that produce exactly this: (1) texture kinds counted
  as non-corroborating outright, so work-titles+banking = one
  corroborating kind -> single-source cap .5 tentative forever;
  (2) overlap suppression (detect_projects used-unit Jaccard >=.7 /
  title-day overlap, AQ dedupe drop, BO mark-and-cap) treated merged
  time-window co-occurrence as identity, so a smaller project worked
  inside a big org-project's windows could be dropped before it ever
  persisted. Which of the two deleted Brightbuild cannot be isolated
  from final-state evidence alone (no per-night candidate log); both
  are the same general flaw and both are fixed.
- Lemons 0 -> 4d is not a structure assertion: briefs name the open
  commitment "Bring soccer team snack roster 2" (due Jan 14) through
  Jan 21 (day 17), then ancient-overdue overflow. In c5 that
  obligation was misdated/dropped, so it never asserted. BQ's
  overdue>3d naming rule would cut this, but unknown tier kept
  legacy naming -- and unknown is the default (model off), so the
  gate was schedule-blind exactly in the normal state. Separately,
  structure staleness was a flat 45d: a weekly facet silent for six
  weeks still read present-tense.
- Routine tp3 -> 2 with fp6 -> 2 (F1 .46 -> .50): AQ same-phrase
  collapse removed junk variants that had matched aliases by luck.
  Not a precision regression; but BO mark-and-cap on unit overlap
  alone would cap distinct co-occurring routines tentative, which
  the identity-signal rule below also fixes.

Deterministic ceiling, stated plainly: capture-only true projects
(Soccer shape) still stay candidate until a second source or model
adjudication promotes them. That is the AQ precision trade working
as designed; BZ does not resurrect clip-title junk to chase F1.

## Fixes (general mechanisms, no persona vocabulary)

- `inference.py` texture corroboration: texture cannot originate a
  project (texture-only still killed, clip-only still cap .5), but a
  texture channel corroborates an anchor already carried by a
  non-texture source when it recurs >=4 days
  (`TEXTURE_CORROBORATION_MIN_DAYS`). Work titles + banking payee
  over weeks is two independent channels, not an echo.
- `inference.py` identity-signal overlap: detect_projects suppression
  and dedupe unit-Jaccard marking now require a shared anchor/
  semantic word (or neither side having a semantic identity).
  Distinct anchors co-occurring in merged windows both surface;
  shared-word echoes still pair. Nothing auto-merges: wrong-merge=0
  preserved, BO possible/guessing filter untouched.
- `inference.py` cadence-relative staleness: dormant/ended-likely
  after 3 missed cycles, floor 14d, cap 45d, only with >=4 evidence
  days (`_stale_threshold_days`). Monthly facets keep 45d; ratified
  revival on returning evidence unchanged.
- `brief_quality.py` unknown tier decays like B for stale-overdue
  naming only: overdue >3d named only tier A or explicit owner
  reminder/user-confirmed; due today/tomorrow/recent always named;
  stale counted in overflow, never silent; push floors untouched.
  Explicit flags now carried on brief entries (mcp_server,
  model_wiring); model_wiring tier key fixed (`tier` ->
  `stakes_tier`, the key entry_tier reads -- BQ tier was invisible
  to admission on that path).

## Tests

New `server/tests/test_bz_project_lemons.py` (6 tests, synthetic
names): texture corroborates sustained anchor; texture-only /
clip-only / short-recurrence stay suppressed; distinct anchors
co-occurring are not merge twins; shared-word overlap still pairs
(never auto-merges); cadence stale thresholds; unknown-tier stale
overdue decays but counts, explicit/tier-A/recent/today named.
BQ tier-overflow expectation updated to BZ semantics.

```
pytest tests/test_bz_project_lemons.py tests/test_inference_precision_aq.py \
  tests/test_merge_adjudication_bo.py tests/test_brief_quality.py -q
# 48 passed
pytest tests/test_bz_project_lemons.py tests/test_stakes_gate_bq.py -q
# 17 passed, 1 failed (BZ ancient-cap assertion in my own test,
# fixed to 5d stale; BQ suite incl. updated expectation passed)
```
(Experiment venv python; uv absent in VM. Full suite not run.)

Ruff: clean on touched files except one pre-existing SIM201 in
inference.py (present on HEAD, outside this diff).

## Residuals

- No sim rerun in this lane: c8 typical is the check, especially
  parent project tp (expect Brightbuild-shape back), lemons
  half-life (expect naming cut at overdue>3), and proposed volume
  (identity-signal rule may surface more distinct-anchor candidates;
  watch fp).
- Capture-only / single-chat true projects remain candidate until
  corroboration or nightly adjudication -- deterministic ceiling,
  by design. Arm-B real-LLM remains the main inference measurement.
- Texture corroboration can lift a media+comms phrase (choir-shape)
  to project kind; user card runner-up + kind adjudication own that
  error, and texture-only junk stays dead.
- Unknown-tier stale-overdue decay trades brief naming of a
  genuinely urgent unclassified item >3d overdue for lemons
  suppression; it stays counted in overflow and push is unaffected.
