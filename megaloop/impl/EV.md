# EV — held/quarantined exclusion at workload + commitments surfaces

Base `dd79131`, worktree `mega-impl-ev`. Local only, synthetic only,
nothing pushed. Gate **0/20**. No sim rerun; targeted tests only.
ET (recall + brief embedded titles) not duplicated.

## Fix

One bulk wall, `shared_device.surface_held_commitment_ids`, mirroring
brief/push semantics: held flags (`attribution_pending`/`quarantined`
— decided not-mine keeps `quarantined=True`, so excluded forever;
attribution_mine clears flags, so the row returns normally), title
naming a pending-attribution guessed/actor label (subject labels
excluded: "Feed the baby" is the owner's work), quarantined linked
capture, or plain identity twin of a held open row (same subject
partition). Own merely-`suggested` rows are unaffected.

Surfaces now excluding held rows (count-only honesty where noted):

- **Workload/Dashboard**: `current_workload` drops held items/
  next_action; payload adds `held_commitments_count` +
  `attribution_pending_count`; Dashboard renders a generic
  count-only "held items waiting on whose they are" Inbox prompt.
  The attribution card in `decisions[]` stays (designed exception).
- **GET /commitments**: held excluded before pagination;
  `X-Held-Commitments-Count` header reports the count.
- **Detail + siblings**: `_owned_commitment` returns None for held
  rows, so detail/PATCH/outcome/reminder/progress/breakdown/focus/
  keep-memory all 404 with no title — no generic accept promotes a
  held row around the attribution decision. DELETE (forget) stays.
- **Plan + notifications list + device schedule**: stale blocks/
  alerts for held rows (incl. plain twins) never list/fire.
- **Anylife surface**: shaped commitments exclude held;
  `held_commitments_count` added. Subjects/queue counts and the
  attribution queue snippet are the designed decision surface.
- **Search (owner endpoint)**: commitment-projection hits of held
  rows and quarantined-capture hits filtered. Agent recall
  (`retrieve`/tools deadlines) untouched — ET's lane.
- **Experience thread/capture work lists, school work list/detail**:
  held titles excluded / 404.

Audited, retained by design:

- **Account export**: step-up, encrypted-by-default whole-archive
  portability. The quarantined capture text is in the archive
  regardless; dropping the commitment row would be theatre and
  would lose the not-mine tombstone on restore. Pinned by test.
  Subject export is partition-scoped; subject brief already
  link-quarantine-filters.
- **Brief/push/inbox-beyond-card**: already clean (EU); untouched.

EU's xfail-strict visibility test flips: replicated here without
xfail (`test_held_commitment_not_in_workload_own_suggested_stays`).
**Integration must drop the xfail marker in EU's
`test_megaloop_eu_held_visibility.py`** (strict xfail will XPASS-fail
once EV lands).

## Tests

`server/tests/test_megaloop_ev_held_surfaces.py`: 9 passed —
workload excludes held + own suggested stays + counts; list/detail/
siblings exclude + header + delete allowed; post-not_mine excluded
forever (pending count 0); post-mine included normally; plain twin
excluded; anylife shaped; search hits; plan/notifications; export
retention pin.

Neighbors green: commitments, workload scope, anylife surface, BX
shared device, context/inbox (41 with EV), school, DH/EM/ER
attribution, integration-31, account export (42), reminder
reliability, continuity/mobile experience. Ruff clean on touched
files. Pre-existing at base (verified by stash): 2 failures in
`test_return_experience.py::test_resolved_work_leaves_no_live_reminder_or_obsolete_decision`.

## Smoke c32 must prove

With ET landed: shared cells `shared_total_attributed` **→ 0**
(the real total, not the diagnostic), S1 clean, brief days 0,
recall 0, pushes 0. Held count must be reported from a count
surface — workload `held_commitments_count` or the
`X-Held-Commitments-Count` header — because `commitments_final`
no longer contains held rows by design, so EU's scorer
`quarantine_held_count` (derived from that list) will read 0 and
must not be quoted as "nothing held"; runner/scorer should read
the header/workload count instead. Expect held ≈2/2 shape while
total is 0: quarantine working, invisibly, with the card/count as
the only trace. Only then is EU's leak-definition re-audit ripe.
