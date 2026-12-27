# CC — model enablement/status, brief-line serve path, raw-boundary opt-in

2026-12-26. Worktree `mega-impl-cc` @8f9207f (integration-14),
local/synthetic/fake model only, no push, no migration. Resumed from a
restart-drain partial diff (inspected, kept, finished). Inputs: BU
owed items (no raw-boundary UI, brief-line cache never read), BF/BO/
BP/BQ lane semantics.

## Model enablement/status (coherent surface)

- `services/model_status.py` + `GET /api/v1/model/status`
  (auth, rate-limited, read-only, **no model call** — deliberately no
  "test connection" ping, which would fake success or spend egress):
  per-lane state for all five `MODEL_*_ENABLED` lanes —
  `off` / `on_no_key` (enabled but abstaining, stated "not working") /
  `on_paused` / `on_stale` / `on_ready` — with flag name, schedule,
  what would egress, deterministic fallback, pending, last success,
  `ever_succeeded` (ready ≠ proven, stated in headline), and 7-day
  egress call counts/last-egress from the content-free `model_egress`
  audit ledger. Overall headline + exact next step (set key/flag in
  server env, restart; no fake in-UI toggle). Provider block carries
  model, egress **host only** (base URL never echoed whole), key env
  name and `key_configured` bool — key material never in payload
  (asserted in tests).
- Web: Settings → **Model** tab (`ModelStatusPanel`) renders the
  above verbatim-honest states; error state reassures deterministic
  LifeLog is unaffected. `.env.example` points at it.

## Brief-phrasing cache serve path (BU owed)

- `stakes_gate.serve_brief_line`: nightly-cached
  `commitment.data["brief_line"]` is re-validated at serve time
  against current facts — model-source only (cached template never
  fakes model phrasing), title/due hash, `for_date` today/yesterday,
  current suppression patterns (text and title), no novel numbers,
  length cap, suggested items must stay hedged. Every failure →
  deterministic template line with reason, never silence, never the
  stale line.
- `compile_context_brief`: only gate-admitted open commitments get a
  served line (`brief_line` + `brief_line_source` stated); raw cache
  never ships (`_brief_cache` popped for admitted, overflow, and
  needs-review entries); highlights use validated model lines;
  non-English briefs keep localized template lines. Compact mode
  carries model `line` only, and phrasing trims before names under
  budget (`brief_quality`).
- Pre-gen walls fixed in `model_wiring.run_brief_phrasing_for_owner`:
  other-subject commitments never enter the phrasing prompt or cache
  (self-partition lane); sensitive-title entries never egress to a
  remote model — template locally, cached as `template`, counted as
  `skipped_sensitive` in result + egress audit. All-sensitive night =
  no call, no egress row, no fake `model_run_complete`.

## Raw-boundary opt-in/status (BU/BP owed)

- `GET/PUT /api/v1/sources/{id}/raw-boundary` (owner-scoped, 404 for
  other owners): supported/source, enabled, misconfigured flag,
  `boundary_ctx`, required ctx, and persisted boundary state
  (received/events/duplicates/quarantined/drift alarms). Enabling is
  explicit per-connection and validated: unsupported source → 400
  (never silent legacy fall-through), banking requires stated
  `source_timezone` + `banking_date_format`, transit requires
  `source_timezone`, timezone/format/currency validated, ctx
  extra-fields forbidden, malformed stored ctx → 400 not 500.
  Generic create/update config writes obey the same guard.
- Web: Sources page raw-boundary panel per supported connection —
  on/off, note, quarantine/drift counts when on, and stated-fact
  inputs (timezone, banking date format) before enabling, so
  banking/transit are actually enableable from the UI.

## Tests

- `server/tests/test_cc_model_usability.py` — 13 passed: all-off
  honest, enabled-no-key never reads as working, ready-but-unproven
  + egress ledger + key absent from payload, paused lane, API shape;
  serve validator (rename/stale-date/template-cache/novel-number/
  post-hoc suppression/hedge-stripped → template+reason); brief
  serves validated model line + template fallback + compact line +
  raw cache absent; stale cache falls back; phrasing prompt contains
  neither other-subject nor sensitive canary, sources labelled
  correctly; raw-boundary opt-in round-trip, unsupported/missing-ctx/
  bad-tz 400s, malformed stored ctx 400, other-owner 404.
- Regression: CC + BQ stakes gate + BU scheduler wiring
  **32 passed**. Ruff clean on touched server files; py_compile clean.
- Web: `ModelStatusPanel.test.jsx` 2 passed (node_modules borrowed
  via symlink from mega-impl-ax, removed); eslint clean on touched
  web files. Full suite not re-run.

## Not done / owed

- Cheap-model quality still unmeasured; fake models prove
  wiring/gates/ledger only. First live enablement (flags + key +
  egress terms) is Jaxon's — Settings → Model now says exactly that.
- No live poller emits raw provider records yet (BU note unchanged);
  opt-in/status surface is ready for a raw poller/importer.
  Quarantine repair (mapping proposal) still has no surface.
- `plan_pushes` whole-schedule cap allocation still owed (BQ/BU).
- Nothing pushed.
