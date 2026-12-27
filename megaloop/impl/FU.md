# FU — precision/escalation: judge the standing pile, gate the card

Base d69464b, worktree mega-impl-fu, branch mega/impl-fu.
Local/synthetic/no-push. No smoke run (manager sequences, ≤30min
exclusive). Model calls only via Fireworks helper, pinned
deepseek-v4p1-flash-1214.

## Root cause: why EZ pack gain (.559→.754) didn't transfer

Pack = one shot over 14d, denominator = model structures only
(19.0→12.25), judge verdict IS the final set. In-product c35
denominator is the cumulative union of every surface, and the EZ
judge verdict-ed only NEW nightly proposals. Decomposition of c35
proposed sets (harness2.score construction, all 14 cells):

- Typical p1 33 = 13 entities + 3 life areas + 5 merge/ask cards +
  12 non-echo structures (4 candidate, 7 ratified, 1 proposed).
  Judge-gated nightly proposals are a minority; entities/life
  areas project from junk the actor already ratified, merge/ask
  cards ask about unratified junk. Neither surface ever met a judge.
- Ignorer p3 40 = 31 standing structures (28 proposed) + 9 inbox
  cards. Fourteen nightly runs mint variants cumulatively; known-
  subject backstop is exact-label + weak-containment only, and the
  standing pile was never re-judged or retired.
- Cold (model off) .222/.235 is deterministic-only: candidate/
  proposed structures alone. Judge scope was zero there by design.
- Standing-pile anatomy (live candidate/proposed, one-to-one
  matched, all c35 cells): candidate-state 1/61, routine detector
  5/73, place 0/34, household 0/14, project 20/74, person_circle
  3/21, person 27/51, org_role 8/8, model_layer 15/34.
  Existence confidence does not calibrate (≥.85 matched .374;
  project/routine/place ~0–.14 at every band) — per-kind numeric
  thresholds cannot rescue these kinds; adjudication can.
  Labelling ≠ judging: llm-labelled matched .302.

## Change

- `model_layer.py` (fu-nightly-v5 / fu-judge-v2): the one judge
  call now verdicts nightly proposals AND the standing unratified
  pile (`standing_judge_items`: candidate/proposed seed rows,
  cap 40/run, ratified/user-labelled excluded, screened labels
  only). Deterministic application: keep stamps the row; drop
  withdraws + retires its pending card accounted; merge_into a
  kept label marks merged; uncertain/merge-into-non-survivor
  abstains candidate/unasked; no verdict leaves the row untouched
  (truncation cannot mass-withdraw). Label-primary verdict
  matching (internal kind_hint vs judge kind vocabulary).
- Escalation tier: uncertain standing items re-adjudicated once
  with the full screened packet (`nightly_judge_escalation`,
  ledgered, subset-of-packet egress); still uncertain abstains,
  never reaches the user. Nightly uncertain demotes pre-card.
- `inference.py`: carding gate — when the nightly lane is enabled
  for the owner, project/routine/place/household/person_circle/
  recurring_context card only with a judge-keep stamp
  (`awaiting_judge` hold; llm labelling does not lift it; lane off
  = no hold, cold ask surface unchanged). Tier-0 label-shape
  holds ($0, cold-safe): mechanical hash place/household
  (`unnamed_place`), weak-label circle (`weak_circle_label`).
  Judge-drop resurrection guard: withdrawn until >1 new evidence
  day or user naming; stamp survives detector pattern rebuild.
- `nightly_adjudication.py`: seed carries label_source/detector/
  descriptive/holds; descriptive screened pre-egress like labels.
- Privacy: judge/escalation packets ⊂ screened nightly packet;
  no new content egress; ratified/user/consequential never
  model-dropped; silence ratifies/merges nothing.

## Measured (real judge replay on frozen c35 snapshots)

`megaloop/sim/fu_measure.py`, product prompt builders, summary-as-
cited-evidence (labelled: snapshots carry no raw evidence),
verdicts applied to snapshot + harness2 re-score. Conservative =
judged structures only; projected also removes entities/life/
merge+ask naming dropped labels.

