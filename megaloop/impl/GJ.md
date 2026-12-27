# GJ — tip verification at frozen 8100a1f (cycle38)

Worktree `mega-impl-gj`, branch `mega/impl-gj` from frozen
`8100a1f` (integration-36, mega-impl-a). Local/synthetic,
nothing pushed. Full suite below is **8100a1f exactly**; exit/PG/
web ran at 8100a1f + GJ brief fix (those surfaces untouched by
the fix; alembic/models/web diff d69464b..8100a1f = 0 files).
Gate 0/20 (no sim/reviewers in lane).

**Board one-liner:** full suite at 8100a1f: **2396 passed, 6
failed, 29 skipped, 18 xfailed, pytest 1123.6s / wall 1150s**
(-n2 loadfile, nice 10, load 5.95 at start spiking 10.8 under
parallel lanes; >5min target, honestly). All 6 reds new since
d69464b, reproduced serially, fixed/pinned on-branch: FY
attribution reserve was popping due names/calendar/inbox-top
and busting tiny caps (product bug, 5 tests), FX coalesce pin
drift (1). Exit PASS, PG061 PASS (31 assertions), web 116/116,
merge-pack refreshed at candidate (474 ahead origin).

## Full suite at frozen 8100a1f

`-n 2 --dist loadfile`, borrowed ev venv, nice 10: **6 failed,
2396 passed, 29 skipped, 18 xfailed; pytest 1123.64s, wall
1150s** (GB at d69464b: 2344+2red, wall 949s — suite grew
~54 tests and load was heavier; not a clean wall comparison).
No safe parallel win: DN measured -n3 worse and `--dist load`
no gain on this 1.5-CPU cell; -n2 loadfile is the polite
optimum. ≤5min still needs splitting top tests (slowest:
recall_brief_b14 bulk-accept 245s under load, connectors_phase1
flood 83s, cost_controls 72s, tuesday_fixes embedding 67s) or
collection diet (DISEASES #40). Quote wall 1150s, not target.

Reds (all reproduced serially, 11.1s; none at d69464b):

1. **Product bug (FY int36), 5 tests** — heavy-morning compact
   named 6/8 due-today, b16 overflow due_today=2, AB ignorer
   inbox top trimmed to None, today-completeness wake counted
   +4 scheduled, int10 small cap shipped 579 bytes vs 500.
   Root cause: FY's 170-char attribution reserve in
   `_trim_size` — the first trim pop created an overflow item,
   the reserve jumped into the size, and the cascade counted
   due names away to pay for their own attribution; FY's
   end-reconciliation also broke out with one listed row left
   over cap. Calendar lines additionally paid ~45B each for
   FY's new ev `ref`. Fixed: attribution footprint discounted
   whole during trim and reconciled at the end (listed →
   labelled unlisted → yields whole at a tiny explicit cap;
   sole counted item stays attributable when budget carries
   it, pinned); calendar refs are trim-time state, discounted
   and stripped from surviving named events (popped events
   keep attribution). New `test_megaloop_gj_tip.py` (4 pins).
2. **Pin drift (FX int36), 1 test** — int15 BY digest no
   longer defers counted behind the cap; FX coalesces a
   daily-full named digest onto the allocated push. Pin
   updated to the coalesced plan shape; displacement still
   [] and host/card untouched asserted.

Post-fix: 6 reds + GJ pins green; neighbours **90 passed**
(reds' files + FY/FX/int36 + brief/wake) and **101 passed**
(brief/push/escalation lanes), -n2 loadfile. Full suite NOT
re-run post-fix (diet; fix is brief-trim-scoped and
neighbour-covered) — freeze should quote "8100a1f full:
2396+6 red, all fixed/pinned on mega/impl-gj" until an
integration full run. Ruff not run (no ruff/uv in VM);
py_compile clean on touched files.

## Exit / PG / web at tip (+GJ fix)

- Exit drill rc=0, 8s, ok=true: export 8631B, destroyed 19
  rows, restore commitments 2 (held tombstone restored +
  excluded), egress 3/3, forget/revoke/source-erase/consent
  all true.
- PG: ephemeral socket-only PG 16.16 + pgvector cluster
  (stopped/deleted after), `aw_pg_migration_proof.py` rc=0,
  **31 PASS assertions**, empty→057→head **061**, downgrade
  057 data intact, re-upgrade, downgrade base rc=0; 15s.
- Web (borrowed ah node_modules, removed after): **21 files,
  116 passed**, vitest 88.4s / wall 92s.

## Merge-pack refresh at 8100a1f (no fetch)

Local refs unchanged since BV/CL (re-measure after fetch at
merge time; local `prod-refactor` ≠ `origin/prod-refactor`,
state target explicitly):

| Base | Ref | Ahead (non-merge/merge) | Behind | Diff |
|---|---|---|---|---|
| `origin/prod-refactor` | `c55602e` | **474** (299/175) | 0 | 780 files, +195,178/−4,066 |
| `experiment/experience-2026-12-24` | `35b5d39` | **391** (239/152) | 0 | 731 files, +168,802/−3,898 |
| local `prod-refactor` | `22d42d1` | 489 (314/175) | 0 | 1033 files, +264,088/−4,744 |

All bases ancestors of 8100a1f (`merge-base --is-ancestor`
yes): fast-forward iff target has not moved since these refs.
Diff vs origin by area: server 495 (227 test files, 21
alembic), megaloop 173 (reports), web 66, ios 23, docs 16,
scripts 2, lifelog_client/README/AGENTS/.gitignore/
.env.example 1 each. Migrations 044–061 single chain, head
061 (PG proof above); rollback as BV §3 (reset pre-merge ref;
back up lived DB before migrating, downgrade ≠ backup).

## Residuals (ranked)

1. Suite wall 1150s > 5min under parallel-lane load; top-test
   split/collection diet owed, no safe parallel shortcut.
2. Full suite post-GJ-fix not re-run; integration owns it.
3. Archive payload partly in memory: ZIP + media stream to
   disk (64K chunks), but every JSON section materializes as
   lists + whole-section `json.dumps` (claims now paginate to
   completeness into one memories.json), subject export is
   fully in-memory BytesIO, encrypted export holds plaintext+
   ciphertext bytes. Streaming JSON sections owed at DESIGN
   volume; not fixed here (big, merge-conflict-prone).
4. Alias scope provenance lost on restore, legacy egress
   no-scope rows ride no subject export (GB residuals, stand).
5. 18 strict-xfail BS fixtures unchanged.
