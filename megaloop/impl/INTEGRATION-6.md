# Megaloop INTEGRATION 6 — impl-y × impl-z × impl-aa

Branch `experiment/megaloop-2026-12-26`, base tip `a37bc28`
(integration-5, impl-x lineage perf). Local/synthetic only, nothing pushed.

## Merges

All three lanes based on integration-4 (`ed858e9`); all merged textually
clean, in Y → Z → AA order.

| Lane | Commit | Merge | Notes |
|---|---|---|---|
| Y subject partitions (`a00fbb7`) | `0c2bde1` | clean | migration renumbered (below) |
| Z slow-time/language/reminder-learning (`d97f935`) | `e687270` | clean; `mcp_server.py` auto-combined Y subject scoping with Z language/cadence | no migration |
| AA voice/OAuth/shape-inbox (`9607e0d`) | `c35071c` | clean; `anylife_surface.py` combined Z labels/reminder card with AA shape wiring, `inbox.py` combined Y consent recheck with AA dismiss tombstone | no migration |
| Cross-lane fixes + walls | `985a961` | — | decisions below |

Y: subject partitions with recorded consent (pending/granted/revoked/
ended), NULL = owner-self, legacy grants stay self-only, per-subject
grants/briefs/wake-briefs/export/erase, MCP wall enforcement, untagged
derived types fail closed. Z: phase-shaped cadence salience for
annual/decadal rhythms, FR/EN brief+cards from one per-person language
knob, reminder timing learned from snoozes/completions/personal-day.
AA: deterministic cited voice ask, OAuth browser GET callback, shape
extraction wired into capture processing/Inbox with dismiss tombstone.

## Decisions the merges had to make

1. **Migration collision**: Y's `056_subject_partitions` collided with
   X's already-merged `056_lineage_perf`. X keeps 056; Y renumbered to
   **`057_subject_partitions`, `down_revision="056"`**, doc reference
   updated, integration-4/5 head pins moved to 057. `alembic heads` =
   single head `057`; pinned by duplicate-revision + single-head tests.
2. **Shape proposals inherit the capture's partition (Y × AA)** — the
   real leak: AA's accept minted commitments with no `subject_id`, so a
   proxy capture became a self commitment visible to self grants/briefs.
   Now: surface/scan skip sealed and unknown/other-unpartitioned
   captures (unknown belongs to nobody; assign/attribute first), cards
   carry `subject_id`, accept re-checks consent at ratification
   (`require_open_subject`, mirroring Y's inbox path) and mints inside
   the partition. Voice-ratifying a shape card inherits the same check.
3. **Voice ask never speaks sealed/unknown rows (Y × AA)**: voice is
   broadcast, so a revoked/ended partition and unknown-attribution rows
   are filtered before speaking, even to the owner who asked; an open
   partition the owner operates may answer. Derived hit types
   (claims/readings/summaries) carry no subject tag yet, so while any
   wall holds content they fail closed, as in Y's walled brief.
4. **Walled brief keeps language + cadence (Y × Z)**: Y's subject brief
   bypassed Z entirely — putting up a wall silently dropped the owner's
   FR rendering and slow-cadence highlights. `compile_subject_brief` now
   resolves the owner's language (`language`/`language_source`), carries
   the cadence block on slow-interval entries, and surfaces approaching
   cadences by name in highlights (max 2, dormant silent, titles
   verbatim), mirroring the whole-life brief.
5. **Sealed partitions teach reminder timing nothing (Y × Z)**:
   snooze/completion signals from revoked/ended subjects' commitments
   are excluded from learning; open partitions still count (the owner's
   behaviour operating them).
6. **Exit carries subjects + consent (Y, found at integration)**: the
   whole-account archive had no `subjects.json` and import restored
   captures without `subject_id`/`subject_kind` — a proxy record came
   back as self, and consent records were lost. Export now writes
   `subjects.json` (consent status/basis/note, ended state) + manifest
   count, commitment payloads carry `subject_id`; import restores
   subjects first with remapped ids, restores capture
   actor/subject attribution, remaps capture/commitment `subject_id`,
   and **refuses** a record naming a partition missing from the archive
   rather than un-partitioning it. Sealed stays sealed across restore.
7. **AnyLife surface tells the truth about walls**: payload/page said
   "groundwork only / label_only / consent model not built" — false
   after Y. Now `state: "enforced"` with the real enforced list, live
   partition list (slug/kind/consent/open), and honest not-built list
   (derived-type tagging, subject UI). Backend + web tests updated.
8. **Cross-lane walls** (`tests/test_integration6_megaloop.py`, 5
   tests): migration chain single-head 057 behind X's 056; shape
   partition inheritance + sealing stops surface/scan/accept; voice
   sealed/unknown silence with self unaffected; walled brief FR +
   cadence highlight; exit round-trip preserving partition, consent,
   and remapped ids.

## Verification

- **Targeted**: lane suites (Y/Z/AA) + integration-4/5 walls: **40
  passed** pre-fix; integration-6 walls + anylife surface: **9 passed**.
  Ruff clean on all merge-touched files.
- **Backend full suite**: **1290 passed, 29 skipped, 1 failed** (9m48s;
  experiment-worktree venv). The one failure is `test_lifelong_core`'s
  subprocess probe invoking `uv`, which is not installed in this
  worktree environment (`FileNotFoundError: 'uv'`) — not a regression:
  with a `/tmp` uv shim delegating to the venv python (as integration-5
  ran), `test_lifelong_core.py` passes **4/4**. Count check: 1252
  (integration-5 passed+failed) + 7 (Y) + 19 (Z) + 8 (AA) + 5
  (integration-6 walls) = 1291 = 1290 passed + 1 env failure.
- **Web full suite**: **7 files, 48 tests passed** (vitest;
  `node_modules` borrowed via symlink from the impl-t worktree, removed
  after).
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0, `ok: true` —
  export → restore → continue, forget + cascade, revoke, source-erase
  all true; restore summary now includes `subjects`.

## Caveats / remainders

- Synthetic/mock only as scoped: no Postgres run (migration 057 and
  partition FKs exercised on SQLite only), no live OAuth provider, no
  real-device voice check.
- Derived claims/readings/threads/open-loops remain untagged (Y's known
  remainder): they fail closed behind walls in brief/MCP/voice, and
  per-subject export/erase cover tagged rows + projections and say so.
  Events and PlanningProfile (incl. Z's language knob, flagged by Z)
  are still not in the exit archive — pre-existing, not widened here.
- Pending shape cards created while a partition was open still show
  their evidence quote in the owner's Inbox after sealing; accept is
  refused, but the card itself is not auto-retired on seal. Owner
  surface only; flagged for a follow-up lane.
- Shape scan/surface now refuse other/unknown-unpartitioned captures
  (decision 2): label-only "about the baby" notes must be assigned to
  the baby partition (or attributed self) before shapes track. This is
  Y's fail-closed rule applied to AA, and changes pre-Y scan behaviour.
- Nothing pushed; branch tip after this report is the integration-6
  result.
