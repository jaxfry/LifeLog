# Incremental intelligence implementation

Implemented on 2026-10-24 (America/Vancouver). This is a working bounded
interpretation loop, not a claim of comprehensive lifelong understanding.

## Audit and reuse

Before this change, LifeLog had several substantial but separate paths:

| Existing path | Alignment change |
| --- | --- |
| RawLog → Event → deterministic facts/source commitments/index | Record a durable cross-source interpretation intent after normalization. |
| Quick intake → note reading → grounded claims → action reconciliation | Route automatic reading through the shared incremental agent when enabled; retain the legacy reader as a fallback mode. |
| Artifact extraction → classification → per-span semantic extraction | Preserve OCR/transcription and indexing; use one shared semantic run rather than compulsory classification and extraction model passes. |
| Session → AI timeline → daily summary | Repair affected mechanical sessions; incremental activity proposals supply provisional semantic timeline entries. Recorded history remains usable without AI. |
| Bounded Pydantic AI interactive assistant | Reuse Pydantic AI, typed scoped tools, routing and Core validation for background interpretation. No custom agent runtime or mandatory agent team. |
| Outbox, processing jobs, leases and recovery | Reuse them for coalesced interpretation jobs and close interrupted derivation attempts. |
| Claims, subjects, unknowns, commitments, privacy and deletion lineage | Extend their existing services instead of introducing another memory store. |

The original incremental reader used the revision 034 schema. Question recall
adds revisions 035 and 036 for decisions and grounded evidence references.
Run `uv run alembic upgrade head` from `server/` before restarting the API and
worker. The migrations leave existing captures and provider settings alone.

## Arrival-to-understanding contract

1. Preserve and normalize authorized evidence immediately. Capture and ingestion
   do not wait for a background model. ActivityWatch now preserves individual
   acquired samples and source IDs instead of squashing away original timing;
   its normalizer also retains short samples.
2. Record `DirtyScope` intents in the source transaction, separated by owner,
   disclosure scope and event-time hour. The quiet interval defaults to 60
   seconds from the first record, so continuous arrival cannot postpone work
   indefinitely. One scope holds at most 1,000 source references.
3. The existing outbox dispatcher queues mature scopes as leased processing
   jobs. Repeated equivalent normalized watcher signals can reuse the latest
   interpretation gate in that window. New text, changed signals, other source
   evidence and explicit reconsideration remain eligible for interpretation.
4. Build exact evidence spans and mechanically aggregate equivalent watcher
   samples, preserving source/device identity and all originals. Supply at most
   24,000 source-text characters in a standard batch. Longer inputs use exact
   reusable fragments or a separately budgeted document run.
5. Retrieve relevant earlier readings and bounded continuity under the current
   owner, privacy and Life Area policies. The reader receives at most 24 earlier
   observations within a 16,000-character budget. It can also see up to 16
   earlier questions, stopping once their quotes reach 3,000 characters.
   PostgreSQL can combine lexical and semantic retrieval. When the query scope
   contains no searchable vectors, skip the external embedding request.
   Tools run sequentially and can inspect exact originals. Earlier evidence
   can support an answer without replaying its actions as new observations.
6. Journal the derivation attempt, then release the owner's write lock before
   provider waits. Read tools retain their dependencies in short transactions.
   Only one leased investigation runs per owner; other jobs defer without using
   their retry allowance. New captures and privacy changes can proceed meanwhile.
7. Reacquire the lock and recheck the scope, derivation and worker lease before
   publication. If consent changed, discard the stale result and trace while
   retaining accounting metadata. Otherwise validate exact quotes, references,
   authority, identity and existing state-transition policies.
8. Persist grounded readings/claims and provisional activities. Activities have
   stable anchors/keys, deterministic evidence-derived time bounds and support
   overlaps. Explicit user obligations use the existing action reconciler, which
   attaches support to existing work, avoids duplicates and separates preparation
   from fulfillment. Third-party obligations require Inbox confirmation.

An agent invocation is not required per observation or watcher sample. Models
cannot execute shell commands, SQL, arbitrary writes, source mutations, or external
research through this surface. A poster does not authorize an attendance task.
Consequential ambiguity remains reviewable through the existing Inbox.

Mechanical session repair revisits only affected owner/logical-day windows.
Streaming batches can extend existing sessions; late AFK intervals can repartition
them and withdraw stale derived timeline entries. Original evidence is retained.

## Limits, coverage and accounting

Standard background runs default to six model requests, six read-tool calls,
up to 64,000 tokens, 90 seconds and US$0.02. Individual runs can have smaller
budgets. The reader reserves room for a final proposal. If OpenRouter refuses
the output reservation and explicitly offers a smaller usable allowance, the
worker can retry once within the original request limit. Both attempts count.
A provider may still charge for the request that reaches a budget limit.

The UTC-month accounting warning defaults to C$20 and the optional-processing
ceiling to C$40. CAD uses the explicitly configured `AI_USD_TO_CAD` rate (default
1.4), not a live exchange rate. Monthly suspension preserves pending jobs and
source references and does not consume retry attempts. Interactive assistance
is outside this optional monthly ceiling and still respects its own limits.
The ceiling currently gates the new interpretation jobs; legacy enrichment and
indexing entry points retain their existing policies. It is not an account-wide
provider billing cap. Set `AI_MONTHLY_OPTIONAL_CEILING_CAD=off` to disable this gate.

Each agent model response has a separate `AIUsage` record with request/run identity,
provider/model, tokens, cached/reasoning-token details, purpose, source types and
request latency. OpenRouter uses the framework's native adapter to preserve
provider-reported charges, including uncatalogued models. Catalogue estimates
and unknown pricing are labelled. Transcription also records available usage
and flags missing token/cost data. Output/reasoning counts must not be added
together as though they were independently billed token totals.

