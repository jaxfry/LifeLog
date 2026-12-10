# Pilot recovery — 2026-10-25

This review focused on capture → grounded memory → useful work → cited answers,
including live checks against the OrbStack pilot. It does not certify every
uncommitted change in the repository or comprehensive lifelong understanding.

## Findings and changes

- The old run contained four extraction failures caused by missing vision
  configuration, and worksheet procedure steps that had become commitments.
  The vision role is now configured in the pilot. The existing source-authority
  boundary was retained and checked with a real synthetic image upload.
- Hybrid recall mixed PostgreSQL text ranks with cosine similarity scores.
  Old embedded records could displace exact matches in freshly saved notes.
  Recall now fuses ranks, applies query coverage before selecting results, and
  uses immediate lexical recall for verbatim multiword names. It does not need
  to wait for embeddings to retrieve a new note.
- Generic work/deadline questions automatically enabled School tools. School
  tools now depend on explicit domain vocabulary or the active scope; the base
  owns shared work. Query hints also recognize “What do I still need to do”.
- Native OpenRouter assistant settings now use the adapter's typed reasoning
  field. `ASSISTANT_REASONING_EFFORT` defaults to `low`, independently of other
  model roles. Invalid output produces labelled, cited evidence excerpts and
  `retrieval.incomplete=true`; unvalidated model prose is not presented as an answer.
- Capture progress now projects the shared durable scope/job ledger, including
  failures and incomplete work. Retrying a failed or incomplete interpretation
  creates a fresh bounded request while preserving the exhausted attempt's
  history. Concurrent retry requests serialize on the owner's lifecycle lock.
- Equivalent-event reuse is limited to watcher activity categories. Repeated
  accessibility/OCR observations retain distinct occurrence evidence.
- Capture readiness accounts for each fanout work key, rather than allowing a
  completed page to hide another pending page. Infrastructure readiness returns
  HTTP 503 for unavailable dependencies and closes Redis clients on failures.

## Verification

- Full backend suite: **522 passed, 26 skipped**. Skips include explicitly gated
  live-provider tests and PostgreSQL-only checks under SQLite.
- Isolated PostgreSQL/pgvector, migrated from empty through revision 034:
  **56 passed** across capture/recovery, incremental interpretation, lifecycle
  and health tests; **25 passed** across retrieval, recovery and assistant-budget
  checks. The test container is separate from the pilot.
- Frontend: **12 passed**; production Docker web build succeeded. Server Ruff
  checks passed. Browser layout and the native iOS app were not exercised.
- Live note: two distinct explicit obligations became two shared commitments;
  deadlines remained unknown; an advertised festival created no attendance task.
- Live assistant: correctly answered with both obligations and unknown deadline,
  cited the situation evidence, and returned `incomplete=false`. The successful
  HTTP probe took about 16 seconds. Earlier failed probes exposed the retrieval
  and tool-selection bugs above; model output remains nondeterministic.
- Live image: a synthetic lab procedure went through OCR and interpretation in
  about 127 seconds and created **zero automatic tasks**. This tests the action
  boundary, not general OCR accuracy or arbitrary document understanding.

## Fresh instance

`uv run --no-project python scripts/pilot.py reset --yes` stops the pilot,
removes its PostgreSQL and Redis volumes and `.pilot/storage`, rebuilds the app,
migrates an empty database, and recreates the account using `.pilot/login.json`.
Configuration, login files and existing backups are retained. Ordinary start,
stop and restart continue to preserve data. Reset does not touch other projects.

The reset was executed and verified: schema 034; one recreated user; zero
captures, logs, events, commitments, claims, readings, conversations, jobs, usage
records, devices and source connections. Stored uploads/cache are empty. The
existing credentials work, the readiness endpoint reports ready, and the worker
is dispatching normally. The disposable PostgreSQL test container was removed.

The reset invalidates old sessions and device pairings. Sign in with the existing
pilot credentials and reconnect devices/sources before collecting fresh data.
Old local device queues must not be replayed if the intention is a fresh archive.

## Remaining limits

The assistant can still need citation repair or return an explicitly partial
answer. Interactive/media paths retain some coarse lifecycle locking during
provider waits; the incremental background path has separate tested concurrency
guarantees. This review did not add step-level durable provider replay, a new
agent memory store, or autonomous external actions. Continued evaluation with
real captures is needed to establish everyday usefulness.
