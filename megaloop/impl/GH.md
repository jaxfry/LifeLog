# GH — decay firing + A7 p2 + steady state (cycle38)

Base `8100a1f` (integration-36), worktree mega-impl-gh, branch
`mega/impl-gh`. Local/synthetic/no-push. Privacy never weakens,
silence never ratifies. No smoke (exclusive later); fixtures +
targeted ≤2min only. Read EVIDENCE-c36, FV, FY, aged-c36 raw
evidence first.

## Traces (exact)

**Decay never fires visibly.** c36 aged: `waiting_by_reason={}`
every checkpoint both personas; p1 pending 5→3→1, decayed+
suppressed d60=0 A5 FAIL; p2 Kiln House suppressed
`stale_low_value` from d60. Three stacked causes:
1. Suppression partitioned before decay at identical tiers:
   `stale_low_value` (45d/conf<0.70) IS the decay tier, and det
   cards expire mint+14d exactly when weak decay (>14d/<0.50)
   opens. Decay-eligible rows were suppressed, never
   waiting-decayed. Only consequential/high rows (suppression-
   exempt) could ever show the bucket.
2. Pile converged by withdrawal before tiers: p1 rows left via
   judge/moot withdrawal (5→1 by d45); sole survivor (Sam
   Okafor person card, high-conf) sits inside bounded persist
   (front to 90d) by FV design. A5's d60 snapshot then FAILs a
   converged pile.
3. Instrument absent: aged evidence carried no withdrawn
   stamps, age buckets, or stale-weak (plan summary didn't emit
   them) — firing was UNMEASURED even where it happened.
   14d `decay_measured:false` is honest (age gate >14d) and
   stays; the missing surface was 30d+.

**A7 p2 withdrawn despite evidence.** St Mary Hospital
kind=project (FY residual), existence .740→.839, evidence
maintained to Apr 2, withdrawn d14–90, triage d11 accepted
nothing p2 (only decoy reject — live card never presented).
Label preserved throughout rules out sensitive screen (it
relabels mechanical). Mechanism: FU standing judge drops the
project as org-echo; no employment keeper exists to
merge_into; drop withdraws + retires card before triage;
refresh evidence (>1 new day) re-opens re-adjudication and
the judge re-drops every checkpoint. Elmwood (evidence stops
d18) went dormant; St Mary (refreshing) stayed withdrawn —
the refresh itself kept it in the drop loop.

## Fixes

- **Decay bucket reachable** (`ask_quality.plan_asks`):
  decay-eligible `stale_low_value`/`expired` rows wait visibly
  in `decayed` (counted, pull-expandable) until FV sweep
  withdraws at forgiveness/moot grace. Answered/decided
  suppression still wins (moot ≠ decay); exemptions unchanged.
  EA/EE pins updated to the new behaviour, labelled.
- **Decay evidence** (`AskPlan.accounting`): `decayed_waiting_
  rows`, `stale_suppressed_rows`, `decay_fired_rows`,
  `stale_weak_pending` beside age buckets/oldest. Scorer
  `_ask_load` counts stale-suppressed as fired (pre-GH plans).
- **Decay measured at 30d**: `ASK_LOAD_GATE.decay_measured_
  span_days` 45→30 (weak tier crosses >14d); weak forgiveness
  judged only ≥45d. Bound 25 @30d unchanged. 14d still
  `decay_measured:false`.
- **Aged instrument**: driver emits plan decay fields,
  cumulative `withdrawn_by_reason` stamps, matched-structure
  `withdrawn_reason`/`judge_verdict`/`judge_drop_overridden`.
  Scorer A5 = cumulative fired (waiting-decayed + stale-
  suppressed + withdrawn `decayed_*`/`moot_*`) + bound +
  stale-weak=0; old evidence without stamps =
  UNMEASURED(instrument), never retro-PASS (c36 re-scores
  UNMEASURED both, A7 p2 still FAIL).
- **A7 judge-drop evidence guard** (`inference.judge_drop_
  overridden_by_evidence`: existence ≥0.70, ≥4 evidence days,
  evidence ≤21d old): standing-judge drop
  (`model_layer.apply_standing_judge_verdicts`, counts
  `drop_overridden_evidence`) and inference resurrection both
  keep the row proposed + carded for the owner instead of
  withdrawn; `awaiting_judge` hold exempted for overridden
  rows (the ask is the adjudication). Silence ratifies
  nothing; weak/stale/thin drops withdraw as before (FU junk
  fixture: existence .85/days 6/no fresh evidence still
  drops). Sensitive screen untouched and still wins.

## Steady-state arm (ready for exclusive smoke, not run)

`arms.steady_cells()` — pair differing in exactly one variable
(bundle ratification), both ignore all triage 30 sim-days,
seed 2027, p3/p4, user provenance, model-on cheap:
- GH-A `steady_ratified_ignorer_30d` (ratify-then-ignore;
  runner `--ratification-decision` plumbing, provenance=user)
- GH-B `steady_ignorer_30d` (never-ratified, egress must be 0)
Segments 2 cells parallel, per-cell TMPDIR, timeout 1200s/
cell. Runtime estimate (anchored c35/c36 14d walls 267–372s
ratified / 110–240s never, ×30/14, labelled estimate):
GH-A ~600–900s, GH-B ~240–520s — each ≤30min segment.
Preregistered gates in `PREREGISTERED_GATES` both arms:
pending ≤25, decay_measured + fired>0 (FAIL as measured, FV
predicted bound may FAIL until generation converges — not
loosened), decisions/ratified=0, S1 denominators, lemons/F1
below. `smoke_cells` still refuses >14d; steady is its own
guarded shape (exactly 30d, ≤2/segment).

**Lemons/F1 denominator ready**: scorer lemons block emits
`denominator{dead_facet, pre_change_assertion_days, post_
change_brief_days, ready, missing[]}` — vacuous shapes name
the missing leg; window block emits `f1_denominators` per
kind + `lemons_denominator`. At 30d F1 gate reads measured
with denominators, lemons judged only when denominator ready.

## Tests (targeted, borrowed ev venv, serial, each ≤2min)

- New `test_megaloop_gh_decay_a7.py` 5: decay bucket fires
  stale+expired-weak (answered/exempt neighbours), 30d gate,
  override thresholds, standing drop overridden (card
  survives, junk still withdrawn, no awaiting_judge hold),
  A7 sparse-clip judge-dropped anchor revives on refresh.
- GH+FV 11 passed; EA+EE+FU 18 passed; FY+int36 14 passed.
- Harness `test_steady_gh.py` + GA: 10 passed (pair single-
  variable, 30d ask_load, aged A5 old-evidence UNMEASURED →
  stamped PASS).
- Ruff unavailable in borrowed venv; py_compile clean.

## Residuals / smoke must-prove

- Override precision risk: strong-evidence judge drops now
  card — watch proposed precision/pile delta in steady +
  typical cells; guard thresholds are preregistered here, not
  tuned on smoke.
- Steady bound 25 may FAIL (FV prediction); that FAIL is the
  steady-state measurement. Decay fired>0 is the GH claim.
- Lemons may still read UNMEASURED(vacuous) if brief never
  asserts dead facet pre-change — denominator block names it.
- In-tree harness changes need shared `megaloop/sim/` sync
  (md5) before exclusive smoke, as prior cycles.
- A7 kind still project not employment; owner ratification
  via card is now reachable, kind fix remains FY residual.
