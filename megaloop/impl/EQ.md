# EQ — duplicate commitments: leftover claim card mints wrapper twin

Local/synthetic only, nothing pushed. Base `7f2d517`
(integration-30). Gate **0/20 honest** — no sim rerun, no
reviewers, targeted tests only (D7 diet).

Board: EQ kills c30 duplicate commitments — EO suppression now
retires the same claim's leftover claim_confirmation card, and
accepting a "Reminder: X is due DATE" claim unwraps to X+DATE so
identity converges on the dated twin (numbered siblings still
mint distinct); gate 0/20.

## Diagnosis (c30 typical vs c29, evidence in shared sim runs)

c30 `7f2d517` typical: duplicate obligations **7/7**, silent
S2 **8/8** (7 duplicate + 1 cancelled-still-open each persona);
c29 `47f2663`: duplicates **0/0**, S2 0/1. Duplicate inbox
cards fell 14/9 → 3/1 (EO worked) but commitments rose
14/16 → 19/19. Every duplicate pair is the same shape: one
dated clean row (`confirmed_source`, corroboration-tracked)
plus one dateless wrapper row (`Reminder: X is due DATE`,
`user_confirmed`, `memory_claim_id`) minted minutes-to-days
later. EK completion is innocent — titles were already
numbered; EO corroboration minted only the dated row.

Mechanism, exact: a repeat assertion's claim is reconciled
first and, below auto-accept confidence, mints a
`claim_confirmation` card ("Confirm this task: Reminder: X is
due DATE", payload `obligation_title` clean, due null). The
source lane then runs `review_source_obligation_claim` with
the clean proposed-action title+due. Pre-EO it upserted its
`source_obligation` card on the same (memory_claim, claim_id)
row, converting the claim card in place — c29 has zero
claim_confirmation cards and twin source cards sharing one
commitment_id. EO instead accounts the assertion on the
owning card (`duplicate_assertions`, corroboration tracks the
dated commitment) and returns without upserting, so the
claim_confirmation survives beside the owner — c30 has 8/7
accepted claim_confirmation cards, c29 none. The typical
actor accepts it; `_project_accepted_claim` identity compares
wrapper title + no due against the dated clean twin, misses,
and mints the second commitment.

## Fix

- `inbox.account_duplicate_assertion`: when a claim assertion
  is accounted on its owning card, retire that exact claim's
  pending `claim_confirmation` (dismissed
  `superseded_by_source_card`, digest-pruned) — same assertion,
  worse door. Keyed by claim id only, so closure cards
  asserting a different claim about the subject stay their own
  ask (EO residual preserved). Covers every EO suppression
  caller that passes a claim (source lane); rescue/uncertain
  callers pass captures and already dismiss their own item.
- `reconciliation._project_accepted_claim` (accept-side
  defense for any wrapper card that still reaches a user):
  a claim title exactly `Reminder: X is due YYYY-MM-DD`
  unwraps to title X and, absent a claim due, that date before
  identity matching/minting. Converges on the dated twin,
  links the claim to it, and a numbered sibling (invoice 2
  beside invoice 1, same due) still mints distinct — clean
  and dated, never wrapper/dateless.

Silence never ratifies: retirement decides nothing for the
user (the owning ask remains), unwrap only reads identity the
claim itself states.

## Tests (targeted, D7, borrowed venv serial)

- New `test_megaloop_eq_dup_commitments.py` (3, red first):
  EO suppression retires same-claim claim_confirmation beside
  corroboration-tracked owner (one commitment, zero pending);
  wrapper accept converges on dated twin + claim linked;
  wrapper numbered sibling mints distinct clean/dated.
- EQ+EO+DA+integration30 **17 passed**; EK+EL+AR+EM **29
  passed**; reading_memory **16 passed**.
  `git diff --check` clean; ruff not in borrowed venv.

## Residuals / re-measure

- A claim_confirmation minted *after* EO suppression (no lane
  does this today; reconciliation runs before the source lane
  in reading/incremental, and a dismissed row is never revived
  by `_review_confirmation`) would rely on the accept-side
  unwrap — no twin, but a redundant ask. Re-smoke expectation:
  typical duplicate obligations back to 0/0, silent S2 back to
  cancelled-only, claim_confirmation cards ~0 beside tracked
  subjects, commitments_final back toward c29 counts with
  corroboration tracking preserved.
