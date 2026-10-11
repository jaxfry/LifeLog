# LifeLog — Current Implementation Report

**Updated:** 2026-08-31
**Branch:** `prod-refactor`
**Product state:** Grade 12 School release candidate; real-device and real-school pilot gates remain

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
