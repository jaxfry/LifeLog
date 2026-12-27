# EX — duplicate obligation p2: cancellation sentence minted as planned twin

Local/synthetic only, nothing pushed. Base `c1531e4`
(integration-32). Gate **0/20 honest** — no sim rerun, no
reviewers, targeted tests only.

Board: EX kills c32 p2 duplicate obligation — surfacing the
closure card retires the pending claim_confirmation twin naming
the same cancellation, and accepting a closure-wrapped claim
unwraps to the tracked title and converges on the single
planned copy (no twin, no mint; closure card still decides
state); gate 0/20.

## Diagnosis (c32 typical p2 evidence)

Duplicate obligations 0/0 (c31) → 0/1, silent S2 duplicate +
cancelled_still_open. `commitments_final` carries both the
dated tracked row "Attend cancelled vendor webinar" (planned,
due 2027-01-15, corroboration-tracked) and a dateless planned
twin "cancelled and no longer required: Attend cancelled
vendor webinar." (`user_confirmed`, `memory_claim_id`, minted
2027-01-15). Two cards for one cancellation, same batch
2027-01-13: the deliberate closure card ("Cancelled? Stop
tracking…", claim A, payload cancellation → tracked row) and a
leftover claim_confirmation ("Confirm this task: cancelled and
no longer required: …", claim B). Actor accepted claim B's card
and rejected the closure card. EQ missed both doors: its
retirement is keyed by the *same* claim id (EO suppression),
and its accept-side unwrap only knew "Reminder: X is due DATE"
— the closure framing matched nothing and minted.

## Fix (deterministic convergence; model judgment untouched)

- `inbox._surface_closure_card`: on surfacing (or re-returning
  the pending) closure card, `_retire_closure_claim_twins`
  dismisses pending claim_confirmation cards whose closure
  candidate is exactly the tracked record (same subject
  partition; quarantined titles never named, reason-only
  payload) or the closure claim's own card —
  `superseded_by_closure_card`, digest-pruned. One decision,
  the deliberate door; retirement decides nothing.
- `reconciliation._project_accepted_claim`: a closure-shaped
  claim title (existing `closure_candidate` grammar) unwraps
  to the tracked title before identity matching, so accept
  links to the single existing planned copy. It neither
  cancels nor promotes that copy (state belongs to the
  closure card; canonical-linked closure claims likewise skip
  DA promotion), and with no twin mints nothing — cancelled
  untracked work is not a task. Numbered siblings still differ
  by identity; a live title merely containing "cancelled"
  ("Attend cancelled vendor webinar") is not closure-shaped.

Silence never ratifies; privacy walls unchanged (owner- and
partition-scoped retirement, no held title surfaced).

## Tests (targeted, borrowed venv serial, red first)

- New `test_megaloop_ex_dup_obligation.py` (3, all red before):
  closure card retires claim twin → one planned copy, one
  pending ask, closure accept leaves zero planned; wrapper
  accept converges on the single planned copy + claim linked,
  EP `plan_pushes` admits exactly that survivor (lead+main,
  tier-B floor); wrapper accept with no twin mints nothing.
- EX+EQ+EP **9 passed**; AD+AJ+loop-c2-ocr **34 passed**;
  EO+DA+reading_memory **27 passed**. `git diff --check` clean.

## Residuals / re-measure

- A claim_confirmation minted *after* the closure card (no
  lane does this today; reconciliation precedes the source
  lane) relies on the accept-side unwrap — redundant ask, no
  twin. Paraphrase closure candidates that only fuzzy-match
  the record are not retired (exact identity only); accept
  still cannot mint a duplicate for them when identity
  converges, but a non-converging paraphrase mints nothing
  rather than planned work.
- Accepting the wrapper card alone leaves the twin planned
  until the closure card is decided — deliberate: the
  confirm-task copy never framed a cancellation decision.
  Re-smoke expectation: typical duplicate obligations back to
  0/0; cancelled_still_open then depends only on the closure
  card's own decision, with no competing door.
