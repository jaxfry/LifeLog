# LifeLog — Current Implementation Report

**Updated:** 2026-10-22
**Product state:** Lifelong memory core, attention policy, and a complete web-first School assignment workflow implemented; real school-week pilot remains

The current direction is lifetime memory with a shared workload, with School as
the first use case. The user will not record lessons. The grand plan is
[RELIABILITY_PLAN.md](docs/RELIABILITY_PLAN.md), and the current rollout procedure
is [QUICK_CAPTURE_RUNBOOK.md](docs/QUICK_CAPTURE_RUNBOOK.md).

## Current checkpoint (2026-10-22)

- General note readings are versioned, evidence-grounded interpretations. Each
  grounded observation projects into a shared, attributed `MemoryClaim` with
  exact spans, context and policy.
- `quick_intake` commitments and declarations converge on the same canonical
  `Commitment` / `UserContext` rows as general readings.
- Reported corrections preserve provenance and cannot silently overwrite a
  verified source record. A late older observation cannot replace a newer
  applied deadline. A negative correction that supplies no replacement date is
  preserved for review, not written back as the denied date.
- Interpretation confidence, evidence authority and factual conclusion
  confidence are stored separately. Reconciliation uses the factual conclusion;
  a well-read third-party report is not treated as a direct personal assertion.
- School is optional at composition. With `SCHOOL_ENABLED=false`, the base
  package, routes, tools, capture hooks, planner and worker run without School
  tables or the School package. A fresh-process probe covers capture, planning
  with a non-School contributor, focus progress, reminder cancellation, history
  and retrieval. Historical School rows are retained when disabled.
- The live note-reading acceptance test ran against a real model
  (`dots-3-note-preview:free` via Hack Club AI). Final run: 4 grounded
  observations, all expected concepts, no invented tasks, no unsupported
  temporal claims, no duplicate commitments, no unnecessary interruptions, and
  the reported deadline correction applied to the right commitment. See
  [LIVE_NOTE_READING_REPORT.md](docs/LIVE_NOTE_READING_REPORT.md). An earlier
  run caught a wrong negative-date correction, which produced a deterministic
  guard and a prompt revision.
- Conversation memory uses the same evidence/reading/claim pipeline. Only user
  turns are eligible; assistant turns are never evidence. Conversations have
  explicit `contribute` and `private` modes, retraction and deletion invalidate
  derived claims/projections, and conversation observations never create tasks,
  reminders, reviews, or notifications. See
  [CONVERSATION_MEMORY.md](docs/CONVERSATION_MEMORY.md). Live single-message and
  fresh multi-turn evaluations passed.
- The shared attention policy is implemented with `off`, `digest`, and
  `interrupt_for_consequences` levels. Ordinary observations stay retrievable
  and quiet; uncertain contradictions do not notify; verified consequential
  changes can create one notification; explicit reminders are unaffected;
  private and retracted conversation data cannot surface. See
  [ATTENTION_POLICY.md](docs/ATTENTION_POLICY.md).
- The web-first School loop now covers discovery/manual entry, one canonical
  commitment, source acceptance, effort/progress-aware prioritization, a
  grounded suggested start tied to the source instructions, focus sessions,
  manual progress, and distinct user-reported finished/submitted outcomes.
  Microsoft Teams is the real source, but its adapter is deliberately deferred;
  the pilot uses pasted instructions. A checksum-verified PostgreSQL and
  storage backup/restore drill passed. See
  [SCHOOL_PILOT.md](docs/SCHOOL_PILOT.md).

Current validation: **full SQLite suite 382 passed, 5 skipped; full
PostgreSQL/pgvector suite 384 passed, 3 skipped; Ruff clean; Alembic head `033`;
live note-reading, single-message conversation, and multi-turn conversation
acceptance passed; web lint and production build passed**. The PostgreSQL run
used an isolated PostgreSQL 18 cluster with pgvector 0.8.7 and the full migration
chain from zero through `033`. Cold restore and deployed storage remain separate
gates. The live runs are synthetic and do not establish reliability across a
real personal archive.

The archived [lifelong architecture audit](docs/LIFELONG_CORE_AUDIT.md) finding
about School-table coupling is now repaired. The complete
assignment-to-outcome workflow and a real school week are still not established.
The remaining rollout gates are deployed storage/restore, signed-phone
offline/retry drills, real media extraction, the School assignment-to-outcome
pilot, historical reprocessing and a real-life pilot. Inspect capture receipts
and coverage flags.

## Historical checkpoint record (2026-08-31)

The remainder describes the previous Grade 12 checkpoint. Recording-first priorities
and its test counts do not describe the new primary workflow or current validation.

## What is implemented

