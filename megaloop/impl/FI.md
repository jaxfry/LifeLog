# FI — aged c33 residuals (live anchor decay, cancelled overdue)

Base 39119fa (integration-33), worktree mega-impl-fi, branch
mega/impl-fi. Local/synthetic/no-push. Gate 0/20. No sim rerun.

Board: FI fixes aged c33's two FG residuals — evidence-clock
maintenance in run_inference keeps the refreshed live anchor
ratified (silent routine still decays, dormant was-ratified
revives on fresh evidence), and a closure tombstone persisted
independent of card existence stops the cancelled obligation
minting/naming/counting overdue from pre-closure evidence;
gate 0/20.

## Why FG didn't fire in the aged driver path

1. **Live anchor clock frozen Jan 14.** FG refreshed a ratified
   row only when a detector candidate restated its subject or a
   dormant twin merged. The live anchor's refresh evidence is
   email clips the detectors never propose from — reproduced
   locally: aged-shaped Robotics Build clips, candidates=0 — and
   the row itself was model-layer minted. No candidate, no twin,
   no touch: clock frozen at ratification evidence, decay took
   live and ended alike (dormant d75, reask "No sign since
   Jan 14" despite refresh to d88). FG's test pre-seeded the
   fresh clock, so it could not see this.
2. **Cancelled obligation overdue d15→d91.** FG retirement acted
   on cards/rows existing at closure time, and its defence keyed
   on the closure_retired stamp on a dismissed card. Aged batch
   order: obligation clip (d5) and cancellation clip (d8) share
   one mature scope; proposals (closure claim) apply first, the
   abstention rescue card mints after from pre-closure evidence.
   Reproduced locally: closure first, then rescue mint = live
   pending card + overdue provisional entry. Nothing was retired
   and no tombstone persisted. FG's test pre-created the card
   before the closure — the reverse order.

## Fixes

- **Evidence-clock maintenance** (`inference.py`, before the
  dormant sweep): deterministic, forward-only. Latest owner/self
  evidence (processable captures + non-automated seeding units)
  whose tokens contain the ratified label's subject tokens
  (≥2 tokens, or one ≥6 chars) advances `last_evidence_at`,
  stamped `last_evidence_refreshed_from=evidence_maintenance`.
  Closure-governed mentions are not signs of life;
  weak-attribution captures never refresh. Dormant was-ratified
  with fresh evidence revives as ratified and its dormant-reask
  card retires (`evidence_returned`). Counts returned:
  `evidence_clock_refreshed`, `evidence_clock_revived`.
- **Closure tombstone** (`inbox.py`): every closure announcement
  persists a `closure_retired_obligation` UserConstraint
  (subject + verb + observed_at), whether or not a card exists.
  Checked at mint time — abstention rescue/coverage cards,
  source-obligation claims, FA local-protection suggested rows —
  and at entry time (provisional card entries + direct suggested
  entries, so neither unaccepted_due naming nor overflow
  counting sees it). Last event wins: evidence captured after
  the closure (new cycle) passes, reinstatement deactivates the
  tombstone even when nothing was tracked, neighbours untouched.

## Tests

`tests/test_megaloop_fi_aged_residuals.py` 7/7: aged p1 shape
(live refreshed d21–88 stays ratified clock ≥d88, silent routine
dormant on d10 clock, no Robotics reask), dormant revival +
reask retirement, closure mention not a sign of life,
closure-before-rescue mint (no card, re-minted card yields no
entry at d15 or d91), closure-before-source-claim mints nothing,
neighbour + new-cycle pass, reinstatement deactivates.
Neighbours: FG+AD+AJ+escalation+FA 45/45,
inference_engine+wiring+integration33+finalfix+AR 54/54.
Ruff on touched files: 2 pre-existing at base, none new.

Residuals, not claimed: p2 live anchor never structured (recall,
not decay); A4 Greta Lind person card; Chess withdrawn-on-silence
d90 mechanism untraced; token-containment maintenance can refresh
on a same-tokens mention that is not participation (closure
mentions excluded; participation judgment stays model/user).
Aged rerun is the proof.
