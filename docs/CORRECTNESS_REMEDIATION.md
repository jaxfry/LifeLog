# Correctness and privacy remediation — 23 October 2026

The eight reported failures were reproduced before changing their implementations. The independent probes first reproduced eight defects and preserved evidence during a provider failure. Converted into safety assertions in `server/tests/test_audit_regressions.py`, the same cases produced **eight failures and one pass** before the fixes. They now pass on SQLite and PostgreSQL. The before-fix transcript for this workspace is `/tmp/lifelog-remediation-before.txt`.

This is a repair of the modular monolith, shared evidence model, and existing job/outbox machinery. It does not establish production readiness or the usefulness of recommendations in daily life. Existing unrelated working-tree changes were retained.

## Root causes and corrections

| Priority / defect | Root cause | Correction and executable evidence |
|---|---|---|
| Critical: deleting a shared original | Capture deletion unlinked a content-addressed path without protecting other attachment references. Moving a file before committing deletion also exposed a crash window. | `core/files.py` serializes attachment creation by blob hash; atomic writes use a temporary file and replacement. `services/workflows.py` records cleanup in the deletion transaction, then acquires the same PostgreSQL advisory lock and checks all live attachment references before unlinking. `test_audit_regressions.py` covers repeated uploads/deleting one copy; `test_lifecycle_safety.py` covers concurrent upload versus cleanup and retry after filesystem failure. |
| Critical: `process:false` ignored for files | Note intake and file jobs did not share an admission/disclosure rule. | `services/context.py` centralizes capture/file processing eligibility; job creation, claimed work, artifact processing, note reading, and the file-aware `services/ai.py` provider boundary recheck it. Originals remain stored. Regression tests assert no artifact jobs and no provider call for opted-out files. |
| Critical: deleted notes survived in summaries | Derived records and saved citation payloads had no complete transitive invalidation path. | `MemoryDependency` records inputs to existing outputs. `services/memory_dependencies.py` walks descendants, removes search/embedding projections, cancels pending/running derived work, withdraws generated text and saved assistant replies, and marks summaries for rebuilding. Reading context is an input even when the model does not explicitly cite it. Tests cover daily-summary rebuilding, transitive saved replies, and later readings influenced by an erased note. |
| Critical: whole-life recall bypassed area restrictions | Scope filtering was conditional on selecting an area; copied policy snapshots could become stale. | `services/context.py` enforces current policies and ancestor restrictions in both scoped and whole-life recall. Retrieval filters before ranking and rechecks results. `core/disclosure.py` applies policy criteria to bounded assistant ORM reads, including aggregates and domain tools. Tests cover selected-area/global recall, later source-policy changes, and direct evidence inspection through assistant tools. |
| High: queue failure stranded raw input | Raw-log commit and queue dispatch were separate operations without durable normalization intent. | `services/ingestion.py` commits normalization jobs/outbox entries with raw data. Duplicate retries nudge dispatch; recovery backfills legacy pending raw logs. Managed normalization lets the leased worker own rollback/retry. Transport failures remain retryable with bounded backoff, including after ten failures. Tests cover dispatch outage, duplicate ingestion, normalization failure/retry, and prolonged outage. |
| High: timeline correction could not rebuild | Reprocessing attempted another timeline insert despite the session uniqueness constraint; completed outputs were treated as permanently current. | `services/timeline.py` updates the existing entry, fingerprints current inputs, resets dependency inputs, and invalidates downstream summaries. Dirty-session detection compares input versions. Summaries use input fingerprints rather than blindly skipping completed days; late captures invalidate their day. The corrected-source regression verifies regeneration without duplicate timeline rows; the summary regression verifies unchanged-input idempotency and rebuilding after erasure. |
| High: changed preference stayed contradictory | Ordinary declaration keys included their changing values, producing unrelated current declarations. | `services/assistant_context.py` conservatively resolves explicit corrections to a unique existing declaration subject, then uses the existing revision/history mechanism. The intake regression changes a study-time preference and checks that only its replacement remains current. This is bounded deterministic matching, not a guarantee for arbitrary semantic paraphrases. |
| High: finished work vanished before submission | Shared commitment completion treated preparation and delivery as equivalent, despite School retaining submission metadata. | `services/commitments.py` owns preparation/delivery outcome semantics. A required `fulfillment_action` keeps finished work actionable until submitted, sent, delivered, or paid. School, generic outcome APIs, workload, planning, and completion paths use the shared rule. Tests cover School submission and a generic payment. User reports remain explicitly unverified; an external source receipt is a separate verification path. |

