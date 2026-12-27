# CB — BX remainders: scheduled sweep, pre-BX backfill, owner aliases, cue-less before detection

Base `8f9207f` (integration-14), branch `mega/impl-cb`, local/synthetic
only, no push, no migration. Inputs: BX honest remainders, AZ
quarantine/batch machinery, AY derived subject tagging.

## Fix

- **Scheduled sweep, conservative default**: APScheduler job
  `shared_source_sweep` registered in lifespan
  (`register_shared_source_sweep`), **on by default**, 30-minute
  interval (config `SHARED_SOURCE_SWEEP_ENABLED` /
  `SHARED_SOURCE_SWEEP_INTERVAL_MINUTES`, clamped ≥5), single
  instance, coalesced, misfire grace, first run delayed 2 min past
  startup. `run_scheduled_sweep` is bounded (100 users, 500
  captures/user), per-user failure-isolated, quarantine-only: it
  never asserts another person and never overrides an explicit
  correction, so unattended runs cannot lose owner work — held items
  stay tracked, never briefed/pushed, batch correction restores.
- **Pre-BX claim/capture retagging/backfill**: the sweep now also
  backfills legacy default-self rows (source `default`/missing or
  confidence missing): external rows naming another person quarantine
  (`pre_bx_backfill`) even before their source is known shared, and
  legacy cue-less rows from an unestablished automatic source are
  held provisional. After every quarantine/release, derived
  claims/readings/open-loops re-tag from lineage
  (`retag_derived_for_source`, plus new
  `retag_self_derived_with_quarantined_lineage` for rows tagged self
  under default-self whose lineage now resolves quarantined/other,
  incl. claim search projections) — already-read pre-BX material
  stops reading as owner-self. Explicit owner confirmation stands at
  every level: explicit captures are never swept, and derived rows
  flagged `user_confirmed`/`confirmed_via`/
  `explicit_owner_confirmation` are never re-tagged. AY fix folded
  in: subject `other` with no partition id now resolves `unknown`,
  never `self` (legacy `None` still self), so correcting a capture
  to Robin cannot leave its claims self-tagged.
- **Owner real-name/username labels, correctable not permanent**:
  confirmed aliases per user in `SystemConfig`
  (`owner_labels:{user_id}`, no migration), loaded alongside the
  username everywhere cues match (capture creation, sweep, propose,
  roster). Batch-correcting (or PATCH-correcting) a
  greeting-quarantined capture to the owner learns the greeting name
  as an alias and releases every other quarantined capture guessed
  to be that name in the same decision; correcting to other forgets
  the alias. `GET/POST /anylife/attribution/owner-labels` sets or
  removes an alias directly — adding releases the matching held pile
  (obligations promoted, cards restored), removing never
  retro-quarantines explicit corrections but future greetings
  quarantine again.
- **Cue-less shared source before detection**: an external source is
  trusted for cue-less items only once *established* as the owner's
  (≥3 owner-named or explicitly owner-corrected items, zero
  other-named items — a shared mailbox never establishes). Before
  that, cue-less automatically-ingested captures are held provisional
  (owner-initiated clips are an owner action and pass; cue/detection
  sweeps still quarantine them retroactively)
  (`unestablished_source`, obligation held-tracked, brief/push
  excluded) and released automatically by the sweep once the source
  establishes, or by one batched correction. And the detection cue
  itself now triggers an immediate in-request sweep, so earlier
  cue-less items from a newly-known-shared source quarantine
  retroactively instead of waiting for the scheduled pass.

## Tests

`server/tests/test_megaloop_cb_bx_remainders.py` **6 passed**:
scheduler registration/config defaults (on, 30 min, single/coalesced,
clamp, disabled = no job); cue-less unestablished mailbox item held +
unbriefed + unpushed, released and briefed after establishment +
sweep; established-source cue-less item retro-quarantined in the
same request as the Robin detection cue, restored by batch
correction; real-name alias learned from one correction releasing
the pile, future greetings pass, removal non-retroactive but future
greetings quarantine, re-adding releases; pre-BX legacy capture +
claim/reading backfilled to unknown while explicit capture and
explicitly-confirmed claim stand, batch correction restores derived
tags; scheduled runner quarantines legacy row and is idempotent.

Regression (resumed lane CB2, re-run after restart-drain): BX +
integration-14 + AZ + AY + captures + anylife surface + subject
walls **41 passed**. Ruff clean on touched files (one import-sort
fix in the new test). Full suite not run (integration's job).

## Honest remainders

- Establishment is evidence-count based: a mailbox where the owner
  is never named and never corrects anything keeps cue-less items
  provisional until one batched correction (by design — account
  alone is not attribution — but it is a real first-run ask).
- Sweep/backfill scan is bounded to the 500 most recent captures per
  user per pass; older legacy rows beyond that window wait until
  they re-enter it (they do not, if newer captures keep arriving) —
  a paged backfill cursor is the follow-up if a real corpus is deep.
- Derived re-tag scans are O(owner's derived rows) per quarantine,
  matching AY's existing pattern; fine at personal scale.
- Event (non-capture) ingestion still defaults actor unknown (BX
  remainder, unchanged); aliases are learned only from explicit
  correction or direct setting, never inferred from mail headers.
