# INTEGRATION-20 — DC earlier attribution / held-due hedge (smoke c19 fix)

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `9c7dee6`
(integration-19, backend 1867/web 115). DC `43981fe` merged `--no-ff`
(merge `5256bc0`; DC was based directly on `9c7dee6`, no textual
conflicts, no web files). Cross-wall fix `48fd960`; code tip
`48fd960` plus this report commit. Inputs: impl/DC.md (carried in
the lane commit), sim/RESULTS-smoke-c19.md (push S1 recovered 1.0/1.0,
brief due 0.286/0.727 FAIL, release day 9-10, structure ratified 0
under the reserve). No sim, no reviewers (per task) — manager
freezes/re-smokes.

## What DC brings

Diagnosis: DB's reserve was reactive/narrow — it blocked only future
structure asks after a card had deferred, while the cold all-cap
(3/7d) was already spent by 1 structure ask + 2 commitment digests,
so surfacing waited for the rolling window (day 9/10) and brief dues
days 4-8 missed. DC: (1) a budget-denied attribution card displaces
the most recent pending undecided structure-class ask (never a
commitment digest, named-S1, or another attribution card; displaced
card returns to `ask_deferred`, ledger row retained verdict
`deferred` + `attribution_displaced` snapshot, measured in
`member_rows`, consuming no cap), and `surface_proposals` ensures
attribution before charging inferred structure in the same run;
(2) count-only held-due hedge (`held_due_signal`: still-held due
recent-overdue ≤7d through tomorrow, CZ1 identity once, sensitive/
conditional/negated/cancellation/unresolved/suppressed excluded;
exactly `{count, window, message}`) in whole-life full + compact
brief with overflow credit, and riding the escalation digest push
under the same proactive caps/attention-off/quiet clamp, standalone
count-only when no named entries; (3) reserve bounded at
`ATTRIBUTION_RESERVE_MAX_DAYS = 10` from deferral or decision.

## Semantic conflicts found and fixed

Cross-wall commit `48fd960` (new
`server/tests/test_integration20_megaloop.py`, 5 tests, all red
pre-fix):

- **DC x DB reserve expiry never arrived.** Every denied
  ensure/sweep retry rewrote `ask_deferred.at`, so the 10-day bound
  refreshed forever under exactly the triggers DC/DB added —
  structure starvation unbounded. Fix: denial writes preserve the
  first-deferral timestamp (`amendments._deferred_at`); pinned with
  retries at day 3/6, structure allowed day 11.
- **DC x BW displacement hid cards gratuitously.** Displacement ran
  regardless of denial reason: with the weekly cap spent by decided
  asks + digests, withdrawing an old outstanding structure ask freed
  no weekly slot, attribution still deferred, and the victim stayed
  hidden with its charge erased from the caps (same shape for a
  batch-shared charge). Fix: if the retry still denies after ≤3
  displacements, every victim is restored exactly (ledger verdict/
  snapshot and card payload).
- **DC x BW displaced card stayed visible.** `inferred_structure`
  is not a `REVIEW_ASK_CLASSES` kind, so the Inbox-list gate
  (`charge_review_item_ask`) returned `(None, None)` and the
  displaced card remained visible while its ledger row consumed no
  cap — visible cards exceeded the exact cold all-cap by one. Fix:
  a deferred non-ask card re-charges at the gate (outstanding row
  reuses; denial keeps it invisible; window roll re-surfaces it
  charged exactly once, deferral cleared; outstanding depth stays
  exact — re-surface also waits for a decided attribution ask).
- **DC x inference charge-free backfill.** `surface_proposals`
  treated the displaced pending card as live and `record_existing_ask`
  backfilled a fresh outstanding ledger row (no budget check,
  `surfaced_at=created_at`) — an invisible ask re-blocking the caps
  and inflating `member_rows` every run, and the structure never
  re-entered `waiting`. Fix: deferred pending cards are not live
  and not backfilled; their structure re-enters `waiting` and
  re-charges only when budget allows.
- **DC x CZ2 weak held rows counted.** `held_due_signal` had no
  confidence gate, so a weak-reading (<0.70) held row contributed
  to the brief/push count, contradicting the CZ2 guard. Fix: mirror
  the escalation provisional gate (interpretation confidence, else
  row confidence; unknown still counts hedged).

## Cross-walls pinned (all passing)

- **DC x BW caps/ledger exact.** Day-one displacement net cards 3 =
  cold all-cap, `member_rows` 4, displaced verdict `deferred`,
  digests untouched (DC test); rollback shape above; displaced card
  invisible at the list gate while caps full, re-surfaces after
  window roll + attribution decision (`member_rows` 5, cards 4);
  no backfill row from `surface_proposals`, ledger length unchanged.
- **Held titles never leak.** Brief full+compact and push
  title/body/payload count-only, no held title/label (DC tests);
  scoped grant (areas-scoped, full + wake) gets no `held_due`, no
  "held item" text, no held titles — the count itself is whole-life
  only; weak held row not counted (count 1, not 2).
- **Reserve expiry.** Denied `attribution_reserve` day 3, allowed
  day 11, and expiry survives repeated ensure retries (above).

## Verification (borrowed `experiment` venv; uv absent in VM)

- Targeted DC+DB+DA+BW+CZ1+CZ2+AT+CM+CV + integration17/18/19/20:
  **80 passed** (28.90s).
- Full backend: **1876 passed, 29 skipped, 18 xfailed,
  2 warnings** (680.26s, rc=0) — green.
  1867 + DC 4 + cross-wall 5 = 1876.
- Web: untouched (zero web/iOS files in DC + cross-wall diffs),
  not re-run; last web count stands at 21 files / 115 passed
  (integration-17).
- Ruff on touched Python files: clean except 1 pre-existing SIM201
  in `inference.py` (untouched lines, also noted by DC).
- No exit drill / proving / PG chain re-run: no migration, no
  export/forget surface in the diff; integration-17 results stand
  (exit ok, proving 18/18, PG head 061).

## Residuals

- **No sim re-run** (per task/D6): brief-due recovery depends on
  day-0/1 attribution surfacing + actor decision and/or the scorer's
  overflow credit counting the count-only hedge; c19 brief
  0.286/0.727 must not be quoted as recovered until a re-smoke on
  the frozen candidate. Watch ask-load accounting (displaced rows in
  `member_rows` vs net cards — a glimpsed-then-withdrawn card is
  measured, panel judges), structure ratification under the bounded
  reserve, and held-due push repeating daily while held items stay
  due (≤7d decay + proactive caps bound it).
- Displacement residual (DC, unchanged): if the cap is spent by
  decided asks + digests with nothing pending to displace, the card
  still waits for the window (caps exact; rollback now guarantees
  nothing is hidden in the attempt) — the held-due hedge covers the
  brief meanwhile.
- Integration-19 residuals stand (Swift/APNs uncompiled, CM timer
  liveness sim-owed, CQ live poller, CX bootstrap trust, CP
  18 BS xfails, cheap/live model unmeasured). Gate still 0/20;
  no sim or reviewer run here.
