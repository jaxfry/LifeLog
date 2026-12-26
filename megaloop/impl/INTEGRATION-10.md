# Megaloop INTEGRATION 10 — impl-an + impl-ap (cycle 10)

Branch `experiment/megaloop-2026-12-26`, base tip `6304bc6`
(integration-9). Local/synthetic only, nothing pushed.

Both lanes branched directly from the integration-9 tip and touch
disjoint files, so both merges are clean, no conflicts, no migration
(head stays single `058`):

- **AN** (`7a0a930`, merge `8ea4611`): nurse role + people inference.
  Night-shift hospital is an employment anchor, not home
  (institution-named places never household; source-labelled home
  wins over overnight dwell); sensitive screen judges a candidate's
  own label/anchor instead of ambient merged-unit texture, so
  coworkers in a hospital channel are people, not a health
  inference, while a patient's clinic routine stays health-tier;
  place-name/institution fragments never mint single-token projects,
  and pre-org junk projects are swept once the org anchor forms;
  people are read from clipped email/calendar headers and nested
  chat-digest sample authors (processable owner/self note captures
  join inference as units; excluded/private, other-actor, and
  other/unknown-subject captures stay quarantined); automated
  senders never qualify; distinct anchored identities are exempt
  from unit-overlap dedupe. Lane detail in `AN-nurse-people.md`.
- **AP** (`ef5fe61`, merge `fe66209`): brief due-tomorrow admission
  spends gate headroom. Due-tomorrow (and one provisional line)
  count toward the adaptive cap raise 900 → up to 1200 chars
  (~300-token gate ceiling); trim yields later/dateless, then
  provisional-not-due-soon, then oldest recent-overdue before any
  due-tomorrow name; overflow always counted, never silent; briefs
  that already fit 900 are byte-unchanged. Lane detail in
  `AP-brief.md`.

## Decisions integration had to make

1. **Clip-derived people must be forgettable through AL's cascade.**
   AN makes Captures inference evidence; a person derived only from
   clipped headers carries capture ids as structure evidence, so
   erasing those clips forgets the structure (tombstoned) instead
   of leaving a name with no lineage. Verified end to end and
   pinned by test — AN's own suite never erased its clips, and
   AL's residue work predates capture units.
2. **AP headroom applies to the default wake budget only.** An
   explicit small caller cap (e.g. a 500-char voice budget) is not
   inflated toward 1200 by the adaptive trigger; due-tomorrow
   lines that cannot fit are counted in overflow. Pinned by test.
   The budget block reports the effective cap, so a raised brief
   never claims it fit 900.

Checked and left alone: AN sensitive-screen loosening × patient
context (label-only sensitive terms still suppress; place-of-care
routine without a work anchor stays health-tier — lane-pinned);
AP trim × provisional honesty (unaccepted count survives whichever
way titles trim — lane-pinned); AN capture units × claim evidence
(capture ids filtered out of event FKs — lane change); AP cap ×
subject-scoped briefs (scope metadata yields before due names at
tiny budgets, pre-existing order unchanged).

## Verification

- **Targeted**: AN + AP lane suites + integration-10 walls
  (`tests/test_integration10_megaloop.py`, 2 tests): **9 passed**.
  Ruff clean on touched Python.
- **Backend full suite**: **1381 passed, 29 skipped, 0 failed**
  (318.68s; experiment-worktree venv + `/tmp` uv shim).
  Count check: 1372 (integration-9) + 2 (AN) + 5 (AP) + 2 (walls)
  = 1381.
- **Web full suite**: **8 files, 55 tests passed** (unchanged —
  neither lane touched web files; `node_modules` borrowed via
  symlink from the impl-t worktree, removed after; run unloaded).
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true.

## Caveats / remainders

- **Sim not rerun.** AN's nurse/people F1 recovery and AP's
  due-recall → ~1.0 for student/nurse/freelancer are predictions
  from c4 evidence, not measurements; a c5 rerun is the proof.
  Parent/retiree brief recall stays capped by the
  accepted-not-committed / inbox-commit lanes AP named.
- AN remainders stand: clip-header people recur only as often as
  the sender is clipped (some true people stay under the ≥3-day
  bar); handle vs initial-name forms are still two identities;
  capture units also feed phrase-project/routine detection from
  clip titles (c5 proposed precision is the check); a recurring
  display-name self in `To:`/`Attendees:` could form a person
  candidate for the ask surface to reject.
- Synthetic/mock only as scoped: no Postgres run (no migration),
  no real-device proof.
- Nothing pushed; branch tip after this report is the
  integration-10 result (87 commits ahead of `35b5d39` before this
  report commit).
