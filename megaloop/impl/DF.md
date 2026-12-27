# DF — held-push lead timing (smoke c22 ignorer/typical)

Local/synthetic only, nothing pushed. Base `mega-impl-df` @de267ca
(integration-22). Inputs: `megaloop/sim/RESULTS-smoke-c22-ignorer.md`
+ c22 typical, DE/DD/AT/CM reports. No sim re-run (D6); scripted
ignorer shape only, manager re-smokes.

c22 ignorer: DE's count-only held push fired, but overdue-framed
on/after the due day — p4 standalone d8 evening for a d8 due and
d13 23:55 local delivered d14 morning for a d13 due, p3 first
append d12, five days after invoice-1's d7 due. No warning by
due-48h. c22 typical: the same rung fired once in p1 while the
actor was already deciding attribution piles (precision
1.0 → 0.917, still PASS).

## Diagnosis (sweep schedule / fire-time computation)

1. **Signal window opened too late.** `held_due_signal` counted
   only overdue..tomorrow, so a due-3/due-2 warning could not
   exist; the earliest possible surfacing was the day before due,
   and any cap/digest/sweep miss that day pushed first surfacing
   to on/after due, overdue-framed.
2. **The scheduler never swept a held-only owner.** CM's
   `plan_owner_pushes` built a digest candidate only from named
   provisional entries (≤48h); with none, `run_push_plan_sweep`
   never called `sweep_inbox_escalations`. Held surfacing rode
   irregular surface opens (Inbox/commitments), hence evening
   fires. p3's append was late for the same reason compounded:
   the named digest it rode was itself a ≤48h rung.
3. **No lead slot in fire time.** Digest/standalone fire was
   `clamp(sweep moment)` (quiet/night guard only), so a 23:55
   sweep delivered next morning — past due for a that-day
   deadline — and an evening sweep buzzed that evening instead
   of taking a morning slot.

## Fix: lead window due-3d..due-48h, 09:00 local

1. **Signal horizon (push rungs only).** `held_due_signal` gains
   `horizon_days`; sweep and plan pass 3. Due in 2–3 days reads
   "N held items due soon -- decide attribution" (window
   `due_soon`, plus `earliest_due` for fire computation); the
   message count is that bucket only, so due-soon rows never
   inflate an "overdue" count. Brief keeps the default tomorrow
   horizon and its exact signal shape. All CZ2/DD walls
   (sensitive/conditional/weak/suppressed/twin) unchanged; held
   titles/labels never appear.
2. **Standalone/append timing.** Append opens at due-3 (count
   rides a named digest from the lead window). Standalone takes
   a nominal 09:00 owner-local slot, quiet/night clamped:
   early-morning sweep → today 09:00; due-3 afternoon/evening
   sweep → due-48h 09:00 (not evening + next-morning double);
   first sighting at/inside due-48h or urgent (due
   tomorrow/today/overdue) fires at once clamped, since waiting
   for the next 09:00 would miss the warning deadline; night
   sweeps keep DE's 08:00 guard clamp.
3. **Scheduler cadence.** `plan_owner_pushes` carries a
   count-only held digest candidate (title = count message, no
   tier/consequential stamp, no displacement rights) when no
   named digest is planned and an undecided pile is in window,
   so the 15-minute CM sweep materializes it without a surface
   open. A standalone already scheduled for tomorrow's slot
   reads as already-planned, not a second spend.
4. **Bounds exact.** Bounded 1/day on the *firing* day (a
   deferred standalone keeps yesterday's idempotency key, so the
   slot guard also adopts/updates a pending standalone firing
   today-or-later and treats a delivered/dismissed one firing
   today as the day's verdict, even at cap > 1). A standalone
   deferred to tomorrow is charged to tomorrow's daily budget;
   weekly windows, attention-off, cap-0, and preemption rules
   are the digest's own. Post-reject still-held piles count for
   brief/append but never stand alone (DE). A pending standalone
   whose pile got decided is cancelled on the next sweep, never
   delivered stale.
5. **Already-deciding suppression (typical precision).** An
   attribution decision/deferral within 48h suppresses the
   *lead* rung only (`held_due_recently_deciding`, in both sweep
   and plan; a pending lead standalone is cancelled). The
   urgent rung (due tomorrow or sooner) still fires, and append
   to a named digest is unaffected — protection does not depend
   on the owner finishing the pile, but a deciding owner is not
   buzzed early for it. Silence still ratifies nothing; no ask
   is charged by any rung.

Precision note: the lead rung can now surface on due-3/due-2 as
well as urgent days, still bounded 1/day inside the proactive
daily/weekly caps, undecided-only, append-preferred, and
suppressed while the owner is actively deciding. The scorer
still cannot title-match a count-only push (c22 panel question,
unchanged); DF moves the surfacing to where a warning can still
change the outcome and stops it reading "overdue" before due.

## Tests

New `server/tests/test_megaloop_df_held_push_timing.py` (10, red
first: 8/8 initial failed in the c22 shape): ignorer due-in-2d
due-soon standalone by due-48h (no titles/labels, 1/day, nothing
ratified); due-3 08:00 sweep → 09:00 slot; due-3 afternoon →
due-48h 09:00 slot with firing-day re-sweep updating in place
at cap 2; pending standalone cancelled when the pile is decided;
append due-soon at due-3; post-reject due-2d + far-due (4d)
never standalone/uncounted; recently-deciding suppresses lead
but not urgent; CM scheduler materializes held-only owner in
the lead window, idempotent on re-run; quiet-hours clamp of the
09:00 slot; deferred slot charged to firing-day cap.

Updated to DF semantics (intent preserved):
integration-17 held-twin test — the scheduler now materializes
the DE count-only rung for a held-only owner, so it asserts
count-only/no-leak/still-unpromoted instead of zero pushes
(pre-DE append-only shape).

After fix (experiment venv): DF+DE+DD+AT+CM+integration22+CZ2+
CA+BW+BY+DA+DB+DC+integration15/17/20/21 **118 passed**.
Ruff clean on touched files. Full suite not run.

## Residuals / not claimed

- No sim re-run: whether count surfacing earns push-S1 gate
  credit remains the panel/scorer-definition question from
  c22; DF claims timing/framing only (warning by due-48h,
  due-soon wording), not named S1 recovery — held titles still
  never push by name (quarantine wall).
- Lead suppression keys on a decided attribution card within
  48h; a typical owner deciding through another door that
  stamps no card still gets the lead rung (bounded as above).
- Quiet hours can still push the slot past due-48h (owner's
  setting wins over the lead deadline, as with AT leads).
