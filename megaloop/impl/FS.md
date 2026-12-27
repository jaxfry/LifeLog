# FS — cold downstream fix (FN trace)

Base `5ee7382` (integration-34), worktree `mega-impl-fs`.
Local/synthetic, nothing pushed. Gate **0/20** (no sim run here;
c35 cold is the proof: counted-surfaced 3/17 + overtime push).

**Board one-liner:** FS fix: (1) wake/compact brief overflow now
preserves `unaccepted_due` + `sensitive_due_count` count-only
(reconciled shown-cap+held+sensitive, no double-count, no naming)
in every brief shape — FN counted 0/17 becomes counted 3/17,
named still wall-by-design; (2) named consequential provisional
(tier A/B/unknown, broadcast-safe) waives the rolling weekly
ceiling with daily ~1/day cap strict, and under daily-full
density displaces one pending lower-warranted lead
(tier C/none or non-consequential; never main/explicit/delivered/
tier-A/equal-class) one-for-one, net interruptions unchanged,
waiver/displacement stamped in payload+audit; (3) union
sensitive count digest coalesces count-only onto an
already-allocated pending push firing today when the digest
slot is cap-blocked (no new interruption, idempotent update,
strip on decide/digest-carries-it/cap-0/attention-off).
Privacy never weakens; cap 0 never waives/displaces/appends.

## What changed

- `brief_quality.render_compact`: whitelist keeps
  `sensitive_due_count`; `unaccepted_due` reconciled as
  `max(caller_total, shown_cap + held + sensitive)` so the
  production folded total and parts-only callers both preserve
  exactly, trim pops increment from the honest base.
  `overflow_line`: sensitive subset never double-counts;
  sensitive-only shapes still get a count line (en/fr catalog).
- `escalation`: `_weekly_waiver_entry` /
  `_displacement_entry` class; lead `_budget_ok(waive_weekly,
  displaced_day)`; digest stamps S1 metadata before the cap
  decision (waiver was decided tier-blind); displacement helper
  cancels one victim with `push_displaced` marker + audit,
  rollback if no usable slot; sensitive-count append reconcile
  (one marker/host, update in place, strip stale).
- `stakes_gate.plan_pushes`: same class mirrored so the CM
  scheduler gate agrees with delivery — weekly waiver,
  one-for-one displacement (allocated day net unchanged even at
  3-fire density), `count_only` digest coalesce plan entry
  (allocated unchanged). `plan_owner_pushes` marks the
  sensitive-only digest `count_only` and ranks a consequential
  member first for the digest's allocation class.
- `commitments._ensure_lead_reminder`: a displaced ratified
  lead is never resurrected by re-ensure (main+brief remain;
  moved deadline mints a new lead key).
- `push_plan_scheduler`: coalesced count append counts as
  materialized, not delivery-deferred.

## Policy bounds (warranted precision)

- Weekly waiver only on a day the daily cap admits (or a
  one-for-one displaced slot): interruptions stay ~1/day
  proactive; the week may reach 7 only via consequential
  due-soon provisionals, one lead/digest slot per day.
- Tier C/none and sensitive count-only earn no waiver and no
  displacement rights. Non-consequential earns neither.
- Victim loss is bounded: ratified lead keeps main+brief,
  provisional lead keeps digest/brief and may re-take a freed
  slot, memory digest keeps pull. Mains, explicit owner
  reminders, delivered pushes, tier-A and equal-class
  consequential leads are never displaced.
- Count append adds zero interruptions and zero naming:
  count + ids only in payload, same line as the digest title.

## Tests

`server/tests/test_megaloop_fs_cold_downstream.py` (10):
FN compact repro + parts reconciliation; all brief shapes
(full/wake-compact/explicit-compact/tiny-full/wake-full) count
sensitive, title absent; counted 3/17 wake scenario
(Jan 8/9/17); plan weekly-waiver class bounds (tier C and
count-only excluded); plan density displacement 3-fire
one-for-one + no-victim deferral; count-only coalesce +
cap-0 wall; Jan 7–16 density integration — overtime catch-up
lead Jan 13 by weekly waiver (allocations 1/2/1/0/1/1 then
3/3/1), overtime digest Jan 15 displacing lower lead (net 3,
mains pending), non-consequential no displacement, union
count coalesce Jan 8 (idempotent, strip on decide), scheduler
coalesce + cap-0 strip.

Regression: FH/CA/DP/escalation-guard/brief (60), FL/CM/DC/DD/
DE/DF/DR/EL/FM (54), attention/commitments/reminder/stakes/
wake/AJ/AR/BY/EP/CZ2/AD/AP (102) — all green. Ruff clean on
changed files. No heavy suite, no sim (Segment B / gate call
separate).
