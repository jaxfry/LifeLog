# EL — brief/push regression (c29)

Worktree `~/workspace/lifelog/mega-impl-el`, base `47f2663`
(integration-29). Local/synthetic, nothing pushed. Gate **0/20**
(no sim/reviewers/full suite, per lane scope).

**Board one-liner:** EL: c29 p2 push S1 3/4 + warranted .786 and
p3 brief .833 + silent S1 traced to one duplicate chain — BN
number-drop mint, merge card swallowing invoice 2, weekday-only
misdated duplicate, stale provisional brief names, pre-verdict
reminders ignoring stakes no-push; five deterministic gates +
5 tests, gate 0/20.

## Diagnosis (evidence vs c28)

- **p2 S1 miss is "Pay daycare invoice 2" (due Jan 15), not a
  cap.** BN extraction dropped the instance number ("Pay daycare
  invoice", due Jan 8); `obligation_identity_match` said no
  (numeric token one-sided), so a duplicate minted and pushed
  Jan 8 02:59. A merge card then paired it with invoice 2
  (possible_duplicate, similarity .75, different dues); the actor
  accepted day 8, invoice 2 was cancelled into the stale
  duplicate, and its lead+due pushes never existed. c28 had no
  BN duplicate and invoice 2 pushed lead+due.
- **p2 warranted .786:** unwarranted = BN duplicate push +
  cancelled-webinar lead+due. Webinar reminders minted Jan 10,
  stakes said tier none/push false Jan 11, and nothing re-checked
  outstanding reminders — both fired.
- **p3 misdated duplicate:** BN phrase "due [phone] (Sunday)"
  resolved to Jan 10 beside the tracked planned record due
  Jan 17 (both Sundays; the redacted date carried the week).
  Identity requires same due, so the rival minted as suggested,
  pushed hedged, and scored duplicate + misdated S1 silent.
- **p3 brief .833:** day 12 named 4 overdue provisional lines
  (incl. the misdated duplicate) while both due-tomorrow tracked
  obligations counted into overflow; day 13 counted due-today
  consent the same way. Trim popped due-tomorrow before stale
  overdue provisional names ever yielded.

## Fixes (deterministic gates; silence never ratifies)

1. `commitments.obligation_identity_match`: token sets differing
   only by a dropped numeric token are identity at the same due;
   differing instance numbers (1 vs 2) stay distinct at any due.
2. `model_wiring._apply_extraction_result`: BN twin check includes
   completed/cancelled (no resurrection mint), and an exact-title
   tracked rival at a different due blocks a BN mint whose date
   phrase carries no explicit calendar date (redacted/weekday-only
   cannot pick its week). Explicit-date readings still mint for
   adjudication; the tracked record is untouched.
3. `merge_adjudication.commitment_candidate_pairs`: non-exact
   lookalikes at different known dues or with differing instance
   numbers never become merge cards. Exact-title moved-deadline
   pairs still adjudicate; merges stay user-decided.
4. `brief_quality.render_compact`: oldest overdue provisional
   names yield (counted in overflow, at least one provisional
   name retained) before a tracked due-tomorrow/due-today name is
   counted away.
5. `stakes_gate.run_nightly_stakes`: freshly classified planned
   commitments re-ensure reminders — stakes no-push cancels
   outstanding lead+main, tier-A/push creates them, explicit
   reminder floors intact. Classification ratifies nothing.

## Tests

New `server/tests/test_megaloop_el_brief_push.py` (5 tests:
identity numeric-drop, merge-pair gate, brief day-12/13 shape,
stakes no-push cancels existing reminders, BN rival/terminal
non-mint with tracked record untouched) — **5 passed**.
Neighbors: bn_extraction + cz2 + dr + stakes_gate_bq **31
passed**; merge_adjudication_bo + do_wrong_merge_wall +
brief_quality + commitments **43 passed**. Borrowed venv from
mega-impl-ah (no `.venv` in this worktree; `uv` not on PATH).

## Residual / next smoke checks

- Single-seed c29: expect p2 S1 named back to 4/4 and warranted
  ≥.867 (webinar pushes gone), p3 brief named 1.0 and no
  duplicate/misdated tax; verify, don't assume.
- BN weekday-only dates with no tracked rival still commit as
  suggested (EC contract) — a wrong-week suggested with no rival
  remains possible; hedged naming + ratification card carry it.
- Hallucinated obligations (2/5 typical, 1/3 ignorer) untouched
  by this lane except the daycare duplicate class.
