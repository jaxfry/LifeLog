# INTEGRATION-16 — CM/CN/CO/CP/CQ/CR/CU/CV/CW/CX

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `945a30a`
(integration-15). Ten lane tips merged sequentially `--no-ff` in task
order: CM `917d3a5`, CN `3bc1886`, CO `3a14957`, CP `b695b9a`,
CQ `18c8228`, CR `d619501`, CU `7d15e18`, CV `5e9f513`, CW `4f3f556`,
CX `965d635`. Lane reports read (CM in-repo `megaloop/impl/CM.md`;
others in `~/workspace/lifelog/megaloop/impl/`). Privacy/egress walls
were not weakened; every resolution below moves toward fail-closed.
No sim, no reviewers (per task).

## Textual conflicts (2)

1. **CO x CR iOS focus** (`APIClient.swift`, `AppModel.swift`). CO
   changed `startFocus`/`startSchoolFocus` planned-minutes default
   25 → nil; CR deleted iOS focus entirely. Resolved as CR (deletion
   supersedes the nil default; server-side CO null default remains
   for web/other clients). Dangling-reference grep clean.
2. **CN x CW Settings imports** (`web/src/pages/Settings.jsx`). Union:
   CN `EgressPanel` + CW developer-event imports both kept; panel
   renders in Settings → Model, CW dev switch intact (pinned by
   cross-wall static test).

All other overlaps auto-merged (CaptureComposer CV-invalidation x CW
hero, Sources, api.js CU/CX/CN, main.py CM scheduler beside CB sweep
and CH APNs sweep — all three registrations present).

## Semantic conflicts found and fixed

Cross-wall commit `66428c7` (new
`server/tests/test_integration16_megaloop.py`, 12 tests) + fix
commits `8dc8091`, `1a62bdb`.

- **CN x c2 rescope (full-suite find, real).** CN's pre-egress ledger
  flush inside the caller's transaction held a write transaction
  open across the model call, so a privacy rescope landing mid-job
  died on the database lock (`test_c2_adversarial` rescope test;
  reproduced on the CN lane alone, passes on base/CW).
  `record_model_egress` now commits the row through a short-lived
  side session on the same engine before the provider attempt —
  which also closes CN's named residual (caller rollback erasing the
  row for a call that did egress). Ledger failure still raises
  before anything leaves. SQLite single-writer fallback: if the
  caller already holds an uncommitted write transaction (budget
  reservation), the side insert locks and the row falls back to the
  caller's transaction (ordering preserved; lock window returns on
  SQLite only). Mock/unbound sessions keep add+flush.
- **CU x CW FirstUse mock (full web suite find).** CU mounts
  VoiceAsk on the Ask surface; CW's updated FirstUse tests mock
  `services/api` without `voiceAPI`, crashing 6 tests. Mock extended;
  VoiceAsk itself was green alone and in the rerun.
- **CV x CR priority comment.** CV reordered the queue to
  school > roster > timetable > attribution > structure; CR's Swift
  comment still documented the old order. iOS renders server order
  (no client sort), so this was documentation drift, fixed and
  pinned. Payload test asserts roster-before-attribution under flood
  and every field the Swift `RatificationProposal` decoder requires.
- **CM x CP/CV/quarantine.** Hypothetical obligations mint nothing
  (CP guard) and the CM sweep materializes no push for them;
  unratified roster discovery + attribution plan no push and apply
  nothing under the sweep; a quarantined tier-A commitment never
  materializes. Silence/proposal still ratifies nothing.
- **CQ x CN/CP.** Banking quarantine propose/ratify/replay creates
  zero egress-ledger rows and no canary/PAN/amount reaches
  `GET /account/egress`; replay-then-repoll of the same record lands
  exactly one event (ratified adapter + shared seen-keys).
- **CP x CN/stakes.** CP second-signal titles (union dues, visa
  renewal) never enter a remote stakes prompt (screen propagates via
  shared `sensitive_category_for`; model-layer blocked set already
  union-complete from CP). Control title still classifies.
- **CX x CJ/CN.** Egress panel API is 401 unauthenticated;
  signup/recovery create zero egress rows and no password/code
  material reaches the panel payload; welcome-draft ingest after
  self-serve signup is exactly-once and stays exactly-once across a
  recovery-code reset + re-login.
- **CO x CR/CW, CW x CU/CV/CX (static pins).** iOS has no
  focus/planned-minutes invention left; web School sends no
  `|| 120`/`|| 25`; `/create-account` + `/recover` routed, VoiceAsk
  mounted on Ask, Ask/Inbox in nav, roster door component intact,
  Settings carries both EgressPanel (CN) and RecoveryCodesPanel (CX)
  after the CW diet.
