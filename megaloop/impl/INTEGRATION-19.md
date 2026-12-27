# INTEGRATION-19 — DB suggested surfacing / attribution reserve (smoke c18 fix)

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `f905f9b`
(integration-18, backend 1858/web 115). DB `ae68b85` merged `--no-ff`
(merge `a149eff`; DB was based directly on `f905f9b`, no textual
conflicts, no web files). Cross-wall fix `02977a4`; code tip
`02977a4` plus this report commit. Inputs: impl/DB.md (carried in
the lane commit), sim/RESULTS-smoke-c18.md (DA release works where
accepted, brief due 0.143/0.0, push S1 0/0, suggested 13/14+11/14).
No sim, no reviewers (per task) — manager freezes/re-smokes.

## What DB brings

Evidence correction to the c18 premise: the stuck pile is not
non-held — every suggested row in c18 is quarantined (13/13 p1,
11/11 p2), correctly excluded by CZ2/brief/push. The seam was
starvation of the second attribution ask: DA's re-ask is
structure-class, cold BW caps were spent by commitment digests +
inferred-structure asks, so it sat `ask_deferred`/invisible while
brief `pending_inbox_count` rose to 11. Separately, ordinary
non-held suggested rows had no acceptance surface and the compact
wake brief stripped their provisional hedge. DB: a pending deferred
attribution card reserves the structure budget (other structure
asks denied `attribution_reserve`, caps unchanged, attribution
exempt from the reserve not the caps); one BW-digest-coalesced
`commitment_acceptance` card per ordinary suggested row (never
held/conditional/negated/sensitive/unresolved/sealed/CZ1-duplicate/
already-asked/decided), explicit-id bulk accept under the same
walls, decide-accept through DA promotion; sweep triggers ensure
both card kinds (no worker dependence); full + compact brief carry
the provisional hedge. Silence never ratifies.

## Semantic conflicts found and fixed

Cross-wall commit `02977a4` (new
`server/tests/test_integration19_megaloop.py`, 6 tests; 3 red
pre-fix, plus one stale integration-17 ledger assertion updated to
DB's sweep-minting contract — exactly one coalesced digest charge
where it previously asserted no charge):

- **DB x DA/CV stale reserve.** The reserve keyed only on a pending
  deferred attribution card. If the whole pile was decided on
  another door (explicit ratification correction), the stale card
  blocked every structure ask forever and `ensure_attribution_
  review_cards` returned early without retiring it. Fix: the
  reserve predicate (`amendments.budget_denial_reason`) counts a
  deferred card only while its snapshot still contains an
  undecided capture (unknown/non-explicit/no subject — the pile
  predicate); ensure retires pending cards whose pile no longer
  exists (`dismissed`, `resolved_by: pile_resolved_elsewhere`,
  deferred flag cleared).
- **DB x DA held-after-mint.** An acceptance card minted while a
  row was ordinary stayed visible (title naming) after a later
  shared-source sweep quarantined the row, because
  `ensure_suggested_commitment_cards` returned the pending card
  without re-charging it; rejecting that card also cancelled the
  held row. Fix: ensure re-charges existing pending cards (charge
  gate re-hides quarantined cards, outstanding charges reuse their
  ledger row), and decide-reject no longer cancels a held row —
  only the attribution decision decides held work (accept was
  already guarded).
- **DB x BW deferred acceptance starvation.** The same missing
  re-charge meant a digest-deferred acceptance card never surfaced
  on later sweep triggers after the window rolled (only an Inbox
  list charge could rescue it). The re-charge fix surfaces it on
  sweep, charged exactly once, ratifying nothing.

## Cross-walls pinned (all passing)

- **DB x BW caps/reserve.** Cold account: first pile surfaces,
  second defers on structure <=1/day; commitment digest acceptance
  card is not reserve-blocked and cannot steal the reserved slot
  (AB partition), ledger exactly 2; inferred structure denied
  `attribution_reserve`; window rolls, re-ask surfaces inside caps
  (ledger 3), reserve lifts, structure allowed next day, held pile
  still held throughout.
- **DB x DA attribution.** Stale-card reserve lift + retirement
  (above); held-after-mint re-hidden, bulk explicit expansion
  skips, reject does not cancel, push entries never name it.
- **DB x CZ1 dedupe.** Paraphrase twins ("Chemistry titration lab
  report" / "Submit ...") get one acceptance card; accepting the
  representative promotes it, the twin is never re-asked (planned
  twin owns surfacing), brief names the work once, no duplicate
  rows minted (2 before/after).
- **Held never surfaces.** Sweep minting + push + compact brief:
  ordinary suggested named once provisional (AB swap into
  `unaccepted_due` once its card exists), held title absent from
  cards, notification text, and the whole brief JSON.

## Verification (borrowed `experiment` venv; uv absent in VM)

- Targeted DB+CZ1+CZ2+DA+BW+AT+CM+CV + integration17/18/19:
  **71 passed** (27.08s).
- Full backend: **1867 passed, 29 skipped, 18 xfailed,
  2 warnings** (681.66s, rc=0) — green.
  1858 + DB 3 + cross-wall 6 = 1867.
- Web: untouched (zero web files in DB + cross-wall diffs;
  `git diff f905f9b..HEAD -- web/` empty), not re-run; last web
  count stands at 21 files / 115 passed (integration-17).
- Ruff on touched Python files: clean.
- No exit drill / proving / PG chain re-run: no migration, no
  export/forget surface in the diff; integration-17 results stand
  (exit ok, proving 18/18, PG head 061).

## Residuals

- **No sim re-run** (per task/D6): brief-due/push-S1 recovery
  depends on the typical actor accepting the now-visible
  attribution re-ask and/or expanding the suggested digest; c18
  zeros must not be quoted as recovered until a re-smoke on the
  frozen candidate. Watch structure-ask delay while a re-ask is
  deferred (by design it outranks inferred structure; an ignorer's
  deferred card holds the reserve until decided — caps still hold,
  held stays unnamed), and a second pile in the same steady window
  can still defer on the all-asks cap (reserve prioritizes, never
  exempts).
- **Scorer caveat for re-smoke:** once DB mints an acceptance card,
  AB's swap moves the suggested row out of brief `open_commitments`
  into hedged `unaccepted_due`; harness2 brief scoring reads
  `open_commitments` titles only, so brief-due recall can understate
  hedged naming (and ordinary suggested rows that CZ2 previously
  named in open now name in `unaccepted_due` until accepted).
  Manager should confirm the scorer counts `unaccepted_due` or
  read the metric with that blind spot named.
- Weak-reading (<0.70) ordinary suggested rows get an acceptance
  card but still never brief/push-name provisionally (CZ2 guard
  unchanged); unknown-confidence rows digest hedged but do not lead
  (AT gate unchanged).
- Integration-18 residuals stand (Swift/APNs uncompiled, CM timer
  liveness sim-owed, CQ live poller, CX bootstrap trust, CP
  18 BS xfails, cheap/live model unmeasured). Gate still 0/20;
  no sim or reviewer run here.
