# CM — plan-push scheduler caller (CA residual)

Local/synthetic only, nothing pushed. Base `945a30a`
(integration-15). Inputs: CA (`plan_owner_pushes` whole-cap plan,
no scheduler caller applying plans/displacements), BY (digest
night guard / quiet clamp), INTEGRATION-15 residuals.

## Changes

- `server/app/services/push_plan_scheduler.py` (new):
  `run_push_plan_sweep` discovers relevant owners (planned/
  in-progress commitment, pending review card, or pending push),
  bounded by owner limit (truncation reported, never silent) and
  per-owner planned-fire limit (overflow defers
  `scheduler_bound` for the next interval). Per owner:
  `plan_owner_pushes` (owner caps/quiet hours, ratified wake
  anchor) -> `apply_push_displacements` filtered to candidates
  actually materialized this run (a bounded-out candidate never
  cancels a scheduled push for nothing) -> materialization only
  through existing delivery paths, never by copying plan fire
  times into rows: ratified via `ensure_due_reminder`
  (quarantine/requires-review/auto-activation/explicit-timing/
  quiet/sleep re-checked, idempotent), provisional/digest via
  `sweep_inbox_escalations` (hedged, hard 21:00-08:00 night
  guard + BY quiet clamp, budget re-check; ratifies nothing).
  Deferred/no-push candidates are never handed to a delivery
  path, so materialization cannot bust the cap the plan
  enforced. Delivery-guard refusals count as
  `delivery_guard`/`provisional_not_scheduled`/
  `digest_not_scheduled` (or the sweep's suppressed reason),
  never silently claimed as planned.
- Cap 0 / attention off: proactive work defers `cap_zero`
  (tier A included); a ratified explicit owner reminder still
  plans, materializes, and counts -- `explicit_bypass_fires`
  and the allocation are in the audit (plan entries now carry
  an additive `explicit` flag from `stakes_gate.plan_pushes`).
- Delivered/explicit never displaced: plan construction plus
  apply-time re-check; `apply_push_displacements` now also
  re-checks explicit intent recorded only on the commitment
  (the `existing_push_allocations` fallback), so a stale plan
  cannot cancel an owner's own reminder.
- Idempotent: already-planned candidates are skipped, a re-run
  mints nothing twice, and an identical no-op re-plan does not
  re-audit (fingerprint over deferred/no-push/allocation;
  materialization/displacement always audits). Audit
  (`push_plan_applied`) is content-free: counts, deferred
  reasons, hashed candidate ids, allocation by day -- no titles.
- Failure isolation: per-owner savepoint + commit; one owner's
  exception rolls back only that owner, counts `errors`, and
  never blocks the rest.
- Config/wiring: `PUSH_PLAN_SCHEDULER_ENABLED` (default on --
  deterministic, no model egress), `PUSH_PLAN_INTERVAL_MINUTES`
  (default 15, floor 5), `PUSH_PLAN_OWNER_LIMIT` (100),
  `PUSH_PLAN_PER_OWNER_LIMIT` (50); `register_push_plan_scheduler`
  (single instance, coalesced, first run delayed) wired in
  `main.py` lifespan alongside the CB sweep; runner logs counts
  only.

## Tests

New `server/tests/test_megaloop_cm_push_plan_scheduler.py` (7):
ratified lead+main materialize + rerun idempotent (no new rows,
no re-audit, content-free audit); tier-A displaces pending
low-tier digest at cap 1; delivered + explicit (payload and
commitment-only) never displaced, tier A defers `cap`, stale
plan apply cancels 0; cap 0 defers proactive `cap_zero` while
explicit bypass fires plan/materialize/count in allocation +
audit; 23:55 quiet-hours digest materializes 08:00 next morning
hedged, card stays pending; failure isolation (synthetic owner
failure, other owner still materializes) + per-owner bound
(`scheduler_bound` overflow); registration interval floor /
disabled no-op.

Run (borrowed `loop-wt-c` venv): CM + CA + BY + integration15 =
**38 passed**. Ruff clean on touched files. Full suite not run.

## Residuals / not claimed

- Materialization bound counts planned fires handed to delivery;
  `ensure_due_reminder` mints its lead+main pair as one candidate
  action, so a bound of 1 can still create the pair the plan
  allocated. `plan_owner_pushes` candidate gathering itself is
  window-bounded (14d) but not row-capped.
- Owner discovery is deterministic-order bounded: owners beyond
  `PUSH_PLAN_OWNER_LIMIT` wait for a raised limit (truncation is
  reported in stats/log counts, no rotation state).
- The escalation sweep may mint a provisional lead at an alternate
  offset (due-4/5) for an item the plan deferred at due-3; it
  still re-checks the whole-schedule budget, quiet and night
  guard, so the cap cannot bust, but plan-vs-mint can differ.
- No sim re-run: displacement liveness / digest load under the
  timer are proven in synthetic tests, not measured in harness.
  APNs delivery unchanged (env-gated, CH residual stands).