- **CX migration 061** is the single Alembic head (`down_revision`
  060), pinned in cross-wall test; four stale head tests
  (integration4/5/6/8) and the PG proof script updated 060 → 061
  with `recovery_codes` assertions. CX `RecoveryCode` added to
  `models/__init__.__all__` unsorted — sorted.
- **CN x assistant budget tests.** Four tests counted
  `session.add` == model calls; CN adds one egress row per request
  by design. Tests now count AIUsage and AgentAuditEvent separately
  (one of each per request — stronger than before).

## Verification (borrowed `loop-wt-c` venv; uv absent in VM)

- Lane suites together (CM/CN/CO/CP-BS/CQ/CV/CX): **129 passed,
  18 xfailed** (BS xfails 28 → 18 via CP, as reported).
- Cross-wall `test_integration16_megaloop.py`: **12 passed**.
- Full backend: first completed run **1811 passed, 9 failed,
  29 skipped, 18 xfailed** (1128s; an earlier run was lost to a VM
  restart at ~46% with no failures visible and was rerun, not
  counted). All 9 triaged above (4 stale migration-head, 4 CN
  budget-count, 1 CN x c2 lock — real). Rerun after fixes:
  **1820 passed, 29 skipped, 18 xfailed, 2 warnings** (671s, rc=0)
  — full backend green.
- Full web (borrowed `node_modules` symlink, removed after;
  `--maxWorkers=2 --testTimeout=30000`): first run 109 passed /
  6 failed (CU x CW mock, above); rerun **21 files / 115 passed**.
- Exit drill: **PASS** `ok: true` (export 6584 bytes, restore /
  forget / revoke / source-erase true).
- Proving fresh-copy (`git archive HEAD`, local mode): **PASS
  18/18**, incl. voice-ask abstention and encrypted `.llenc` export
  4115 bytes. Local-mode limits unchanged (create_all schema, no
  Redis/worker/web/iOS, no photo/LLM).
- PG migration chain: ephemeral PostgreSQL 16 + pgvector,
  socket-only throwaway cluster (stopped/deleted after),
  `aw_pg_migration_proof.py` **rc=0, passed: true, 31 assertions
  ok**: empty -> 057, seed, -> head **061** (058 backfill, 059
  derived tags, 060 push columns, 061 `recovery_codes` asserted),
  downgrade 057 (cols + `recovery_codes` gone, rows intact),
  re-upgrade 061, downgrade base rc=0.
- Ruff on 45 touched Python files: clean except pre-existing
  findings on untouched lines (intelligence I001 — CN-noted;
  model_layer B023 — CP-noted; roster RUF001/E501/B905/RUF005;
  BS-test RUF100/E501; bu-test F841). New findings fixed
  (integration16 unused import, CX `__all__` sort). ESLint on 32
  touched web files: clean.

## Residuals

- Swift/APNs still uncompiled/undelivered (CR adds ratification +
  welcome parity in code only); first Mac build remains the proof
  step. iOS has no signup/recovery surface (CX web-only door).
- CN ledger side-session commit: on SQLite, when the caller holds
  an uncommitted write transaction the row falls back to the caller
  transaction (rollback-erasure + lock window return, SQLite only;
  PG path always side-commits). Ownerless/sessionless calls remain
  usage-only, named in coverage. APNs alert egress named, not
  packet-ledgered (unchanged).
- CM scheduler now applies CA plans on a timer (default on,
  deterministic, no model egress); displacement liveness/digest
  load under the timer are synthetic-proven only — sim-owed.
  Owner discovery truncation and plan-vs-mint offset residuals stand
  as CM reported.
- CO proposed values keep old numbers (120/day, 25-min start),
  labelled and never recorded as stated; profile
  `preferred_block_minutes [5,15,25]` default family remains.
  Backfill is one page per advancing pass.
- CQ proposer is deterministic-local only (zero egress); no live
  poller emits raw records yet; adapter rollback UI owed.
- CX bootstrap trust (first to reach a fresh instance claims it),
  per-IP rate limits, no MFA — as CX reported.
- CP: 18 BS xfails remain (row6/15-recall/20-church/22/24);
  accepted fail-closed false positives stand.
- Gate still 0/20; no sim or reviewer run in this integration
  (per task). Next evidence step is the manager's call (smoke tier
  per CY proof discipline, frozen candidate).
