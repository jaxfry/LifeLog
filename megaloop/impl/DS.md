# DS — EXIT/CONSENT STATE round-trip

Worktree `mega-impl-ds`, base `935a1f0` (integration-24), local/synthetic.
Gate **0/20** unchanged. No sim/full suite; freeze-verify = changed
surfaces only.

## Gaps found (R11 confirmed, wider)

- **DI**: ratification + lane switches (`agent_audit_events`) were not
  exported at all — restore lost consent; worse, `_assert_fresh` never
  checked audit/profile state, so restoring a revoked archive into an
  account that had ratified (then wiped content / toggled pre-import)
  left the target's consent standing: reversal.
- **DL**: sensitive consent (`PlanningProfile.data`) not exported —
  same lose/reverse pair.
- **DH**: learned owner aliases (`SystemConfig owner_labels:*`) not
  exported; pending `attribution_correction` cards were dropped on
  import (pile `source_id` names no row → unmapped → skipped);
  dismissed/decided piles not exported (do-not-reask re-asked).
  Capture/commitment attribution fields already round-tripped.
- **Sealed**: subject consent restored, but pending sealed cards,
  due reminders and search projections for sealed partitions were
  resurrected by restore.
- **Forget**: `CaptureTombstone` (erased offline captures) not
  exported; forget tombstones/suppressions already round-tripped.
- **Revoke**: grants already never restored + fresh-account block;
  verified in diff test (no grant row, token absent from archive).

## Fix

- New `consent_state.json` in the archive (+ manifest counts): DI
  decisions in seq order + snapshot, DL full per-category map
  (explicit offs), DH owner aliases, capture tombstones.
- Import validates it strictly before writing anything (unknown
  lane/category/action, non-bool, out-of-order seq → `ImportRejected`).
  DI decisions replay onto the target ledger, then corrective
  decisions force the final state to the archive snapshot regardless
  of prior target consent. DL written as full map; aliases
  overwritten, never merged; capture tombstones merge.
- Legacy archive (no `consent_state.json`): consent fails closed —
  ratification revoked, sensitive consent off, aliases cleared,
  reported in `skipped` — never left as the target had it.
- Review items export pending + decided attribution piles (status
  carried); import mints fresh pile source ids, restores status
  (non-pending only for attribution), skips sealed-subject cards.
- Sealed partitions: no reminder recreation, no search projection.
- Import summary gains `consent_decisions_restored`,
  `consent_corrections`, `model_lanes_ratified`,
  `sensitive_consent_on`, `owner_aliases_restored`,
  `capture_tombstones_restored`.

## Tests (targeted, exact)

- New `tests/test_megaloop_ds_exit_consent.py`: **4 passed** —
  export→restore snapshot diff (ratified/switch-off/revoke-re-ratify,
  DL on+revoked, aliases, subjects granted/revoked/ended, weak/held/
  explicit attribution, held commitment, pending+dismissed cards,
  tombstones, suppression; sealed card/reminder/search absent, own
  reminder present, grant not restored); revoked archive beats
  pre-consented target; legacy archive fails closed; malformed
  consent state rejected pre-write. All 4 failed pre-fix.
- Neighbours: exit-forget completeness + account export + DI
  defaults **20 passed**; grant-broker exit drill **6 passed**.
- Ruff clean on touched files. Total **30 passed, 0 failed**.

## Residuals

- Absent lane switch corrected to switch-on when the target had one
  (enabled-equivalent in every ratification state; switch dict may
  differ, enabled state never does).
- Subject-scoped export (`build_subject_export_zip`) untouched —
  account exit only.
- PlanningProfile beyond sensitive consent (quiet hours, capacity)
  still not exported; out of consent scope, noted not fixed.
