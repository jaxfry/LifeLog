# DN — test-suite disease (D7/#40)
Base 8e6a41d (int23). Gate 0/20. Local only.

## Counts
- Before: 1970 collected, 1923 passed/29 skip/18 xfail.
- After: 1965 collected, 1918 passed/29 skip/18 xfail. Net -5.
- Audit verdict: count was not the disease. ~476 promise-ish tests
  (walls/ledger/forget/export/revocation/push/egress/silence) + rest
  mostly behaviour; exact-string pins rare (2 long-string asserts),
  no duplicate test names, identical bodies only parametrize variants.
  Deleting hundreds would gut promise/behaviour coverage. Kept.
- Deleted classes: 5 exact migration-head pins (int4/5/6/8/16, rewritten
  every migration lane) -> 1 generic single-linear-head test
  (tests/test_migration_chain.py); 1 static source-grep presence test
  (routes/panels in web/iOS source) + comment-text pin in int16.
  Absence guards for removed diseased behaviour kept. xfail(strict)
  anti-pins kept.

## Runtime (same VM, 1.5 CPU, other lanes running throughout; load 1.3-7)
- Before serial: 683s pytest / 704s wall, user CPU 390s.
- After `-n 2 --dist loadfile`: 356s pytest / 360s wall, user 352s.
- After `-n 2 --dist load`: 353s (no gain; loadfile recommended, safer
  module-state isolation). `-n 3 loadfile`: worse (triple import cost,
  880s at load ~4-7, 1 lock flake since fixed below).
- Targeted lane (3 files, 19 tests): 18.5s wall. Budget <=2min met.
- Full <=5min: NOT met under contention (356s at load ~2.5-3).
  Measured floor: user CPU 352s => ~235s at full 1.5 CPU before
  imbalance/sys; uncontended estimate 260-290s. Blockers: CPU-bound
  sim-like tests (slowest below) + per-worker import (~17s user
  collection; litellm/pydantic-ai top-level imports, lazy-importing
  them is invasive/conflict-prone, not done).

## Speed fixes (the real disease was execution, not count)
1. conftest cleanup: DELETE sweep over all ~93 tables + commit after
   every test -> one UNION EXISTS probe, delete only non-empty tables
   (FK order kept; Postgres full sweep unchanged).
2. Test sqlite pragmas both engines: synchronous=OFF,
   journal_mode=MEMORY, temp_store=MEMORY, busy_timeout=10000.
3. Egress ledger: side-session commit waited full 5s busy_timeout
   whenever caller held a write txn, then fell back — ~5.0s stall on
   every call_llm/embedding test (~100 call sites). Side session now
   busy_timeout=100ms on sqlite: fail fast to same fallback; independent
   commit preserved when caller holds no lock (flushing in caller txn
   instead deadlocks c2 rescope hook — tried, reverted).
4. bcrypt: LIFELOG_BCRYPT_ROUNDS env (prod default 12 unchanged),
   conftest sets 4 for synthetic accounts; dummy-hash timing property
   holds at configured cost.
5. pytest-xdist>=3.6,<4 added to requirements; command documented in
   pytest.ini (not addopts: targeted runs would pay worker startup).
   Per-worker DB already PID-scoped; no shared-path/env/chdir hazards
   found. Verified locally via /tmp target install (no venv in worktree).

## Slowest remaining (final -n2 loadfile, contention-inflated)
lifelong_core school-package-unavailable 40s; recall_brief bulk-accept-57
32s; connectors_phase1 flood-digest 18s; incremental multisource_replay
x4 5.6-10s; history scan-cap 9s; lineage bulk 8.4s; connectors erase
6.2s; forget encrypted-export 5.9s. These are behaviour/promise sims;
shrinking them is a coverage decision, not done here.

## Conflicts expected with int24 (935a1f0)
None in touched files: int24 diff vs base touches none of conftest,
security.py, egress_ledger.py, pytest.ini, requirements, int4/5/6/8/16
tests. Their disease-pin rewrites (41 test files) merge clean of DN;
favour their behaviour as instructed if manager sees otherwise.
