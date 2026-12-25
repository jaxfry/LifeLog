# Ops health + search/chat latency (B12, 2026-12-24)

Findings addressed: brief/search/chat latency growth over 14 sim-days
(474→2,978 / 32→1,003 / 655→7,151 ms at 182 captures), 49
`conversation_reading` jobs stuck `running` never reclaimed, 22
`memory_enrichment` "Unsupported stage" errors, all masked by
`processing_failures=0`; silent reader abstention.

## Job health truth

Root cause of stuck jobs: `start_job` marks jobs `running` at queue time
with **no lease**. Recovery only reclaimed `lease_expires_at <= now`,
which NULL never satisfies — lease-less running jobs were invisible
forever. `ensure_conversation_reading_job` also returned the stranded
job as if work were in progress.

- `workflows.stuck_job_clause(now, threshold)`: running AND (lease
  expired OR lease-less and started/updated older than threshold,
  default `CAPTURE_STUCK_THRESHOLD_MINUTES`=30). Injectable time.
- `recover_interrupted_jobs(now=, threshold=, user_id=)`: reclaims both
  shapes — back to `pending` with a fresh unique outbox dispatch
  (`StuckJobReclaimed`), or terminal `failed` (`StuckJobExpired`) when
  retry budget is exhausted, with loud capture Inbox item /
  conversation-unavailable marker. Runs on the worker dispatch cadence
  and from `POST /health/processing/sweep` (owner-scoped, returns
  `reclaimed_job_count`). `ensure_conversation_reading_job` heals a
  stranded job inline.
- `GET /health/processing` gains `jobs` (owner-scoped; unknown target
  shapes excluded, never leaked): `by_stage` pending/running/stuck/
  failed, `stuck_by_stage`, `oldest_stuck_age_seconds`,
  `failed_by_stage`, `unsupported_stage_failed_count`,
  `open_dead_letter_count`, and `processing_failure_count` = distinct
  (stage, target) across failed jobs ∪ open dead-letters, so neither
  source masks the other. Top-level `processing_failure_count` /
  `stuck_job_count` mirror it; status is `attention` when either is
  non-zero.
- `memory_enrichment` root is a barrier over span children: dispatching
  it now defers while children are live (bounded, then fails loudly)
  and finalizes when terminal — no more "Unsupported stage" errors.
  Genuinely unsupported stage/target pairs raise `UnsupportedStageError`
  and fail immediately (deterministic, non-retryable).
- Admin readiness `expired_leases` uses the same stuck predicate.

## Search/chat latency

Profiled seeded 500 captures / 1,000 search docs / 100 entities / 200
relations (SQLite, shared CPU — ms noisy, query counts exact):

| path | before | after |
|---|---|---|
| search endpoint (10 timeline+10 files+10 chunks) | ~38+ queries (per-item `target_visible` CTE ×30) | **8 queries** |
| `graph_context` | 12 queries, ~80 ms median | **6 queries, ~21 ms** |
| `starting_evidence` (chat first look) | 16 queries, ~274 ms | 14 queries, ~184 ms |
| `retrieve` limit 10 | 5 queries, ~191 ms | 5 queries, ~180 ms (min 129→114) |
| lexical candidate query | length/replace per term | instr presence+phrase, min 47→34 ms |

Fixes: bulk `visible_targets` in search compatibility projections,
`graph_context` lineage, and tools (`inspect_evidence`,
`inspect_claim_history`, `inspect_user_context`); batched entity-family
walk (`kernel.entity_family_ids_many`) and superseded-name resolution;
embedding column deferred out of candidate ranking; candidate term sets
tokenized once; chat first-look candidate cap 120→48
(`candidate_multiplier=6`, limit 8).

Caps are deterministic and signalled, never silent: `retrieve(...,
stats=)` reports `candidate_cap`/`candidates_considered`/
`candidates_truncated`/`visible_dropped`; search returns
`retrieval_truncated`, the `search_memories` tool returns `truncated`.
SQL scoring (exact phrase, then term presence) still ranks before the
cut, preserving B8's exact-match guarantee. Brief path unchanged
(B8 bulk visibility verified via brief tests).

## Reader abstention

`services/abstention.py`: processing completes with zero tracked
obligations/claims + conservatively obligation-like text (due-phrase or
task signal **and** a date-ish token) + nothing else tracked/pending
for the capture → one quiet Inbox item "Saved, nothing tracked —
check?" (`reader_abstention`, manual-entry/dismiss). Hooked into
note-reading and incremental interpretation completion (incl. OCR span
text). Dismissal respected per text signature; tracked work resolves
it; private/non-processable captures never nag.

## Leftovers

- Postgres path unmeasured here (ts_rank_cd + pgvector); SQLite LIKE
  scan is still O(corpus) per query — FTS5/tsvector index is the next
  step if absolutes matter.
- `retrieve` default candidate multiplier stays 12 to protect
  area-scoped recall after visibility filtering.
- Dead-letters without a resolvable owner source count only in the
  superuser admin view, not per-user health.
