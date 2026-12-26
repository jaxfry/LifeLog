# AB — ask-budget reserve + ignorer provisional value (cycle 6)

Input: `megaloop/sim/RESULTS-c2.md` findings #1/#2 (and #7's warning).
Local/synthetic only, no push.

## Problem, as measured

- Structure asks surfaced in 30d: student 0, nurse 0, freelancer 4,
  parent 2, retiree 5, vs 22–51 commitment asks. Caps `all_7d=3`
  (cold) / 4 (forming) were first-come-first-served, and exempt
  due/user-captured commitment batches (~9/week) counted in the shared
  window and in raw outstanding depth, so structure ratification was
  budget-denied essentially always under commitment load.
- Ignorer (never triages): obligation recall 0.0, brief due recall
  0/0.22/0.17, zero pushes, inbox pending 41/35/27. Value was fully
  gated on ratification; "loud" meant present in an inbox never opened.
  Existing escalation named only `source_obligation` items due ≤48h,
  framed as "accept it in your Inbox or no reminder will fire".

## Fix 1 — reserve structure slots, batch commitment charges fairly

`server/app/services/amendments.py` (`budget_denial_reason`, caps):

- New caps `structure_reserve_7d/30d`: cold 1, forming 2, steady 1.
  The shared all-window cap is now a partition, not a race:
  commitment batches contribute at most the non-reserved share
  (`all_cap − reserve`) to a structure ask's window check, however
  many exempt batches arrived. A structure ask still counts against
  the same total, so the reserve is not a blank cheque (cold: exactly
  1 reserved slot/week under flood; forming: 2).
- Budgeted non-structure asks are denied (`structure_reserve`) when
  they would consume a still-unused reserved slot.
- Fair batching in outstanding depth: a batch is one outstanding ask
  however many cards it carries (previously raw row count, so one
  10-card board filled depth=3 alone), and non-structure asks may
  not take the last outstanding slot while no structure ask is
  outstanding. An ignorer's unanswered commitment cards therefore
  cannot block structure depth forever.
- Exempt due/user-captured commitment cards still surface and remind
  (unchanged carve-out); they just no longer displace structure.

## Fix 2 — ignorer gets hedged provisional value, silence ≠ consent

`server/app/services/escalation.py`, `mcp_server.py`,
`brief_quality.py`, `scripts/solace_wake.py`,
`school_reconciliation.py`:

- Provisional kinds widened from `source_obligation` only to
  `source_obligation`, `claim_confirmation` (commitment claims only —
  "Confirm this task:"), and `commitment_acceptance` (still-suggested
  discovered work; due read from the suggested record / stamped on
  the payload at creation). These surface in brief
  (`unaccepted_due` entries now carry `provisional: true` + `hedge`,
  plus `provisional_obligation_count`; compact entries keep the flag)
  and in the existing one-per-day capped digest reminder, which the
  worker sweep (`sweep_all_inbox_escalations`) now also runs for the
  widened kinds — no Inbox open required.
- Wording is hedged everywhere: "Possible deadline (not confirmed):
  X due …" in brief highlights, digest title/body, and wake script,
  replacing "accept it in your Inbox or no reminder will fire" /
  "need you in your Inbox".
- Safety gates (`_provisionally_safe`): confidence ≥0.70 (min of item
  and preview), no sensitive-category title (deterministic screen),
  no cancellation / moved-deadline / conflicting-claims payload, no
  pending-conflict / date-conflict / ambiguous-match /
  possible-duplicate flags, no conflict/unknown date status.
  `note_actions` bundles excluded (no single title/due to hedge).
- Silence ≠ consent, identity especially: `inferred_structure`,
  `entity_merge`, `claim_conflict`, `commitment_revision/update`
  are never provisional. Surfacing creates no commitment, arms no
  tracked reminder, records no verdict; items stay pending and a
  suggested commitment stays suggested (asserted in tests). This
  also keeps RESULTS-c2 #7's hostile-ratifier surface unchanged:
  provisional naming is not ratification and accepts nothing.

## Fix 3 — inbox pending is not loud

- `pending_inbox_count` stays exact in brief/summary (honesty), but
  is no longer a brief highlight/headline. Wake keeps only the
  neutral trailing count (RT-08 shared-device privacy). What is
  loud is a named provisional deadline + its digest; a pending pile
  no longer masquerades as coverage for a deadline.

## Tests

New `server/tests/test_megaloop_ab_ask_ignorer.py` (6 tests):
commitment flood (9 batches) cannot starve the cold reserved slot
and reserve is exactly a partition; forming reserve = 2; 10-card
batch = 1 outstanding; budgeted commitments cannot take the last
outstanding slot; provisional safety excludes identity/merge/
conflict/sensitive/low-confidence/cancellation; end-to-end ignorer
brief (full+compact) + wake + digest names all three provisional
kinds hedged, pending count exact but not highlighted, nothing
ratified/materialized.

Updated: `test_today_completeness.py`, `test_ratification.py`
(pending-highlight expectations → count metadata + hedged line).

Run (experiment venv python; `uv` not on PATH in this VM):
`test_megaloop_ab_ask_ignorer + test_escalation_guard +
test_amendments + test_brief_quality + test_brief_completeness +
test_ratification` = 69 passed; `test_today_completeness +
test_inbox_trust + test_antihardcode_round2 +
test_inference_wiring` = 42 passed. Ruff clean on touched files.
Full suite not run.

## Residuals / not claimed

- Sim re-run not done; expect structure asks >0 under commitment
  load and ignorer brief/push >0 for safe obligations, but scorer
  "loud = in inbox" and brief-due-recall definitions are harness-side
  (RESULTS-c2 seams) and may not credit `unaccepted_due`/digest.
- Confidence ≥0.70 gate may exclude some real low-confidence email
  obligations from provisional surfacing; they remain pending-counted
  only. Deliberate safety/value tradeoff, revisit with sim data.
- Outstanding reserve caps budgeted commitment depth at 2 while no
  structure ask is outstanding (steady phase included).
