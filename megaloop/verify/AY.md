# AY — Security/privacy residuals (cycle 11)

Branch `mega/impl-ay` on integration-10 `694216d`. Local/synthetic
only, nothing pushed. Inputs: CLOSENESS objection class 6, R06
blockers 1/3/6, R10 wall-proof objections. All four tasked items
landed; residuals named honestly below.

## 1. Extensions: subprocess isolation + capability-scoped secrets (R06-1)

Extensions never run in the server/worker process again.
`app/loader/runner.py` spawns `app/loader/_sandbox_child.py`
(`python -I`) per normalize/poll/lookup call:

- Scrubbed environment (allowlist: PATH/locale/TZ/CA/proxy only) — no
  DATABASE_URL, SECRET_KEY, source-secret key, provider keys, or any
  ambient credential. Throwaway cwd/HOME/TMPDIR, no inherited fds
  (DB/Redis sockets stay in the parent), CPU/file-size/fd/core
  rlimits, wall-clock timeout (30/120/60s, env-capped override) with
  process-group kill, 32MB input/result caps, result on a dedicated
  fd so extension stdout cannot forge the protocol.
- A poller receives only its own connection's config+secrets on
  stdin; a normalizer only its payload. Manifest `secret_keys`
  (new, validated) capability-scopes further: when declared, only
  those keys cross into the sandbox (`extension_runtime` filters).
  Undeclared = legacy all-of-this-connection, never another's.
- Extension-id validation + path containment (a stored
  `../../etc` id can no longer traverse out of the extensions root).
- SDK error semantics survive the boundary: ConnectorConfigError /
  ConnectorAuthError / ConnectorRateLimited (incl.
  retry_after_seconds) / ProvenanceError re-raised as themselves, so
  reconnect/rate-limit handling is unchanged.
- `_load_extension_module` remains TEST-ONLY, labelled as such.

**Honest residual:** same uid — a hostile extension can still read
files the server user can read (local .env/SQLite) and use the
network. This removes ambient in-memory secrets, other connections'
decrypted secrets, and DB-session access; it is not a
filesystem/network jail. Third-party extensions still want a
dedicated worker user/container. No sandbox-off escape hatch.

## 2. Ingest TOFU: loud first-bind + loud starvation (R06-3)

- First-bind is never silent: audit row
  (`device_extension_tofu_bound`), a high-priority owner Inbox card
  naming device + claimed extension with the rotate/pre-bind remedy,
  and `device_binding: tofu_first_bind` + warning in the ingest
  response.
- Binding mismatch (the silent-starvation path: a source the owner
  thinks is flowing 403ing forever) now surfaces a deduped Inbox
  card with rejected count ("that data is NOT being recorded"),
  audit on 1st/every-100th, re-surfaces after dismissal at each
  100th. Cards are acknowledge/dismiss only — a card a device caused
  can never change the binding.
- Concurrent first-ingest race closed with a row lock + recheck
  (loser 403s against the winner's binding).

## 3. Sealed titles in owner Inbox (R06-6)

- Revoke/end/erase (`_seal_grants`) retire+scrub every pending card
  linked to the subject (capture/source/payload subject/commitment):
  title replaced, summary/payload/choices wiped, status dismissed,
  count in the seal result (`inbox_cards_retired`).
- Defense in depth: Inbox list retires sealed cards before rendering
  (covers sealing that bypassed the service), and deciding a sealed
  card retires it and refuses instead of acting/echoing.

## 4. Derived-data subject tagging (claims/readings/open-loops)

Migration 059: `subject_id` + `subject_kind`
(self|other|unknown) on `memory_claims`, `memory_readings`,
`open_loops`; `subject_kind` on `search_documents` (unknown
projections no longer read as owner-self). Legacy rows backfill
self; readings inherit their capture's partition in-migration;
FK on PG, column+index on SQLite (SQLite cannot ALTER-add FKs).

- Tagging from lineage, one partition or quarantine: mixed/absent
  lineage = `unknown`, fails closed behind walls, never assumed
  self. Claims tag at `index_claim` from evidence lineage; readings
  at creation (note/conversation/incremental); open-loops at
  upsert/refresh from evidence refs. `backfill_derived_subject_tags`
  re-tags unknown rows idempotently; `assign_row` re-tags derived
  rows (and claim search docs) when a source moves partition.
- Walls stop costing recall: `row_partition_allowed` answers exactly
  for derived types (MCP search), voice speakability checks the tag
  (self claim speakable while a proxy partition exists; sealed/
  unknown still unspoken behind walls), subject brief includes the
  partition's tagged open-loops, subject export carries tagged
  claims/readings/loops, partition erase deletes them, whole-life
  export/import preserves claim/loop partition (remapped; missing
  partition refuses, never un-partitions into self).
- Cross-partition corroboration closed: reconciliation peers must
  share the exact partition; unknown claims corroborate nothing, so
  a proxy claim cannot confirm/conflict a self claim or leak its
  existence through the verdict.

## Tests (synthetic, loop-wt-c venv, SQLite)

- New `tests/test_ay_security_residuals.py`: **7 passed** — hostile
  extension env/cwd probe (no ambient secrets), poller sees only its
  connection's secrets, timeout kill + traversal rejection + crash
  surfacing, manifest secret_keys validation, TOFU loud bind +
  mismatch starvation card/count/decide, sealed-card retirement at
  revoke + decide-refusal, derived tagging (self/proxy/mixed-
  quarantine), wall matrix, cross-partition corroboration blocked /
  same-partition corroborates, subject export+erase of derived rows.
- Regression: subject_walls_y + security_impl_ai ingest + ios
  extension **11 passed, 1 failed** on the new export-counts shape
  (test updated to the AY counts); connectors_phase0 + extensions +
  anylife_surface **77 passed, 1 failed** on SDK exception type
  across the sandbox (fixed: types preserved; re-run of that test +
  full AY suite **8 passed**).
- Migration 059 proven on ephemeral SQLite (stamp 058 -> upgrade:
  reading inherits proxy partition, legacy claim self). Full-chain
  SQLite upgrade fails pre-existing (JSONB in early migrations);
  PG chain not proven in-loop. Ruff clean on touched files.
- Full suite not re-run this lane (integration's job).

## Honest remainders

- Sandbox is process isolation, not a uid/fs/network jail (above).
- `secret_keys` is opt-in per manifest; bundled manifests don't
  declare it yet, so capability scoping is available, not default.
- Derived rows created on paths that neither index nor tag (e.g.
  inference/investigation claims before indexing) stay `unknown`
  until backfill/index — fail-closed, at some recall cost.
- ReviewItems themselves still carry no subject tag (proposals API
  still fails closed behind walls); sealed-card retirement is by
  linkage, not by card tag.
- Summaries/threads-as-conversations remain untagged types.
