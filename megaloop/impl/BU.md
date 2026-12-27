# BU — scheduler/poller wiring (BN/BQ/BR/BP owed wiring)

2026-12-26. Worktree `mega-impl-bu` @04a7d3b (integration-12),
local/synthetic/fake model only, no push, no migration (head 059).
Inputs: INTEGRATION-12 caveats + BN/BQ/BR/BP "not done" sections.

## Enablement (fail-closed, default off)

`MODEL_EXTRACTION_ENABLED`, `MODEL_STAKES_ENABLED`,
`MODEL_BRIEF_PHRASING_ENABLED`, `MODEL_ASK_PIPELINE_ENABLED` join
BO's `MODEL_NIGHTLY_ENABLED` in config + `.env.example`; each lane
opts in separately. Enabled with no key: extraction/stakes abstain
as `no_model_configured` (no fake egress, capture stays eligible),
brief phrasing falls back to template, adjudication stub abstains.
`model_enablement()` reports flags + `model_configured` (bool only)
and rides `interpretation_status`.

## What shipped

- **Capture → BN extraction** (`services/model_wiring.py`):
  scheduler sweep (interval job, `MODEL_EXTRACTION_INTERVAL_MINUTES`)
  over recent self note/photo/scan captures with text.
  `run_capture_extraction` walls first (unknown/other subject,
  private/excluded, withheld packet = zero model calls), writes a
  content-free `model_egress` audit row (purpose/provider/model/
  prompt+packet hash/bytes/excluded counts) **before** every call,
  then `model_queue`/`model_run_complete` after. Commit-disposition
  proposals land as **suggested** commitments (gate commits the date
  reading; owner ratifies; exact title+date twins deduped),
  uncertain → BN cards, cancelled/excluded counted only.
  Idempotent per capture+text hash — never re-egresses.
- **Nightly stakes + brief phrasing** (same cron as adjudication,
  `run_model_nightly_lanes` sequences enabled lanes, per-owner
  isolation): BQ `run_nightly_stakes` (its own egress ledger) +
  completion audit; brief pre-gen over the lemons-admitted +
  `admit_obligations` set only, egress-ledgered, lines cached on
  `commitment.data["brief_line"]` hash-checked (never serve path,
  no audit content). `plan_pushes` cap allocation from pending
  notifications remains owed (BQ note unchanged).
- **Connector pollers → BP `ingest_raw`**
  (`services/connector_boundary_wiring.py` + `extension_runtime`):
  per-connection opt-in `config.raw_boundary=true` +
  `config.boundary_ctx` (self_ids/timezone/banking format — facts
  adapters may not guess); legacy kind-record path byte-identical
  otherwise. Dedup keys (FIFO-capped 5000), quarantine (redacted
  samples, capped 200), monitor baseline and drift alarms persist
  in a `connector_boundary` SourceCheckpoint stream (deep-copy +
  `flag_modified`: nested JSONB mutation is invisible to SQLAlchemy
  tracking and silently failed to persist on batch 2 — caught by
  test). State persists only **after** fresh events ingest
  (`persist=False` in the poller) so a crash cannot dedup away
  unlanded events; boundary stream is excluded from checkpoints
  handed to the poller sandbox. Fresh events ride RawLog as
  `{"boundary_event": ...}`; the six BP processors pass them
  through, provenance re-validated in `process_log`. Drift alarm →
  content-free `connector_drift_alarm` audit + persisted alarm.
  No Sources-UI toggle yet: opt-in is config JSON only.
- **Ask generator, honest metadata or abstain**
  (`services/ask_generation.py`): structures — P =
  `existence_confidence` only when in (0,1) with ≥2 evidence days,
  unlocks = distinct source kinds, cost = named kind-policy table;
  uncertain-date commitments — P = fitted confidence-word rate
  only (unfitted word abstains; no word→number mapping), unlocks =
  1 + pending reminder rows, cost = cached stakes-tier table
  (none/unknown abstains). Every candidate carries provenance;
  abstentions counted by reason. Selected asks → pending
  ReviewItems charged to the ask ledger (over-budget deferred-
  invisible, `auto_apply: False`). Production answered-checker
  egress/queue ledgered; evidence summary suppression-filtered.
- **Stale banner surfaces**: `interpretation_status` now tracks
  queue/success **per purpose** (one lane succeeding never clears
  another's queue; legacy rows = nightly) + enablement, keeping
  top-level pending/stale/banner. Banner renders on web LifeMap
  and Dashboard (workload payload now carries `interpretation`)
  via shared `InterpretationBanner` component.

## Tests

- `server/tests/test_bu_scheduler_wiring.py` — 7 passed: defaults
  off/no lane runs; capture extraction ledgered + suggested + card
  + idempotent; unknown-lineage zero calls + model-down queue →
  per-purpose banner; connector persisted dedup/quarantine/drift
  alarm + processor passthrough; nightly stakes tier + brief line
  cached + egress purposes; ask honest metadata/abstain counts;
  synthetic day-in-life (morning capture sweep + Spotify poll →
  nightly adjudication/stakes/brief/ask lanes → banner clear).
- Regression: BN+BO+BP+BQ+BR+integration-12+BF model layer
  **92 passed**; extensions+workload+onboarding **20 passed**;
  BU+extensions re-run after fixes **17 passed**.
- Web: `InterpretationBanner.test.jsx` 2 passed + Dashboard 1
  passed (node_modules borrowed via symlink from impl-ax, removed).
- Ruff unavailable in VM (no ruff in lane venv, `uv` absent);
  py_compile clean on touched modules. Full suite not re-run.

## Not done / owed

- Cheap-model quality still unmeasured everywhere; fake models
  prove wiring/gates/ledger only. First live enablement is
  Jaxon's (flags + key + egress terms).
- Raw-boundary opt-in has no UI and no live poller emits raw
  provider records yet (fakes/OAuth pollers emit kind-records);
  wiring is ready for a raw poller/importer, quarantine repair
  (mapping proposal) still has no surface.
- Brief-line cache is written nightly but no brief serve path
  reads it yet; `plan_pushes` whole-schedule cap allocation owed.
- Ask candidates from merge pairs / uncertain cards without fitted
  calibration abstain by design until verdict history exists.
- Nothing pushed.
