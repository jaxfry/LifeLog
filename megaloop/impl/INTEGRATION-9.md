# Megaloop INTEGRATION 9 — impl-al only

Branch `experiment/megaloop-2026-12-26`, base tip `9efdba7`
(integration-8). Local/synthetic only, nothing pushed.

AL branched directly from the integration-8 tip, so this is a clean
single-lane merge (`7e87072`, lane commit `ee9ad65`), no conflicts,
no migration. AL: forget residue classes closed or disclosed at
delete time (non-iOS raw-log payloads, derived-copy scrub across
summaries/timeline/notifications/review/inference, shared-blob
sibling safety + retention count, cascade measurement/relation/
merge-snapshot closure, source-erase conversation scrub, provider/
paraphrase/backup residue disclosure) and an encrypted export
option (`.llenc`, scrypt + AES-256-GCM, import round-trip, stale
temp sweep). Lane detail in `AL-forget.md`.

## Decisions integration had to make

1. **Plain ZIP stays the default export; encrypted remains an
   option.** AL left this to integration (R06 wanted encrypted by
   default). Kept plain-default: anti-lock-in is the product core,
   there is no web export UI yet to carry passphrase UX (verified —
   AH added no export door, the option is API-only), and a lost
   passphrase on a default-encrypted whole-life archive is an
   unrecoverable exit failure, which is worse than the disclosed
   plain-ZIP risk for a self-hosted single owner. Revisit when a
   web export flow exists to warn properly. Pinned by test.
2. **Export passphrase is not a step-up substitute.** The AI-era
   step-up gate runs before the encrypted branch on both account
   and subject export; a correct passphrase with a wrong step-up
   password is still refused. Pinned by test — encryption wraps
   the archive, it does not authenticate the owner.
3. **Subject-partition encrypted export** (AL shipped it alongside
   account export) round-trips through the same container and
   400s without a passphrase. Pinned by test; AL's own suite only
   covered the account path.

Checked and left alone: AL scrub × AJ closure/open-loop rows
(secondary fields scrubbed, no closure-card resurrection path —
scrub only redacts, never mints); AL temp sweep × concurrent
exports (sweep only removes `lifelog-export-*` older than 1h, so
an in-flight export is never swept); AL forget × AH subject
partitions (shared-blob retention is refcounted across captures
regardless of partition, counted in the report).

## Verification

- **Targeted**: AL lane suite + integration-9 walls
  (`tests/test_integration9_megaloop.py`, 2 tests): **8 passed**.
  Ruff clean on touched Python.
- **Backend full suite**: **1372 passed, 29 skipped, 0 failed**
  (583.72s; experiment-worktree venv + `/tmp` uv shim).
  Count check: 1364 (integration-8) + 6 (AL) + 2 (walls) = 1372.
- **Web full suite**: **8 files, 55 tests passed** (unchanged —
  AL touched no web files; `node_modules` borrowed via symlink
  from the impl-t worktree, removed after). Two earlier runs
  under concurrent backend-suite load each failed one FirstUse
  timing test; the file passes alone (25/25, 8.9s vs 29s loaded)
  and the full web suite passes unloaded — contention flake, not
  a regression.
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true.

## Caveats / remainders

- AL remainders stand: encrypted export API-only, no web UI;
  paraphrase-without-lineage, provider-side copies, and prior
  exports/backups are disclosed at delete time, not erased;
  dedup/tombstone hashes retained deliberately; scrub is a Python
  scan per forget (rare operation, index-backed selection is
  future work).
- Synthetic/mock only as scoped: no Postgres run (AL adds no
  migration), no sim rerun.
- Nothing pushed; branch tip after this report is the
  integration-9 result.