Ordinary worker exceptions restore usage snapshots after transaction rollback.
A hard process crash can still leave provider charges ambiguous: individual model
requests are not step-checkpointed. Provider billing reconciliation or a future
durable runtime integration is needed for that stronger guarantee.

The reader sees verified authorship for each passage. It can explicitly abstain
on an individual passage or return no proposals for the entire batch. When it
accounts for only some user-authored passages, one bounded recheck gives it a
chance to recover skipped material. An unresolved omission marks the batch
incomplete. Multi-page documents keep their whole-document interpretation.

`processed` records that the reader handled the supplied inputs.
`semantic_completeness` remains `unverified`. Deferred spans,
rejected evidence references, exhausted limits, failed jobs and pending sources
are inspectable. Privacy changes scrub dependent traces/reviews and requeue
still-authorized evidence rather than abandoning unrelated records in a batch.

## API and operation

- `GET /api/v1/intelligence/status`: monthly usage, warnings, waiting scopes and
  recent visible jobs, including deferred or incomplete work.
- `GET /api/v1/intelligence/runs/{id}?life_area_id=...`: authorized run metadata,
  actual model messages, tool calls/results and validated output references.
- `POST /api/v1/intelligence/reconsider`: explicitly request bounded incremental,
  consolidation or reflection work over existing authorized source IDs. Supply
  `sources`, `mode`, optional `life_area_id` and `idempotency_key`. Reusing a key
  with the same request does no extra work; changing its inputs is rejected.

`INCREMENTAL_INTELLIGENCE_ENABLED=true` selects the new background path. Setting
it to false retains the legacy reader/artifact/session-timeline behavior. In
incremental mode the old scheduled session-to-AI generator is disabled to avoid
duplicate semantic work. Deterministic history, sessionization and consolidation
remain available. The extraction model uses the existing role-based router.

Automatic long-term semantic reflection is not scheduled. Explicit consolidation
and reflection use the same framework and controls; deterministic consolidation
does not recursively trigger model runs on their own output.

## Measured evaluation

The checked-in [evaluation artifacts](../server/evaluations/incremental_alignment/README.md)
contain full synthetic replay traces, persistent claims/tasks/timeline results and
live-model findings. They include a failed free-model probe and an earlier paid
probe that omitted action fields, rather than hiding those failures.

The final measured paid probe used `deepseek/deepseek-v4.1-flash-1017` through
OpenRouter: two requests, 10,267 reported input tokens (8,704 cached), 2,272
reported output tokens, and a provider-reported US$0.001408822 charge, approximately
C$0.00197235 at the configured 1.4 conversion. It found both explicit obligations
and created no festival-attendance task. Request latencies were 1,497 and 24,298 ms.
This is one synthetic scenario, not a monthly cost or general reliability result.

The tested free Hack Club proxy model emitted no usable grounded claims on that
scenario. Free access therefore did not satisfy this quality gate. The earlier
paid probe described obligations without actionable fields; an output-contract
validator now requires those proposals or an explicit reclassification.

Verification includes the full non-live suite, migrated PostgreSQL concurrency
and privacy-race tests, and the existing real Redis outage → retry → ARQ worker →
PostgreSQL probe. The PostgreSQL race verifies that another capture can be saved
during a blocked model call and that revoked input cannot subsequently publish.
The exact final command outcomes are recorded in the evaluation README.

## Remaining limitations

- No demonstrated C$20/month operating cost, comprehensive understanding, or
  general arrival-order independence across a real archive. The replay covers
  a bounded synthetic scenario with identical occurrence times across schedules.
- Live probes use synthetic text and normalized OCR/accessibility evidence. The
  voice-note integration scripts transcription; it does not evaluate real audio,
  speaker attribution, OCR accuracy or screenshot capture quality.
- Sensor-specific movement/change detectors and new source integrations are not
  implemented by this change. Nor are unrestricted graph mutations, automatic
  identity merges, autonomous external investigation or validated long-term trends.
- Embedding/indexing provider billing is not yet integrated into this request
  ledger. The measured live probe isolates interpretation costs. Existing
  interactive and media-extraction paths retain some coarse lifecycle locking;
  the unlocked provider-wait guarantee is tested for the new interpretation path.
- Scoped tool, prompt and action behavior still needs a larger adversarial and
  real-life evaluation corpus. Cheap-model output can be structurally valid while
  missing useful meaning; the coverage fields deliberately do not claim otherwise.
- Existing historical records remain retrievable; this does not automatically
  spend money reinterpreting the entire pre-existing database. Use bounded
  reconsideration for selected history.
- The initial implementation did not redeploy the pilot. The later
  [instance recovery](INSTANCE_RECOVERY.md) rebuilt it, exercised synthetic live
  captures, and reset its archive. Automated tests use separate databases.

## Modified modules

Core implementation: `services/incremental.py`, `usage_accounting.py`,
`intelligence.py`, `ai.py`, `note_reading.py`, `reading_memory.py`,
`artifact_workflow.py`, `artifacts.py`, `media.py`, `commitments.py`, `inbox.py`,
`memory_dependencies.py`, `derivations.py`, `workflows.py`, `consolidation.py`,
`sessionizer.py`, `retrieval.py`, `reading_context.py`, `situational_memory.py`,
`tools.py`; `workers/process.py`, `workers/files.py`; `api/health.py`;
`core/config.py`; `main.py`; intelligence model docstrings. ActivityWatch's client
collector and normalizer preserve source samples. Tests cover the new integration,
live probe, request accounting and revised session/legacy-mode contracts. Project
rules, intelligence documentation and `.env.example` describe the new boundary.
