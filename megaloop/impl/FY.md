# FY — aged anonymous overflow + A7 p2 + A1 late decay (panel c35)

Base d69464b (integration-35), worktree mega-impl-fy, branch
mega/impl-fy. Local/synthetic/no-push. Gate 0/20. No proof
smoke/aged rerun (exclusive later); unit fixtures only.

Board: every counted brief item is now attributable to a row
(overflow_items ref/bucket/due, openable/dismissible by id, no
spoken stale title; held/sensitive labelled count-only privacy
markers); A7 p2 live anchor structures deterministically from
sparse clips; A1 weekly routine decays on cadence by d45 and
was-ratified dormant rows are never withdrawn; aged scorer
cleanliness has a real denominator and fails anonymous counts.
Gate 0/20.

## Source row identity (the +1, traced)

p1's only commitment in aged c35 (commitments_total=1 every
checkpoint) is the triage-accepted d11 card "Bring your notes
to the Saturday robotics build session at Westbrook"
(commitment_acceptance, status 200). Ancient-overdue admission
(ancient_cap=0 compact) counted it "+1 more overdue" every
brief d15-91; p2 (0 commitments) never showed it; cancelled
naming was already [] (FQ). It was never the cancelled
harborview item. Unattributable because the brief payload
carried only the anonymous bucket count — no ref existed in
any evidence shape (driver also recorded no overflow items /
commitment snapshot). Instrumentation now makes the identity
checkable on rerun instead of inferred.

## Fixes

- Overflow attribution (`brief_quality.py`, `mcp_server.py`):
  `admit_obligations_attributed` returns per-row
  `overflow_items` {ref, bucket, due, status?} (ref =
  commitment/review-item id; GET/PATCH/DELETE
  /commitments/{id} is the open/dismiss path). No title rides
  the count (ancient naming = lemons; compact is broadcast).
  Wired through full + compact briefs, unaccepted not-shown,
  needs-review cap, calendar refs, and every trim pop in
  render_compact/trim_brief. Held/sensitive counts carry
  labelled count-only markers (held_wall/sensitive_wall) —
  privacy never weakens, anonymity is explicit. List capped
  at 20 with labelled unlisted remainder; budget
  reconciliation shrinks attribution to 1 listed + unlisted
  before busting cap or popping a due name (minimal ~170-char
  reserve in trim; slim item shape so named due lines do not
  yield at the 300-token ceiling — AP/AD pinned).
- A7 p2 (`inference.py` detect_projects): sparse clip-only
  life merges to 5 units (4 facets co-occur), so every facet
  phrase tripped the >60% glue guard; detectors proposed only
  people+circle (probe: units=5, candidates=5, all person).
  Glue now requires a real denominator (>=12 units) and
  proper-named recurring phrases are identity evidence.
  St Mary Hospital / Elmwood Clinic / pottery now structure
  deterministically as proposals for owner ratification.
  Residual: kind is project, not employment (org-role anchor
  still owns institution-as-employer when place/domain
  evidence exists); p1 job "northgate pharmacy" still
  sensitive-screened (pharmacy health term) — A3 neighbour,
  not claimed.
- A1 (`inference.py`): model-minted ratified chess carried no
  cadence pattern (flat 45d threshold) and reference lagged
  latest evidence in sparse checkpoints, so weekly routine
  stayed ratified to d60, dormant d75. Now detector touch
  (glue fix) or FI-maintenance cadence derivation from
  mention days gives cadence-relative threshold (14d floor);
  dormant by d45 in fixture. Withdrawn d90 mechanism: dormant
  was-ratified rows were exposed to sensitive/legacy sweep,
  candidate sensitive screen, and below-floor withdrawal —
  all three now guard was-ratified dormant (silence keeps
  dormant, never unratifies; FG principle, dormant gap).
  Live /inference/run reference=now was tried and reverted:
  breaks historical-fixture determinism (inference_engine);
  nightly already passes now, cadence fix suffices aged.
- Aged evidence/scorer in repo (`megaloop/sim/harness2/
  aged_driver.py`, `aged_score.py`, runner overflow_items):
  driver/scorer previously lived outside the repo, which is
  why attribution was impossible in evidence. Checkpoint now
  records brief_overflow, brief_overflow_items,
  commitments_all (id/title/status/due). Scorer
  brief_cleanliness: denominator = stale opportunities
  (brief-days after cancelled due d12) + named due lines +
  counted due; gate UNMEASURED(vacuous) only at denominator
  0; FAIL on stale naming, anonymous counted (counted minus
  listed/count-only/unlisted attribution), unresolved
  commitment refs, or counted closed rows. Re-scored c35
  evidence honestly: p1 FAIL (denominator 12, anonymous 6),
  p2 PASS non-vacuous (denominator 6, stale 0).

## Tests

`tests/test_megaloop_fy_aged_overflow.py` 7/7: ancient
attribution to source row (no title), compact attribution +
held marker + budget, cap unlisted labelling, trim-pop
attribution, A7 p2 sparse-clip structuring (deterministic,
no model), A1 cadence decay d45 + dormant-not-withdrawn d90,
was-ratified sensitive-sweep survival. Aged scorer test in
harness2 tests (standalone pass; repo harness2 test file does
not collect at base — renderers/world modules absent from
repo copy, pre-existing).
Neighbours: FM+FQ 10/10, FI+FG+BY+DR 22/22 (FI mechanism
count assertion updated to outcome: detector touch now
maintains the live clock), brief_quality+AD 28/28 after
budget-reserve fix, AP+AD+FY 29/29, FS+FP+brief_completeness
28/28 after trim attribution shrink, inference_engine 12/12,
AP/AR/escalation 26/27 before slim-item fix (AP ceiling now
green in AP+AD+FY run).

## Smoke/aged criteria (exclusive rerun)

- Aged p1: overflow overdue 1 with overflow_items ref
  resolving in commitments_all to the robotics-notes row
  (planned, due <=d7); brief_cleanliness PASS denominator
  >0, anonymous 0; cancelled naming/counting still 0.
- Aged p2: A7 live anchor structured by d14 checkpoint
  (proposal or ratified after scripted triage accept),
  ratified/alive d90 on refresh evidence; cleanliness PASS
  denominator >=6.
- Aged A1 both: routine dormant by d60 checkpoint (expect
  d45), never withdrawn at d90; was_ratified kept.
- Smoke: brief/push S1 and due recall unchanged; watch
  precision/pending for glue-guard early-sparse proposals
  and brief token median for overflow_items footprint
  (reconciled, ~170-char reserve only when overflow exists).
