# INTEGRATION-28 — DX (perf) + DY (interpret batch) + DZ (circle) + EA (ask pile) + EB (nurse lag)

Local only, nothing pushed, synthetic only. Base `e93515a`
(integration-27). Merged `--no-ff` sequentially: DX `adc491c` as
`efed0d8`, DY `7c733bc` as `d35fa98`, DZ `09499a1` as `1649530`,
EA `931563b` as `1e1f738`, EB `c8281b1` as `db83bf5`. Cross-wall
fix `db7f400` on top; this report commit is the tip. Gate **0/20
honest** — no sim, no reviewers, no full suite (D7 diet, targeted
only); manager freezes candidate next.

Board: INTEGRATION-28 merges DX+DY+DZ+EA+EB — merge cards can no
longer identity-merge circle members, EA dedupe is pair/framing
proof, EB aggregation never folds DY per-capture withheld rows;
gate 0/20.

## Conflicts

EB only, both additive unions: `egress_ledger.py` (DY
target/batch_size + EB excluded/aggregation params and detail
blocks both kept) and `inference.py` (DZ circle-repair and EB
life-area projection inserted adjacently before `_ratify`, both
kept). DX/DY/DZ/EA auto-merged.

## Cross-walls (`test_integration28_megaloop.py`, 8 tests)

Initial run 5 failed / 2 passed: four code seams below plus one
test-shape assertion (reading edge is span→reading, corrected).
A fifth seam (DX AsyncOpenAI) surfaced in the neighbour batch.

1. **DX depend/lineage/caps x DY batch egress + sensitive split:**
   coalesced 3-capture batch, private policy landing after record
   time blocks exactly that ref (DX bulk lineage), sensitive item
   withheld per capture, kept capture ledgers alone
   (batch_size 1), scope depend edges unique, reading only for the
   kept capture, one usage row counted once by DX `_spent_slices`
   (== `_spent` oracle) with purpose-cap breach naming. Passed
   as merged. **Red found via CN neighbour:** DX lazy imports made
   embedding/transcription resolve a local `from openai import
   AsyncOpenAI`, bypassing the `ai.AsyncOpenAI` seam and egressing
   to the real client. Fix: `_async_openai()` resolves/caches the
   module global; regression test pins fake-client embedding +
   one ledger row.
2. **DZ circle guard x EB merge card/area consolidation (red):**
   a circle-detector row converted to a life-area kind paired
   cross-detector with a same-label project, EB duplicate-area
   ratify raised a merge card against a legacy multi-person side,
   and accepting either card set `explicit_identity_merge` —
   identity-merging members into the other kind. Fix at every
   layer: reconcile marking and adjudication pairing skip
   multi-person x different-kind, `_project_life_area` stamps
   duplicate name but raises no card, `_merge_structures` refuses
   a stale card pre-mutation (reject/keep-both still works;
   genuine identity merge still needs the explicit
   decide_structure flag). Circle+circle consolidation pinned:
   members unsuperseded, distinct, `member_of` the survivor.
3. **EA front10/waiting/suppressed x EB merge card + DZ grouping
   card (red):** det circle card ("Circle: …", structure-keyed)
   and llm circle card (bare enumeration) stayed two cards —
   framing token differed and rank order let the llm card register
   the proposal before the det card took the structure path. Fix:
   proposal key strips Circle:/Group: framing for person_circle,
   structure path joins an already-registered proposal. EB
   duplicate-area + adjudication cards for one `pair_key` now
   group as one decision (same kind only). Pile test: front ≤10,
   expired consequential merge card never suppressed, expired
   plain suppressed with reason, accounted == pending.
4. **DY cache/no-op x EB withhold aggregation (red):** EB
   aggregation folded into a DY-style per-capture targeted
   withheld row (same purpose/categories), stamping
   `aggregated_count` onto capture provenance. Fix: aggregation
   folds only into a prior aggregated untargeted row, and a
   targeted withhold never aggregates. Pinned end-to-end:
   sensitive duplicate never cache-served (own targeted withheld
   row each time), clean duplicate cache-served with zero
   egress/withheld growth, EB aggregated row untouched by DY rows.

## Verification (D7 diet: targeted only, no full suite)

- Lane suites on merged tree pre-fix: **41 passed**.
- Cross-walls after fix: **8 passed**.
- Targeted touched-surface batch (int28/27/26/25, DX, DY, DZ, EA,
  EB, DP, DO, BO, cost-controls, CN, DL, DW, lineage-many,
  incremental, amendments): **181 passed, 2 skipped, 1 failed**
  in 670s serial — the failure was CN embedding packet ledger,
  the DX AsyncOpenAI seam in (1), fixed and regression-pinned in
  the cross-wall file; the single CN rerun did not complete
  (approval timeout), so CN green is asserted via the regression
  test, not a rerun.
- Harness synced to shared `megaloop/sim/`: EA evidence fields
  changed (`inbox_plan` + front/waiting/suppressed), so
  `rigor.py`/`runner.py`/`score.py` copied md5-identical;
  harness tests **19/19** in shared tree.
- Web/iOS: 0 files touched. `git diff --check` clean. Ruff not in
  borrowed venv, not run.

## Smoke command (manager, frozen candidate)

Arms **sequential**, **2-stream** within each arm (c27 ran both
arms at once = 4-stream contention; DX+DY should now fit 720s at
2-stream — that is the measurement). Caps are production daily
caps x14 (14 sim-days compressed into one real day; label scaled
caps in the report). Helper pinned (DV-updated chat.py, argv[4]
reasoning effort; pinned DeepSeek V4.1 Flash 1214, no router).
Report each arm's `model_on` evidence block verbatim; a timeout
is a finding, salvaged partial. Expect vs c27: cells finish 14d,
interpret calls collapse (DY coalescing), front ≤10 with
waiting/suppressed emitted (EA), wrong merges 0 on the circle
shape (DZ), p2 duplicate "Sunshine Daycare" as one merge card
with synthesis served and withheld rows aggregated (EB).

```
cd ~/workspace/lifelog/megaloop/sim
export AI_BACKGROUND_DAILY_CAP_USD=3.50
export AI_PURPOSE_DAILY_CAP_INTERPRET_USD=2.10
export AI_PURPOSE_DAILY_CAP_EXTRACT_USD=2.10
export AI_PURPOSE_DAILY_CAP_BRIEF_USD=0.70
run_cell() {  # persona actor arm
  timeout 720 <venv>/python -m harness2.runner persona \
    --persona "$1" --days 14 --seed 42 --actor "$2" \
    --profile typical --model-on cheap \
    --fireworks-helper ~/workspace/custom-connectors/custom.fireworks/bin/chat.py \
    --server <abs frozen server> \
    --out "runs/smoke-<candidate>-$3-modelon-cheap-fireworks"
}
# Arm 1 (typical, 2-stream), then arm 2 (ignorer, 2-stream).
run_cell p1-student typical typical & run_cell p2-nurse typical typical & wait
run_cell p3-freelancer ignorer ignorer & run_cell p4-parent ignorer ignorer & wait
```

Cheap-model quality/cost/latency at 2-stream (incl. DY larger
bundles, EA pile shape, EB p2 conversion) still unmeasured until
that smoke runs; gate 0/20.
