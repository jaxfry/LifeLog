# BX — shared-device/default-self: account alone is not attribution

Base `3a17f79` (integration-13), local/synthetic only, no push, no new
tables/migrations. Inputs: sim RESULTS-c6 headline 2 (housemate
obligations absorbed 4/4, brief contaminated 20/30 + 24/30 days, push
precision 1.0→0.81 / 0.90→0.72), impl AZ (quarantine machinery existed
but nothing routed shared-mailbox text into it), BS row 23 (owner/self
with no attribution source/confidence trusted silently — the hole),
AY subject tagging (unknown lineage fails closed; actor-unknown with
subject-self still slipped brief/push).

## Fix

- **Attribution source+confidence required** (`shared_device.
  needs_attribution_check`, now the anylife queue gate): owner/self
  with source `default`/missing/`inferred`, or confidence
  missing/<0.6, queues a check — never silently trusted. BS row-23
  xfail flipped to a passing test. Capture creation always stamps
  both: explicit 1.0, owner-authored 1.0, device 0.85, clip/source
  0.65, MCP-client 0.8 (was `default`/None).
- **Textual cues → unknown/quarantine proposal** (`textual_cues`,
  deterministic, propose-only — never asserted other): greeting to a
  named person, "for <Name>", "<Name>:" title, possessive obligation,
  verb-titled obligation, named sender speaking first-person/sign-off
  (sender header alone is not a cue), and self-identification
  ("Robin here") on any channel incl. a device logged in as owner.
  Greeting/for/title cues apply only on external channels (clip/source
  connection), so the owner's own note about Maya is not quarantined.
  Quarantine = actor/subject `unknown`, source `inferred`, confidence
  capped 0.55, proposal (guessed label + evidence) in context hints
  and the anylife attribution queue.
- **Shared-source detection**: captures grouped by source connection
  or source app (mailbox/calendar); ≥2 distinct named actors (owner
  included) = shared source. At capture time a cue-less external item
  from an already-shared source quarantines (`shared_source`);
  `POST /anylife/attribution/shared-sources` sweeps legacy rows the
  same way. Explicit corrections and owner-named items are never
  overridden/quarantined.
- **Brief/push exclude quarantined**: whole-life + subject briefs skip
  `attribution_pending`/`quarantined` commitments (subject-other alone
  still briefs — owner's baby commitment is not quarantine); subject
  brief skips unknown-actor captures; calendar brief skips named-other
  events; provisional escalation annotates actor-unknown/pending as
  not-open (brief + digest + lead push); `ensure_due_reminder` never
  pushes held work; unknown-actor captures mint no source-obligation
  card and are not note-read/interpreted until corrected.
- **Owner obligations still held-tracked**: any quarantined obligation
  (owner-addressed or not — greeting name need not match username)
  is tracked immediately as held `suggested` + `attribution_pending`.
  Batched correction (AZ endpoint, extended): to owner → subject
  defaults self, promoted `planned`, reading requeued; to other →
  tracked forever quarantined from owner brief/push; proposal cleared,
  explicit 1.0 sticks.

## Tests (Robin-shaped fixtures)

`server/tests/test_megaloop_bx_shared_device.py` **6 passed**: cue
extraction over all 4 sim obligations (mail + calendar shapes) +
workplace sign-off, owner-mail/own-note/sender-only controls; gate
matrix; e2e clip of 4 Robin emails → unknown/unknown proposals
guessing Robin Ashford, 4 held suggested, no brief naming, no push
even if planned, queue surface, batched correction to Robin stays
tracked+unbriefed; owner obligation caught by greeting-name mismatch
held then promoted+briefed on correction; shared-source detection +
sweep (Robin + cue-less quarantined, owner's untouched, 2 held);
provisional push excludes quarantined with resolved control.

Regression: AZ + BS (28 xfail remain, row 23 now passes) + anylife
surface/platform, brief quality, escalation guard, subject walls,
AY residuals, captures, inbox trust — all passed in the runs above
(one anylife-platform failure during development fixed by the
subject-other distinction). Ruff clean on touched files. Full suite
not run (integration's job).

## Honest remainders

- Owner labels = username only; mail greeted by real name quarantines
  (held + one batched correction, never silent loss) until a display
  name source exists.
- Cue-less housemate items arriving *before* the source is known
  shared still enter at clip/source 0.65; the sweep quarantines them
  retroactively, but a brief between arrival and sweep can name them
  hedged. No scheduler wiring for the sweep in this lane.
- Already-read claims from pre-BX absorbed captures are not re-tagged
  here (AY backfill covers unknown lineage, not default-self lineage).
- Event (non-capture) ingestion still defaults actor unknown; only
  the calendar brief cue-filters it. Spotify-style shared-account
  events remain inference's shared-attribution ceiling, unchanged.
