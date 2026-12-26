# Merge pack: experience branch → prod-refactor

PR-description draft for merging `experiment/experience-2026-12-24`
into `prod-refactor`. Local only as of writing; nothing pushed.
Update the tip hash and test counts at actual PR time.

## Summary

LifeLog's thesis is **being able to stop remembering things without
worrying that they'll be forgotten**: photograph the board, put the
phone away, trust LifeLog to remember, remind, and show its work.
This branch is the 2026-12-24 night run plus the 2026-12-25 loop
cycles 1–2, built against simulation and adversarial harnesses that
measured where that trust silently broke, then fixed those breaks.
The through-line of almost every change: **silence is the bug** —
anything LifeLog couldn't do (unreadable photo, unconfigured vision
model, stuck job, unsynced reminder, ambiguous date, scoped capture,
pending conflict, dropped restore item) becomes a visible Inbox item
or an exact count with a way out, never limbo.

- Base: `origin/prod-refactor` @ `c55602e` (calm completeness;
  merged into this branch, so the diff below is experience-only,
  0 behind).
- Tip at pack time: `cfef0d5` (cycle-2 integration; this docs
  update is the only commit after it). Re-fetched 2026-12-25:
  `origin/prod-refactor` still `c55602e`, 0 behind — merge is a
  fast-forward of prod-refactor to this branch, no conflicts.
- Size: 80 commits ahead (57 non-merge, 23 merge), 135 files,
  +25,295 / −1,059. Of that: `server/app` +13,338/−976 (64 files),
  `server/tests` +9,407/−41 (41 files), `docs` +1,505 (12 files),
  `web` +159/−14 (7 files), `ios` +247/−12 (4 files),
  `server/alembic` +148 (3 migrations).
- Contract: [EXPERIENCE_2026-12-24.md](EXPERIENCE_2026-12-24.md).
  Proving: [PROVING_RUN.md](PROVING_RUN.md) +
  `python3 scripts/proving.py check`.

## Changes by theme

### 1. Loud capture failure (B3, B12, c1-ocr)
Unreadable/unconfigured/budget-blocked/provider-down/stuck captures
surface as high-priority Inbox items with retry / type-it-in /
dismiss; deterministic config failures surface immediately instead of
burning silent retries; duplicate uploads return the existing
capture. `GET /api/v1/health/processing` reports
`photo_reading_available` / `llm_configured` / stuck counts
(booleans and counts only). Job-ledger health tells the truth
(stuck by stage, failed incl. unsupported-stage) and stuck jobs are
reclaimed by sweep. Key commits: `4676f19`, `660fe7e`, `f64484b`,
`08f3c0c`, `a9935af`.

### 2. Board-date reading with shown uncertainty (B1, B13, c1-ocr)
Abbreviated/numeric/relative/ordinal dates resolve ("Fri Jan 8",
"Jan 13", "tomorrow"); ambiguous "1/9" is provisional with both
candidates; past dates are flagged, never silently rolled forward;
weekday/date contradictions commit no date and show candidates;
date ranges are ambiguous, not truncated to day one; board
shorthand ("Fri EOD", "hwk q.1-10 due Thu") parses; char-class OCR
misreads ("Jan l5", "Jan 1S") are grounded normalizations instead of
manual-correction-every-time. The verbatim phrase stays ground
truth; model-normalized expansions are only consulted when their
components are already in the verbatim text, and are flagged.
Key commits: `ee5b1b1`, `d3513f6`, `160a566`, `61d048c`, `c01cd6f`,
`d724de9`, `a12de6d`.

### 3. Inbox trust surface + bulk gates (B2, B9, B10, c1-adv)
Every obligation (photo, email clip, calendar, quote) arrives the
same way: title, verbatim quote, parsed date with
status/flags/candidates, confidence, link to the original — before
accept. Date correction at accept flows to commitment + reminder.
Bulk accept only takes confident items and reports every skip with
a reason; cycle 1 added bulk blockers for confident moved-deadline
redates, far-future dates (two tiers: photo/scan >120d past capture
= `far_future`; any source >365d from today = `far_future_date`;
photo >365d gets both, pinned by `f466a31`), instruction-shaped
titles, and pending-vs-pending conflicts (same-title siblings with
different dates are now visible; accepting a stale sibling no
longer silently redates by click order). Accepting into an
auto-activated commitment now guarantees a due reminder.
Web: loud-failure panel, moved-deadline line, workload honesty.
Key commits: `485dfde`, `79fac35`, `3b334fd`, `b650813`, `5118900`.

