# PR2 — precision cycle 2: wire canonical proposals in-product

Base `38d81e3` (integration-39), worktree `mega-impl-pr2`, branch
`mega/impl-pr2`. Local/synthetic only, nothing pushed. Privacy
walls untouched; life-area echo NOT folded (product call pending
Jaxon); no scorer narrowing.

**Status: INCOMPLETE — wrapped early on Jaxon's 23:12 MST
laptop-transfer order.** Code below is written and compiles
(`py_compile` OK on all 4 touched files); **no tests were run,
no pack/fixture/smoke measurement was run, no cost measured.**
In-product precision/F1/ratified/pile are UNMEASURED. Do not
quote PR1 pack numbers (.694/.868, seed+canon .724/.897) or the
c38 replay (.375/.546) as PR2 results — they remain PR1 bounds.
Gate 0/20. Claim/hostile/caps UNMEASURED (SS lane).

**Board one-liner:** PR2 cycle 2 code wired but UNMEASURED
(wrap-up order): canonicalize_structures now runs in nightly
run_nightly (ledger: accepted frozen, rejected never returns,
silence binds nothing; thin abstention → ask), deterministic
twins of a judge-surviving canonical proposal withdraw into it
(structure/ask/merge duplicate cards retired system-accounted,
sticky across inference) instead of nightly judge verdicts;
tests/measurement/smoke NOT run, precision move unproven.

## Plain terms

PR1 proved one canonical proposal per facet scores far better
on frozen packs, but in the product the deterministic pile
still stood beside the model cards asserting the same facets
again, and the judge re-verdicted those twins every night.
PR2 closes that gap in code: the nightly model re-derives from
the raw-slice packet (held/sensitive evidence already excluded
by the packet builder — GK wall unchanged), code canonicalizes
the result against the correction ledger, and any deterministic
row that is the same facet (exact core identity, cross-kind;
people by full name only) folds into the canonical proposal
instead of remaining a duplicate surface. The canonical card
is the one thing the user decides.

## What is wired

- `canonical_proposals.py`: `ledger_corrections` (only explicit
  accepted/rejected/corrected bind; pending/dismissed silence
  dropped), `ABSTAIN_REASONS`; docstring updated to PR2 wiring.
- `model_layer.canonicalize_validated`: runs
  `canonicalize_structures` in `run_nightly` after
  `validate_proposals`, against packet corrections. Accepted
  label/kind frozen, rejected demoted, texture demoted,
  guessing/possible-thin demoted to bounded asks (thin → ask,
  not card). User-only merge/S1 proposals never folded/demoted.
  Canonical identity set captured before the already-known
  backstop, so a facet already pending/accepted still folds
  its twins.
- `model_layer.canonical_twin_candidate_ids` +
  `withdraw_canonical_twins`: packet-seed candidate/proposed
  deterministic twins (exact canonical identity) are excluded
  from the standing-judge list (no nightly judge verdict), and
  after the judge they withdraw (`state=merged`,
  `canonical_fold` stamp, merged_into_label) with pending
  duplicate cards retired accounted `system_not_user`:
  inferred_structure card, ask_pipeline twin, and
  structure/entity merge cards asking twin-vs-canonical.
  Merge pairs against a different facet stay (real question).
  Recall guardrail: if the judge drops the canonical proposal,
  its twin is NOT withdrawn that night
  (`judge_dropped_kept_twin` counted). Judge queue/fail-closed
  withdraws nothing.
- Walls in twin identification: only packet-seed rows whose
  label survived the packet screen (stripped = held/sensitive,
  untouched); `attribution_weak_only` rows untouched (GK);
  ratified/dormant/user-labelled/life-area rows never touched.
  GG brief admission/grouped promotion untouched (twin
  promotion skip from 93b3a24 preserved — no ask_quality change).
- `inference.canonical_fold_sticky`: folded twins stay merged
  across deterministic inference runs (merged-no-keeper revive
  and existence/dormant branches both honour the stamp;
  user-labelled rows exempt). Without this the twin would
  revive beside the canonical card until the next nightly.
- `merge_adjudication.apply_merge_verdicts`: pairs with a
  merged/withdrawn/rejected/split side are skipped, so a merge
  card cannot resurrect a folded twin surface.
- Audit/result: `canonical` counts (twins_withdrawn,
  cards/ask/merge retired, canonical_proposals,
  judge_dropped_kept_twin) on model_run_complete + result dict.
- No extra model call added (canonicalize/withdrawal are
  deterministic); judge prompt shrinks by the twin rows.
  Cost/persona-day UNMEASURED this cycle.

## What is NOT done / not proven

- **No tests run** (wrap-up order; no venv located in time).
  Only `py_compile` on the 4 touched files. A PR2 test file
  (nightly twin withdrawal, ledger, thin→ask, held/user/
  ratified/life-area untouched, judge-drop keeps twin, sticky
  fold) still needs writing and running, plus neighbours
  (PR1, int39, FU/GC judge, GG, GE/GM/GK walls).
- **No measurement**: frozen pack head-to-head vs PR1, c38
  replay under PR2 semantics, in-product fixture
  precision/F1/ratified/pile, and cost/persona-day all NOT run.
  Whether in-product precision moves off c38 .281/.524 toward
  replay/pack class is exactly what the exclusive smoke after
  SS+PR2 integration must prove. Kill criterion (two cycles no
  material move) cannot be judged until that measurement exists;
  cycle 2 is code-complete-ish, evidence-empty.
- Known design risks to check in tests/smoke: same-label
  distinct facets folding into one canonical identity (BO/BJ
  caution — mitigated by exact core identity + people full-name,
  not eliminated); canonical card dismissed (silence) leaves
  twin folded until model re-derives; det rows outside the
  60-row packet seed are not folded that night; entity/life-area
  echo deliberately standing.
- No harness sync needed (no megaloop/sim changes this cycle).

## Next (whoever resumes)

1. Write + run PR2 tests and neighbours (targeted ≤2min batches).
2. Pack head-to-head + fixture/replay precision/F1/ratified/pile
   + cost/persona-day (DeepSeek pin via helper, max_tokens≥2000).
3. Integrate with SS, then exclusive smoke proves in-product
   precision/F1/ratified/pile + walls (held leak 0, gift-card 0,
   cold/never egress 0, push ~1/day, Inbox uncapped ranked).
