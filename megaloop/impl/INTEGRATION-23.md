# INTEGRATION-23 — DF held-push lead timing (smoke c22 fix)

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `de267ca`
(integration-22, backend 1903/web 115). DF `23df280` merged
`--no-ff` (merge `4dfe885`; DF was based directly on `de267ca`,
no textual conflicts, no web/iOS files). Cross-wall fix+pins
`fe7d0bc`; code tip `fe7d0bc` plus this report commit. Inputs:
impl/DF.md (carried in the lane commit),
sim/RESULTS-smoke-c22-ignorer.md (push S1 scorer 0/4 + 0/3 not
recovered, named 0; DE count-only held push fired p4 standalone
x2 overdue-framed on/after due, p3 append-only x2 first at d12,
no warning by due-48h; brief 1.0/1.0, caps hold, silence ratifies
nothing) + c22 typical (same rung fired once in p1 while the actor
was already deciding, precision 1.0 -> 0.917, still PASS). No sim,
no reviewers (per task) — manager freezes/re-smokes.

## What DF brings

Timing/framing only, no named S1 recovery claimed. (1) Signal
horizon: push rungs pass `horizon_days=3` to `held_due_signal`;
due in 2–3 days reads "N held items due soon -- decide
attribution" (window `due_soon`, count is that bucket only, plus
`earliest_due`); brief keeps the default tomorrow horizon and its
exact signal shape; CZ2/DD walls (sensitive/conditional/weak/
suppressed/twin) unchanged, held titles/labels never appear.
(2) Standalone/append timing: append opens at due-3; standalone
takes a nominal 09:00 owner-local slot, quiet/night clamped —
early-morning sweep -> today 09:00, due-3 afternoon/evening ->
due-48h 09:00 (no evening + next-morning double), first sighting
at/inside due-48h or urgent fires at once clamped, night sweeps
keep DE's 08:00 guard clamp. (3) Scheduler cadence:
`plan_owner_pushes` carries a count-only held digest candidate
(title = count message, no tier/consequential stamp, no
displacement rights) when no named digest is planned and an
undecided pile is in window, so the 15-minute CM sweep
materializes held-only owners without a surface open; a
standalone already scheduled for tomorrow's slot reads as
already-planned. (4) Bounds exact: 1/day on the firing day (slot
guard adopts/updates a pending standalone firing today-or-later,
delivered/dismissed firing today is the day's verdict even at
cap > 1), deferred standalone charged to the firing day's daily
budget, weekly/attention-off/cap-0/preemption are the digest's
own, post-reject still-held never stands alone, a pending
standalone whose pile got decided is cancelled. (5)
Already-deciding suppression: an attribution decision/deferral
within 48h suppresses the lead rung only (sweep + plan, pending
lead standalone cancelled); urgent rung and append unaffected;
silence ratifies nothing, no ask charged by any rung.

## Semantic conflicts found and fixed (`fe7d0bc`)

Three real defects, caught by the cross-walls (6 of 10 red
pre-fix, incl. 2 test-shape corrections):

1. **Post-reject overdue lent urgency/framing/count.** With a
   post-reject overdue row plus an undecided due-3 row, the
   overall signal window was `overdue`, so the standalone fired
   immediately (evening urgent buzz, no 09:00 slot), titled
   "1 held item overdue -- decide attribution" — the overdue row
   is the decided one — and recently-deciding lead suppression
   never applied. Fix: `held_due_signal` (push horizon only)
   also reports `undecided_window` / `undecided_message` /
   `undecided_earliest_due`, counted over the undecided bucket
   only; standalone title/body, fire slot, recently-deciding
   suppression, pending-lead cancellation, and the plan
   candidate all key on the undecided bucket. Overall
   count/message still serve brief/append, where post-reject
   rows keep counting (DD). Brief signal shape unchanged.
2. **Named entry on the firing day lost to the slot.** A lead
   standalone deferred to tomorrow 09:00 kept yesterday's
   idempotency key; a named entry appearing on the firing day
   minted (or, at cap 1, was suppressed by) a second digest
   while the standalone still fired count-only — append-wins
   broken across the slot, named S1 suppressed at cap. Fix: the
   sweep adopts a pending standalone firing today-or-later as
   the slot when entries exist, converting it in place to
   named+count (one push, standalone flag gone, fire time
   stands); if a named digest already owns today, the deferred
   standalone is cancelled (`named_digest`) instead of doubling
   the append. Delivered/dismissed standalones remain the
   firing day's verdict for the standalone rung only.
