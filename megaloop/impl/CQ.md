# CQ — quarantine repair surface + connector live-shape

2026-12-26. Worktree `mega-impl-cq` @945a30a (integration-15),
local/synthetic only, no push, no migration. Inputs: BP (boundary
mechanics), BU (persisted quarantine/dedup/drift, "quarantine repair
still has no surface"), CC (raw-boundary opt-in/status, same owed
item). This lane builds that surface end to end.

## What shipped

**Local replay vault** (`connector_boundary_wiring.py`): the redacted
sample alone cannot be replayed into real values, so quarantined
records now also persist a scrubbed local copy (`raw`) in the same
`connector_boundary` checkpoint state — PANs masked to `****last4`
(last-4 transform still works), secret-named fields redacted,
16 KB cap (oversized/non-JSON stays inspect-only with a stated
reason). The vault never surfaces: no API returns it, the
checkpoints endpoint now excludes the boundary stream entirely
(it previously returned dedup/quarantine state), the poller sandbox
already excluded it, disconnect-erase deletes the checkpoint, and
resolved entries' vault copies are cleared. Entries gain
id/status/attempts; legacy pre-CQ entries get a stable derived id,
stay inspectable/dismissable, and are honestly `unreplayable`
(re-poll/re-import to recapture). Quarantine trimming drops
resolved entries before pending ones and counts pending drops.
Summary counts pending only, plus proposals/adapters/drift-ack.

**Repair service** (`services/quarantine_repair.py`) + API under
`/sources/{id}/raw-boundary/quarantine` (owner-scoped, 404 other
owners): `GET` inspect (pending grouped by shape fingerprint:
counts, codes, value-sanitized reasons, shape paths, redacted
sample re-scanned by the BP egress gate, deterministic suggested
kind, proposals, adapters, drift status); `POST propose` (local
deterministic semantic matcher over the redacted sample — **no
model call, zero egress, stated in payload**; holdout dry-run
against the group's quarantined records; idempotent re-propose);
`POST proposals/{id}/ratify` (explicit confirm required, BP
`ratify_mapping` allowlists + 100% holdout adapt→normalize→hard
gate, failure = 422 with sanitized reasons persisted as
`last_error`, no adapter installed); `reject`; `POST replay`;
`POST dismiss` (recorded disposition, vault cleared); `POST
drift/ack`. Content-free audit rows for propose/ratify/replay/
dismiss (`actor_type=owner`, counts/fingerprint only).

**Banking local-only, unchanged and enforced in the surface**:
banking samples are headers+types only, inspect/propose/ratify/
replay payloads carry no banking values (canary-tested), failure
reasons are value-sanitized, vault PANs are masked at rest.

**Ratified adapters run live** (`ratified_adapters` in wiring):
persisted adapters are re-validated against BP allowlists on every
load (tampered state mapping authorship/sensitivity or naming a
non-allowlisted transform never runs) and fingerprint-gated — an
adapter repairs exactly the shape it was ratified on; a different
drift shape quarantines again. Future poller batches and replay
both use them. This is the connector live-shape path: drift →
alarm → repair → future records of that shape ingest cleanly.

**Exactly-once replay**: per-entry `ingest_raw` (built-in +
ratified adapters, shared seen-keys) → fresh events land through
the ordinary RawLog pipeline (`ingest_log` + `process_log`,
provenance re-validated) with stable `external_revision =
external_id`, so the RawLog ingest key is identical on a
crash-retry (the poller path now passes the same stable revision,
so poller/replay cannot double-land); entries resolve
pending→replayed/duplicate (vault cleared) only after landing,
state persisted last. Crash-after-landing retry is test-proven to
create no second Event/RawLog. Still-failing records stay pending
with attempts/code/reasons updated; duplicates resolve as
duplicates. Replay does not auto-run on ratify — separate explicit
step, offered in the UI.

**Drift alarm status**: inspect payload carries status
(`ok`/`repair_pending`/`drift_alarm_open`/`repaired_or_dismissed`),
headline, baseline rate, overall quarantine rate, totals, last
10 alarms, unacknowledged flag (ack identity is the alarm itself,
not a clock comparison), ack endpoint. CC raw-boundary state now
also reports proposals/adapters.

**Web**: Sources → raw-boundary panel gains `QuarantineRepairPanel`
(drift headline/status/ack, per-shape redacted sample + kind select
+ propose/replay/dismiss, proposal field-map table with transforms
and holdout result + ratify/reject, active adapters, replay-all;
banking headers-only and no-model-call notes stated). API client
methods added.

## Tests

- `server/tests/test_cq_quarantine_repair.py` — **4 passed**:
  Spotify drift end-to-end (inspect/propose idempotent/confirm
  gate/ratify/replay 3 events/replay-again no-op/future same-shape
  auto-repair + different-shape still quarantines); banking
  local-only (headers-only sample, canary/PAN absent from inspect,
  state, events, audit; wrong-kind holdout fail + 422; debit-sign
  adapter; vault cleared); crash-after-landing exactly-once retry
  (1 Event, 1 RawLog); legacy unreplayable + drift ack + dismiss +
  checkpoints exclusion + other-owner 404.
- Regression: BU connector-boundary + CC raw-boundary **5 passed**
  (BU totals assertion updated for CQ disposition counters);
  BP boundary suite 36 passed pre-change on this base.
- Web: `QuarantineRepairPanel.test.jsx` **2 passed**
  (node_modules borrowed via symlink from mega-impl-ax, removed);
  eslint clean on touched web files; ruff clean on touched server
  files. Full suite not re-run.

## Not done / owed

- Proposer is deterministic-local only. A real mapping model would
  plug into BP's `MappingModel` protocol behind a model lane flag,
  egress ledger, and S3 consent (banking never); not built here —
  zero-egress is the honest current state, and cheap-model mapping
  quality remains unmeasured.
- No live poller emits raw provider records yet (BU/CC note
  unchanged); repair is ready for the first raw poller/importer and
  proven on synthetic drift shapes only. First live check is
  Jaxon's.
- Replay landing failure (`process_log` raise) aborts the replay
  request with entries still pending; retry is safe by the
  exactly-once layers above, but there is no partial-progress
  response shape yet.
- Adapter deactivation/rollback UI not built (state carries
  `active`; surface lists adapters read-only).
- Nothing pushed.
