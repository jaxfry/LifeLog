# GM — GF reclaim completions closed (every pile rests, every door)

Board: c37B claim_undo resting FAIL — reclaim attempts
16/19, completions 8/11 (gate 0), refusals 8/8, final held
2/2, final actioned 0, alias absent, doubling 0, restored
10/7 < corrected 29/21. Final shape was good; completions
inside cooldown were not. Gate 0/20, local/synthetic,
nothing pushed, no smoke run.

Base `81e350b` (integration-37), branch `mega/impl-gm`.

## Trace (c37B run evidence, claim_events + actor decisions)

- Every refusal (8/8) was the named Robin Ashford pile:
  GF resting worked exactly as designed there, in cooldown
  and after it (typed name refused post-cooldown too).
- Every completion (8/11) was the GD unprovenanced pile
  ("Held — no source info"), claimed with the generic
  consequence ack the step-up actor supplies daily
  ("these are mine and their deadlines will be tracked as
  mine", confirmation_kinds=[consequence_ack], no alias, no
  trust). Undoing it recorded `resting=[]`: GF rested only
  named labels and shared contexts, and integration-37
  pinned the unprovenanced pile as a distinct no-resting
  door ("nothing to scope trust to"). That pin is the hole;
  GM supersedes it. No undo-aware ack was ever supplied by
  the actor, and none was ever asked for on this pile.
- Churn amplifier: undo attempts 14, completions 5. A new
  capture joining a claimed pile resurrects its card
  pending and stripped `batch_result`, so the card-door
  undo of the live claim 409'd and the actor claimed the
  enlarged pile instead (corrected counts the same pile
  daily; restored only counts the undos that landed).

## Fix

- Pile identity is every identity the card groups by,
  whatever the hold reason: named label (any reason, not
  only textual_cue/pre_bx), shared context key,
  `__unprovenanced__`, legacy nameless `__shared__`. Undo
  of an owner claim rests all of them (ratchet 3/7/14/30d
  unchanged, username never rests, not-mine/later never
  gated). Ledger records `pile_keys`; pre-GM records derive
  identities from named persons, contexts and prior
  proposals, so an unprovenanced claim recorded before GM
  rests when undone after GM. Claim → undo → not-mine →
  claim-by-id still meets resting (ledger identity +
  actor_label), proposal popped or not.
- Resting hard-blocks in `batch_correct` before any
  mutation, for any owner claim whatever subject label it
  wears: in cooldown every ack refuses, including a perfect
  undo-aware one; after cooldown only an undo-aware ack the
  actor actually supplies completes. Type-the-name and the
  generic pre-undo ack are replays and fail on every pile
  kind. First-claim friction: named-other piles type the
  name whatever the hold reason (shared_source named was a
  one-tap door; ratification tap likewise); legacy nameless
  shared keeps its FJ one-tap first claim, resting after
  undo is its closure. No trust/alias scope widened:
  alias learn/expansion stays textual-cue only, unprovenanced
  claim still learns no channel trust.
- Every other door closed to resting re-claim:
  captures PATCH routes any update that would take a held
  capture out of quarantine through `batch_correct`
  (pre-GM unprovenanced/shared_source/legacy piles and any
  subject_id partition move flipped owner by direct setattr
  with no ack); owner-labels gates on resting before the
  matching-pile and no-pile alias-learn paths, with an
  optional supplied undo-aware ack for post-cooldown
  re-learn (label alone never completes it); propose
  refuses a resting capture (strong-signal flip and weak
  identity rewrite alike); sweep never auto-releases a
  resting pile (no actor ack there, in or after cooldown);
  `sync_capture_surfaces` uses the one quarantine predicate
  (owner/about-other with no subject partition no longer
  promotes held obligations).
- Card: resting state/friction/summary now render for
  unprovenanced and legacy piles too; unprovenanced claim
  consequence discloses resting before the first claim.
  Resurrected/pending cards preserve
  `undoable_decision_id`, and the inbox undo door accepts
  it on the pending card — undo lands the morning after a
  claim even when new captures joined the pile overnight.
  Scorer/actor/gates unchanged (actor still supplies only
  typed name / generic ack; reclaim completions gate stays
  0, definition not narrowed).

## Measured (fixture tests, synthetic, targeted ≤2min)

- New `test_megaloop_gm_reclaim_completions.py` (6 passed):
  c37B unprovenanced churn loop at product level (claim
  generic ack → new item joins, card resurrects one row →
  card-door undo lands → generic and perfect undo-aware
  re-claims refused in cooldown, held restored); post-
  cooldown generic refused / undo-aware completes, no
  trust, second undo ratchets 3d→7d, not-mine open,
  settled-by-id reclaim rests; every-door hard block
  (PATCH typed/undo-aware/subject-partition game, batch
  subject-label game, owner-labels matching and no-pile,
  propose, PATCH owner/about-other obligation promotion,
  not-mine-then-claim-by-id); owner-labels post-cooldown
  label-alone refused / undo-aware completes; named
  shared_source friction + resting; sweep never
  auto-releases a resting legacy pile.
- Fixture churn: integration-37 cross-wall pin flipped
  (unprovenanced undo rests, same generic ack refuses,
  breaker row still held); ratification named-other tap now
  supplies typed name.
- Neighbours, borrowed ev venv, serial,
  `-p no:cacheprovider`, each batch ≤2min: GM+GF+GD+int37
  23 passed; FJ+FO+FW 17 passed; CB/DH+EM+EV+DT 32 passed;
  anylife+ratification 23 passed.
- Ruff on touched files: only pre-existing findings on
  untouched lines (inbox.py:869/4752, shared_device.py:776).
- Known pre-existing red, verified at base `81e350b` in a
  clean worktree, not GM-caused and not fixed here:
  `test_megaloop_co_fake_defaults_backfill::
  test_shared_evidence_carries_across_backfill_pages`
  (GD sweep holds the cue-less page the CO pin expects
  released).
- Full suite not run; proof smoke not run (exclusive later).

## Smoke criteria (for the exclusive proof run)

Same pre-registered GF claim plan, definitions unchanged:
claim_undo undo ≥1, restored ≥ corrected, aliases removed
≥1, re-claim attempts after undo completions =0 and every
attempt resting-refused, final held ≥2, final actioned
leak 0, alias absent final, doubling 0. Expected shape
change vs c37B: first undo lands next morning on both
piles (undoable id preserved), both piles resting-refuse
daily thereafter, corrected stops recounting the same pile.
Any completed re-claim = FAIL, as before.

## Residuals

- Deliberate post-cooldown undo-aware re-claim still
  possible on every pile kind (friction + cooldown +
  audit, not authentication; R13-2 stands). The scorer
  counts that leak in full.
- Scorer reclaim metric is identity-blind (any claim
  completion after a successful undo counts, even a first
  claim of a never-undone pile). GM closes the c37B piles;
  if a future cell presents a third pile mid-window, the
  metric needs an identity-aware companion, not a quiet
  redefinition.
- Resting tombstones still not in account export (GF
  residual stands, now covering unprovenanced/legacy piles
  too; restored account returns to first-claim friction,
  never weaker).
- Sim numbers UNMEASURED until the exclusive smoke re-runs
  claim_undo; lane evidence above is fixture-measured.
