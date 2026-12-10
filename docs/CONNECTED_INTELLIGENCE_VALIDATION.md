# Practical validation — October 26, 2026

Result: **53 passed, 2 skipped**. All database operations used the test fixtures'
isolated SQLite database. No production records were read or changed.

## Isolated service replays

```sh
uv run pytest tests/test_connected_intelligence.py tests/test_incremental_intelligence.py tests/test_continuity_experience.py tests/test_situational_memory.py tests/test_durable_intelligence.py -m 'not live' -q
```

Result: **52 passed, 2 skipped**, 18.39 seconds. The practical additions exercise
real persistence, lineage, policy, tools, review decisions and Pydantic AI runtime;
model outputs and the remote source are controlled for these cases.

| Scenario | Observed result |
| --- | --- |
| Different assignment names and context labels | No silent merge; Inbox confirmation connects both observations to one subject. |
| Authorized rubric question | Exact quoted text retained and inspectable through the assistant; repeated lookup reuses evidence; no task created. |
| Longitudinal interpretation | A tentative pattern retains exact supporting quotes from separate dated sources; summary evidence can be opened directly. |
| Privacy changes during model work | Result is withheld, usage retained, and work remains pending. |
| Day story across processing batches | Activity fragments form one validated episode; cross-source rubric evidence enters the summary; time boundaries come from records. |
| Existing ingestion and continuity scenarios | Bulk, individual, late and interleaved arrivals, context separation, state history, withdrawal and durable processing checks pass. |

## Live-model replay

```sh
LIFELOG_RUN_LIVE_TESTS=1 uv run pytest tests/test_incremental_intelligence_live.py::test_live_incremental_multisource -q
```

Result: **1 passed**, 78.69 seconds. Model:
`deepseek/deepseek-v4.1-flash-1017`. Recorded usage: 2 requests, 13,108 input tokens,
2,909 output tokens, approximately **US$0.001507**; no requests had unknown cost.

Synthetic inputs combined repeated computer activity, a personal note, terminal
accessibility text showing a failed test, and text representing a photographed
festival poster. The model:

- created the two explicit obligations: finish the Atlas parser and email Sam;
- preserved the distinction between the Atlas software project and an Atlas geography assignment;
- interpreted the terminal test failure as evidence without claiming completion;
- retained the advertised event without creating an obligation to attend;
- retained missing deadlines and the undecided attendance question as unresolved;
- completed processing without rejected proposals or processing errors.

The full synthetic trace is at `/tmp/lifelog-incremental-live/live.json` on the
machine where this validation ran. A compact result is retained alongside the
repository evaluations under `server/evaluations/connected_intelligence/`.

## Bugs found and fixed

The first regression run had five failures, including two manifestations of one
bug. Practical testing led to these fixes:

1. Day-summary invalidation used the global owner-memory withdrawal path. A later
   activity could cancel unrelated interpretations and auto-created commitments.
   Projection refresh now invalidates its own dependencies without broadcasting a
   source/privacy withdrawal. Actual source withdrawals retain the broad behavior.
2. Withdrawal recognized only the old identity origin. It now retracts assignments
   from explicit references, shared URLs and confirmed contextual links as well.
3. Consolidation dropped accepted structured claims without textual quotes. These
   now retain a deterministic predicate/value projection; model synthesis still
   requires quoted evidence.

One older test expected a long note to be fragmented and deferred. It was updated
to check the current whole-document contract: the entire original text appears
in one processed input without loss or duplicate processing.

## Scope of the result

These checks establish concrete behaviors and caught real integration bugs. The
live replay is one synthetic run, not a general accuracy estimate. Rubric lookup,
contextual review, longitudinal synthesis and day-story assertions use controlled
model/source responses. Actual Teams/email/device adapters, OCR/transcription
quality, PostgreSQL-specific behavior and performance on a lifetime archive were
not evaluated by this batch.
