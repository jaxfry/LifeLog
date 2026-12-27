# DB — suggested-commitment surfacing (smoke c18)

Local/synthetic only, nothing pushed. Base `mega-impl-db` @f905f9b
(integration-18). Inputs: `megaloop/sim/RESULTS-smoke-c18.md` + c17
+ c18 evidence JSON, CZ1/CZ2/DA/BW/AT/BY/CM reports. No sim re-run
(D6 ≤30 min proof); manager re-smokes.

## Root cause (evidence correction to the lane premise)

The bulk pile is **not non-held**. Every suggested row in c18
evidence is quarantined (`attribution_pending`/`quarantined`):
13/13 p1, 11/11 p2. CZ2 direct-suggested brief/push and brief
admission correctly exclude held rows; that is why brief open
counts fall to 0 (day 5 p1 / day 8 p2), brief due stays
0.143/0.0 and push S1 0/0 despite CZ2+DA. Answers to the lane's
diagnostic list: brief admission status filter — no (suggested is
admitted, held is excluded); card coalesce hiding members — partly
(deferred cards are invisible, below); CZ2 gates — not the drop
(rows never reach them, held first); scheduler sweep not running —
contributing (no worker in harness; triggers were capture/sweep/
inbox only); actor accept path only cards shown — yes, and the
decisive card was never shown again:

1. **Attribution re-ask starved inside BW caps.** DA minted one
   card per cell (p1 rejected "Physics" pile day 1, p2 accepted
   shared pile day 2). New held captures kept arriving and
   `ensure_attribution_review_cards` minted/refreshed the next
   pile's card, but it is structure-class and cold caps
   (structure ≤2/7d ≤1/day, all ≤3/7d) were already spent by
   commitment digest cards + inferred-structure asks (ledger:
   5 cards both cells, structure 3). The re-ask sat
   `ask_deferred`, which Inbox presentation hides — brief
   `pending_inbox_count` rose to 11 while the actor saw nothing
   to decide. Inferred-structure asks, charged at inference time,
   kept winning freed slots ahead of the deferred re-ask.
2. **Ordinary non-held suggested had no acceptance surface.**
   Extraction rows with no card brief/push hedged via CZ2, but no
   `commitment_acceptance` card was ever minted for them (only
   school reconciliation minted that kind), bulk accept was
   source-obligation-only, and the compact wake brief stripped
   the provisional hedge (title/due/ref only).

## Fix

- `amendments.budget_denial_reason`: a pending `ask_deferred`
  attribution card **reserves the structure budget** — other
  structure-class asks (inferred structure, merge/split, scope)
  are denied `attribution_reserve` until it surfaces. Caps
  unchanged and charges measured (steady ≤3 commitment digest +
  ≤1 reserved structure = ≤4 cards/30d arithmetic intact); the
  attribution card itself is exempt from the reserve, not from
  caps. Decided/dismissed piles lift the reserve.
- `inbox.ensure_suggested_commitment_cards`: one
  `commitment_acceptance` card per ordinary suggested row,
  charged through the BW commitment digest (one coalesced card
  per window, members named in payload, expandable via
  `?digest_batch_id=`). Never minted for held/link-quarantined,
  conditional/negated/sensitive, unresolved-date, sealed-partition
  rows, CZ1 identity duplicates (earliest representative; planned
  twin owns, held twin suppresses), rows a pending provisional
  card already asks about, or already-decided acceptance cards.
- `inbox.bulk_accept_confident`: explicit-id bulk accept now
  covers `commitment_acceptance` digest members under the same
  surfacing walls (held/conditional/negated/sensitive/unresolved/
  deferred skip with reasons); default no-ids bulk stays
  source-obligation-only. Decide-accept routes through DA
  `promote_accepted_commitment` (planned + confirmed + deadline
  default + reminder).
- `escalation.sweep_inbox_escalations`: retries attribution
  re-ask + ensures suggested cards on the ladder's existing
  triggers (Inbox open, device schedule sync, push scheduler,
  card creation) — no worker dependence. `ensure_attribution_
  review_cards` takes injectable `now`.
- Brief hedge: full entries carry `provisional/unaccepted` for
  suggested; compact wake shape carries `provisional: true`
  (AT/BY semantics). Push digest/lead, quiet/night clamps, CZ2
  gates untouched; silence never ratifies (cards/digest leave
  status `suggested`).

## Tests

New `server/tests/test_megaloop_db_suggested_surfacing.py` (3,
red first: missing acceptance surface/hedge, attribution re-ask
deferred in smoke shape): ordinary suggested briefs hedged
(compact), digest-pushes hedged, stays suggested, gets 2 cards
coalesced into 1 ledger charge, re-ensure idempotent, explicit
bulk accept promotes both; gates — held/conditional/negated/
sensitive get no card and never push-name, CZ1 twin names once,
pending source-card twin not re-asked; c18 shape — cold caps
spent (1 structure + 2 commitment), new held pile's card defers
invisible and unnamed, window rolls, inferred-structure denied
`attribution_reserve`, re-ask surfaces inside caps (4 cards
total), accept releases that pile only, rejected pile stays held.

After fix: DB 3 passed. Neighbours (experiment venv):
CZ1+CZ2+DA+BW+AT+BY+CM 48 passed; inbox_trust+brief_quality+
brief_completeness+escalation_guard+amendments+BX+CB 65 passed.
Ruff clean on touched files. Full suite not run.

## Residuals / not claimed

- No sim re-run: brief due / push S1 recovery depends on the
  typical actor accepting the (now visible) attribution re-ask
  and/or expanding the suggested digest. Manager re-smoke must
  confirm actor behaviour + ask-load; watch structure-ask delay
  while an attribution re-ask is deferred (by design it outranks
  inferred structure; an ignorer's deferred card holds the
  reserve until decided — caps still hold, held stays unnamed).
- A second attribution pile in the same steady window can still
  defer on the all-asks cap (reserve prioritizes, never exempts);
  it surfaces when the window rolls and a sweep trigger runs.
- Weak-reading (<0.70) ordinary suggested rows get an acceptance
  card (the user decides) but still never brief/push-name
  provisionally (CZ2 guard unchanged); unknown-confidence rows
  digest hedged but do not lead (AT gate unchanged).
