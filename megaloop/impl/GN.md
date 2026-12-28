# GN — smoke speed: profile, call-count fixes, segment design

Base `81e350b` (integration-37), worktree mega-impl-gn, branch
mega/impl-gn. Local/synthetic/no-push, privacy never weakened
(no new egress content; several lanes egress less). No proof
smoke run here; fixture timing + targeted batches ≤2min only.

Board: GN profiles c37 cell time (model latency 55–80% of
wall; segments died of shape — 10–20 cells at 2 streams),
cuts judge re-escalation cadence, per-entry brief-phrasing
cache, ask-checker chunk 25→40, judge output budgets/reason
cap, helper timeout 180→75s, probe private mode, fixture
SQLite WAL, per-phase timing evidence; segment plan
`arms.gn_segments()` 8 segments, all arms, predicted
makespan 1000–1386s ≤1650 budget inside 1800 cap.

## Profile (c37 evidence at 81e350b, shared runs)

Segment walls: A/B/C2 killed at 2100s (10/20/10 cells queued,
2 streams); C1 finished 1125s. Cells segment-elapsed
360–845s. Per-cell timeout 720 rc124: shared_cueless p2 and
shared-hostile p2, both day<5 (c36: 356/361s complete) — a
tail-latency/regression shape, not steady-state cost; no
partial evidence existed to attribute it (progress printed
every 5 days, one wall number). Ignorer slower c36→c37:
p3 455→668s, p4 389→589s wall; cheap latency 305→425s /
258→485s at *fewer* tokens (in 244k→220k, out 64k→46k p3)
— provider latency variance + GI probes (1→23–24) +
escalation nights 9→12 / 8→13. Local (wall − cheap latency)
90–260s/cell: boot/import, drain jobs, brief, triage, probes.

Call inventory per 14d ratified cell (egress rows; extraction
ledgers per capture, nightly usage aggregates 3 calls):
nightly_inference 14, nightly_judge 9–14, escalation 2–13
(ignorer 12–13), extraction captures 13–47 (batched ≤8),
stakes 7–10, brief_phrasing 6–14 (p2 14/14), ask_pipeline
1–25 (p1/ignorer high, p2 low), structure_labelling 6–12
(batched ≤12), longitudinal_synthesis 0–13. ≈110–130 model
calls/cell sequential; cheap latency 200–485s = 55–80% wall.
Fixture sizes (`megaloop/sim/gn_measure.py`, synthetic):
judge prompt 17.1KB at 40 standing, escalation prompt 40.8KB
(10 uncertain + full 250-item packet), verdict JSON 60 items
19.5KB at 25-word reasons vs 11.4KB at 10 words.
Fake fixture local profile (cueless p2, 3d, after): boot
17–24s, drain ≈75% of sim wall (model tick subset 2.1s),
brief/batch/triage rest — DB/job execution, not model, is
the local lever; probes were contribute-mode reading jobs.

## Fixes

Product (measurement/privacy preserved or strengthened):
1. **Judge cadence** (`model_layer`, gn-judge-v4): uncertain/
   merge_into standing rows re-judge only on material growth
   (≥2 new evidence days; was ≥1, i.e. nightly for recurring
   texture). Keep sticky, drop review, GH override unchanged.
   Projected ignorer escalation 12–13 → ~6 nights.
2. **Judge output**: reasons ≤10 words in judge + escalation
   prompts; budgets judge 6144→3584, escalation 4096→2560
   (verdict JSON fixture above; truncation still queues
   fail-closed, never passes unjudged).
3. **Brief phrasing per-entry cache** (`model_wiring`): was
   identical-set only — one new admitted entry re-phrased all
   (p2 14/14 nights). Now hash-matched model lines revalidate
   locally, only fresh entries egress; now-sensitive entries
   still template (consent revocation beats cache).
4. **Ask checker chunk** 25→40 (`ask_suppression`) + budget
   512→768: 80-pile sweep 4→2 calls, evidence summary
   amortized; same candidates, same stamps. Parallel chunks
   rejected: production checker writes ledger/usage on the
   shared session — unsafe to gather.
5. **Helper timeout** 180→75s (`config`): c37 max observed
   lane latency 16.9s; four hangs ate a whole cell at 180.
   Timeout still queues/abstains, never invents.

Harness:
6. **Recall probes private** (`runner`): probe Q&A no longer
   becomes conversation-memory evidence + reading job per
   probe (contamination + drain cost). Denominator/gates
   unchanged; recall not 1:1 vs c37, may read lower honestly.
