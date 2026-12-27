# GC — confident-drop over-drop: sticky keep + second opinion

Base 8100a1f (integration-36), worktree mega-impl-gc, branch
mega/impl-gc. Local/synthetic/no-push, privacy never weakened
(review packet ⊂ screened nightly packet, same purpose/ledger;
judge reason text never re-egresses, only verdict+evidence_days
seed the hysteresis). No smoke (manager sequences). Model calls
only via Fireworks helper: pinned deepseek-v4p1-flash-1214 in
product; glm-5p3 measured as a labelled replay arm only.

## Trace: why in-product collapses (p2 F1 .114–.257) vs replay (.631)

Replay and product judge different sets under different dynamics:

1. **Ratification protection (the big one).** End-state replay's
   standing pile excludes ratified rows. Typ p2's c35 recall rode
   ratified "St Mary Hospital" (project) and "Sunshine Daycare"
   (project) — label-true/kind-wrong rows hitting role/place
   aliases. Replay could not drop them (F1 .631). In-product the
   FU carding gate holds gated kinds unasked until judge-keep, so
   the judge meets them *pre-ratification* and kills them:
   Sunshine employment judge-dropped @11d ("only drop-off/invoices"
   — kind mismatch), Sunshine project merge_into "Daycare" @3d,
   St Mary project withdrawn. Role/project/place → 0/0/0.
2. **Drop absorbing, keep not sticky.** `standing_judge_items`
   re-judged every candidate/proposed row nightly — the seed did
   not even carry the prior judge stamp. Keep bought one night;
   drop withdrew + retired the card, and resurrection needs >1
   new evidence day beyond the drop stamp (ratchet: re-drop
   re-stamps). 14 nights of coin flips, facet only has to lose
   once. c36: 398 judge-drop withdrawals / 26 cells, 162 with
   named labels; typ p2 withdrawn 15, ratified 6, proposed 0.
3. **Merge into thin air.** Merge survivors only had to be a
   judge-keep label, including nightly-only proposals that may
   never persist (Sunshine → "Daycare": no such live row at end).
   Merged rows leave the scored set; the survivor never arrives.
   2/10 merged rows in c36 name a survivor absent from live rows.
4. **Screened evidence reads as absent.** Standing cited refs
   resolve only if the evidence item survived walls/sensitive
   screen into tonight's packet; inbound-only people (J.
   Whitfield, Priya N) arrive with empty citations and the strict
   prompt drops them for "no cited evidence" — 208/398 c36 drops
   cite empty/thin citation in their reason. Replay instead gave
   every row summary-as-cited-evidence. (Trace arm D below: cited
   stripping alone does not reproduce the collapse — labels/days/
   clusters remain; it is a contributor for inbound people, not
   the main dynamic.)
5. **Uncertain abstained forever.** Uncertain (3/119 replay) left
   the row candidate + `awaiting_judge`-held: never asked, never
   ratified, re-judged nightly. Silence-as-withdrawal.
6. Denominator collapse is the same mechanism from the other
   side: precision ≥.5 FAIL 7/8 because the gate+judge shrinks
   proposed (typ p2 13→6) by removing true and junk alike;
   precision rises only where junk dominated the pile.

## Change

- `model_layer.py` (gc-nightly-v6 / gc-judge-v3):
  - **Sticky keep / stamp hysteresis:** seed carries prior judge
    verdict + evidence_days (never reason text). Keep-stamped
    rows leave the standing pile (user/decay decides);
    uncertain/merge stamps re-judge only when evidence days grow.
  - **Second opinion on confident drops:** named/thin drops
    (`drop_needs_second_opinion`: person/employment/education/
    place/org/client/course/recurring/household named labels,
    days ≥2; project/routine only multi-source — single-source
    named projects are merchant/playlist texture and a second
    opinion rescued them in replay) stamp `drop_review`, withdraw
    nothing, and join uncertain items in the one full-packet
    escalation call (`first_verdict`/`first_reason` carried).
    Final pass applies keep/uncertain/drop; confirmed drop
    withdraws + retires card as before. Texture shapes (hash
    place, descriptive `·` schedule, weak circle, bare handle,
    one-day) still drop on one verdict.
  - **Merge survivor must be a live row** (standing/ratified/
    dormant seed label); merge into a nightly-only proposal
    defers as uncertain instead of vanishing the facet.
  - Prompts: kind mismatch alone never drops a named facet;
    empty cited_evidence = screened, not absent (named +
    recurrence → uncertain); review confirms texture drops
    (merchant/utility/tax/rent/grocery/transit/listening
    recurrence is not a facet; keep needs non-transactional
    evidence).
- `inference.py`: **uncertain → ask.** `awaiting_judge` lifts on
  keep *or* uncertain (data cannot decide = legitimate ask);
  `drop_review` stays held. Other holds unchanged.
