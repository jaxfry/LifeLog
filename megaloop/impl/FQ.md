# FQ — aged cancelled provisional (c34, identical to c33 despite FI/FM)

Base 5ee7382 (integration-34), worktree mega-impl-fq, branch
mega/impl-fq. Local/synthetic/no-push. Gate 0/20. No sim rerun.

Board: FQ fixes aged c34's cancelled provisional — closure
retirement/suppression no longer depends on a model closure claim
reaching review; explicit closure language in verbatim capture
evidence retires the provisional card/suggested row and suppresses
mint, unaccepted_due entry naming, and entry-derived overflow
counting, partition-walled, last-event-wins; gate 0/20. NOTE p1
"+1 more overdue" overflow.overdue is likely NOT the cancelled
item (see below) and may persist on rerun.

## Trace: why FI/FM never fired on the aged shape

Aged driver: obligation clip d5 ("Please submit the harborview
grant report by 2027-01-16. This is due …"), cancellation clip d8
("Cancelled: harborview grant report" / "The harborview grant
report is cancelled and no longer required. Do not submit it."),
both fed before the d11 drain/inference/model tick; triage leaves
the "Track this obligation? Please submit … This" rescue card
pending; brief day15 names it unaccepted_due both personas.

- FI tombstone is recorded only inside
  `review_source_obligation_claim`, i.e. only if a model proposal
  for the cancellation span exists AND its statement/quote is
  governed by the narrow `closure_candidate` patterns. FI's test
  hand-fed exactly that claim. The aged path guarantees neither
  (extraction/proposals may skip the span; a paraphrase like
  "Ruth cancelled the report" matches no pattern). No claim → no
  tombstone → mint drop, entry filter, and suggested suppression
  all key on an empty set. Reproduced locally with zero model
  claims: card minted d5, cancellation processed d8, card still
  pending, entry named at day15.
- FM scrub only drops entries already marked closed
  (status/title-prefix/closure_announced); the provisional entry
  title is the live obligation line, so nothing scrubbed it.
- Subject matching was never the problem: entry tokens
  {submit,harborview,grant,report} vs candidate
  {harborview,grant,report} matches 3/4.

## Overflow attribution correction (p1 d31–91)

`overflow: {overdue: 1}` is the open-commitment admission bucket,
not `overflow.unaccepted_due`. At day15 it coexists with the named
unaccepted_due entry; p2 (no commitments) never shows it; p1's
only commitment is the triage-accepted "Bring your notes to the
Saturday robotics build session" card, ancient-overdue under
compact admission (ancient_cap=0) from day15 on. The cancelled
card is gone from pending by d30 both personas and unaccepted_due
is empty d31+ both, so cancelled overflow counting is not proven
by this evidence — the +1 is most consistent with the accepted
robotics-notes commitment. FQ suppresses entry-derived
unaccepted overflow regardless; an aged rerun may still show
p1 +1 overdue from robotics-notes, which needs its own
attribution (brief evidence should name overflow sources) rather
than another closure fix.

## Fix (deterministic enforcement, no model judgment)

- `inbox.capture_closure_announcements`: explicit closure /
  reinstatement language per line of capture intent+text via the
  existing narrow patterns; quarantined unknown actor/subject and
  non-processable (private/excluded) captures announce nothing;
  partition-tagged (subject_id/kind), observed = captured_at.
- `closure_tombstones` now merges persisted FI tombstones with
  verbatim capture announcements (vocab-prefiltered scan), so
  every existing check inherits it: abstention/coverage mint
  drop, source-obligation mint, local protection, provisional
  entry filter (naming + overflow counting derive from entries),
  suggested-row entries, brief open-list suppression, top-ask.
  Reinstatement announcements supersede earlier closures
  (persisted or verbatim); evidence captured after the closure
  (new cycle) still passes; neighbours untouched.
- Partition walls: verbatim announcements only retire/suppress
  their own subject partition; unknown caller partition matches
  self announcements only. Legacy persisted tombstones unchanged.
- Retirement: `retire_closure_announcements_from_capture` runs
  when a capture is processed (abstention, coverage, and a
  scope pre-pass before any rescue mints, so same-scope order
  cannot mint cancelled work) — provisional card dismissed with
  closure_retired stamp, suggested row cancelled, tombstone
  persisted. Tracked planned work untouched; its closure still
  waits for the owner's closure-card verdict.

## Tests

`tests/test_megaloop_fq_aged_cancelled_provisional.py` 5/5:
aged shape with no model claim (card retired+stamped, no entry
day15/31/91), entry+overflow defence when cancellation capture
never processed (provisional entry empty, suggested twin
suppressed), closure-before-mint blocks rescue,
neighbour/new-cycle/reinstatement pass, other-partition +
unknown-actor do not suppress.
Neighbours: FI+FM+AD+integration33+34 40/40;
FG+escalation+AJ+brief_quality+wake+AR+BY 59/59.
Ruff touched files: 1 pre-existing at base, none new.

Residuals, not claimed: aged rerun is the proof (model lanes may
still mint a differently-shaped card); p1 overflow.overdue
attribution above; verbatim scan is vocab-prefiltered but
unindexed text search at large capture scale; a capture quoting
closure language for work in the same partition retires the
provisional ask (tracked work still verdict-gated).
