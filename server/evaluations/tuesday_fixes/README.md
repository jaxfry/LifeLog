# Tuesday fixes: measured replays, 2026-10-25

Isolated SQLite databases and synthetic sources only. No pilot records, deployment settings or production data were changed. `voice-*.json` use the exact scenario transcript; `activity-*.json` ingest the twelve ActivityWatch records through the normalizer. Quiet period is set to zero only for replay. Embeddings are disabled in these live scenarios, and their failure/success accounting is covered by deterministic integration tests.

The interpretation model is `deepseek/deepseek-v4.1-flash-1017` through OpenRouter with the existing DeepInfra provider pin honored, reasoning disabled. Each final voice/activity interpretation made **one model request, zero read-tool calls**, then returned a structured `Interpretation`. Returned tool output is a proposal, not direct mutation authority. Measured provider costs are converted using the configured USD→CAD factor 1.4; this is not a current exchange-rate quote or a monthly operating-cost estimate. Cache hits affect individual run costs.

| Replay | Requests | Input tokens | Output tokens | CAD | Commitments | Semantic timeline entries | Coverage |
|---|---:|---:|---:|---:|---:|---:|---|
| [activity-1](activity-1.json) | 1 | 6026 | 1155 | 0.000620775 | 0 | 2 | incomplete |
| [activity-2](activity-2.json) | 1 | 6031 | 1090 | 0.000594707 | 0 | 2 | incomplete |
| [activity-3](activity-3.json) | 1 | 6024 | 1041 | 0.000573578 | 0 | 2 | incomplete |
| [audio-1](audio-1.json) | 2 | 5454 | 1267 | 0.004368396 | 3 | 0 | incomplete |
| [audio-2](audio-2.json) | 2 | 5453 | 1360 | 0.004406538 | 3 | 0 | processed |
| [audio-3](audio-3.json) | 2 | 5451 | 1469 | 0.004451128 | 3 | 0 | processed |
| [voice-1](voice-1.json) | 1 | 5458 | 1370 | 0.000631340 | 3 | 0 | processed |
| [voice-2](voice-2.json) | 1 | 5452 | 1381 | 0.000635044 | 3 | 0 | processed |
| [voice-3](voice-3.json) | 1 | 5449 | 1827 | 0.000818206 | 3 | 0 | processed |

**Final nine live tests: 9 passed.** Total: **12 provider requests**, **50,798 known input tokens**, **11,960 known output tokens**, **USD 0.0122140792 / CAD 0.01709971088**. All nine interpretation runs made one model request, zero read-tool calls. The three actual-audio cases each add a measured 27-second transcription request, cost USD 0.0027; that service returns no token counts, so those counts are unavailable rather than measured zero. All final request costs were returned by the provider. Final interpretation request latency was approximately 11–19 seconds; audio totals including transcription were 15–20 seconds.

The full non-live server suite passed **503 tests, 8 skipped, 17 live cases deselected**. Frontend tests: **12 passed**; build and Ruff passed. Swift syntax parsing passed; iOS XCTest could not run without the Xcode simulator SDK.

Exact request instructions, input JSON, model responses and tool calls are under `runs[].output_refs.trace`; `provider_responses` also retains responses rejected by framework limits. `usage` contains per-request token/cache/reasoning/latency/pricing records. `documents`, `readings`, `claims`, `commitments`, `timeline` and `situations` show persistent records and actual retrieval results. IDs vary across isolated runs. Available read tools are `search_memory`, `inspect_situation`, `inspect_memory_reading`, and `inspect_span`; none were needed in these final fresh-database cases.

Partial coverage is not hidden: each ActivityWatch run rejected one ungrounded claim quote while still persisting two useful activities. Audio trial 1 discarded unsupported optional action details while persisting all three obligations. Those four runs are marked **incomplete**, not comprehensive understanding. No task was lost in the final runs; Chemistry remained undated and its structured question persisted in all six voice/audio cases.

