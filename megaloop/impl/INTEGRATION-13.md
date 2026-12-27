# Megaloop INTEGRATION 13 — BU/BV (cycle 13)

Branch `experiment/megaloop-2026-12-26`, base tip `04a7d3b`
(integration-12). Local/synthetic only, nothing pushed.

Merged (verified at tasked tips, zero textual conflicts):
BU `d0d5e47` (scheduler/poller wiring), BV `95c86b4`
(proving/merge pack) — sequential `--no-ff` merges
`f5932c5`, `1c37e3d`; cross-wall fixes `da9f65a`.
No new migration; Alembic head stays **059**.

Lane summaries: BU wires the integration-12 remainders — capture
sweep → BN extraction (egress-ledgered, suggested commitments,
uncertain cards), nightly BQ stakes + brief-phrasing pre-gen,
BR ask generation with honest P/unlock/cost or abstain, BP
`ingest_raw` behind per-connection `raw_boundary` opt-in with
persisted dedup/quarantine/drift state, per-purpose stale banner
on Dashboard + LifeMap; every lane opt-in, default off. BV fixes
the one-command proving check (step-up headers, abstain/ratify/
ledger/forget probes → 18/18 local), refreshes the real-device
checklist, and packs merge/migration/rollback evidence.

## Semantic conflicts found and fixed at integration

Both merges were textually clean; every conflict below was
semantic, found by cross-lane audit of the tasked walls
(defaults-off zero egress, per-purpose banner/stale, proving at
the new tip):

- **Brief phrasing required stakes**: BU nested brief phrasing
  inside the stakes-enabled branch of
  `run_nightly_stakes_brief_for_owner`, so
  `MODEL_BRIEF_PHRASING_ENABLED` alone (stakes off) silently did
  nothing — lanes did not opt in separately as BU claimed.
  Dedented; brief-only enablement now runs brief only.
- **Ask queue cleared by its own run**: when the answered-checker
  was unavailable, BU recorded `model_queue` (ask_pipeline) and
  then unconditionally `model_run_complete` in the same run, so
  per-purpose pending cleared instantly and the ask lane could
  never show paused/stale. Unavailable now queues with no
  complete (status `queued`; selected asks from checked
  candidates still land, deduped on re-run).
- **Ask egress ledger claimed non-egress**: the production
  checker ledger row was written before the pipeline gates, so
  candidates all dropped by suppression/lemons still ledgered an
  egress that never happened. The ledger row now lands inside a
  wrapper on the first actual checker call, with survivor count/
  hash.
- **Brief template fallback recorded as model success**: model
  down / unusable reply fell back to template lines and recorded
  `model_run_complete`, clearing an older brief queue and
  refreshing `last_success`. `phrase_admitted_brief` now reports
  `model_status` (responded/unavailable/not_called); unavailable
  queues under `brief_phrasing` (template line still cached),
  stub/no-key neither queues nor completes (same rule as
  extraction/stakes), responded-but-rejected/empty still
  completes.
- **Stub adjudication fake egress + success**: nightly enabled
  with no key ran the stub through `run_nightly`, ledgering a
  `model_egress` row and a `model_run_complete` nightly —
  clearing a real adjudication queue and refreshing
  `last_success` with no model. `run_model_nightly_for_owner`
  now returns `no_model_configured` for the stub before any
  packet/ledger (direct `run_nightly` stub abstention unchanged).
- **Raw-boundary opt-in fail-open**: `raw_boundary=true` on an
  extension with no BP adapter returned `None` from
  `boundary_source_for`, silently falling through to the legacy
  kind-record path with raw provider records. It now raises;
  the poller surfaces it as a visible connection error.
- **BV proving doc vs BU flags**: `docs/PROVING_RUN.md` step 0
  said setting `DEEPSEEK_API_KEY` exercises the nightly model
  path; post-BU a key alone enables nothing. Doc now states the
  per-lane `MODEL_*_ENABLED` flags (default off) must be set too.
- **Banner date**: `InterpretationBanner` appended `Z` to
  `last_success_at` unconditionally — Invalid Date for
  offset-aware (PG) timestamps. Zone appended only when absent,
  invalid dates render nothing.

Preserved throughout: defaults off / zero egress, walls
fail-closed, silence ≠ consent (suggested commitments,
`auto_apply: False` asks/cards), uncertain never committed,
egress ledger content-free and before the call.

## Cross-lane wall tests

`server/tests/test_integration13_megaloop.py` (8 tests):
defaults off with a key configured → every lane entry point
disabled/no-op and **zero audit rows**, connector boundary
default legacy; raw-boundary opt-in on unsupported extension
raises; brief phrasing runs without stakes (brief purposes
only); ask checker unavailable queues, stays paused, other-lane
complete does not clear; brief model-down queues until brief
responds; extraction queue stale at +49h despite nightly
success (banner names extraction only); stub adjudication no
egress/success rows; suppressed ask candidates never reach the
checker and ledger no egress.

## Verification

Interpreter/`node_modules` borrowed as in prior integrations
(`loop-wt-c/server/.venv`, `mega-impl-ax/web/node_modules`
symlink removed after); no `uv` in VM.

- **Targeted**: integration-13 walls + BU **15 passed**;
  BN+BO+BP+BQ+BR+BS+BF+integration-12+extensions+workload
  **139 passed, 29 xfailed** (BS strict-xfail packs as designed).
- **Web full suite**: **11 files, 67 tests** — first run 66
  passed + 1 FirstUse 5s timeout under concurrent backend load;
  FirstUse + InterpretationBanner re-run alone **27 passed**.
  Green-equivalent 67/67.
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true (grants not restored = 1).
- **Proving fresh-copy at new tip**: `git archive HEAD` →
  `/tmp/i13-fresh` (no `.pilot`, no docker, interpreter via
  `LIFELOG_PYTHON`), `python3 scripts/proving.py check --mode
  local` → **PASS 18/18**. Local-mode limits unchanged (BV §1):
  `create_all` schema not Alembic, no Redis/worker/web/iOS,
  degraded ready, no photo reading / live model. BU wiring
  defaults off, so the proving boot egresses nothing.
- **Ruff** on touched files: clean except 1 pre-existing BU
  test F841 (lane code, left).

Full backend suite not re-run this cycle (integration-12:
1598 green-equivalent at base; targeted lanes above cover every
file BU/BV touched plus their neighbours).

## Caveats / remainders

- BU remainders stand: cheap-model quality unmeasured; raw
  boundary has no UI and no live raw poller; brief-line cache
  has no serve-path reader; `plan_pushes` cap allocation owed;
  ask candidates without fitted calibration abstain by design.
  First live enablement (flags + key + egress terms) is Jaxon's.
- BV remainders stand: real-device proving run not yet done by
  anyone (iOS uncompiled, OCR/vision + phone sync unproven);
  merge-pack ahead/behind counts were measured at `04a7d3b` and
  must be re-measured after a fetch at merge time — this cycle
  adds BU+BV+fixes on top.
- A lane disabled after queueing keeps its banner until it next
  completes; that is deliberate visibility, not silent staleness.
- Nothing pushed.