3. **Scheduler never reconciled a pending lead standalone.**
   Recently-deciding suppression removes the held candidate from
   the plan, so no sweep ran and a lead standalone scheduled
   before the owner started deciding still fired stale — DF's
   cancellation only happened on a surface-open sweep. Fix:
   `_apply_owner_plan` runs one escalation sweep first when a
   pending standalone exists (reconcile/convert/refresh under
   its own caps/attention walls; it cannot mint a second
   standalone while the slot exists), then plans against the
   updated schedule.

## Cross-walls pinned (all passing, `fe7d0bc`)

New `server/tests/test_integration23_megaloop.py` (10 tests):

- **Held no leak.** Sensitive, weak-interpretation, conditional,
  and identity-twin held rows due-3 never inflate the lead count
  (count 1, undecided_count 1 exact); payload count-only, no
  items/titles; brief horizon stays tomorrow (`held_due_signal`
  default returns None at due-3, brief shape unchanged);
  areas-scoped grant (full + wake brief) gets no `held_due`, no
  "held item" text, no held titles. Mixed post-reject/undecided
  buckets leak neither title and frame/count from the undecided
  bucket only.
- **Caps exact.** Weekly ceiling binds a lead standalone
  deferred to tomorrow (`weekly_cap`, daily unspent);
  attention-off and cap-0 owners get no scheduler
  materialization; dismissed lead standalone is the firing
  day's verdict at cap 2 (no resurrection/doubling, no ask
  charged, silence ratifies nothing); named conversion at cap 1
  is one push total, no double-spend.
- **Quiet/night timing exact.** 23:55-local sweep the night
  before due fires 08:00 on the due day (personal day rolled,
  "due today", never at night/after due); due-3 afternoon
  deferral into quiet 08:30–10:00 lands 10:00 on the due-48h
  day; DF's own pins stand (09:00 slot, due-48h deferral,
  quiet clamp, firing-day cap charge, scheduler idempotence).
- **Suppression/append.** Recently-deciding suppresses the
  mixed-bucket lead standalone and cancels a pending lead via
  the scheduler cadence, but the count still appends to a named
  digest; urgent rung still fires (DF pin).

## Verification (borrowed `experiment` venv; uv absent in VM)

- Targeted DF+DE+DD+AT+CM+CZ2+CA+BW+BY+BX+DA+DB+DC+AR+AJ+AB+AD+AP
  + escalation_guard/inbox_trust/brief_quality/brief_completeness/
  attention_policy/amendments/stakes_gate_bq/wake_brief +
  integration17/18/19/20/21/22/23: **265 passed**.
- Full backend: **1923 passed, 29 skipped, 18 xfailed,
  2 warnings** — green, exact (1903 + DF 10 + cross-wall 10;
  1970 collected = 1923+29+18). Run in file-list halves
  (979/9/0 + 943/20/18xfail + integration pipeline 1) per
  integration-21's SIGTERM precedent.
- Web: untouched (zero web/iOS files in DF + cross-wall diffs),
  not re-run; last web count stands at 21 files / 115 passed
  (integration-17).
- Ruff on touched Python files: clean.
- No exit drill / proving / PG chain re-run: no migration, no
  export/forget surface in the diff; integration-17 results
  stand (exit ok, proving 18/18, PG head 061).

## Residuals

- **No sim re-run** (per task/D6): DF claims timing/framing
  only — warning by due-48h, due-soon wording, no evening/night
  first surfacing, deciding-owner lead suppression. Whether
  count surfacing earns push-S1 gate credit remains the
  panel/scorer-definition question measured in c22 (scorer
  title-match credits count-only neither S1 nor precision; p4
  precision 0.0, typical p1 0.917); held titles still never push
  by name (quarantine wall). c22 push S1 0/4 + 0/3 must not be
  quoted as recovered until a re-smoke on the frozen candidate;
  watch lead-rung precision (due-3/due-2 surfacing is earlier
  and more frequent than DE's urgent rung, bounded 1/day inside
  daily/weekly caps, append-preferred, deciding-suppressed).
- Lead suppression keys on a decided attribution card within
  48h; deciding through a door that stamps no card still gets
  the lead rung (bounded as above). Quiet hours can still push
  the slot past due-48h (owner's setting wins, as with AT
  leads).
- Integration-22 residuals stand (ask-load cap+1/sequential
  panel call, structure ratification, Swift/APNs uncompiled,
  CM timer liveness sim-owed, CQ live poller, CX bootstrap
  trust, CP 18 BS xfails, cheap/live model unmeasured). Gate
  still 0/20; no sim or reviewer run here.
