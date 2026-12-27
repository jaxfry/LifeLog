# INTEGRATION-17 — CZ1/CZ2 c8 regression fix

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `152bb7b`
(integration-16, backend1820/web115). Lane tips merged sequentially
`--no-ff`: CZ1 `1a62c8b` (merge `2864410`), CZ2 `d6934da` (merge
`23a42e0`), both based on `945a30a` (integration-15). Cross-wall
fixes `645da00` + `ad5b224`; code tip `ad5b224` plus this report
commit. Inputs: impl CZ1/CZ2, sim RESULTS-c8. Privacy/quarantine
walls were not weakened; every resolution moves toward fail-closed.
No sim, no reviewers (per task) — manager freezes candidate next.

## Textual conflict (1)

**CZ1 x CZ2 `compile_context_brief` payload projection**
(`mcp_server.py`). Both lanes fixed the c8 crash by adding
`ReviewItem.payload` to the pending-inbox select (CZ1 inline, CZ2
with comment). Reconciled to one correct fix: single
`ReviewItem.payload` selection with a merged comment naming the
rescue-obligations read. No other textual conflicts; CZ1's
`shared_device.py` changes auto-merged over integration-16.

## Semantic conflicts found and fixed

Cross-wall commit `645da00` (new
`server/tests/test_integration17_megaloop.py`, 9 tests; 6 failed
pre-fix) + `ad5b224` (full-suite triage, below).

