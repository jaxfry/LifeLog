# INTEGRATION-18 — DA suggested-promotion / attribution door (smoke c17 fix)

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `bd38632`
(integration-17, backend 1847/web 115). DA `e2c0a75` merged `--no-ff`
(merge `58bc63a`; DA was based directly on `bd38632`, no textual
conflicts, no web files). Cross-wall fix `e02af7f`; code tip
`e02af7f` plus this report commit. Inputs: impl/DA.md,
sim/RESULTS-smoke-c17.md (duplicates fixed 0/1, brief due
0.143/0.0, push S1 0/0, commitments stuck suggested 13/14 + 12/14).
DA.md copied into `megaloop/impl/` (the lane commit did not carry
it). No sim, no reviewers (per task) — manager freezes/re-smokes.

## What DA brings

Root cause was not CZ2's gates: stuck rows were quarantined
(corroboration auto-accept -> shared-source sweep demotion, no
Inbox resolution door, release never re-armed reminders), and
acceptance did not always promote the suggested twin. DA:
acceptance promotes non-held suggested -> planned + reminder on
claim/source/commitment paths; held never promotes without an
explicit attribution decision; one coalesced ask-charged
(structure class) `attribution_correction` Inbox card per
quarantined pile, grouped by guessed label, naming no held title;
accept releases + learns greeting alias + re-arms reminders,
reject keeps held, dismiss leaves held with no immediate re-ask;
corroboration sibling leads pruned, holds retract title-naming
leads/digests.

## Semantic conflict found and fixed

Cross-wall commit `e02af7f` (new
`server/tests/test_integration18_megaloop.py`, 5 tests; 1 red
pre-fix, 1 test-assertion correction):

- **DA x CV stale card overrode explicit correction.** The DA
  card payload is a snapshot of pile capture_ids. If one capture
  in the pile was explicitly corrected on the CV ratification
  surface after the card was minted (e.g. "this one really is
  Maya's", actor=other, source=explicit), accepting the stale DA
  card flipped it back to owner and released its held row —
  breaking CV correction-stickiness. Fix in the
  `attribution_correction` decide path (`inbox.py`): accept/reject
  now filter payload capture_ids to still-undecided captures
  (actor unknown, no subject partition, not explicit — the same
  predicate `ensure_attribution_review_cards` piles by), record
  `skipped_already_decided` in the payload, and decide only the
  remainder. Explicit-correction endpoints that call
  `batch_correct` directly keep their intentional override.

## Cross-walls pinned (all passing)

- **DA x BW ask caps.** Two piles on a cold account: largest pile
  (Maya, 2 captures) surfaces charged once; second pile (Robin)
  is `ask_deferred` with reason `structure_daily_cap` (cold
  structure <=1/day), pending-but-invisible in the Inbox list,
  ledger stays 1 card across ensure + inbox surfacing + re-ensure
  (no double charge), and deferral/silence releases nothing.
- **DA x CV ratification priority.** School > roster > attribution
  order unchanged with a DA card pending; ratifying roster+school
  releases/promotes no held work; DA accept afterwards releases
  the pile and its per-capture ratification attribution ask
  disappears (one decision, both doors).
- **DA x CZ1 identity.** Held row + plain paraphrase twin
  ("Chemistry titration lab report" / "Submit ..."): held twin
  suppresses plain pre-release; DA release promotes the held row,
  mints no duplicate (2 rows before and after), brief names the
  work once, exactly one pending reminder notice, no double
  provisional push entry.
- **Robin wall.** Bulk triage never sweeps attribution cards;
  owner-pile accept (alias learned, owner work briefed) leaves
  the Robin capture unknown/non-explicit, its row
  suggested+quarantined, unnamed in brief, no reminder, no
  provisional entry, and its card still pending for its own
  explicit decision.

## Verification (borrowed `loop-wt-c` venv; uv absent in VM)

- Targeted DA+CZ1+CZ2+BW+BX+CB+CM+CV + integration18:
  **59 passed** (25.75s).
- Full backend: **1858 passed, 29 skipped, 18 xfailed,
  2 warnings** (673s, rc=0) — green.
  1847 + DA 6 + cross-wall 5 = 1858.
- Web: untouched (zero web files in DA + cross-wall diffs;
  `git diff bd38632..HEAD -- web/` empty), not re-run; last web
  count stands at 21 files / 115 passed (integration-17).
- Ruff on all 9 touched Python files: clean.
- No exit drill / proving / PG chain re-run: no migration, no
  export/forget surface in the diff; integration-17 results stand
  (exit ok, proving 18/18, PG head 061).

## Residuals

- **No sim re-run** (per task/D6): brief-due/push-S1 recovery
  depends on the typical actor accepting the attribution card in
  Inbox triage, and on ask-load with the new card kind (cold
  structure cap <=1/day defers later piles to the next window,
  still pending). Smoke c17 numbers must not be quoted as
  recovered until a re-smoke on the frozen candidate.
- Ignorer arm: held piles stay held (silence never ratifies);
  ignorer protection remains the CZ2/AT hedged path for non-held
  suggested only.
- Corroboration-tracked rows are still demoted by an inferred
  sweep until the attribution decision; DA makes that decision
  askable and restorative, it does not make corroboration
  outrank quarantine.
- Integration-17 residuals stand (Swift/APNs uncompiled, CM timer
  liveness sim-owed, CQ live poller, CX bootstrap trust, CP
  18 BS xfails, cheap/live model unmeasured). Gate still 0/20;
  no sim or reviewer run here.