- `nightly_adjudication.py`: seed judge verdict/days plumbing.
- Privacy: no new egress content (review ⊂ screened packet,
  existing `nightly_judge_escalation` purpose/ledger/budget);
  ratified/user/consequential rows still never model-dropped;
  silence still ratifies/merges nothing.

## Measured (replay, `megaloop/sim/gc_measure.py`, GC-measure.json)

Frozen c35 pack, 8 cells, one shared DS judge call/cell;
A = verdicts applied FU-style, B = +DS second opinion,
C = +GLM second opinion (labelled/priced), D = cited-stripped
judge applied FU-style (trace arm). Summary-as-cited-evidence,
end-state pile — replay cannot measure sticky-keep/uncertain→ask
dynamics (fixture-tested); only 8/119 standing items reach
review in replay because true facets are ratified-protected
there. In c36 product snapshots, 77/398 judge-drops (person 26,
project 22, routine 21, employment 6, education 2; ~3/cell/14d)
meet the review floor, incl. Kumon Centre, St Mary Hospital,
Sunshine Daycare, J. Whitfield, Coding Club.

| arm | cons prec | proj prec | mean F1 | role/proj/ppl/rout/place |
|---|---|---|---|---|
| before (c35) | .228 | — | .490 | — |
| A baseline (gc prompt, FU apply) | .354 | .378 | .572 | .875/.236/.636/.485/.628 |
| B + DS second opinion | **.364** | **.389** | **.580** | .875/.278/.636/.485/.628 |
| C + GLM second opinion | .364 | .389 | .580 | identical verdicts to B |
| D cited-stripped | .380 | .396 | .571 | .875/.236/.666/.450/.628 |

Per-cell B vs A: typ p2 prec .400→.444 (Hydro One uncertain→
drop on review), ign p4 prec .333→.368 F1 .610→.677
(Brightbuild rescued, Soccer/Bookkeeping uncertain→ask),
others identical. First run with broader eligibility (all named
projects) rescued texture (Tim Hortons/Save on Foods/Bus Ride/
Hydro One kept by DS review; cons prec .348 < A .366) — that is
why project/routine review is multi-source-only and the review
prompt confirms texture. Run-to-run variance at temp 0 is real
(A cons .366→.354 between runs); B−A deltas are within ~2x that
noise and are **not** claimed as proof — the in-product dynamics
(sticky keep, merge guard, uncertain→ask, pre-ratification
review) are what smoke must prove. GLM buys exactly zero over
DS on the review tier too (identical verdicts, 8 items): keep
the DeepSeek pin, no GLM routing. D shows cited-stripping alone
does not collapse F1 (.571) — dynamics 1–3 above are the load-
bearing trace, not citation poverty alone.

Cost (helper-reported, 8 replay cells): judge $0.0052 total;
DS review $0.0021 total over 5 cells with review items
(~$0.0004/cell-14d ≈ $0.00003/ppd, heavy ×30×5 ≈ $0.005/mo);
GLM review $0.0186 (~8.7x DS review, ~$0.04/mo heavy) buying
zero. In-product review volume ~3 items/cell/14d by c36
eligibility count, one extra call on nights with an eligible
drop/uncertain (merged into the existing escalation call).

## Tests

`tests/test_gc_drop_review.py` 6/6 (sticky keep/hysteresis,
eligibility floors, deferred drop → rescue/confirm, live-survivor
merge guard, uncertain→ask vs drop_review held, run_nightly
second-opinion overturn end-to-end). Neighbours: FU 4 + EZ 5
(15 passed with GC), integration-36 + DK gates + merge-BO
28 passed + 1 version-pin updated (gc-nightly-v6) then passed.
Targeted only (≤2min batches), no full suite, no smoke.

## Smoke must prove

- p2-shaped cells: role/project F1 off 0 (St Mary/Sunshine-class
  facets survive via review/uncertain→ask/merge guard), mean F1
  back toward replay .6 without precision giving back the FU
  gain (≥.5 still the bar; denominator no longer collapses by
  true-facet removal).
- Ask pile: uncertain→ask adds asks (watch pending/ask_load;
  replay uncertain+review ≈1/cell, c36 candidate-uncertain 3/26
  cells) without doubling; drop_review rows never card pre-review.
- Judge/escalation egress rows + cost split visible; review
  overturn rate reported (rescued vs confirmed); leak 0;
  unratified/cold model calls 0; kept rows not re-judged
  (standing counts shrink), judge-dropped texture still retires.

## Risks

- Sticky keep keeps once-kept junk proposed until user/decay —
  precision cost bounded by first-judge strictness; smoke watches
  proposed denominator.
- Uncertain→ask could grow asks if judge uncertainty widens
  under the new prompt; ask_load gate is the tripwire.
- Second opinion is same-model (DS): correlated errors remain;
  GLM measured identical here, so diversity buys nothing priced.
