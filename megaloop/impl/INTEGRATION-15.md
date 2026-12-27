# INTEGRATION-15 — BY/BZ/CA/CB/CC/CE/CH/CI/CJ/CK/CL

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `8f9207f`
(integration-14). Eleven lane tips merged sequentially `--no-ff` in
task order: BY `d771f6b`, BZ `5faa9da`, CA `25dabce`, CB `bd17e9c`,
CC `6f95cee`, CE `d114d1c`, CH `b6a9863` (CH2), CI `c0cdaf3`,
CJ `829d5ea`, CK `f272dff`, CL `2957e29`. Each lane was one commit
off the base; reports read in `megaloop/impl/` (CH2 for CH) and
`megaloop/verify/` (CE, CL). Privacy/egress walls were not weakened;
every resolution below moves toward fail-closed.

## Textual conflicts (3)

1. **BY x CA `escalation.py` digest budget.** BY added lead +
   night-clamped carry-over digest counts to the audit count; CA
   replaced it with `max(audit, allocated-by-firing-day)`. Resolved
   as an exact union: allocated pushes on their owner-local firing
   day (all CA kinds, incl. BY carry-over and leads) plus audit
   `proactive_created` rows whose notification is not already in
   the allocated set (a dismissed push still spent attention; no
   double-count). Weekly = max of CA rolling windows and the
   union window. Neither lane's count is weakened.
2. **BZ x CC `mcp_server.py` brief entry.** Additive: BZ explicit-
   intent flags and CC `_brief_cache` candidate both kept.
3. **CB x CH `main.py` scheduler.** Both jobs kept: CB shared-source
   sweep registration and CH APNs sweep.

All other overlaps auto-merged (brief_quality, model_wiring,
stakes_gate, subjects, config, commitments API, Settings,
SubjectsPanel, Dashboard, api.js, CL/CE test file).

## Semantic conflicts found and fixed

Cross-wall commit `218fec8` + full-suite triage `7c74785`; new
`server/tests/test_integration15_megaloop.py` (9 tests).

- **BY x CA S1 stamp / displacement.** `plan_owner_pushes` fed BY
  interpretation confidence (hedged-naming gate) into CA proven-S1
  displacement, which cancels another push. Displacement now reads
  the CA stamp (conclusion) confidence for provisional and digest
  candidates, matching BY's deliberate line (ask exemption stayed
  on conclusion) and `schedule_provisional_leads`. Interpretation
  0.78 / conclusion 0.6474 tier-A digest names hedged, defers
  counted, displaces nothing.
- **CA x identity (full-suite find).** `stamp_review_item_s1_metadata`
  treated a `moved_deadline`/`cancellation` candidate match as a
  linked commitment and filled `commitment_id`/`obligation_title`
  from it, so preview skipped the possible-duplicate blocker and a
  renamed restatement (PS7) read bulk-confident. Only true links
  (`commitment_id`, `existing_commitment_id`, commitment source)
  stamp now.
- **CA x bulk sibling conflict.** The stamp fills payload due dates
  at charge time, so pending-sibling conflicts now surface for
  every sibling; `_bulk_reasons` then re-blocked the newest source
  as `not_confident`. Conflict-only newest source accepts, per the
  documented bulk contract; older siblings stay skipped.
- **BZ x owner-entered work.** BZ unknown-tier stale-overdue decay
  hid an owner-entered owed invoice 12d overdue (no explicit flag
  was ever set on API create). Owner-entered planned/in-progress
  commitments now stamp `user_confirmed` (suggested rows do not),
  which is exactly BZ's exemption.
- **BZ x CC stakes tier keys.** Verified: `model_wiring` entries
  carry `stakes_tier` (the key `entry_tier` reads) plus explicit
  flags; pinned by test. CC serve path pops `_brief_cache` for
  admitted/overflow/needs-review; BY closure-announced entries are
  not admitted and ship neither model line nor raw cache (test).
- **CC x brief budget (full-suite find).** CC's per-entry
  `brief_line` pushed a scoped brief over budget and trim dropped
  recent captures before shrinking phrasing. `trim_brief` now pops
  brief lines before content sections (phrasing yields, as in CC
  compact mode).
- **CB x CI attribution.** CI's guess consulted only the username,
  so a confirmed CB owner alias ("Jaxon" for `jaxfry`) carded as
  "looks like Jaxon's, not yours" and Right would have marked the
  owner's mail as another person's and forgotten the alias. Guess
  now consults `load_owner_labels` in list and decide; Right marks
  owner and keeps the alias (test). CI Right/Wrong already routes
  through CB `batch_correct`, so alias learning/release applies.
- **CC x CE egress/export/model status.** CE ledger whitelist
  dropped CC's count keys and `skipped_sensitive` never reached
  `excluded_before_egress`; both fixed (counts only, planted
  content still never surfaces). Coverage statement now names APNs
  alert title/body egress to Apple (CH, off unless configured,
  ledgered in reminder delivery ledger, not model-egress ledger).
  CE encrypted-by-default export broke `scripts/proving.py`
  (expected plaintext ZIP): proving now exercises the passphrase
  `.llenc` path. Settings merge kept CC Model tab + CE export
  passphrase + CK attention demotion; two test mocks lacked
  `modelAPI` (CC import) and were fixed.
