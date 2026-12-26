# BP — C12-4 connector boundary (BL rows 16/18)

2026-12-26. Worktree `mega-impl-bp` @653a412 base. Local/synthetic only,
no real provider, nothing pushed. Implements audit-BL "what to build"
1–4 and LLM-AUDIT C12-4: deterministic in the stream, LLM at the
onboarding/drift boundary only.

## What shipped

**`server/lifelog_sdk/connector_boundary.py`** (new, exported from
`lifelog_sdk/__init__.py`):

- **Raw-shape adapters** for Spotify / AniList / Teams / Discord /
  banking / transit: provider payloads (Spotify Web API play/playlist/
  episode, AniList GraphQL list-entry/activity, Teams Graph
  chatMessage/system/transcript, Discord message/voice/reaction,
  banking CSV/OFX rows, Compass-style transit rows) → the existing
  kind-records → existing normalizers. Mess handled deterministically:
  epoch s/ms, UTC offsets, HTML bodies stripped to inert text,
  bot/guest authorship, deleted/edited tombstones, embeds, null
  track/title (quarantine, not null-label emit), fuzzy AniList dates
  (partial stays partial), score formats preserved, pending txns,
  accounting-parentheses amounts, full PAN stripped to last-4 at the
  boundary, missing tap-out (`destination_known=false`), DST-fold
  flagging (`time_ambiguous`; note BC is permanent-DST since 2026, so
  the BL R5 Vancouver fold no longer exists — test uses Toronto).
  Ambiguity quarantines instead of guessing: slash banking dates need a
  declared `banking_date_format`; naive banking/transit times need a
  stated `source_timezone`.
- **Per-record quarantine, never batch-kill** (`ingest_raw`): each record
  is adapted/normalized/gated in isolation; failures land in
  `BoundaryResult.quarantined` with code + reasons + value-free shape
  fingerprint + redacted sample. Non-dict records and adapter crashes
  quarantine too. This kills BL's D0 failure (48/48 raw failures, first
  bad record kills the batch).
- **Provenance hard gate**: every emitted event must pass
  `validate_connector_event` *and* carry its kind's essential
  label/value fields (`ESSENTIAL_FIELDS`). Drift therefore converts to
  loud quarantine, never the BL holdout's 20/24 silent-corrupt emits.
- **Stable-id dedup**: caller-owned `seen_keys` set keyed on
  `source:external_id`, where external ids are synthesized from stable
  identity (`played_at+track`, FITID, `tap+origin+card`), never payload
  hash — BL S7 (same play, context field dropped) dedups correctly,
  across batches.
- **Quarantine-rate drift alarm**: per-batch alarm (rate > 20%,
  n ≥ 5) plus `QuarantineRateMonitor` with a rolling clean-batch
  baseline; a spike (> baseline+15pts and > 2×) alarms with reason-code
  histogram. Drift batches never move the baseline, so drift cannot
  normalize itself.
- **Redacted-sample mapping proposal → ratified deterministic adapter**:
  `redact_sample` (deterministic pre-redaction: Luhn-valid PANs — epoch-ms
  timestamps are not PANs — emails, long digit runs, message bodies as
  `<text len=N>`) → `assert_sample_egress_allowed` → model proposes a
  `MappingProposal` (field map + named transforms only) →
  `ratify_mapping` gates on explicit user ratification, allowlisted
  target fields (authorship/sensitivity can never be proposed — code
  stamps them), allowlisted transforms (sign conventions are named:
  `debit_to_signed_minor`, `cents_identity`, …), required fields mapped,
  and held-out local records passing adapt→normalize→hard-gate.
  The ratified adapter then runs in `ingest_raw(extra_adapters=[...])`
  locally forever. `FakeMappingModel` is the deterministic stand-in
  (semantic key matching over the redacted sample); a real model plugs
  into the same `MappingModel` protocol. Per-record LLM parsing is not
  implemented anywhere — by design (BL: $12–36/mo flood + S2/S3 egress).
- **Banking local-only egress rule**: banking samples are headers +
  types + synthetic placeholders only (`headers_only`), no values ever;
  a forged values-carrying banking sample is denied even with consent.
  Mapping proposals for banking come from schema and are validated
  against local holdout rows that never leave. S3 samples from other
  sources require explicit consent.

**`server/lifelog_sdk/connectors.py`**: new schema types for the four
BL-quarantined kinds — `media.episode.observed.v1` (Spotify),
`comms.transcript.observed.v1` (Teams, S3),
`comms.reaction.observed.v1` (Discord, S2, digest-able downstream),
`mobility.fare_adjustment.observed.v1` (transit) — registered in
`CONNECTOR_SPECS` so provenance gating covers them. AniList private
entries are S1 (BL truth; LLM's S2 was the audit's one substantive
disagreement), score format/private pass through, transit
`time_ambiguous` passes through.

## Tests

`server/tests/test_connector_boundary_bp.py` (36 tests): BL main-pack
shapes per source; batch isolation; stable-id dedup incl. S7; **drift
holdout shapes** (wrapper objects, renamed keys, epoch dates, cents
ints, flattened authors, `debit`, `pan`) asserting every record is
accounted for and no emitted event lacks essentials (zero silent
corruption, PAN never in events or quarantine samples); drift alarm +
monitor baseline/spike; redaction + egress gates incl. banking
local-only; fake-model proposal ratified and repairing drift for 15
(source, kind) pairs incl. debit-sign and cents; ratification rejecting
unratified / smuggled-authorship / bad-transform / wrong-field
proposals; ratified-adapter dedup.

Run: `pytest tests/test_connector_boundary_bp.py` (plus connector
phase 0/1/2 regression). Note: test wall-time here is dominated by
shared-CPU contention across lanes (load ~9), not the tests.

## Not done / owed

- No wiring into pollers/processors yet: `ingest_raw` is the boundary
  API; extension processors still call `normalize_connector` on
  kind-records. Wiring raw import/poller payloads through it (and
  persisting `seen_keys`/quarantine/monitor state) is integration work.
- Teams system-event and Discord voice-session *drift* shapes have no
  mappable schema yet — they quarantine loudly (correct failure mode),
  repair needs those kinds added to `MAPPABLE_FIELDS`.
- Cheap-model rerun of classification/mapping quality still owed
  (BL validity limit; fake model proves the ratification mechanics,
  not model quality). No real provider touched; first live check
  remains Jaxon's.
- Unknown-source classification (BL onboarding 90/90) is represented
  only by the proposal flow's source/kind being caller-chosen; a
  classifier proposal type is future work.