LifeLog is a self-hosted modular monolith with one owner-scoped, evidence-backed
memory. The Grade 12 system is a typed first-party School module over the shared
capture, evidence, commitments, planning, retrieval, review, notification, and
assistant capabilities. Canvas and Google Classroom are narrow source adapters;
they do not own School truth or UI.

The implemented School loop includes:

- offline-first iPhone class bundles with segmented audio, photos, scans, files,
  bookmarks, and timestamped notes;
- resumable, hash-verified uploads with distinct local-safe, server-verified, and
  searchable states;
- page/window processing, layout/time locators, OCR/transcription quality states,
  exact evidence spans, retryable stages, leases, outbox, DLQ, and consolidation;
- typed terms, courses, timetable patterns, class meetings, schoolwork,
  submissions, learning objectives, mastery observations, planning profiles,
  work breakdown, progress, focus sessions, and planner lineage;
- evidence-backed academic extraction, deterministic date resolution,
  conservative course/work identity, source revision reconciliation, and one
  unified Inbox for consequential ambiguity;
- Today, Work, Classes, Courses, Review, detail, planning, focus, playback, and
  readiness experiences on web and iPhone;
- hybrid lexical/vector retrieval, graph and aggregate tools, grounded lesson
  recall/practice preparation, workload calculation, plan simulation, conflict
  inspection, and a bounded read-only assistant;
- model-role routing, fallbacks, budgets, circuit breaking, versioned caching,
  and per-owner AI usage accounting;
- quiet-hour/timezone-aware idempotent local notifications with receipts and deep
  links;
- owner isolation, Life Area privacy propagation, capture export/deletion, secure
  ranged media download, encrypted source credentials, and true old-key to
  new-key secret rotation;
- Canvas, Google Classroom, iPhone Calendar, and ActivityWatch acquisition paths;
- operational readiness, backup/restore, queue/lease recovery, provider/storage
  degradation, and one-command release verification.

Migrations `018`–`027` implement the durable and School-specific persistence on
top of the earlier owner/evidence/claim/source/capture migrations.

## Verified state

`cd server && uv run python -m scripts.verify_school_release` passes:

- backend: **278 passed, 1 skipped**;
- Ruff: clean;
- School corpus: **1.00 precision**, **0.90 recall**, **1.00 exact-due
  precision**, **0 ambiguous silent promotions**;
- web lint and production build: pass;
- production dependency audit: **0 vulnerabilities**;
- Swift source and test parsing: pass.

Additional production-shaped verification already completed:

- complete isolated PostgreSQL/pgvector suite: **276 passed, 3 skipped**;
- empty PostgreSQL schema migrated from zero to Alembic `027`;
- real Redis/ARQ enqueue and cleanup plus expired lease/outbox reclaim;
- destructive isolated PostgreSQL/storage backup and restore with checksum and
  restored-data verification;
- storage-write outage, AI/provider outage, and source-secret key migration;
- web main chunk reduced to roughly 331 KB minified; School is independently
  split at roughly 39 KB.

## What still blocks a truthful production-ready claim

These require the actual deployment, phone, credentials, or real consented data:

1. Accept the installed Xcode license, choose a signing team, build the signed app,
   and run full-length/offline/interruption/background recording drills on the
   actual iPhone. The repository cannot accept a machine-wide license or certify
   physical microphone/storage behavior.
2. Connect the real Canvas or Google Classroom tenant and validate OAuth/scopes,
   source content, rate limits, revisions, and school-specific naming.
3. Deploy with TLS, durable storage, provider keys, backups, and alerts; then run
   the operations runbook against that deployment.
4. Run a controlled real school week and expand the approved multimodal and
   assistant corpora. The small synthetic corpus meets its thresholds but cannot
   prove noisy classrooms, handwriting, whiteboards, speaker attribution, or the
   user's actual workflow.

Until those four gates pass, LifeLog should remain a release candidate and the
user should keep a parallel assignment list during the controlled pilot.

## How to resume

1. Read [`docs/SCHOOL_SYSTEM_PLAN.md`](docs/SCHOOL_SYSTEM_PLAN.md) for the product
   contract and exact remaining gates.
2. Read [`docs/OPERATIONS_RUNBOOK.md`](docs/OPERATIONS_RUNBOOK.md) for deployment,
   restore, outage, secret migration, and signed-iPhone drills.
3. Run the safe verifier above. Use `--postgres` only with an explicit isolated
   test database whose name contains `test`; use `--signed-ios` only after the
   Xcode license and signing environment are ready.

Runtime databases, uploaded originals, temporary collector data, and packaged
iOS build artifacts are excluded from the repository. The obsolete collect-only
iOS server and tracked `.ipa` files have been removed from the current tree.
