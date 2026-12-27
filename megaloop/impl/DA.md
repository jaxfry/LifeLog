# DA — suggested-promotion / brief-push recovery (smoke c17)

Local/synthetic only, nothing pushed. Base `mega-impl-da` @bd38632
(integration-17). Inputs: `megaloop/sim/RESULTS-smoke-c17.md`,
RESULTS-c8, CZ1/CZ2 reports + smoke evidence
`runs/smoke-candidate-2026-12-26-bd38632-typical/`. No sim re-run
(D6 ≤30 min proof); manager re-smokes.

## Root cause (evidence, not the CZ2 hypothesis)

CZ2's direct suggested path was not failing its gates — in harness
conditions it never sees the rows. Every stuck commitment in both
smoke cells (13/14 p1, 12/14 p2) is **quarantined**
(`attribution_pending`/`quarantined`), and CZ2/brief/push correctly
exclude held rows. Two stacked mechanisms:

1. **Corroboration → sweep demotion, no resolution door.**
   Two-source obligations auto-accept via corroboration into
   `planned` (`user_confirmed=False`, `corroboration_tracked=True`;
   actor never tapped them — inbox "all accepted" is mostly
   corroboration, actor decisions show only lemon/missed/structure
   accepts). The BX/CB shared-source sweep later quarantines their
   captures (mail/calendar naming ≥2 actors, or greeting the owner
   by a real name the system doesn't know) and demotes them
   planned→suggested, cancelling pushes, because only explicit
   user confirmation outranks the inferred sweep. Single-card
   user-accepted rows survive (`user_confirmed=True`) — exactly
   the planned/suggested split in evidence. The only release was
   batched attribution correction on the ratification surface:
   **no Inbox card ever asked the question**, so the pile and the
   owner's real-name alias never resolved, later captures kept
   quarantining at creation (dateless held rows, conf 0.55,
   `shared-device:` mapping), and brief open counts fell to 0.
   Release also never re-armed the cancelled reminder.
2. **Acceptance didn't always promote the suggested twin.**
   `claim_confirmation` match/canonical paths left status
   `suggested` (only a missing due_at was filled);
   `commitment_acceptance` accept set `planned` + `user_confirmed`
   even on held rows (flags remained, brief/push still excluded);
   `confirm_source_obligation` stamped `user_confirmed` on held
   twins. A corroboration sibling's provisional lead also survived
   resolution and the later hold, naming the quarantined title.

## Fix (semantics: acceptance = ratification; held never promotes
## without an explicit attribution decision; silence never ratifies)

- `commitments.promote_accepted_commitment`: non-held suggested →
  planned + `user_confirmed` + deadline default + due reminder;
  held/completed/cancelled never promote. Wired into
  `confirm_source_obligation` (canonical + confident twin;
  held moved-deadline/restatement no longer stamps confirmed),
  reconciliation claim projection (canonical + identity match),
  and `commitment_acceptance` accept (held stays suggested+held,
  not stamped confirmed). No duplicate mint (CZ1 identity paths
  unchanged).
- `shared_device.ensure_attribution_review_cards`: one coalesced,
  ask-charged (structure class, BW caps intact, largest pile
  first) Inbox card per quarantined pile, grouped by guessed
  label so accepting the cue-less/shared pile never releases a
  separately-named person's pile. Card names no held obligation
  title — only guessed addressee + count. Minted/refreshed on
  capture quarantine, anylife propose, and every shared-source
  sweep (same transaction). Decided/dismissed piles are not
  re-asked until new captures join. `review_item_quarantined`
  exempts this kind (it IS the attribution decision).
- Decide path: accept = `batch_correct(owner)` (alias learned,
  held suggested → planned, flags cleared); reject =
  `batch_correct(other)` (kept held, never named); dismiss =
  leaves held, no immediate re-ask.
- Release re-arms push: `batch_correct` and
  `sync_capture_surfaces` restore call `ensure_due_reminder` for
  released rows; `attribution_confirmed` counts as owner
  responsibility for catch-up.
- Lead leak closed: corroboration prunes sibling provisional
  leads at resolution; `hold_commitment` retracts pending
  lead/digest entries naming the held title.
- Unaccepted non-held suggested: CZ2 hedged brief/digest path
  unchanged and regression-pinned (ignorer: hedged naming, digest
  push, status stays suggested).

## Tests

New `server/tests/test_megaloop_da_suggested_promotion.py` (6;
red first: missing attribution door import + promotion gaps by
code/evidence trace): claim-confirmation accept promotes twin
(planned, brief names, reminder pending, one row); held
commitment-acceptance never promotes/names/pushes; attribution
card releases greeting pile + learns alias + brief/push, one
ledger charge on re-ensure, no held title on card; dismiss keeps
held + no re-ask; harness shape end-to-end (corroboration →
planned+push → sweep hold → brief/push excluded → two separate
pile cards → accept shared pile restores planned/brief/push,
Robin pile untouched); ignorer hedged brief/digest, not ratified.

After fix: DA 6 passed. Neighbours (experiment venv):
CZ1+CZ2+BW+AT+CM 36 passed; BX+CB+AR 24 passed;
integration14+15+inbox_trust+brief_quality+brief_completeness 48
passed; captures+context/inbox+AZ+anylife_surface 25 passed.
Ruff clean on touched files. Full suite not run.

## Residuals / not claimed

- No sim re-run: brief due / push S1 recovery depends on the
  typical actor accepting the attribution card in Inbox triage
  (structure cap: ≤1/day cold, largest pile first; later piles
  defer to next window, still pending). Manager re-smoke must
  confirm actor behaviour + ask-load with the new card kind.
- Ignorer arm: held piles stay held (silence never ratifies);
  ignorer protection remains the CZ2/AT hedged path for non-held
  suggested only. If ignorer brief/push must recover for held
  work too, that is a product call against quarantine, not this
  lane.
- Corroboration-tracked rows are still demoted by an inferred
  sweep until the attribution decision; the fix makes that
  decision askable and restorative, it does not make
  corroboration outrank quarantine (named-other leak stays shut).
