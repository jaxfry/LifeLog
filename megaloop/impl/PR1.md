# PR1 — precision pivot cycle 1: canonical proposal architecture

Base 48975b3 (integration-38), worktree mega-impl-pr1, branch
mega/impl-pr1. Local/synthetic/no-push. Privacy walls untouched:
packet builder still screens sealed/unknown-lineage/weak-pile/
sensitive evidence before egress; held evidence cannot enter
re-derivation. Gift-card/hostile/claim cells UNMEASURED (day-0
hang arms avoided per pivot order; no smoke run this cycle).

**Board one-liner:** PR1 cycle 1: precision shape was the wall,
not the judge — pinned cheap model re-deriving one canonical
proposal per facet from raw slices scores **.694 precision /
.868 F1** on frozen packs-c24 (seed+canonical validation
**.724/.897**) vs frontier arm-B .615/.852 and pipeline c38
.281/.524; surface-kill alone on frozen c38 snapshots replays
.281→.375 (cards+structure fold, F1 .524→.546) / .415 with
life-area echo also folded. Denominator healthy (14–18 pack,
mean 17.6 replay), F1 held/up everywhere — no collapse.

## Plain terms

LifeLog was asserting the same facet five times: a project, its
schedule-suffixed routine twin, an ask card about each, a merge
card asking if they're the same, then entity + life-area after
ratification. Only one of those can be "right", so precision was
capped at .369 even with perfect junk removal (GL oracle). The
fix is one canonical proposal per facet: the model re-reads the
raw evidence nightly and emits the whole set once, code folds
cross-kind duplicates deterministically instead of asking the
user to adjudicate duplicates the system created, thin guesses
become asks instead of cards, and past corrections stick
(accepted label/kind frozen, rejected never returns, silence
binds nothing).

## Measured 1: cheap raw-slice re-derivation (frozen packs-c24)

14d seed 42, p1–p4, same packs/truth/scorer as ARM-B-C24.
Pinned DeepSeek via helper only, served model verified.
`megaloop/sim/pr1_measure.py`, raw `PR1-measure.json`. One-shot
whole-window re-read (hindsight shape, labelled; nightly
incremental + ratification dynamics are smoke's to prove).

| arm | prec | mean F1 | totals | role/proj/ppl/rout/place F1 | wrong merges | decoy |
|---|---|---|---|---|---|---|
| frontier arm-B (rescore) | .615 | .852 | 16–23 | .825/.893/.808/.734/1.0 | 0 | 0/4 |
| cheap raw (L3+L1, no L2 seed) | **.694** | **.868** | 14–16 | .917/.839/.837/.748/1.0 | 0 | 1/4 (p1) |
| cheap raw + canonical validation | .687 | .873 | 14–16 | .917/.839/.859/.748/1.0 | 0 | 1/4 (p1) |
| cheap raw+L2 seed | .703 | .885 | 15–18 | .917/.857/.792/.861/1.0 | 0 | 0/4 |
| cheap seed + canonical validation | **.724** | **.897** | 14–17 | .917/.857/.853/.861/1.0 | 0 | 0/4 |

Per persona seed+canon prec/F1: p1 .647/.792, p2 .714/.911,
p3 .867/.949, p4 .667/.938. Project F1 .857 mean incl. p2 1.0
(pipeline p2 project F1 was 0 — the union-committee class facet
is proposed when the model reads raw evidence instead of
texture seeds). Asks 3–6/persona. Cost: raw $0.0184 total /
seed $0.0095 total for 4 personas × 14d (helper cost reporting
varies run to run; order $0.0002–0.0003/persona-day for one
full-window re-derivation, vs c38 pipeline $0.001678/ppd all-in).
Latency 6.9–9.5s/call. Seed helps (+.01 prec, decoy 1→0) when
paired with canonical validation; seed alone was the old anchor
problem only because nothing folded its duplicates.

## Measured 2: surface-kill replay on frozen c38 snapshots

End-state counterfactual, 20 completed c38 cells, same scorer
(`megaloop/sim/pr1_c38_replay.py`). Labelled bound, not product
proof: it folds surfaces the old pipeline already minted.

| fold | prec | ≥.5 | F1 | mean total |
|---|---|---|---|---|
| before (c38) | .281 | 1/20 | .524 | 26.5 |
| ask/merge cards only | .328 | 1/20 | .524 | 21.4 |
| duplicate structures only | .316 | 2/20 | .546 | 22.8 |
| cards + structures (proposal-time) | **.375** | 3/20 | **.546** | 17.6 |
| + life-area echo of entity/structure | .415 | 8/20 | .533 | 16.4 |

Guardrails: F1 up in the proposal-time fold, totals shrink by
duplicates not facets (17.6 vs oracle-class 11–25), wrong
merges 0, decoy 0. Ratified count unchanged by construction in
replay; ask pile shrinks (one ask per identity). Life-area echo
is the one surface NOT deleted in product: life areas are
user-facing lenses (PRODUCT_MODEL), deleting the lens to gain
+.04 precision at −.013 F1 is a product call for Jaxon/cycle 2,
reported with numbers, not taken silently.

## Change

- `server/app/services/canonical_proposals.py` (new):
  `core_label` (strips detector schedule/app/place suffixes),
  `identity_key` (cross-kind facet identity; people keep
  full-name identity, never fold into facet/namesake),
  `canonicalize_structures` (one proposal per identity with
  evidence folded into the winner, GL texture floor, guessing →
  abstain, possible-without-support → ask, correction ledger:
  accepted sticks, rejected never re-proposes, pending/dismissed
  silence binds nothing, cap 18).
- `model_layer.py`: prompt `pr1-nightly-v8` — ONE canonical
  entry per facet across kinds (schedule in note, not routine
  twin), correction-ledger semantics replace do-not-repropose,
  cap 18; `validate_proposals` folds cross-kind identity
  duplicates at proposal time (`duplicate_identity_folded`),
  user-only items never folded.
- `ask_generation.py`: ask candidates dedupe by canonical
  identity, not label+kind — project + routine twin get one ask
  (`structure_duplicate_identity` abstention, counted).
- Deterministic walls unchanged: GK held-pile/provenance,
  privacy partitions, sensitive screen, GE breaker, GM resting,
  ledger/revocation all sit in packet/card paths this feeds.

## Tests

`tests/test_pr1_canonical_proposals.py` 7/7 (suffix stripping,
cross-kind fold, people non-fold, texture/abstention, ledger
stick/reject/silence, validator fold, prompt rules).
Neighbours: GL+GC 18 passed with PR1; EF+model-layer 13;
ask-volume/quality 14. One version pin updated. Targeted
batches only, no full suite, no smoke.

## Residuals / cycle 2

- In-product proof owed: nightly re-derivation + ratification
  dynamics + ignorer pile + held-pile leak + gift-card 0 must
  re-prove in smoke (hang arms UNMEASURED here). Pack numbers
  are one-shot hindsight; c38 replay is end-state counterfactual.
- Standing deterministic pile still exists beside model cards;
  cycle 2 should withdraw det twins folded into a canonical
  model proposal (identity-keyed) instead of judge-verdicting
  them nightly, and decide the life-area echo question.
- p1 decoy asserted in raw-no-seed arm; seed+canon avoids it —
  keep seed, with canonical validation as the anchor guard.
- Kill criterion not triggered: precision moved materially
  (.281 → .375 replay / .694–.724 pack) with F1 held/up.
