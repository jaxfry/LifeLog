# FD — exit re-drill + freeze-surface re-proof at tip (panel c32 R10)

Worktree `~/workspace/lifelog/mega-impl-fd`, base `c1531e4`
(integration-32). Local/synthetic, nothing pushed. Gate **0/20**.
Verify-scope = changed since int29 freeze (`47f2663`):
egress_ledger +85 (EN), account_import +10, account_export 1 line,
Dashboard.jsx +5; migrations/models 0 files (head still 061).

**Board one-liner:** FD exit re-drill PASS at c1531e4+fixes (destroy
19 rows, egress kinds 3/3 exact, held not-mine tombstone restored +
excluded), PG head 061 proof PASS, claims-cap loss now quantified —
but full suite exposed 16 reds hidden since int29 (EE suppression
ate source_obligation inbox cards; ED/EM/ET contract drift), all
fixed/pinned, suite green 2211 at -n2 wall 10m46 (>5min target,
profiled); gate 0/20.

## Exit drill at tip

Baseline at `c1531e4` PASS (8272B, destroyed 17, egress 2/2) — but
snapshot omitted egress_kind/provider/remote (the EN surface) and
seeded no held row (EV). Extended drill PASS: standin egress row
(kinds remote/remote-withheld/standin exact in equivalence),
decided not-mine held commitment; export 8598B, destroyed 19,
restore commitments 2, egress 3/3, held tombstone restored
(quarantined, attribution_pending=False) and still excluded from
workload (held count ≥1) + MCP; forget cascade/revoke/source-erase
green. Targeted FD+EG+EN+EV+DS+exit-forget 36 passed; neighbours
61 passed. Ruff clean.

## Claims truncation scale (R10 obj.5)

Probe 5010 claims: archive 194136B, newest 5000 kept, oldest 10
dropped, truncated=true both places, restore 5000 — flagged but
unquantified, restore summary silent. Fix: `claims_total`/
`claims_dropped` in memories.json + manifest.truncated;
`claims_truncated`/`claims_dropped` in import summary (legacy
False/0). Cap unchanged — pagination/raising it is a product
decision (ranked residual 1). Pinned in
`tests/test_megaloop_fd_exit_reproof.py` (limit→3, 5 seeded).

## PG / web

PG proof re-run at tip (ephemeral PG16+pgvector, socket-only,
deleted after): rc=0, 31 assertions, empty→057→head **061**,
downgrade 057 data intact, re-upgrade, downgrade base rc=0.
Web: Dashboard.jsx +5 only; Dashboard.test.jsx 1 passed (borrowed
node_modules, removed).

## Full suite — the freeze defect

First run -n2 loadfile: **2195 passed, 16 failed**, wall 21m17
under swarm load 5–9 (user CPU 10m17). All 16 reproduced serially.
Bisect: 12 already red at int29 tip (green at int28/EG base), 4
new int30–32 — no full suite since EG hid them (D7 cost).

- **EE (int29) product bug, 9 tests:** `live_decided_reasons`
  claim branch suppressed source_obligation cards whose claim was
  accepted — accepted is the ask's precondition, not its decision;
  scoped/email/calendar obligations vanished from inbox. Fixed:
  claim-decided mootness skips source_obligation/
  commitment_acceptance kinds.
- **ET (int32) overreach, 1:** brief recent_captures walled
  owner-actor explicit-subject notes (anylife baby). Narrowed at
  brief surface only; guessed/held stays walled.
- **Contract pins, 6:** ED idempotent decide (stale/revoked/
  sealed-retired re-post = no-op 200, safety asserts kept), EM
  explicit attribution_mine in int20/21, ER card title in DG pin.

Rerun post-fix -n2 loadfile, load ~1–3: **2211 passed, 29 skipped,
18 xfailed, 0 failed; pytest 639s, wall 10m46, user 9m08 — over
the ≤5min target, honest.** Top durations: everyday_continuity
79.6s, recall_brief_b14 70.3s, ej_mcp_real_client 39.6s,
lifelong_core 30.8s (top-4 = 220s, loadfile-pinned to single
workers). No cheap safe win in-lane; hitting 5min needs splitting
those files/tests or collection diet (DISEASES #40), not -n4 on a
1.5-CPU cell. Freeze quotes 10m46, not the target.

## Residuals (ranked)

1. Claims cap 5000 still lossy at real scale (now quantified);
   pagination/multi-part archive owed.
2. Suite wall 10m46 > 5min; top-4 files above.
3. Subject-scoped export still carries no egress rows (EG residual);
   egress completeness/APNs unledgered (R10 obj.4) untouched.
4. Gate 0/20: no sim/reviewers in this lane.