- **CE x CH revoke-all.** Panic button deactivated devices but left
  APNs token/opt-in for a later reactivation to resume. Revoke-all
  now clears `push_token`/`alerts_opt_in` (test).
- **CH migration 060 / APNs vs CA plan.** Single Alembic head 060
  (`down_revision=059`, verified by parse + PG chain). APNs sweep
  only pushes pending/delivered rows, so CA-displaced and
  CE-sealed-retired (cancelled) notifications never push; due
  pending pushes once per kind (test, stubbed transport). APNs
  remains env-gated off by default; no compile/device/delivery
  claim (Swift uncompiled, plists parse).
- **CI x CK ratification/manual.** Auto-merge verified in tree:
  Dashboard has CI one-card + CK `planned_minutes: null`; School
  CRUD behind CK disclosures with CI school card on Today/Inbox;
  SubjectsPanel add-person behind CK disclosure with CE encrypted
  subject export. Web suite green (below).
- **CJ x CK/CB welcome/login.** CK did not touch Welcome/Login;
  CJ draft ingest capture carries `welcome_draft` hints and is not
  external, so CB cue-less unestablished-source sweep does not hold
  it (test). Exactly-once replay test passes.
- **CE export default vs exit/proving.** Exit drill (internal
  export/restore) passes; proving fresh-copy passes on encrypted
  export (below). Plaintext remains double opt-in only.
- **CL stale tests.** CL's three triage fixes merged clean with CE
  (both changes present in `test_adversarial_audit_b10.py`) and
  pass. CH head move stale-dated four migration-head tests and the
  PG proof script's head assertion; updated to 060 with push-column
  assertions. CE manifest `secret_keys` was not synced to the
  distributed client copy of `com.lifelog.aw`; synced byte-identical.

## Verification (borrowed `loop-wt-c` venv; uv absent in VM)

- Cross-wall: `test_integration15_megaloop.py` **9 passed**.
- Targeted lane suites (BY/BZ/CA/CB/CC/CE/CH/CI + integration14,
  BW, BX, BQ, brief_quality): **121 passed**; plus CL triage 3 +
  CJ welcome replay + AQ/BO: **35 passed**. After triage fixes,
  targeted + loop_c2_ocr + adversarial_b10: **149 passed**.
- Web suite (borrowed `node_modules` symlink, removed after;
  `--maxWorkers=2 --testTimeout=30000`): first run 89 passed /
  3 failed (modelAPI mocks, fixed), rerun **16 files / 92 passed**.
- Full backend: first run **1702 passed, 11 failed, 29 skipped,
  28 xfailed** (796.73s). All 11 triaged above (4 stale head
  expectations, CA identity/bulk, BZ owner-entered, CC trim,
  CE manifest sync, CA stamp in export semantic compare); the 11
  rerun **11 passed**. Full rerun after fixes: **1713 passed, 29 skipped, 28 xfailed, 2 warnings** (706.71s, rc=0) — full backend green.
- Exit drill: **PASS** `ok: true` (export 6585 bytes, restore /
  forget / revoke / source-erase true).
- Proving fresh-copy (`git archive HEAD`, local mode): **PASS
  18/18**, incl. `GET /account/export (encrypted .llenc by
  default)` 4110 bytes. Local-mode limits unchanged (create_all
  schema, no Redis/worker/web/iOS, no photo/LLM).
- PG migration chain: ephemeral PostgreSQL 16.16 + pgvector,
  socket-only throwaway cluster (stopped/deleted after),
  `aw_pg_migration_proof.py` **rc=0, passed: true, 28 assertions
  ok**: empty -> 057, seed, -> head **060** (058 backfill, 059
  derived tags, 060 push columns asserted), downgrade 057 (cols
  gone incl. `push_token`, rows intact), re-upgrade 060,
  downgrade base.
- Ruff on 67 touched server Python files: clean except one
  pre-existing SIM201 in `inference.py` (BZ noted it; outside lane
  diffs). Import-sort (CI) and a curly apostrophe (CK French label)
  fixed. ESLint on touched web files: 6 pre-existing unused-import
  errors in ConnectedClients/Dashboard test files, not in lane
  diffs, left untouched.

## Residuals

- No sim rerun: BY/BZ c7 fixes, CA S1 liveness, CB sweep, CI card
  volume remain sim-owed (c8), per lane reports.
- Swift/APNs uncompiled and undelivered; APNs needs paid team,
  provisioning, real device, sandbox/production. Background wake
  for a future (incl. night-clamped) notification is silent
  content-free; alert payload title/body egress to Apple is named
  in the egress coverage statement, not packet-ledgered.
- `plan_owner_pushes` still has no scheduler caller applying
  plans/displacements (CA residual); delivery paths count the one
  budget today.
- CE structural remainders stand: same-uid sandbox, legacy
  interpretation egress usage-accounted only, no MFA, egress ledger
  API without web panel.
- CK server-side fake defaults (`daily_capacity_minutes: 120`,
  `planned_minutes: 25` when omitted) remain invisible in UI.
- CB sweep backfill window (500 captures/user/pass) and
  establishment first-run ask stand as designed.