Paths above are relative to `server/app/` unless prefixed with `server/` or a test filename. The regressions live in `server/tests/`.

Implementation entry points: [blob cleanup](../server/app/services/workflows.py#L33), [attachment creation](../server/app/core/files.py#L91), [processing admission](../server/app/services/context.py#L21), [disclosure SQL](../server/app/services/context.py#L43), [transitive invalidation](../server/app/services/memory_dependencies.py#L106), [durable normalization intent](../server/app/services/ingestion.py#L229), [timeline regeneration](../server/app/services/timeline.py#L25), [summary regeneration](../server/app/services/summarizer.py#L24), [declaration identity](../server/app/services/assistant_context.py#L25), and [shared fulfillment](../server/app/services/commitments.py#L13).

## Privacy semantics

| Setting | Original storage / owner export | Interpretation | Whole-life recall | Area recall |
|---|---|---|---|---|
| Global | Preserved | Permitted | Permitted | Permitted when linked |
| Selected areas | Preserved | Permitted | Excluded | Only allowed, linked, active areas |
| Private / excluded / `process:false` | Preserved until explicit erasure | Blocked | Excluded | Excluded |

Private capture wording now says “Preserve only; exclude from AI and recall.” Direct owner inspection/export is distinct from assistant disclosure. Restrictions follow input dependencies; changing a source policy cannot rely solely on old copies of that policy. Area ownership is checked when capture privacy is updated.

Per-owner PostgreSQL transaction locks serialize relevant processing/disclosure and withdrawal; per-blob locks serialize attachment creation and cleanup. A withdrawal waits for an already active authorized provider operation. It cannot recall a request already sent. SQLite tests do not prove these concurrency guarantees; PostgreSQL tests exercise them.

## Validation and limits

Completed checks:

- Complete non-live SQLite suite after all follow-ups: **409 passed, four skipped**, three live tests deselected.
- Complete non-live suite after all follow-ups against an isolated PostgreSQL 18.6 database with pgvector and Alembic-created schema: **413 passed**, three live tests deselected. This includes the history stress case with 33,005 activity observations. Its synthetic bulk insert now explicitly refreshes PostgreSQL statistics; the totals assertion is unchanged.
- The original nine safety regressions passed on migrated PostgreSQL, including all eight defects and provider-failure preservation. Additional lifecycle tests cover concurrency, provider admission, transitive invalidation, normalization retry, and generic fulfillment.
- Fresh migration chain through 033, upgrade to 034, and a populated synthetic 033→034 probe. The probe checks original note/user-turn preservation, generated summary and cited-reply withdrawal, dependency backfill, and reopening a finished delivery obligation. See `server/tests/probes/migration_034_probe.py`.
- Web production build and Ruff checks passed. Dependencies cap SQLModel below 0.0.43 because newer resolution changed datetime behavior in this environment; the verified run used 0.0.42.
- A real Redis/ARQ transport probe passed: a refused queue connection left committed PostgreSQL input and dispatch intent intact, retry through an isolated Redis instance reached the actual ARQ worker and produced one normalized event, and duplicate ingestion preserved identity. Only the source adapter was stubbed. The legacy-cache purge was also exercised against that disposable Redis. See `server/tests/probes/redis_recovery_probe.py`.
- `alembic check` against the upgraded PostgreSQL schema found no new upgrade operations. The final seeded upgrade also checked materialized legacy opt-out policy and recovery of a failed transport outbox message.

The nine original safety regressions and thirteen lifecycle cases are included in the full suites. The focused follow-ups also verify the general memory-policy endpoint withdraws dependent saved replies, area-only privacy updates preserve restrictions, and a withdrawn contextual reading can regenerate without erased context. Context inputs participate in derivation fingerprints, and acknowledged corrections record their influence on earlier readings. Test setup registers application models before creating SQLite tables, so selected files do not depend on full-suite collection to register their schema.

Important remaining limits:

- Most service tests mock queue transport; the dedicated probe additionally exercised real Redis and ARQ. It tested connection failure and recovery, not every Redis persistence, host restart, network partition, or process-crash schedule. Deployment-environment checks are still required.
- External AI, real devices, signed mobile builds, and actual source-provider receipts were not exercised. Provider failure/disclosure tests use mocked providers. The school workflow was exercised through services/APIs, not a real school account.
- The dependency mechanism covers the repaired paths and relational backfills; it does not prove every historical free-form JSON payload, graph label, or future extension has complete lineage. In particular, older unrecorded AI-context dependencies cannot be reconstructed precisely. Migration withdraws legacy generated summaries and cited replies conservatively, but a comprehensive legacy archive erasure audit remains necessary before trusting highly sensitive historical imports.
- Erasure of the online database/files does not erase backups, user exports, provider logs, or data already disclosed externally. These need explicit retention/deletion procedures. Previously lost originals cannot be reconstructed by this patch.
- Physical deletion is eventual after a filesystem failure. The database erasure and cleanup intent commit first; cleanup retries until references are absent and storage is writable. Monitor that queue rather than interpreting an HTTP success alone as proof that bytes were physically removed.
- Conservative declaration matching intentionally leaves ambiguous identity changes unresolved. Recommendation adaptation and daily usefulness remain product-pilot questions.
- Automatic replay of every withdrawn interpretation after a policy is relaxed is not established. The reading services can regenerate with changed context; daily summaries are scheduled for rebuilding. Verify explicit retry/restore workflows before relying on automatic recovery of all derived views.

## Deployment and migration

Do not run old workers alongside new API code during this rollout.

1. Stop API writers, workers, and schedulers. Take a consistent PostgreSQL and original-file backup. Check referenced files exist and verify hashes; restore missing originals from backups separately.
2. Install the reviewed dependency set with `uv pip install -r requirements.txt` from `server/`.
3. Set the intended database configuration and run `uv run alembic upgrade head`. Migration **034** adds the dependency table/index, backfills relational lineage and legacy opt-out policies, revives failed transport outbox records, withdraws old generated summaries/cited assistant replies, and reopens identified finished-but-undelivered commitments. It does not delete original captures or original user conversation turns.
4. With old writers still stopped and the correct Redis configuration, run `uv run python -m scripts.purge_legacy_ai_cache`. It removes disposable `llm:*` entries and fails visibly if Redis is unavailable. New owner-scoped AI responses are not written to that shared cache. The purge was verified against disposable Redis here; it has not been run against deployment data.
5. Start matching API, worker, and scheduler versions. Check pending normalization intents and cleanup outbox entries drain; check invalidated historical daily summaries rebuild. Recovery is bounded per batch and requires a running scheduler/dispatcher.
6. In the deployment environment, verify a queue outage/restart, privacy change during processing, erasure and its physical cleanup, repeated upload, and a finished→submitted assignment using disposable data. Then begin a small daily pilot and measure overhead/follow-through.

Migration 034 deliberately clears disposable generated text. Downgrading removes its table/index but cannot restore cleared text or previous obligation states. Restore a consistent backup for a true rollback; otherwise regenerate permitted derived material. Review the withdrawal behavior before deploying if old generated summaries/replies are valued.

To repeat the seeded migration probe, use a **new disposable PostgreSQL database whose name ends in `_test`**. From `server/`, with its `DATABASE_URL` set:

```sh
uv run alembic upgrade 033
PYTHONPATH=. uv run python tests/probes/migration_034_probe.py seed
uv run alembic upgrade head
PYTHONPATH=. uv run python tests/probes/migration_034_probe.py verify
```

For full migrated-schema tests, set `TEST_DATABASE_URL` to an isolated test database already upgraded to head and `LIFELOG_TEST_MIGRATED_SCHEMA=1`, disable external provider keys, and run `uv run pytest -m 'not live'`. The fixture verifies migration 034 instead of silently creating tables from model metadata.
