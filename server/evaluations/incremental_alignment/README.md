# Incremental alignment evidence

All source content, people, projects and accounts in these artifacts are synthetic.
Only the files named `live*.json` involve external model calls. No production
LifeLog database or real personal evidence was used.

## Replay traces

- [bulk.json](bulk.json): one bulk delivery.
- [individual.json](individual.json): staggered deliveries and intermediate processing.
- [late.json](late.json): the test-failure snapshot is interpreted after the note.
- [interleaved.json](interleaved.json): unrelated GPS evidence changes the order.

Each replay uses the same occurrence-time dataset, two days before ingestion:
100 watcher samples, a note with two obligations, a terminal/accessibility failure,
a GPS sample, and event-advertisement OCR. These files show original raw logs,
events, captures, processing scopes/jobs, actual scripted model messages and tool
calls, claims, commitments, timeline results and accounting records. UUIDs differ
between independent fixtures; expected final meaning is compared through assertions.

The scripted model is Pydantic AI FunctionModel. Its token counts are **simulated**,
not provider measurements or semantic-quality evidence. Bulk delivery reduces 104
source references to five mechanical groups and one two-request investigation.
Repeated unchanged watcher pulses exercise the no-additional-model gate. All
original source records remain stored.

The scripted scenario preserves the existing parser commitment, keeps the geography
worksheet separate, creates the unrelated email obligation, records the failing
test at occurrence time and creates no festival-attendance task. Other tests cover
source-obligation confirmation, contradictory evidence, excluded/scoped material,
fragment deferral, usage rollback, idempotent reconsideration, ingestion/normalization,
voice-note transcription integration, queue interruption and concurrent writers.

## Live probes

[The final paid probe](live.json) used `deepseek/deepseek-v4.1-flash-1017` via OpenRouter.
It passed the two explicit-obligation checks and produced no festival-attendance
commitment. Provider-reported usage: **2 requests,
10,267 input tokens and 2,272 output tokens**.
Input includes 8,704 cached tokens.
Provider-reported charge: **US$0.001408822**, approximately
**C$0.00197235** at the configured USD→CAD rate of 1.4.
The request latencies were 1497, 24298 ms.
Reasoning-token fields are retained as reported and must not be added a second
time to total output tokens.

[The free proxy probe](live-hackclub.json) used `dots-studio/dots-3-note-preview:free`.
It failed the quality gate: no usable grounded claims were persisted, and neither
explicit obligation reached Operations. Its configured access charge was zero;
that does not make its output adequate. The JSON retains its rejected output.

[The earlier paid probe](live-before-contract-validation.json) is retained because
it described obligations without actionable fields. That miss motivated the typed
output-contract validator; successful completion alone is not a quality result.
An initial tool-budget exhaustion also motivated reserving a final proposal turn.

These are smoke probes, not a controlled model ranking: provider behavior, prompt
iterations and completion limits differ. They do not establish archive-scale
accuracy, real OCR/transcription quality or a C$20/month operating cost. The final
recorded live run preceded subsequent mechanical-gating, lock-lifetime and trace
packaging refinements; those changes are exercised by deterministic integration
and PostgreSQL tests. Re-run the opt-in live probe for a new deployment/model.

## Verification

[checks.json](checks.json) records the final command outcomes:

- Full non-live suite: 483 passed, 8 skipped, 8 live tests deselected.
- Migrated PostgreSQL reliability suite: 58 passed.
- Real Redis outage/retry and ARQ normalization into PostgreSQL: passed.
- Lint and whitespace checks: passed.
- Alembic check: no schema changes required.

The PostgreSQL suite includes a blocked-model privacy race: another capture saves
within the test's two-second bound, revocation proceeds during the provider wait,
and the stale result publishes no task or trace. This verifies lock behavior in
that test, not a production latency SLA.

Run scripted probes with API keys disabled and `LIFELOG_REPLAY_TRACE_DIR` pointing
to a disposable output directory. Use a dedicated `TEST_DATABASE_URL` and
`LIFELOG_TEST_MIGRATED_SCHEMA=1` for PostgreSQL checks. To make real calls, explicitly
set `LIFELOG_RUN_LIVE_TESTS=1` and run `tests/test_incremental_intelligence_live.py`.
`LIFELOG_LIVE_PROVIDER=hackclub` selects the optional proxy comparison.

See [the implementation report](../../../docs/INCREMENTAL_INTELLIGENCE.md) for
architecture, settings, endpoints, modified modules and known limitations.
