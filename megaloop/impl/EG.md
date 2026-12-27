# EG — candidate-tip verification (panel c28 R11/R16/R20)

Worktree `~/workspace/lifelog/mega-impl-eg`, base `56c3169`
(integration-28). Local/synthetic, nothing pushed. Gate **0/20**
unchanged — no sim, no reviewers; this lane only re-proves the
stale freeze evidence at tip and fixes what it found.

Board: EG exit drill now destroys the original and proves
consent/forget/revoke/ledger equivalence (egress ledger was not in
the archive at all — fixed); proving 18/18, PG head 061, CN 14/14,
full backend 2089 green at -n2 in 6m11 wall (over the 5min target,
honest); gate 0/20.

Commits: `bbce6d3` (egress ledger + drill), `9613894` (full-suite
triage), this report on top. Borrowed `loop-wt-c` venv (uv absent);
xdist installed to `/tmp/eg-xdist` only (pytest pinned to the
venv's 8.4.2, plugin loaded via `-p xdist.plugin`).

## Exit drill: export → destroy → restore (R11)

Stale since integration-17, and weaker than claimed: the drill
restored beside the original (never destroyed it), seeded no
consent/ledger state (restore summary showed zeros), and the
**egress ledger was not in the archive at all** —
export→destroy→restore erased the owner-visible record of what
left the machine. Fixed:

- `egress_ledger.json` in the archive (model_egress / withheld /
  queue rows, detail re-whitelisted via `safe_egress_detail`,
  manifest count). Import replays it with key whitelist + value
  caps, so a crafted archive cannot smuggle free-form content
  into the restored ledger; target ids remap or drop; legacy
  archives restore zero rows, reported in the summary
  (`egress_ledger_entries`).
- Drill seeds DI ratification + one lane switched off, DL
  sensitive consent (health on, finances explicitly off), an ask
  ledger row, egress + withheld rows, and a grant revoked before
  export; snapshots consent/ledger surfaces; **destroys the
  original account** (FK-closure delete, 17 rows; both grant
  tokens dead, marker capture gone); restores and asserts exact
  snapshot equivalence, grant non-resurrection, then forget
  cascade + fresh-grant revoke + source erase on the restored
  life. Verdict `ok: true`, export 8251 bytes,
  `consent_ledger_equivalence: true`, egress 2/2, ask 1/1,
  consent decisions 2, grants_not_restored 2.
- New `tests/test_megaloop_eg_exit_ledger.py` (3): round-trip
  equivalence + summary counts, legacy zero, crafted-archive
  smuggling rejected/capped. Neighbours DS + grant-broker +
  exit-forget: **19 passed** with EG.

## Proving / PG / CN (R16/R20)

- Proving fresh copy (`git archive HEAD` at `bbce6d3`, local
  mode): **PASS 18/18** incl. voice-ask abstention and encrypted
  `.llenc` export 4644 bytes. `/health/ready` degraded
  (redis unreachable, storage low_space — local-mode limits,
  unchanged).
- PG chain: ephemeral PostgreSQL 16.16 + pgvector, socket-only
  throwaway cluster (stopped/deleted after),
  `aw_pg_migration_proof.py` **rc=0, passed: true, 31 assertions**:
  empty → 057, seed, → head **061**, downgrade 057 (data intact),
  re-upgrade 061, downgrade base rc=0. No new migration in EG.
- CN egress rerun (the int28 approval-timeout gap):
  `test_cn_egress_visibility.py` **14 passed** standalone at base,
  and green again inside the full suite at tip.

## Full backend suite (D7 freeze verification)

First run at tip (`-n 2`): **2066 passed, 23 failed**, 29 skipped,
18 xfailed, pytest 356.59s / wall 6m00. All 23 reproduced
serially — real accumulated breakage since the last full run
(int17), not xdist artifacts. Triaged, none waved through:

Code bugs fixed (`9613894`):
- Assistant budget x9: DL consent lookup ran for local/test
  providers, breaking mock-session seams; a pre-try raise left
  `attempt` without `latency_ms`, KeyError-masking the refusal in
  caller accounting. Lookup remote-only, latency starts at 0.
- DY: model construction moved ahead of whole-document capacity
  check (oversized doc requested a model — bundle-text pre-check
  restores the contract); cache/no-op completion dropped
  per-capture review linkage on identical repeats (empty receipt
  instead of the deduped card — prior action ids carry over);
  coalescing starved span/source-unmergeable scopes until a later
  drain (future calendar evidence + out-of-order answers never
  queued — leftovers queue as own primaries same drain).
- Kernel API: superuser merge endpoint is the explicit user
  decision the DO wall requires; it now names the decider
  (`explicit_user_decision`) instead of 400ing person merges.
- DX tool-catalog cache was process-static: disabling School
  leaked school tools. Cache keyed by handler set.
- Brief: DG top-ask line named ancient provisional lemons,
  undoing counted-not-named admission; declared-context captures
  duplicated `user_context` in recent captures at salience 1.5
  and trimmed real scoped captures out of tight budgets; EA plan
  accounting detail now yields before content in `trim_brief`.

Contract updates (intended DG/DK/DL/EA behaviour, stale tests):
int24/roster/sync to EA front≤10 + waiting pull-expand and DG
uncapped attribution; int14/ab to DK coin-flip floor 0.50 (0.69
names, 0.49 fails) and DL sensitive owner-named hedged +
owner-only annotation; c3 F1 RT-01 hard cap → DG/EA accounted
front.

Rerun at `9613894`: **2089 passed, 29 skipped, 18 xfailed,
0 failed**, pytest 366.50s, **wall 6m11 — over the ≤5min target,
reported honestly**. Context: 2133 tests (int17: 1894), collection
alone ~61s serial, 4-core VM under swarm load (load avg ~1.9
during rerun). -n2 roughly halves the old serial wall (686s at
int17 for 286 fewer tests) but does not hit 5min on this box;
hitting it needs collection/import diet or -n4, neither in EG
scope. Ruff clean on touched files (one pre-existing F402 in
`egress_ledger.py` untouched). Web/iOS: 0 files touched.

## Residuals

- Suite wall >5min at -n2 (above); freeze decision should quote
  6m11, not the target.
- Egress ledger export is unbounded like the ask ledger; a
  years-long ledger makes a large archive (content-free rows,
  compresses well). No cap added — capping audit history on exit
  would re-open the R11 hole.
- Subject-scoped export still does not carry egress rows (account
  exit only, same scope as DS consent state).
- Gate still 0/20: no sim/reviewer evidence in this lane; the
  frozen candidate still owes the int28 smoke command.
