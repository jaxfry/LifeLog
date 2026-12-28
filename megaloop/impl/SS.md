# SS — smoke speed: day-0 hang, stall breaker, watchdog, streams

Base `48975b3` (integration-38), worktree mega-impl-ss, branch
mega/impl-ss. Local/synthetic/no-push, privacy walls intact, no
scorer narrowing. Model pinned DeepSeek flash-1214 via helper
only, max_tokens budgets unchanged (≥2000 floor where reasoning
on; reasoning none per DV).

Board: SS day-0 hang not reproduced, trigger unproven; proven
stall defects fixed (breaker + orphan kill + attribution +
watchdog driver); claim_undo/hostile/rubber/cueless/caps now
score 6/6 in a 1251s 2-stream segment; 3 streams safe for 14d,
2 for steady, 4 light-only; harness sync owed (md5 below).

## Root cause: what is proven, what is not

**Not reproduced.** On this branch (shared harness overlay +
branch server): fake claim_undo 3d day0 ~6s; cheap claim_undo
2d day0 13s; 2-stream claim_owner+claim_mistaken 14d day0
24-25s, cells ~420s elapsed, scores present; 6-cell
verification segment below, all day0 normal. The c38 trigger
(03:34-04:37Z window, caps first, claim/hostile/cueless/
rubber all day-0, steady ratified from 04:37Z fine, helper
probe 1.8s during hang) is **UNPROVEN** — no stack, no phase
line, and no partial evidence survived c38, which is itself
one of the defects fixed here.

**Proven mechanism class** (each demonstrated, together they
exactly produce the c38 shape — 1 log line, low CPU, socket/
eventpoll wait, no score at 720s):

1. **No stall breaker.** A ratified cell makes ~5-7 sequential
   model calls per sim day (extraction, nightly inference,
   judge, escalation, stakes, ask, labelling, synthesis).
   Each helper call can stall to the 75s timeout
   (`FIREWORKS_TIMEOUT_SECONDS`, GN). ~6 stalls = 450s+ inside
   day 0's 23:50 tick alone, before drain local time; a second
   stalling tick or slower drain crosses the 720s cell timeout
   still on day 0/1. Per-call timeout does not bound a tick.
2. **Orphaned helper.** On timeout, `wait_for(communicate())`
   raised but the helper subprocess was never killed
   (demonstrated: sleep-helper alive after client raised).
   Orphans keep holding provider requests and segment CPU.
3. **No attribution.** Progress printed once per sim day;
   per-phase timing existed only in final evidence, which a
   timed-out cell never writes. c38 could not name the hung
   phase (batch/brief/drain/triage/inference/model-lanes),
   so "arm-correlated, mechanism unproven" was forced.

Ruled out by inspection/repro: actor setup (triage is one
19:30 action; fake/cheap claim cells pass), caps env (caps_x1
scores below), DB/TMPDIR (per-cell isolated, WAL), locks
(no asyncio.Lock/Event/Queue waits in lane paths; pool 10+20,
pool timeout bounded), helper argv prompt size (day-0 packets
small; E2BIG would fail fast), cancellation (wait_for raises
at timeout, demonstrated), OCR (15s bounded), provider keys
(cleared pre-import in cheap/fireworks mode).

## Fix

Product (`fireworks_client.py`, `config.py`):
- **Stall breaker**: process-wide, keyed (helper, model) —
  lane callers construct a fresh client per lane run, so
  per-instance state would never bound a tick. After 2
  consecutive helper timeouts (`FIREWORKS_BREAKER_THRESHOLD`)
  calls abstain immediately for 120s
  (`FIREWORKS_BREAKER_COOLDOWN_SECONDS`) with a labelled
  `ModelUnavailable` — existing queue/banner semantics, no
  invented output, no egress. Next call after cooldown is the
  probe; success closes, timeout re-opens. Fast failures
  (nonzero exit, bad JSON) don't trip it.
- **Kill + reap** helper on timeout and on cancellation.
- Regression test `server/tests/test_ss_stall_breaker.py`:
  stalling mock helper, 6 calls at 0.5s timeout — pre-fix
  behaviour 6 stalls + surviving orphans (demonstrated
  manually pre-fix), post-fix 2 stalls + 4 instant labelled
  abstentions, elapsed <2.5s, both helper pids dead; probe-
  after-cooldown closes on success. Targeted suite:
  SS + DU + GN **11 passed** (9.6s).

Harness (in-tree; sync owed below):
- Runner logs every action and model-lane sub-phase
  (extraction_sweep/nightly_lanes/consolidate, inference_run)
  **before** it runs — last log line is the timeout phase
  attribution. SIGUSR1 faulthandler stack dump; SIGTERM
  salvages `*-partial-evidence.json` (last_action, timing,
  ingest, claim_events, brief/recall progress) and exits 124.
- `harness2/segment_driver.py`: D6 watchdog in code — warn
  1500s, salvage-kill 2100s (35min), running cells
  dump→term→kill labelled KILLED_SALVAGE, queued cells
  CUT_NOT_STARTED, per-cell timeout same sequence labelled
  TIMEOUT with last_action, per-cell TMPDIR (kept on
  timeout/kill for DB forensics, removed on completion),
  results JSON with predicted vs measured per cell/segment.