### 4. Reader grounding + abstention (c1-ocr)
The deterministic guards now look where cycle-1 attack found silence:
deadline quotes must bind to their obligation (no date swaps),
titles must bind to their quote, fuzzy/intent-misclassified claims
surface instead of vanishing, document-scope abstention and a
per-line coverage hint catch partial omission (narrowed at
integration so questions and others' work stay quiet, `501b7c1`),
announcement/completed-work promotion is gated. Attack result:
silent wrong 10→3, silent missing 17→4 of 67 obligations; the
remainder is structurally undetectable downstream (fluent misread
that parses cleanly, line that never reaches the transcript) and is
what the real-device proving run measures.
Key commits: `f9d2aea`, `772a811`, `8e1ed85`, `501b7c1`.

### 5. Reminder reliability + sync truth (B5, B11, B16, c1-sync)
Reminders move `awaiting_phone_sync → synced_to_phone →
fired/presumed_fired`; unacked past due becomes `missed`:
headline-first in the brief, high-priority Inbox item, dashboard
banner. Delivery ledger (`GET /api/v1/notifications/ledger`)
records fetch vs sync-ack vs fired separately; web ack no longer
falsifies phone sync (ack provenance); schedule pagination and
sweep paging remove silent caps; note-path obligations get
reminders; clock-skew fired reports are handled; exact-deadline
morning reminders and superseded-reminder cleanup; late/past
accepts get catch-up/overdue reminders instead of none;
unaccepted-due escalation so ignoring the Inbox is also loud.
iOS: sync ack, fired report, background reconcile (code-reviewed,
not compiled in this environment).
Key commits: `53d6c82`, `f26e555`, `ddcaa93`, `f47b1c1`, `65c2fe3`.

### 6. Brief quality, exact counts, lemons guard (B4, B8, B14, B15)
Compact wake brief (~130 tokens typical) keeps due lines last in
trimming; `max_chars` is a hard cap; counts are exact and
scope-correct; `pending_inbox_count` always present (0 =
checked-and-clear; whole-life count excludes area-tagged items so
brief and Today agree); overflow is counted and spoken, never
silently dropped; protected (overdue/today/tomorrow) lines outrank
redundant counts. Rejected obligations never resurface (lemons
guard, now also covering chat retrieval and DayStory inputs);
suppressed topics mute a subject in brief + recall, revocably;
threads decay with age. Composes with origin's calm completeness
(full brief: timezone, calendar_today, exact summary, urgency tags,
truncated flag). Deterministic deadline recall answers "what's due
Friday?" with all matches, totals, and source refs — no LLM needed.
Key commits: `f6a6150`, `5bdd6e7` brief shape, `53d6c82`
protected lines, `f6104ae`, `8fe53b6`, `5879945`, `e39fb9b`.

### 7. Email/calendar obligations + moved deadlines (B7)
Email/calendar sources reach the Inbox through the same trust
surface; a restated obligation shows its moved deadline and updates
the existing commitment (no duplicate, old reminder superseded);
uncertain matches are possible-duplicate warnings, never
auto-merged. Key commits: `f3fda87`, `0a61a9d`.

### 8. Ownership: export/restore, forget, audit, caps (B6, B10, c1-adv)
`GET /api/v1/account/export` → portable ZIP; `POST
/api/v1/account/import` verifies checksum + manifest before writing,
remaps ids (including capture privacy area ids), restores pending
Inbox obligations (cycle 1: they were silently dropped), and never
restores grants/secrets; non-empty target is refused (409), not
merged. Forget (`DELETE /api/v1/commitments/{id}`) propagates to
reminders, workload, brief, conversations, and export, leaving a
content-free tombstone. Proactive surfacing capped (default
1/owner/day); agent writes audited content-free (`GET
/api/v1/account/audit`); revoked grants' staged proposals are
provenance-flagged/dismissed instead of silently executable;
delete-photo reports pending items/claims/search docs actually
removed. Scoped (Life-Area) captures keep their obligations:
privacy rescope preserves/re-scopes instead of withdrawing.
Key commits: `a2b3781`, `fe019cb`, `138d53e`, `7214ddb`, `e56af09`,
`e39fb9b`.

### 9. Docs + proving kit
Experience contract, this pack, <30-min real-device proving run
(photo → phone away → accept → reminder → brief/source → revoke →
export, pass/fail per step), thesis-first README, per-theme docs
(DATE_RESOLUTION, LOUD_FAILURE, REMINDER_RELIABILITY, BRIEF_QUALITY,
EMAIL_CALENDAR_OBLIGATIONS, ESCALATION_AND_FORGET, OWNERSHIP,
OPS_LATENCY, FINALFIX_B15). `scripts/proving.py check` is the
one-command boot check (docker pilot, or throwaway local SQLite API
with its limits printed); `up` deploys either mode.

Cycle 2 (after the cycle-1 pack above) attacked the fixes and
closed what it found: cancellation/rename/French/next-weekday
dates and confidence gates in the reader; per-client ack tracking
with re-offer to a surviving phone, device-bound ack provenance
(registered device key, self-declared phone credited as nothing),
snooze/dismiss actions, presumed-fired expiry; rescope-mid-job
race, whole-life scoped visibility, bulk-poison v2, restore
grant survival; brief/search/chat perf (migration 043) and
capture clock-skew flags. Lane commits `e5ba714`, `271eb7a`,
`ff2db72`, `2215cf5`; integration fixes `e043a75`, `cfef0d5`.

## Migrations

Three new Alembic revisions, additive only, all with downgrades:

- `041_suppressed_topics` — new `suppressed_topics` table
  (owner FK cascade, unique owner+pattern) + owner index.
- `042_ownership_audit_and_proactive_cap` — new
  `agent_audit_events` table (content-free audit; JSONB `detail`)
  + `attention_policies.proactive_daily_cap` (int, server default
  1, check 0–50).
- `043_index_owner_scoped_recall` — owner-first composite indexes
  on `search_documents`, `commitments`, `notifications`
  (index-only; models declare the same indexes, no drift).

Notes: renumbered during integration (ownership was briefly 041);
no existing table is altered except the one defaulted column, so
old code against the new schema is safe, and new code against the
old schema fails only on suppression/audit/cap paths. Verified
2026-12-25 on real PostgreSQL 16.16 + pgvector: full chain
empty→042, downgrade/upgrade round-trip, `alembic check` no drift,
live API writes to both tables. Re-verified at `cfef0d5`
(cycle 3): full chain empty→043 (81 tables), downgrade 043→042
drops exactly the three indexes, re-upgrade clean, `alembic
check` no drift; PG spot suite (perf/skew + c2 integration +
ops-latency) 14/14 — the cycle-1 PG-only `test_ops_latency`
failure no longer reproduces. Alembic remains Postgres-only
(JSONB/Vector) — the local proving check uses `create_all` and
says so; it does not verify migrations.

## Test evidence

- Backend (SQLite): **909 passed, 29 skipped, 0 failed** at
  cycle-2 integration tip `cfef0d5` (875/29/0 at cycle-1 tip
  `501b7c1`; with a `uv` shim on PATH — without it, one
  environment-only failure,
  `test_core_runs_with_school_package_unavailable` needing `uv`).
  Baseline before the night run: 826 tests. New/changed: 41 test
  files, +9,407 lines, including per-theme suites
  (loud failure, date phrases, inbox trust, reminder reliability,
  brief quality/completeness, ownership, adversarial B10, sim
  regressions B13, recall B14, loop-c1 OCR/adversarial/sync-scale/
  integration).
- Web: vitest **38/38**, `vite build` OK, built SPA serves 200
  via `vite preview` (re-verified at `cfef0d5`, cycle 3). Two
  lint errors, neither from this branch: pre-existing
  `ConnectedClientsTab.jsx` set-state-in-effect, and unused
  `capturesAPI` import in `Dashboard.test.jsx` (from origin
  `c55602e`).
- Postgres: migrations 041–043 as above; full PG suite
  835 passed / 2 failed / 19 skipped / 7 errors at cycle-1 platform
  check (one failure env-only `uv`, one the then-dialect-dependent
  `test_ops_latency` contract, 7 teardown-cascade errors under
  load). Cycle-3 spot suite on PG at `cfef0d5`: 14/14 including
  `test_ops_latency`. Full PG suite not re-run at `cfef0d5`
  (17 min, cleanup-bound); spot + migrations are the PG evidence.
- Ruff clean on integration-touched files.
- Fresh-clone boot: `python3 scripts/proving.py check` in a clean
  clone of `cfef0d5` (local mode, no Docker on the VM;
  re-verified cycle 3, same result as at `501b7c1`):
  **14/14 PASS** — schema bootstrap (80 tables), owner account,
  uvicorn boot, health/ready, login, processing health, Inbox,
  grant → compact brief → revoke → 401, export ZIP. Docker mode
  fails cleanly with the missing prerequisite named when Docker/
  `.pilot` is absent; docker-mode success is **not yet verified**
  (no Docker in the build VM) — first proving-run step 0 on the
  pilot Mac is that verification.
- Simulation/attack evidence (synthetic, seams at vision/reader):
  trust harness 1/16 → 16/16; cycle-1 OCR/LLM attack silent-wrong
  10→3, silent-missing 17→4; sync/scale, adversarial, and platform
  lanes in `~/workspace/lifelog/loop/` reports.

## Risk areas / what is NOT proven

1. **Real OCR/vision + real LLM reader.** All photo evidence uses
   scripted transcripts/proposals at the product's own seams.
   Fluent misreads that parse cleanly are structurally invisible
   downstream. The proving run (step 3) is the first real measure.
2. **iOS compile + firing.** Client contract reviewed, not built
   (Linux VM); no APNs — reminder firing depends on the app
   syncing and scheduling locally. Proving run step 4.
3. **Docker pilot boot of this tip.** Compose/migrate/worker/web
   not booted end-to-end in the build VM. Proving run step 0.
4. **Brief count semantics** are subtle by design (whole-life
   pending excludes area-tagged; `counts` buckets by owner-local
   date while `summary` overdue is instant-exact). Two integration
   conflicts lived here; semantics are pinned by tests, but any
   future brief change must re-check brief/Today agreement.
5. **Bulk-accept gates** trade convenience for safety: more skips
   with reasons is intended; watch for gate fatigue in real use.
6. **Coverage hint** can nag if obligation-like detection drifts;
   narrowed twice already, regression-tested.
7. **Restore** targets a fresh account only; grants/secrets never
   restore (by design — connected apps must re-grant).
8. **Config is load-bearing:** empty `VISION_MODEL` means photos
   are never read (now loud, but still not read). Deploy must set
   `VISION_MODEL` + provider key and a non-default `SECRET_KEY`.

## Rollback

- Code: revert the merge commit (or redeploy `c55602e`); no
  data-format changes beyond the three additive migrations.
- Schema: `alembic downgrade 040` drops the 043 indexes,
  `suppressed_topics`,
  `agent_audit_events`, and `proactive_daily_cap`. Data loss is
  limited to suppressions and audit rows created since deploy;
  commitments/captures/reminders are untouched. Take the pilot
  backup first (`scripts/pilot.py backup`) — rollback of the
  *pilot* is restore-from-backup, not downgrade, if anything looks
  off.
- Grants issued under new code keep working under old code
  (grant tables predate this branch); revocations already applied
  stay applied.

## Pre-merge checklist

- [ ] Re-run backend suite + web vitest/build at PR tip; record counts.
- [ ] Re-run PG suite (or at least migrations empty→head + downgrade
      round-trip) and record the delta vs the cycle-1 numbers.
- [ ] `python3 scripts/proving.py check` on the pilot Mac (docker
      mode) — first docker-mode verification.
- [ ] Real-device proving run (docs/PROVING_RUN.md) recorded with
      commit + per-step pass/fail.
- [ ] Confirm `VISION_MODEL` + provider key + non-default
      `SECRET_KEY` in the deploy env.
