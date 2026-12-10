# Core processing fixes — 2026-10-25

**Subsequent change:** Automatic photo-library sync has been removed at the user’s request.
The earlier photo-ledger fix described below is historical. The app no longer scans
or observes the library or requests library-wide permission, and legacy queued
metadata is excluded from upload. The iOS source normalizer (version 1.0.2) ignores
legacy photo-library signals without creating Events or AI work. Manual photo
capture, selection and upload remain.

Implemented against the existing incremental processor; no new agent layers, nightly reflection, SQL models or database migrations. Existing pilot data and runtime configuration were not modified. This checkout already contained substantial earlier work; this report describes the current fix pass, not every dirty file.

## Before and after

1. **Native voice:** AudioRecorder emitted `recording`/`recovered_recording`, which did not establish the intended user-voice authority. Ordinary/recovered notes now emit `voice_note`; classroom recordings remain `class_capture`. Legacy ambiguous recordings are not automatically promoted. Commitment proposals now require typed actions and question observations require structured information gaps before persistence; an unsupported optional deadline no longer discards an otherwise grounded obligation. Repair requests remain bounded and are counted. The contract distinguishes an explicit self-obligation from unattributed third-party speech. A date-only information gap does not suppress an explicit obligation with no proposed deadline. Any obligation withheld by validation or policy is recorded as incomplete coverage with its claim reference. A bounded mechanical check requests repair when explicit first-person cues in a short note appear in no observation quote; this does not infer that they are obligations or establish comprehensive semantic coverage. Audio mentions cannot fabricate activity timestamps from capture time.
2. **Actual transcription:** An additional real-M4A replay exposed LiteLLM's unsupported OpenRouter STT route and a fallback 404. The adapter now uses the existing OpenAI SDK directly for OpenRouter `/audio/transcriptions`, canonicalizes `whisper-1` to `openai/whisper-1`, disables hidden SDK retries, bounds request time and records duration/cost/token availability. This follows [OpenRouter's transcription API](https://openrouter.ai/blog/tutorials/transcription-on-openrouter/), not a new agent.
3. **ActivityWatch:** Routine interpretation is instructed to use supplied evidence directly. Searches exclude supplied source IDs before candidate limits. One read-tool round is allowed before final output, with existing request/token/time/cost bounds. OpenRouter model construction now honors the configured provider pin; reasoning is disabled for routine interpretation. The twelve-event replays complete bounded runs and persist provisional activities; exact counts and partial-coverage rejections are retained in the replay report.
4. **Timeline:** Recorded history is now the default, with occurrence and arrival times, source details and pagination. AI chapters/interpretations remain separate views. AI failure does not prevent source-history rendering. Daily cost and coverage are shown separately; success never means verified semantic completeness.
5. **Accounting:** Provider responses are captured before framework token checks, including rejected responses. Failed attempts, repairs, embeddings, transcription and interactive runs are recorded; rollback snapshots preserve usage when a transaction fails. Hidden SDK retries are disabled. Capture extraction failures are visible even without an interpretation job. Day costs use request time; evidence coverage uses occurrence time, including late records, and reports pending/unprocessed/failed/deferred/incomplete/successful/reused states. Unknown charges remain unknown. Embedding batches are partitioned by owner.
6. **Ingestion:** Both distributed ActivityWatch collectors/processors/manifests match at version 1.0.6. Raw samples and source IDs are retained; the old under-five-second filter is removed. Collector polling remains ten seconds, with batches at 50 events or over 30 seconds. Existing server dirty-scope batching still uses the configured sixty-second delay and hourly owner/privacy scopes; it is not one model call per window event. Photo-library metadata scanning now uses a persistent encrypted asset-ID ledger instead of a capture-time cursor, discovers newly synchronized old assets, survives restarts and prevents duplicate imports. It scans the authorized library in bounded write batches. Automatically scanned photographs remain metadata-only (`content_ingested=false`); no image-content ingestion is implied.
7. **Images:** Uploaded photo/screenshot bytes can use one configured vision request to extract exact visible text and a separate qualified visual description. Description-derived claims are marked inferred. Original bytes remain retained. Vision provider routing is separately configurable so an extraction-model provider pin does not silently make vision unavailable.

## Persistence and validation

The same grounded proposal services validate exact evidence spans, user/source authority, privacy, task identity, action details and provenance. Stable identities and existing locking/idempotency paths remain in place. The agent cannot execute arbitrary writes. The exact voice replay creates three unfinished commitments, preserves tentative satellite interest, and retains the Chemistry deadline uncertainty. It does not assert worksheet completion or code-test success. Physics's Thursday phrase remains in evidence; some runs resolve a date-only Thursday constraint, while others leave it unset. Chemistry remains undated rather than choosing between Friday and Monday.

The actual input/tool/output/state records and measured costs are in [the replay report](../server/evaluations/tuesday_fixes/README.md). Final transcript and activity runs require no read tools; the structured output tool returns proposals to deterministic persistence. Existing source discovery/context assembly still runs before the model. These fresh-database replays do not establish matching accuracy for every pre-existing subject or arrival order.

## Files changed in this fix pass

- iOS: `ios/LifeLog/AudioRecorder.swift`, `AdditionalCollectors.swift`, `LocalVault.swift`; `ios/LifeLogTests/LocalVaultTests.swift`.
- Both `server/extensions/com.lifelog.aw/` and `lifelog_client/extensions/com.lifelog.aw/`: `collector.py`, `processor.py`, `manifest.json`.
- Server services: `incremental.py`, `usage_accounting.py`, `intelligence.py`, `ai.py`, `retrieval.py`, `tools.py`, `processing_coverage.py`, `artifacts.py`, `model_router.py`.
- Server routes/config: `app/api/ai_chat.py`, `app/api/health.py`, `app/core/config.py`, and `.env.example`.
- Web: `components/RecordedHistory.jsx`, `pages/Timeline.jsx`, `services/api.js`, `pages/Timeline.test.jsx`.
- Server tests: `test_tuesday_fixes.py`, `test_tuesday_live.py`, `test_assistant_budget.py`, `test_extensions.py`.
- Reports and synthetic replay artifacts: this file and `server/evaluations/tuesday_fixes/`.

## Verification and limits

- Full non-live server suite: **503 passed, 8 skipped**, with 17 live cases deselected.
- Final live transcript/ActivityWatch replays: **9 passed** across three transcript, three actual-audio and three ActivityWatch trials.
- Frontend: **12 passed**; production build passed.
- Ruff: passed. Swift syntax parsing passed for all four changed files.
- The iOS XCTest regressions now cover legacy photo-queue exclusion, manual-photo preservation and voice/class authority. It could not be executed here because the iOS simulator/Xcode SDK is unavailable. No real iPhone microphone capture or device sync was exercised; live speech came from locally generated M4A.
- Vision was configured only inside the isolated test. A working deployed photo/screenshot upload path requires setting VISION_MODEL. Automatic photo sync still collects metadata; automatic screenshot capture, Teams, email and message integrations remain missing.
- No claim is made about C$20/month operation or universal reconciliation accuracy. Live cost totals exclude embeddings in these scenarios; separate integration tests cover embedding request accounting. Source acquisition, transcription accuracy and uncertain semantic interpretations can still fail; their state is exposed rather than silently treated as complete.
- A hard process kill between provider billing and ledger persistence can still leave unknown upstream expenditure. Provider failures without returned billing cannot be assigned a trustworthy dollar amount. There is no exactly-once billing guarantee or upstream invoice reconciliation.
- Historical activity reconstruction from voice notes is deliberately not inferred from recording time. Location/motion semantics, past-photo linkage and meaningful code completion remain outside what these replays demonstrate.