| cell | standing | verdicts k/d/m/u | precision before→cons→proj | meanF1 before→cons |
|---|---|---|---|---|
| typ p1 | 6 | 1/4/1/0 | .212→.250→.269 | .536→.578 |
| typ p2 | 5 | 1/3/1/0 | .308→.444→.444 | .572→.631 |
| ign p3 | 31 | 15/14/2/0 | .200→.292→.353 | .328→.433 |
| ign p4 | 24 | 8/8/5/3 | .219→.353→.455 | .527→.674 |
| shared p1 | 4 | 0/4/0/0 | .176→.231→.231 | .539→.571 |
| shared p2 | 5 | 0/5/0/0 | .250→.316→.316 | .534→.573 |
| cold p1 | 27 | 11/9/6/1 | .222→.462→.462 | .492→.602 |
| cold p2 | 17 | 4/8/4/1 | .235→.600→.600 | .389→.264 |

Reading, honest: precision up in every cell, F1 up in 7/8 (cold
p2 over-drops true facets on summary evidence: St Mary/Sunshine/
people variants). End-state replay cannot reach ≥.5 in
typical/shared/ignorer because the denominator is already-
ratified junk + projections + merge/ask cards minted before any
gate; the carding gate prevents that denominator forming from
day 1, which only smoke can prove. Steady-state counterfactual
(`fu_measure_steady.py`, judge all live rows) is mixed/invalid
where recall lives in entities/ratified rows — not headlined.
Uncertain is used sparingly (5/119 standing); escalation resolved
or abstained without user asks.

## Cost, priced per tier (helper-reported usage)

- Tier 0 deterministic prefilter/gate: $0.
- Tier 1 judge (nightly + standing, one call): measured replay
  $0.00037–$0.00234/cell for the standing pile alone (1.5k–7.4k
  in / 0.4k–2.0k out tokens, summary evidence; product cited
  evidence larger). Incremental over EZ judge ≈ standing tokens
  only; pile shrinks as drops withdraw, so steady-state nightly
  increment ≪ first-night pile. All-in c35 was $0.00225/ppd;
  budget headroom to 1–4¢/ppd is >4x even at first-night pile
  prices every night.
- Tier 2 escalation (uncertain subset, full packet): $0.0001–
  $0.0016 when it fires (3/8 cells), else $0.
- Frontier scenario (unmeasured, arithmetic only): same tokens
  at $1.50/$6.00 per M (ai.py openai rates) ≈ 10x tier-1/2 —
  still ≤~$0.02/ppd at replay volumes; no frontier model was
  called (only pinned cheap is sanctioned).

## Tests

tests/test_fu_precision.py 4/4 (standing scope, verdict
application incl. card retirement, escalation wiring, holds).
Neighbours: EZ judge + FF gate 19 passed with FU; DK gates +
integration-33 15 passed. Targeted only, no full suite/smoke.

## Smoke must prove (manager sequences)

- Typical/ignorer/shared precision moves toward ≥.5 from day-1
  gating (not end-state replay): junk det kinds never card
  pre-judge, ratified-unmatched and entities/life-areas shrink,
  merge/ask cards about dropped labels disappear; F1/recall held
  (per-kind project/role not collapsing from over-drop), ask
  cards/pending down, ignorer pile converges faster.
- Cold: tier-0 holds only (no judge), brief/push S1 + counted-
  surfaced held, pending down from unnamed/weak-circle holds.
- Judge/escalation egress rows present, cost/ppd split visible,
  unratified/cold model calls still 0, leak 0, silence ratifies
  nothing, judge-dropped rows do not resurrect next inference run.

## Risks

- Over-drop of true thin facets (cold p2 F1 .389→.264 replay):
  mitigated by uncertain-for-named-recurrence prompt + escalation
  + re-evidence revival, unproven in-product.
- Awaiting-judge hold could starve true project/routine asks if
  nightly lane lags/fails: judge queues fail-closed already;
  hold lifts only on keep stamp, so a dead lane = no gated asks
  (person/org still ask). Smoke must watch pending-by-kind.
- Standing cap 40/run: large piles judge over multiple nights;
  unjudged gated kinds stay unasked meanwhile (ask burden down,
  recall delayed, labelled).
