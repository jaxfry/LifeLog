# EP — c30 push collapse: tier-B admission floor

Worktree `~/workspace/lifelog/mega-impl-ep`, base `7f2d517`
(integration-30). Local/synthetic, nothing pushed. Gate **0/20**
(no sim/reviewers/full suite, per lane scope).

**Board one-liner:** EP: c30 push collapse (typical 20/14→2/7,
S1 named 1/2+2/4, ignorer p4 1/2, warranted 1.0) was EL's
re-ensure sweep enforcing cheap-model tier-B/push=false as a
veto — tier B is now a deterministic admission floor
(`push_admitted`: explicit/A/B push, C model-decided, none
never), C/none no-push still cancels, targeted 56 tests green,
gate 0/20.

## Diagnosis (c30 evidence vs c29)

- **EL overbroad, confirmed.** In c29, reminders minted before
  the stakes verdict survived it (push_metadata tier/push
  `None/None` on 20/20 p1 pushes), so B/push=false obligations
  still pushed lead+main and scored warranted 1.0. EL added a
  re-ensure sweep after nightly classification; `ensure_due_
  reminder`'s pre-existing `stakes_no_push` (any tier but A,
  push=false) then cancelled lead+main for every B/C row. c30
  notifications are exactly the push=true subset (2/7 typical,
  8/6 ignorer, all tier A or B/true).
- **Every S1 miss is tier B/push=false, planned, brief-named:**
  p1 Pay transit pass renewal 1 (B/false; consent A/true
  pushed → 1/2), p2 Pay daycare invoice 2 + Submit overtime
  claim form 2 (both B/false; consent/licence A pushed →
  2/4), p4 Submit signed consent form bundle (B/false;
  Hartman A pushed → 1/2). The cheap model tiers real S1 work
  "B: real but recoverable" and separately says push=false;
  the raw push bit is not a safe veto.
- **EM title wall: exonerated.** No pending-attribution name in
  any missed title; rows are planned (not held/suggested) and
  brief named held 1.0 in all four cells.
- **EO corroboration state: exonerated.** Missed rows carry
  `corroboration_tracked`/confirmed-source planned state with
  `reminder_default: standard` — EO tracked them; EL's sweep
  then silenced them. (Duplicate *commitments* 7/7 typical is
  a separate layer, untouched here.)
- Warranted precision 1.0 was bought by silence: scorer
  warrants any named push matching a non-cancelled GT
  obligation, and c29's B/C pushes were warranted (p1 20/20).
  Restoring B admission restores warranted volume, not noise;
  the unwarranted class (cancelled webinar tier none, BN
  duplicate) stays cancelled by none/C no-push + EL identity.

## Fix (deterministic admission; model judges tier only)

- `stakes_gate.push_admitted(tier, push, explicit=)`: explicit
  owner request or tier A/B always pushes; tier none never;
  tier C keeps the model's push/no-push call; unknown tier
  keeps the legacy floor. HYBRID2 already promised lead+main
  for tier B — this makes admission match.
- `_validate_stakes` normalizes B→push=true at cache write
  (same toward-recall rule A/none already had); admission
  floor also covers legacy B/false caches already stored.
- `_push_wanted` (plan_pushes) delegates to `push_admitted`;
  `commitments.ensure_due_reminder` `stakes_no_push` and
  `_stakes_lead` use it, so EL's sweep now cancels only
  C/none no-push and creates/keeps lead+main for A/B.
- `amendments.build_s1_metadata` stamps push=true for A/B,
  false for none, so notification/planner metadata agrees
  with admission even on legacy caches.
- Silence ratifies nothing: classification/admission decide
  no card, merge, or attribution; suggested/quarantined/
  terminal walls in `ensure_due_reminder` unchanged.

Expected volume from c30 rows (planned dated A/B × lead+main
upper bound): typical 18/14 (c30 2/7, c29 20/14), ignorer
12/10 (c30 8/6, c29 15/8) — c29 shape minus C-tier pushes
(lemon juice/library), which stay silent on C/no-push.

## Tests

New `server/tests/test_megaloop_ep_push_admission.py` (3,
red first on missing `push_admitted`): admission matrix,
plan_pushes B/false lead+main with C/none no-push, nightly
sweep keeps B/false lead+main while C/false and none/false
cancel + cache normalized. Targeted (borrowed venv):
EP+EL+BQ+CA **36 passed**; EM+EO+AR **20 passed**.
`git diff --check` clean; ruff not in borrowed venv.

## Residual / next smoke checks

- Verify, don't assume: c31 expect S1 named back to 2/2,
  4/4, p4 2/2 if tiers repeat; warranted ≥.8 with B volume
  restored. A future S1 tiered C/push=false would still miss
  — that is now the model's one remaining veto; watch tier
  distribution, not just push bits.
- Duplicate commitments 7/7 (typical) and proposed precision
  are separate c30 regressions, not this lane.
