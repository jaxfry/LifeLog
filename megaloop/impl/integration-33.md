# INTEGRATION-33 — EX+EY+FF(+EZ)+FA+FG+FD+FE

Local/synthetic only, nothing pushed. Base `c1531e4`
(integration-32, frozen `candidate/2026-12-27-c1531e4` unmoved).
Merged `--no-ff`: EX `44ff324` as `1b74f08`, EY `3c2344b` as
`5a16718`, FF `b4c8825` (incl. EZ judge `2e82a08`) as `ca2a55d`,
FA `df97249` as `1d1b86b`, FG `a1da380` as `1c385bf`, FD
`6590e3b` as `28cd4c4`, FE `7b4a65d` as `9588ed8`;
reconciliation + cross-walls `9576a34`, `4629ca0`; this report
commit is the tip, frozen `candidate/2026-12-27-<tip>`.
Gate **0/20 honest** — no sim, no panel, targeted tests only
(FD full suite 2211 green on its tree stands; not re-run).

Board: INTEGRATION-33 merges EX+EY+FF/EZ+FA+FG+FD+FE — ask
pile converges (one merge card per cluster/record, judge +
deterministic gates on the precision denominator), cold owners
get local suggested brief/push protection at zero egress,
closure/decay/tombstone identity fixes land, MCP payloads carry
epistemic labels with held count-only; gate 0/20.

## Conflicts

Two textual, three semantic. Stricter privacy/quality wall wins;
silence ratifies/merges nothing; push budget 1/day; Inbox
uncapped; cold unratified model calls 0; held invisible
count-only.

1. **EY × FF entity-merge minting** (`inbox.py`, textual): both
   blocked the entity twin beside a structure_merge card. Union:
   EY `cluster_pairs` accounting on the owning card + FF gate-log
   abstention (`record_already_has_merge_ask`), whitespace-
   normalized label pairs on every path (`_card_label_pair`).
   One outstanding merge ask per record/cluster; disjoint pairs
   still card.
2. **EX × FG closure retirement** (`inbox.py`, textual + stamp):
   both inserted retire helpers; FG runs first and dismisses the
   claim_confirmation wrapper (`closure_retired`), so EX never
   stamped it. EX now also stamps FG-retired exact twins
   `superseded_by_closure_card` — one dismissed card, both
   provenances, planned row still waits for the closure verdict.
3. **FG × EY/AQ ratified twins** (`inference.py`, semantic, red
   first): FG merged any subject-matching unratified twin into
   the ratified keeper — including EY's exact-label twin with a
   conflicting routine signature and AQ's containment facet
   ("Community Garden" beside ratified "…Committee"), both of
   which are the owner's merge decision. Reconciled: FG merge
   only for already-retired twins (dormant/withdrawn, off the ask
   surface, clock transfer) with no conflicting discriminator
   (routine_signature/place/location/schedule); EY ratified
   mark/demote only for exact-label twins; containment variants
   stay proposed+marked, FF surface hold keeps them from
   triple-asking. FG aged dormant-twin merge unchanged.
4. Auto-merged clean and verified by tests: EZ judge × EY model
   cards (judge silence demotes, model cards survive det sweep),
   FA local mint × EX/EQ convergence (suggested-only, card-owned
   block, closure retires suggested), FD EE-suppression fix × FF
   gates (source_obligation cards live; claim abstentions stay
   `review`, never auto-accepted), FE labels × ET/EV wall (held
   excluded, brief epistemics `held_count` + source, no oracle
   in search/commitments).

## Cross-walls (`test_integration33_megaloop.py`, 5 tests)

Judge silence demotes + entity twin accounted on owning merge
card (cluster_pairs, disjoint still cards); cold local row named
in brief labelled `inferred`, push-planned, re-sweep no twin,
zero egress; closure union (suggested cancelled, wrapper
dismissed with both stamps, planned waits, accept cancels);
ratified decay → dormant + `dormant_reask` ask, conflicting-
signature twin demoted candidate never merged; MCP brief held
title absent, `held_count`/`held_count_source` present, own
suggested labelled inferred.

## Verification (targeted, touched surfaces only)

- Lane + cross-wall + int30/31/32 + neighbours (merge/entity/
  EC/EA/EE/DO/AQ/inference/model/ratification/closure/BX/brief/
  MCP/exit/EP/CA/attention): **311 passed**.
- Second neighbour batch (DP/ED/DG/inbox/wake/CZ2/CM/DF/DE/BW/
  AB/export/DS/CI): **101 passed**.
- Ruff on reconciliation files: 2 pre-existing at base, none new.
  `git diff --check` clean. No full suite (diet; FD 2211 stands),
  no sim/panel.

## Smoke c33 must prove (manager sequences; not run here)

- **FB rerun in an exclusive window** (no parallel build lanes,
  per-lane TMPDIR): multiseed typical seed123 + hostile/
  rubberstamp cells complete; seed variance, hostile leak,
  cue-less shape measured, not UNMEASURED.
- **Aged rerun** (FC driver): ratified decay → dormant ask (not
  immortal, not ended), rejection tombstone holds cross-detector,
  cancelled obligation neither named nor counted overdue.
- Precision path: claim/merge cards down per FF counterfactual
  (typ ~.14/.22, ign ~.23/.25 territory), EZ judge drops texture
  pre-card, EY pending merge clusters + duplicate proposals down,
  ratified/F1 held (16/9 territory), model pending not the new
  pile.
- Cold: brief/push recovery vs c32 .824 / 5/6, `unratified_
  model_calls` 0/0, egress remote/unknown 0, local mints
  suggested-only, doubling not worse, consent ask honest.
- EX duplicate obligations back to 0/0; push S1/warranted held
  at ~1/day; brief named ≥ c32; held count honest from count
  surface, no held title in any brief/MCP payload; FE labels
  present (inferred vs ratified) without budget eviction.