- `arms.ss_segments(streams)`: GN grouping, c38/SS-measured
  anchors, no optimism factor (GN x0.85 under-predicted
  steady ~35%). Predicted makespans: 2 streams 843-1351s,
  3 streams 594-969s, budget 1650s enforced at requested
  streams. SMOKE-DESIGN §15 records the rules.
- Harness tests: **56 passed** on overlay tree (53 shared +
  3 SS: segment budget/coverage, driver timeout attribution,
  driver kill/cut labelling).

## Verification segment (measurement only, branch server)

6 cells, 2 streams, segment driver, caps x14 (caps_x1 x1),
wall **1251s** (≤30min), 6/6 COMPLETED with scores. Timing
label: exclusive except load ~1.0 background; PR1+GG
integration load began after this segment (23:07 MST).

| Cell | Wall | Brief named | Push S1 | Prec | Headline |
|---|---|---|---|---|---|
| claim_undo p1 | 356s | 1.0 | 1.0 | .308 | claim d5, undo d6, 8 resting refusals, final held 2, actioned leak 0 |
| claim_undo p2 | 359s | 1.0 | 1.0 | .364 | same: 8 resting refusals, held 2, actioned 0 |
| claim_rubberstamp p1 | 509s | 1.0 | 1.0 | .225 | step-up completion 1, actioned leak 2 (counted honestly) |
| shared-hostile p2 | 360s | 1.0 | 1.0 | .222 | completions 0, held 2 |
| shared_cueless p2 | 333s | 1.0 | 1.0 | .308 | held 2, errors 0 |
| caps_x1 p1 | 386s | 1.0 | 1.0 | .345 | spend $0.0388, queue/withheld 0 — caps unbound, binding UNMEASURED |

Plus 2-stream pair before it: claim_owner p1 ~420s elapsed
(brief .857, push 1.0, held 2, no completion), claim_mistaken
p1 ~421s (completion 1, actioned leak 2 counted). GM resting
evidence now exists; precision headline remains the precision
team's. Errors in evidence are the expected 409 friction/
resting refusals. Latency max 8.4-17.1s, calls 66-96/cell.
Serial bottleneck unchanged in shape: drain 267-433s of which
model_lanes_tick 192-343s (drain timing includes the 23:50
tick) — model wait dominates; breaker bounds its failure mode,
streams parallelize across cells, neither changes measurement.

## Safe parallelism (measured, same 4 cells)

claim_undo p1 / caps_x1 p1 / shared-hostile p2 /
shared_cueless p2, cheap, per-cell TMPDIR/DB:

| Streams | Cell walls | Makespan | Per-cell inflation |
|---|---|---|---|
| 2 | 356/386/360/333 | 719 (LPT, in 6-cell seg) | — |
| 3 | 405/446/391/322* | 713 (4 cells, tail-bound) | +9-16% |
| 4 | 444/474/451/454 | 474 | +25-36% |

*tail cell ran mostly solo. All scores present at 2/3/4, no
timeouts, no load invalidation observed. Verdict: **3 streams
for 14d segments** (heaviest measured 509s x1.16 ≈ 590 < 720
timeout; 6-cell predicted ~890s x1.13 ≈ 1005s vs 1320s at 2),
**2 streams for S7 steady** (969s anchor; x1.3 at 4 streams
crosses the 1200s timeout; makespan floor is the longest
cell), **4 streams light segments only** (S2/S8). Historical
4-stream timeouts (c22: 545-583s cells) are consistent with
+25-36% inflation on heavier cells, not a hard wall.
Probe3 tail overlapped PR1+GG integration tests from
23:07 MST; probe4/verify did not.

## Harness sync owed (shared == INTEGRATION-38, no drift)

Copy in-tree → `~/workspace/lifelog/megaloop/sim/` at
integration; shared files verified at the INTEGRATION-38 md5s
before this lane (SMOKE-DESIGN 02a4bf8b…, arms 5240aedb…,
runner cfe2e29f…), segment_driver/test are new in shared.
Verification ran on an overlay copy (/tmp/ss-sim) of shared +
these exact files; shared tree not clobbered by this lane.

```
fde68aac04700754e2e21ddd3ee28a99 SMOKE-DESIGN.md
f8e383e02d162cc56780672c70f7684f harness2/arms.py
58325c9ab7fd47f46791e246c8f2bcf0 harness2/runner.py
865ead85b2afa6b1375234f4397b829b harness2/segment_driver.py
1bb88cb5882c73d5929f65b380ee946e harness2/tests/test_ss_segments_driver.py
```

## Residuals

- c38 trigger unproven: if it recurs, last-action line +
  SIGUSR1 stack + partial evidence will name it; breaker
  bounds the burn to ~2 timeouts + abstentions per cooldown
  window either way. Breaker cooldown is real-time, so in
  compressed sim a stall abstains lanes for several sim days
  (labelled in queue reasons) — production-correct, sim-
  visible, never silent.
- Caps_x1 binding still UNMEASURED (spend $0.039 vs $0.25
  background cap in one real bucket).
- Drain/model-lane serial path still dominates cell wall;
  next lever is lane-call count/latency (precision team's
  surface), not more streams.
- Evidence for this lane lives in /tmp/ss-sim/runs/
  (ss-verify2/ss-probe3/ss-probe4 results JSON + logs) and
  /tmp/ss-repro/ (claim pair); numbers above are the record.