- **CZ1 x CZ2 identity twins double-named.** CZ2 deduped direct
  suggested entries by exact title only, so legacy paraphrase twins
  ("Chemistry titration lab report" / "Submit Chemistry titration
  lab report", same due) briefed and pushed twice — CZ2's named
  residual. Escalation now dedupes card + direct suggested entries
  by CZ1 identity (title core + same due + same subject partition,
  or shared source capture); brief dedupes open/needs-review
  entries the same way (planned/confirmed representative wins) and
  card entries in `unaccepted_due` against already-named twins.
  Display dedupe only: rows are not retro-merged or deleted, no
  ask is charged, nothing ratifies. Confirming a restatement
  against a suggested-without-card twin promotes that row (CZ1)
  and the direct entry disappears — no duplicate mint, one brief
  naming.
- **Suggested twin of a planned row double-pushed.** The planned
  row owns the reminder rung; its suggested paraphrase twin also
  entered the digest. Direct/card provisional entries identity-
  matching a planned/in-progress twin are now suppressed (planned
  owns push), in escalation and brief alike.
- **Quarantine held twins leaked through plain twins.** A legacy
  plain + held pair named/pushed via the plain copy (brief open +
  card, digest). Held identity twins now suppress their plain
  twins on brief (open/needs-review/unaccepted), escalation
  (card + direct), and `ensure_due_reminder`; the held copy is
  never promoted by its twin. Attribution correction remains the
  only release. Fail-closed trade: a genuinely distinct owner
  obligation with the same core+due as a held row is suppressed
  until attribution is resolved.
- **CZ x CM scheduler never discovered suggested-only owners.**
  CM owner discovery read planned/in-progress + pending cards +
  pending pushes, so a CZ2 suggested-without-card obligation had
  a plan entry but no timer ever applied it. Discovery now
  includes suggested commitments. Caps/quiet verified with direct
  entries: cap 0 defers counted with no notification, cap 1
  coalesces four suggested entries into one digest, night sweep
  (23:55 owner-local, quiet 22:00-08:00) clamps the digest to
  08:00 owner-local and ratifies nothing.
- **CZ x CV roster/school ratification unaffected.** Roster +
  school-activation proposals stay pending and ordered
  (school before roster) across a direct-suggested push sweep;
  ratifying both applies roster shifts + school and promotes the
  suggested row not at all; its provisional entry survives.
- **CZ x CP hypothetical/sensitive.** Hypothetical owed shapes
  mint nothing; sensitive suggested rows (union dues, visa
  renewal) and conditional-modality rows produce no escalation
  entry, no scheduler materialization, and never enter a remote
  stakes prompt (control title still classifies).
- **Ask caps under digest deferral.** BW steady budget exhausted
  (3 cards/30d): deferred card + suggested twins brief/push
  hedged exactly once, ledger stays 3 cards (<=4/30 shape), card
  stays pending.

## Full-suite triage (2 failures, both real)

First full backend run: **1845 passed, 2 failed, 29 skipped,
18 xfailed**. Neither failure was waved through:

- **AB ignorer hedged brief.** Brief identity dedupe dropped the
  hedged `unaccepted_due` card entry for a suggested row already
  named unhedged in open commitments. Hedged naming is the AB
  contract, so the swap now runs the other way: the card entry
  wins, the open suggested entry is removed, and counts/overflow/
  total stay exact.
- **Loop-c2 abbreviation rename.** CZ1 made abbreviation rename
  (PS7 ~ Problem set 7) identity, reversing loop-c2's deliberate
  grade (plausible, never proof; uncertain, out of bulk-accept —
  PS7 could be another PS7). Abbreviation rename is identity now
  only with a shared source capture; otherwise it grades
  uncertain/possible-duplicate as before. Core paraphrase and
  >=0.8-similar rename at same due remain identity (the c8
  duplicate fix).

## Verification (borrowed `loop-wt-c` venv; uv absent in VM)

- Lane suites CZ1+CZ2: **18 passed**. Cross-wall
  `test_integration17_megaloop.py`: **9 passed**.
- Neighbours batch 1 (CZ/BX/CB/BN/BO/BW/BQ/BY/CA/CM/BS-xfail/
  CV roster/ratification/integration14/15/16): **243 passed,
  18 xfailed**. Batch 2 (brief completeness/quality, escalation
  guard, commitments, subject walls, inbox trust/context, AD/AJ/
  AP/AR brief-push, wake brief, email-calendar, amendments, CQ,
  BU wiring): **147 passed**. Batches overlap; do not sum.
- Full backend rerun after triage fixes: **1847 passed,
  29 skipped, 18 xfailed, 2 warnings** (686s, rc=0) — green.
  1820 + CZ1 13 + CZ2 5 + cross-wall 9 = 1847.
- Full web (borrowed `node_modules` symlink, removed after;
  `--maxWorkers=2 --testTimeout=30000`): **21 files / 115 passed**
  (no web files in lane diffs).
- Exit drill: **PASS** `ok: true` (export 6583 bytes, restore /
  forget / revoke / source-erase true).
- Proving fresh-copy (`git archive HEAD`, local mode): **PASS
  18/18**, incl. voice-ask abstention and encrypted `.llenc`
  export 4108 bytes. Local-mode limits unchanged.
- PG migration chain: ephemeral PostgreSQL 16.16 + pgvector,
  socket-only throwaway cluster (stopped/deleted after),
  `aw_pg_migration_proof.py` **rc=0, passed: true, 31 assertions
  ok**: empty -> 057, seed, -> head **061**, downgrade 057,
  re-upgrade 061, downgrade base rc=0. No new migration in CZ.
- Ruff on all 14 touched Python files: clean.

## Residuals

- **No sim re-run** (per task/D6): brief-due/push-S1 recovery and
  duplicate-count collapse are proven on scripted c8 shapes only.
  The frozen candidate still owes smoke-tier evidence; c8 numbers
  must not be quoted as recovered until then.
- Existing duplicate rows are display-deduped, not retro-merged;
  merge adjudication/user decision still owns the rows. Paraphrases
  beyond title core / >=0.8 similarity at same due still mint,
  flagged `possible_duplicate_of`; dateless paraphrases from
  different captures stay separate (deliberate BJ trade). BU's
  specific c8 contribution remains unproven (flags default off).
- Direct suggested entries carry no stamped tier: they never
  displace or earn the named-S1 ask exemption (fail-closed);
  word-only-confidence suggested rows digest hedged inside 48h
  but get no due-3d lead until numeric confidence is stamped.
- Identity dedupe is pairwise over open commitments in brief and
  escalation; fine at current scale, a perf watch item if open
  rows grow into the thousands.
- Integration-16 residuals stand (Swift/APNs uncompiled, CM timer
  liveness sim-owed, CQ live poller, CX bootstrap trust, CP
  18 BS xfails). Gate still 0/20; no sim or reviewer run here.
