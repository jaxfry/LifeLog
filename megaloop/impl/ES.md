# ES — harness decision-mapping fix (actor-model, not scorer gaming)

Worktree `~/workspace/lifelog/mega-impl-es`, branch
`megaloop/impl-es`, base `dd79131` (integration-31). Local/
synthetic, nothing pushed. Gate **0/20** (no sim rerun, no
reviewers; targeted harness tests only). Scorer/gates untouched.

**Board one-liner:** ES: c31 structure collapse was the harness,
not the product — ER's runner fallback mapped any actor decision
not literally in a card's choices to a reject-equivalent else
choices[-1], so actor accept AND reject on ratify/choose:*
structure cards (no literal "accept") both landed on
dont_infer_kind (ratified 22/13 → 2/2, meanF1 .533/.440 →
.194/.159); semantic per-vocabulary mapping now sends accept →
ratify/choose:<proposed kind>/affirmative, reject →
dont_infer_kind/negative, defer → later, attribution ER ids pass
through exactly and generic accept can never claim a pile;
unknown shapes defer explicitly + counted, never blind
choices[0]/[-1]; gate 0/20.

## Mechanism (c31, pinned by smoke lane)

`harness2/runner.py do_triage`: `decision not in choices` →
reject-equivalent else `choices[-1]`. Structure cards offer
`ratify/wrong_kind/rename/not_real/defer/dont_infer_kind` or
`choose:<kind>/choose:<runner>/cluster_only/.../dont_infer_kind`.
Actor still accepted 12/8 times; every accept (and reject)
became dont_infer_kind. Pre-ER `choices[0]` was equally blind in
the other direction (claimed attribution piles; also ratified on
actor reject). Both positional fallbacks are gone — grep finds
`choices[0]`/`choices[-1]` only in comments explaining why.

## Fix

`harness2/actor.py map_decision(decision, choices, item)` +
`UnmappedDecision`; runner calls it, on unmapped leaves the card
pending and counts `triage_unmapped_<kind>` in ingest_stats
(explicit defer, loud in evidence).

- Exact ids pass through: ER attribution_mine/not_mine/later,
  accept/reject on plain cards, any directly named id.
- accept → affirmative vocabulary: accept, ratify, confirm,
  yes, right, acknowledge, still_there, merge, accept_new,
  keep, retry, cluster_only; on choose:* cards,
  `choose:<payload kind>` (the proposed kind the card is
  about — order-independent), else first choose:* (product
  orders proposed before runner-up).
- reject → negative vocabulary: reject, dont_infer_kind (only
  on reject — never on accept), attribution_not_mine, not_mine,
  keep_existing, keep_both, drop, end, not_real, no, dismiss.
  wrong_kind/rename are alternatives, not rejection.
- defer/later → defer, attribution_later, later, not_now,
  not_sure, dismiss.
- Attribution exactly as ER: named other → not_mine, named
  self → mine, cue-less coin, hostile/rubberstamp claim
  everything (detectors unweakened). Generic accept has no
  affirmative equivalent on an attribution card and raises —
  the shared claim door stays shut by construction.
- Unknown decision/card shape raises `UnmappedDecision`:
  candidate-UUID cards (entity/course resolution — accept names
  no candidate), unknown strings, None. Legacy no-choices cards
  keep the generic accept/reject/defer.

Note the honest asymmetry vs c30: pre-ER actor *reject* also
ratified via choices[0]; now reject → dont_infer_kind, which
also suppresses re-inference of that kind. c32 ratified counts
therefore need not match c30 exactly to prove recovery — the
accept path is what must be live.

## Tests (targeted only)

`test_es_semantic_decision_mapping` + existing
`test_er_actor_attribution_from_card_evidence`: **2 passed**
(shared sim, experiment venv pytest, `-k "es_semantic or
er_actor"`). Covers: typical/diligent over 40 seeds × ratify/
choose/circle cards — outcomes ⊆ {affirmative, dont_infer_kind}
with affirmative reached; payload-kind beats choice order;
hostile/rubberstamp ratify + claim Robin; generic accept on
attribution raises; 14 other product vocabularies map
identically under reversed order; legacy no-choices and
exact-id passthrough; UUID/unknown/None raise. Mechanism replay
by hand: accept→ratify, accept→choose:routine,
reject→dont_infer_kind. In-tree harness2 is a subset (no
faults/personas) so tests run from shared, as before.

Sync discipline: landed in-tree, copied to shared
`~/workspace/lifelog/megaloop/sim/harness2/`, md5-identical —
actor.py `f18c3ae7e17e575c82cb57039d3e25dd`, runner.py
`035dacdaee8425bf036837d63a0b7720`, tests/test_harness2.py
`d3df3b2eed24ea94f1dccf74d4461136`.

## What smoke c32 must prove

1. Structure ratified back to ~22/13 territory (typical),
   meanF1 recovering toward .533/.440, life areas non-zero —
   accept path live end to end, not just in unit tests.
2. attribution_not_mine held for typical/diligent (Robin pile
   stays held; no shared-claim leak returns), hostile/
   rubberstamp detectors still claim.
3. EP push + EQ duplicate wins from c31 hold (push S1, dup
   obligations 0) — mapping change must not regress them.
4. `triage_unmapped_*` counts zero or explained per kind;
   ask load / pending piles sane now that rejects kill kind
   inference instead of ratifying.
