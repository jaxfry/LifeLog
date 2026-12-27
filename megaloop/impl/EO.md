# EO — duplicate inbox card minting: one subject, one ask

Local/synthetic only, nothing pushed. Base `47f2663`
(integration-29). Gate **0/20 honest** — no sim rerun, no
reviewers, targeted tests only (D7 diet).

Board: EO kills duplicate obligation cards — card identity is
the obligation subject (title identity + due) across capture,
capture-less ingest, rescue, uncertain-extraction and
acceptance surfaces; repeat assertions are accounted on the
owning card and corroborate it instead of minting a twin;
gate 0/20.

## Diagnosis (c29 seed7 evidence)

Duplicate-title inbox cards 12/13 shared, 9/8 cold_ignorer.
Nearly all are `source_obligation` twins for one dated
obligation (extra cards by cell: shared 12/11 source + 1
acceptance + 1 structure; cold 9/8 source):

- **Two captures, same title+due** (most pairs): each capture
  read minted its own claim, and card identity was the claim
  id, so each minted its own card. Corroboration (AR) then
  accepted both — commitment single, ask doubled (two cards,
  two ask-ledger members; member_rows 84/77 shared, 49/38
  cold against 42/38 and 26/19 cards).
- **Capture + capture-less ingest claim** (2–6 pairs/cell):
  the incremental lane restated the same obligation hours
  later and minted again.
- **Third restatement after tracking** (consent bundle x3 in
  3 cells): already-accepted subject re-carded, once landing
  pending/rejected beside the tracked obligation.
- **Dateless restatement** (invented quarterly report x2):
  exact title, no due either side, still two cards.
- **Acceptance surface twin**: `commitment_acceptance`
  re-minted for a subject whose source card was already
  decided (Book Noah dentist; Daycare drop-off dateless x2)
  — `ensure_suggested_commitment_cards` checked pending asks
  only, and dateless identity never matched.
- EC/ED fixed this shape for structures/ask lane; obligation
  cards were the residual surface keyed by asserting claim.

## Fix

- `inbox.py`: subject identity helpers
  (`obligation_card_facts` across source/acceptance/rescue
  cards, closure cards excluded; `same_obligation_subject` =
  CZ1 title identity + same due, exact title when dateless,
  dated-vs-dateless-owner still mints its dated card,
  different due = moved-deadline decision, numbered siblings
  distinct; `find_obligation_card_owner` pending-first then
  accepted, area + subject-partition walls;
  `account_duplicate_assertion` stamps
  `duplicate_assertions`/`suppressed_duplicate_count` on the
  owner, gate-logs `duplicate_subject_suppressed`, and links
  claim provenance to the owning card).
- `review_source_obligation_claim`: repeat assertion returns
  the owning card, accounted; when independent it
  corroborates that one card (`_maybe_corroboration_track`
  extra-assertion path, same independence/partition/sensitive/
  blocker/prior-rejection-veto guards; commitment stamped
  `corroborating_claim_ids`/`corroborating_capture_ids`,
  owner `resolved_by=corroboration`). Accepted/tracked never
  re-asks. Fresh evidence after a user rejection may re-ask
  once (AR contract kept), but the re-ask gets no twin and
  corroboration still cannot override the no.
- `abstention.py` (both rescue mint sites) and
  `obligation_extraction.py` (uncertain cards): same owner
  check before minting; rescue capture corroborates the
  owning card instead of minting a rescue twin.
- `ensure_suggested_commitment_cards`: pending **or accepted**
  owner card suppresses the acceptance twin, stamped on the
  suggested row (`duplicate_ask_suppressed`) + gate log.
- AR rescue tests updated to the one-card contract (second
  rescue/source returns the owning card, accepted).

Silence never ratifies: suppression mints nothing, decides
nothing; corroboration auto-track keeps every AR guard and
the automatic-policy requirement.

## Tests (targeted, D7, borrowed venv serial)

- New `test_megaloop_eo_dup_cards.py` (5, red first): second
  source corroborates one card + third capture-less
  restatement accounted, review-policy one pending ask,
  rejection re-asks once without twin/override, dateless
  twin suppressed while numbered/moved subjects mint,
  acceptance surface no twin after decided subject.
- EO + AR **17 passed**; EC/ED/EE/EA/DB/int29/int19
  **42 passed**; DA/BN/inbox-trust/context-inbox **35
  passed**; assignment-loop/c1/c2/AY **48 passed**.
  `git diff --check` clean; ruff not in borrowed venv.

## Residuals / re-measure

- `inferred_structure` same label+kind re-proposed under a
  new structure id after ratification (shared p2 Nurses
  Lounge routine x2) — upstream structure-row identity, not
  card minting; not fixed here.
- Closure `claim_confirmation` beside a still-pending track
  card (cold p2 lemon juice) — different decision, left as
  its own ask.
- Restatement of a tracked commitment with no card at all
  still mints a moved-deadline-shaped card; only card-owned
  subjects are suppressed.
- Re-smoke expectation: duplicate-title cards ~0, ask
  member_rows fall by roughly the twin count, corroboration
  still tracks two-source obligations with one card.