7. **Per-phase timing evidence**: boot/batch/brief/drain/
   triage/recall/inference_run/model_lanes_tick seconds +
   counts, egress payload bytes by purpose, cheap usage by
   lane operation, daily progress lines (timeout salvage can
   now attribute). Structures endpoint fetched once (was 2×).
8. **Fake client shape** (`model_on`): bare namespace crashed
   `run_nightly` cost aggregation — fake cells never completed
   a judge night. Full ModelResponse fields now.
9. **Fixture SQLite WAL/NORMAL** (`runner` boot, labelled in
   boot evidence): synthetic tmp DB, durability not under
   test (prod PG); removes per-commit fsync from drain/triage.

Parallel streams assessed, mostly rejected safely: extraction
already batches ≤8 and daily captures ≈2–3 (1 chunk/day);
labeller already batched+concurrency 4; stakes→phrasing and
generation→suppression are ordered semantics; probes write
conversation turns. Cell-level 2-stream + segment shape is
the parallel lever that does not change measurement.

## Before/after timings (fixture, labelled)

- Fake cueless p2 6d before: wall 82.1s, real 115s, nightly
  judge crashed nightly (fake shape bug). After: judge
  completes (more pile work, correct path); 3d fixture wall
  37.5s → 26.5s with WAL (drain 27.8→20.8s; contention on
  shared 1.5-CPU cell, treat as directional).
- `gn_measure.py` (4.1s): sizes above; ask sweep 4→2 calls;
  verdict output −42% bytes at reason cap.
- Projected ratified cell wall ×0.85 (cadence + phrasing +
  chunk + output + WAL; conservative vs ignorer escalation
  halving alone). **Projection, not measured smoke wall** —
  provider variance (c37 ignorer +40% latency at fewer
  tokens) can still eat it; segment budget carries margin.

## Segment design (all arms, ≤30min each)

`arms.gn_segments()` + SMOKE-DESIGN §13: ≤6 cells/segment,
2 streams, longest-predicted-first, predicted makespan
≤1650s budget in 1800 cap, per-cell timeout 720/1200
unchanged. Anchors = c37 segment-elapsed; predicted =
anchor ×0.85 ratified / ×1.0 never-ratified.

| Seg | Cells | Predicted makespan |
|---|---|---|
| S1 typical_fresh/typical-42/shared p1+p2 | 6 | 1024s |
| S2 ignorer-42/cold/fresh-ignorer | 6 | 1186s |
| S3 GD adapter+as-is/caps p1 | 5 | 1309s |
| S4 claim owner/mistaken/undo | 6 | 1202s |
| S5 cueless/hostile p2 first + claim/shared rubber | 6 | 1364s |
| S6 cueless/hostile/rubber p1 + shared-rubber p2 | 6 | 1386s |
| S7 steady ratified/never + aged | 6 | 1000s |
| S8 hostile/caps p2/never-ratified | 5 | 1025s |

Every `ARMS` arm covered (test-pinned). Total evidence time
grows vs one mega-segment — that is the honest price; the
cap is per segment, arms move to the next segment, never cut
silently. Timeout-risk p2s run first beside light cells.

## Verification (targeted, each ≤2min)

- GN + DV + GC: **17 passed** (28.3s).
- Harness GN segments + GI probes: **6 passed** (in-tree
  harness lacks shared-only modules, pre-existing; full
  harness suite is integration sync's job).
- BU + DU: **13 passed**; EE suppression + FU + CC: **26
  passed**. Fixture `gn_measure.py` 4.1s; fake cueless p2
  3d/6d fixture runs above. No proof smoke, no full suite.

## Smoke must prove / residuals

- Cueless/hostile p2 complete under 720 (or timeout with
  timing split attributing model vs drain vs triage — either
  is evidence; a silent cut is not).
- Ignorer escalation nights ≈half c37, F1/ask/pending not
  regressed by cadence; judge truncation queue rate 0-ish at
  new budgets (queue = finding, not loosened post-hoc).
- Phrasing egress entries/night drops on p2; brief named/
  counted gates unchanged. Ask checked count same at chunk
  40 (missing-verdict rate printed).
- Probe recall re-baselined private (denominators 23–24);
  do not claim c37→GN recall delta as product change.
- Residuals: escalation still re-sends full packet (40.8KB
  fixture) — scoped context would weaken second-opinion
  evidence, rejected here; nightly inference re-reads 30d
  window daily (delta packet is a product redesign, not a
  speed patch); boot ≈17–24s/cell import-all kept for clock
  rebinding safety; provider latency variance uncontrollable
  — margin + segment shape is the mitigation, not a promise.