## Concrete voice result

Input includes the exact 467-character ramble, its span/document IDs, capture timestamp and an empty known-context list in this fresh database. The complete request including instructions and schemas consumes approximately 5,450 input tokens. Voice trial 1 persisted six claims covering: uncertain Physics progress, remaining Physics questions, Chemistry obligation/deadline uncertainty, tentative satellite interest, and the Sid email obligation. Three commitments were persisted; no satellite task or Chemistry deadline was invented. Physics sometimes retains a resolved Thursday date-only constraint, while uncertain dates remain unset. The Chemistry deadline and whether to pursue satellite tracking remain unresolved. `inspect_situation` retrieves those observations. Recording time is not used as the time of mentioned activities; the source capture remains independently visible.

## Concrete ActivityWatch result

Twelve timestamped events are supplied as mechanical evidence groups with source counts and span IDs. The agent returns interpretations directly without searching those same records again. Trial 1 persisted provisional programming/Python-error-research and YouTube-viewing entries. It did not assert that tests passed, the programming problem was resolved, or YouTube was an intentional distraction. Two semantic entries supplement the twelve source events. Exact grouping/labels vary between trials.

## Actual media, not supplied transcripts

`voice.m4a` is locally synthesized speech of the exact scenario, not a real iPhone microphone recording. `audio-understanding.json` runs that audio through actual OpenRouter transcription and then interpretation: 2 requests, 4,576 interpretation input tokens, 1,349 output tokens, 3 commitments, 5 claims, no semantic timeline entries. Cost: USD 0.00314352056 / CAD 0.004400928784. This initial successful probe preceded the null-token availability flag correction. Transcription is duration-priced; the final `audio-1/2/3.json` correctly mark its null token counts unavailable, not measured zero. `audio-1.json`, `audio-2.json` and `audio-3.json` are the final opt-in pytest replays with assertions on persistent output.

`poster.png` is an actual synthetic image. `image-understanding.json` records a live Gemini 2.5 Flash Lite vision request plus the normal interpretation request: 2 requests, 4,892 total input tokens, 659 output tokens, CAD 0.000393420384. It persisted the advertised event as a third-party claim, with no attendance commitment or activity entry. The image probe explicitly configured VISION_MODEL inside its isolated process. The pilot setting was not changed.

## Failures retained

`initial/` preserves the first six successful interpretation runs, before the additional audio-mention timeline guard. Some generated misleading activity labels at recording time; those are not final results. `diagnostics/` preserves earlier failed/partial probes, including a truncated response and timeout, a rejected provider-parameter combination, and the initially unsupported transcription route. Failed requests with unknown billing are explicitly unknown, so their zero recorded cost is not proof of zero charge. The tables above are final replay costs, not all development expenditure. `authority_iteration/`, `question_iteration/` and `coverage_iteration/` retain subsequent nine-case batches, each with an observed failure that drove a concrete fix: a date-only review suppressing Chemistry; an unstructured Chemistry question; and a summary recognizing all topics while persisting only Physics. The final contract requires action/question payloads, repairs unattributed self-obligation reports, and checks mechanical coverage of explicit first-person cues in short notes. The cue check is not proof of semantic understanding and does not assign task intent. Repairs stay within the existing run limits; malformed, over-limit and failed requests remain accounted.

## Reproduce

From `server/`:

```
TEST_DATABASE_URL=sqlite+aiosqlite:////tmp/lifelog-regression.db uv run pytest tests/test_tuesday_fixes.py
LIFELOG_RUN_LIVE_TESTS=1 TEST_DATABASE_URL=sqlite+aiosqlite:////tmp/lifelog-live.db LIFELOG_REPLAY_TRACE_DIR=/tmp/lifelog-traces uv run pytest tests/test_tuesday_live.py
```

The second command makes paid requests (three trials each for transcript, activity and actual audio). It uses configured providers and existing spending bounds. Three actual audio pytest trials were run in the final nine-case suite.
