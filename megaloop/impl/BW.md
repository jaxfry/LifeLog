# BW — ask-load decay: budgeted/coalesced escalation cards (c6 headline 1)

Local/synthetic, nothing pushed. Input: `megaloop/sim/RESULTS-c6-rigor.md`
headline 1 — steady aged churn: structure 1/mo (cap ✓) but 30 total
ledger asks in month 1 (29 commitment) vs caps ≤4/30d total, ≤3/30d
commitment. The exempt due-escalation path (and its sibling, the
user-captured exemption — in the c6 evidence 35/42 commitment rows were
size-1 capture batches) charged the ledger but bypassed every cap, so
total ask load never decayed forming→steady; only structure did.

## Fix

Both blanket exemptions retired (`server/app/services/amendments.py`):

- **Commitment asks are budgeted and coalesced into one digest card
  per window** (`charge_commitment_digest_ask`, used by review items
  and both open-loop ask surfaces — brief + ratification queue had the
  same due-exempt leak). Items arriving while a digest is open join
  that standing card at no extra charge, named in its payload; opening
  a new digest spends budget (commitment + all-asks caps, structure
  reserve and outstanding-depth partition unchanged) and can be
  denied, deferring the item invisibly (`ask_deferred`) until a later
  digest can open. Due-soon-ness and user-capture no longer exempt.
- **Decay forming→steady is the digest window**: cold 2d, forming 3d,
  steady 10d (`DIGEST_WINDOW_DAYS`), on top of existing caps
  (commitment 2/7d forming → 3/30d steady). Steady arithmetic:
  ≤3 digest cards + 1 reserved structure card = ≤4 cards/30d.
- **S1 exempt only named**: the sole cap exemption is a named tier-A
  escalation — BQ cached stakes tier A stamped on the payload,
  consequential *as proposed* (escalation-flipped consequential does
  not count, same wall as AT), confidence ≥0.70, real title, due
  ≤72h. `consequential` alone is not S1: every source obligation in
  the c6 sim carried it. Unknown tier is not proven S1 and goes to
  the digest. Exempt S1 cards still charge individually and displace
  later non-urgent asks in the rolling windows.
- **Honest accounting (ask load = cards user sees)**: `GET /inbox`
  presents a digest batch as ONE card (representative named, payload
  `digest_card` with member_count/ids/titles), not N cards sharing
  one charge. Members expand only on explicit request
  (`?digest_batch_id=`, or a capture-scoped view), already charged.
  `ask_load_summary` counts distinct charges, never member rows;
  `GET /inference/ask-ledger` now reports `ask_load_30d`
  {cards, by_class, member_rows}.

## S1 protection (AT ladder) intact

The ladder reads pending items regardless of ask deferral, so a
budget-deferred due item is still named provisionally (lead due-3d →
digest push → brief). Pinned by test: budget exhausted, card deferred
`commitment_monthly_cap`, `pending_escalations` still names it as a
consequential provisional (lead-eligible). Nothing ratifies; silence
≠ consent unchanged. Bulk accept/triage still operates on digest
members in one action (verified in inbox-trust suite); deferred items
still skip bulk with `ask_budget_deferred`.

## Tests

New `server/tests/test_megaloop_bw_ask_decay.py` (5):
- sim-shaped steady: aged 270d, 30 commitment arrivals over 30d →
  0 deferred, 3 digest cards (30 member rows), + structure ask = 4
  cards/30d total.
- decay: same daily arrival 14d → forming 4 cards (2/7d cap binds)
  vs steady 2.
- only named tier-A S1 exempt: budget full → unknown-tier due-tomorrow
  denied, escalation-flipped tier-A denied, named tier-A surfaces
  charged individually (4 cards total).
- deferred due item still named by AT ladder (above).
- inbox presents 1 digest card for 5 members, expansion returns 5,
  ledger `ask_load_30d` = 1 card / 5 member rows.

Updated to BW semantics: `test_ledger_completeness_o` (digest
coalescing, no due/user-captured exemption), `test_inbox_trust` (2),
`test_c1/c2_adversarial` pending-obligation helpers expand digest
cards. Run (experiment venv): BW+O 11, AB+AT+context+inbox-trust 31
(2 initially failing, fixed), inbox-trust 11, email/reminder 15,
c1/c2/return 25+3-fixed-then-green (8-test rerun), open-loops+BR 30,
sim-regressions+sync-scale 21. Ruff clean on touched files. Full
suite not run.

## Residuals / not claimed

- **No sim re-run.** ≤4/30d is proven in the sim-shaped synthetic
  test, not measured in harness2. Next sim cycle must confirm, and
  the sim actor must learn the digest card: it currently decides
  inbox rows one by one, so it will tap through digest members
  (admin minutes) or miss members behind the representative unless
  it uses bulk-triage / `digest_batch_id` expansion — the intended
  one-action path. Ledger cards will read ≤4 either way; obligation
  recall is the number to watch.
- **Tier-A stamping upstream is incomplete**: BQ caches tiers on
  commitments; review-item payloads are not yet stamped from it, so
  in production today most S1 cards will ride the digest (still
  named, still AT-protected) rather than the exemption. Stamping
  `payload.stakes.tier` at card creation is the follow-up that makes
  the exemption live; until then it is a safe, tested gate, not a
  measured S1-card rate.
- **Ignorer steady state**: undecided digest members hold outstanding
  depth; after 2 open digests the third opening is denied
  (`ask_outstanding_cap`, structure slot reserved) and new commitment
  cards defer — cards stay ≤4, AT/brief naming carries due items.
  Whether deferred low-stakes items should expire vs accumulate is
  unchanged from before.
- Standing digest card updates within its window are re-views of one
  card, not new asks (same convention as re-opening the Inbox);
  member-level tapping after expansion is work inside one card.
  If reviewers count update-notifications as asks, the digest must
  not push on join — it currently does not.
- Digest grouping is owner-Inbox presentation only; brief pending
  counts still count members (honesty count, not ask load), and
  subject-partition/grant surfaces are unchanged.
