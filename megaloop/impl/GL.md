# GL — precision/F1 balance: floor the evidence override

Base 81e350b (integration-37), worktree mega-impl-gl, branch
mega/impl-gl. Local/synthetic/no-push, privacy never weakened
(review packet ⊂ screened nightly packet, same purpose/ledger;
seed adds only a `descriptive_only` bool, judge reason text
never re-egresses). No smoke (manager sequences). Model calls
only via Fireworks helper: pinned deepseek-v4p1-flash-1214 in
product; glm-5p3 measured as a labelled replay arm only.

## Trace: sticky keep is not the junk hose; the GH override is

c37A (8 cells, precision .167–.286, 0/8 ≥.5, denominator
restored 18–42, project F1 0 in all three p2 cells, facet/
person recall 0) live structures by judge stamp, one-to-one
raw-matched against ground truth:

| stamp | matched / live | reading |
|---|---|---|
| keep (sticky, GC) | 21/24 | junk keeps are texture-shaped |
| uncertain (→ask, GC) | 26/31 | ask limit would cut true facets |
| merge_into | 3/3 | — |
| no stamp (user/model-layer) | 23/25 | — |
| **drop + GH evidence override** | **18/78** | **60 junk rows carded/ratified over correct judge drops** |

The judge was mostly right; code overruled it. GH override
(existence ≥.70, ≥4 days, fresh ≤21d) had no shape/source
floor, and existence does not calibrate (FU: ≥.85 matched
.374) — recurring texture is exactly what scores .76–.92
over 14 days: hash places (Place 39EB .92/14d), descriptive
schedule routines, below-floor merchant/playlist projects
(Tim Hortons, Hydro One, Bus Ride, Kids Car Songs), digit
handles (Lurker42, ratified in 5 cells), single-source
chat/activity projects (Anime Lounge, Physics Lab,
Designers Den). Override is sticky (int37) and lifts the
carding gate, so junk ratified, projected into entities/
life areas, and minted ask cards — denominator restored
with junk beside true facets, ratified-unmatched up.
Candidate-state texture also resurrects every >1 cumulative
evidence day after a drop, so dropped junk re-entered the
scored pile between nightly re-drops.

Classification of the 78 overridden rows by the GL floor
below: texture shape **1/51 matched**, deterministic-
override-eligible (multi-source / consequential kind /
authored single-source) **16/17**, strong single-source
project/routine review pool **1/10** (Robot Arm Main vs
Anime Lounge/Physics Lab — indistinguishable
deterministically; that is a model call, made twice).
Per-kind keep floors / uncertain ask limits as first
suggested would have cut the 21/24 and 26/31 pools:
simulated keep+uncertain shape+multi-source removal gives
precision .412 but F1 .495 and totals 9–15 — denominator
collapse buying precision, rejected.

**Precision ≥.5 is unreachable by judge balance alone on
this denominator.** Oracle arm (every live structure
matching no truth withdrawn, projected surfaces removed)
caps at mean .369, range .267–.462, 0/8 ≥.5: duplicate
assertions of true facets across entity + life-area +
ask_pipeline + structure_merge + structure surfaces count
one-to-one matched once and fp thereafter, plus Held
attribution cards counted as proposals. GL reaches .336
of the .369 oracle ceiling without collapsing F1 or the
denominator; the remaining gap is surface duplication /
scorer denominator, a named residual for its own lane, not
a reason to over-drop.

Project F1 0 in p2 is proposal generation, not keep
floors: the sole p2 project truth (Union local 221
bargaining committee) is never proposed in any p2 cell,
while junk projects are. No judge-side floor creates it.
Facet/person probe recall 0 rides held/unratified
structures (GD hold in c37A), not judge verdicts.

## Change

- `inference.py`: `texture_shape` (hash label whole/head,
  descriptive-only, below-floor label, digit handle) +
  `judge_drop_override_eligible` (facet-shaped AND
  multi-source OR consequential kind OR authored/structured
  single-source calendar/email/message/capture/note/voice/
  document — the St Mary aged shape). GH thresholds
  unchanged; product callers pass shape, legacy
  thresholds-only call preserved. **Sticky texture drop**
  in the state machine, symmetric to GC sticky keep:
  judge-dropped texture stays withdrawn on cumulative day
  growth, revives when shape clears (rename/holds) or user
  naming; stale pre-GL override stamp cleared.
- `model_layer.py` (gl-nightly-v7 / gl-judge-v4):
  - Override in `apply_standing_judge_verdicts` floored as
    above, both passes; confirmed review drop of a denied
    row withdraws, never overrides.
  - Strong-evidence single-source project/routine drops
    denied the deterministic override route to GC second
    opinion (`drop_needs_second_opinion(strong_evidence=)`;
    weak label alone no longer bars that review, texture
    shapes still bar it) instead of carding or silently
    withdrawing.
  - Per-kind keep/uncertain floor: uncertain of any texture
    shape and keep of hash/descriptive/digit shapes demote
    to drop (`texture_demoted` count). Keep of a
    below-floor-only proper name stands (Kumon Centre
    mechanical keep is a model decision with cited
    evidence; demoting it cost F1 in replay).
  - Pre-GL texture/single-source overrides un-stick in
    `standing_judge_items` and re-enter the pile once.
  - Judge + escalation prompts: texture shapes are drop,
    never keep/uncertain, however often they recur;
    single-source merchant/utility/playlist/chat-server
    project keep needs non-transactional evidence; schedule
    routine restating a named facet is merge_into it;
    uncertain reserved for named facet-shaped labels.
- `nightly_adjudication.py`: seed `descriptive_only` bool.
- Privacy: no new egress content; ratified/user/
  consequential rows still never model-dropped; silence
  still ratifies/merges nothing.

## Measured (replay, `megaloop/sim/gl_measure.py`, GL-measure.json)

Frozen c37A snapshots, 8 cells, product classification,
projected entity/life/inbox removal, harness2 re-score.
GL-det = review pool withdrawn (review-confirms bound);
GL-DS/GL-GLM = review pool (7 items, 4 cells) adjudicated
by escalation prompt over summary packet. End-state
counterfactual: sticky-drop/ask dynamics fixture-tested,
day-1 gating is smoke's to prove.

| arm | mean prec | range | ≥.5 | mean F1 | totals | role/proj/ppl/rout/place |
|---|---|---|---|---|---|---|
| before (c37A) | .224 | .167–.286 | 0/8 | .470 | 18–42 | .625/.194/.653/.374/.501 |
| GL-det | **.336** | .235–.455 | 0/8 | **.553** | 11–27 | .625/.292/.711/.462/.675 |
| GL-DS review | .326 | .235–.455 | 0/8 | .549 | 11–30 | .625/.275/.711/.462/.675 |
| GL-GLM review | .336 | .235–.455 | 0/8 | .553 | 11–27 | identical to GL-det |
| oracle ceiling | .369 | .267–.462 | 0/8 | .568 | 11–25 | .625/.305/.711/.486/.713 |

Per-cell GL-det precision/F1: fresh .308/.636, .400/.589;
typ .308/.482, .455/.631; ign .292/.409, .357/.640;
shared .318/.688, .235/.259. Project F1 still 0 in p2
cells (union never proposed, above); role/people/routine/
place all rise. Denominator shrinks only by junk removal
(totals 11–27 vs oracle 11–25), F1 rises in 7/8 cells —
no F1 or denominator collapse.

DS second opinion kept 3/7 review items (Anime Lounge x2,
Physics Lab — all junk) and dropped the one true item
(Robot Arm Main, shared p1): same-model rescue of texture,
as GC replay found, but still far better than the
deterministic override it replaces (kept 7/7, precision
.224). GLM dropped all 7 (6 junk + Robot Arm), matching
GL-det exactly. n=7, summary evidence, single pack: not
proof GLM routing buys precision in product, and GLM
egress terms remain unverified — keep the DeepSeek pin,
no GLM routing. If DS review rescue repeats in smoke, the
next lever is review-overturn-to-uncertain (ask once)
rather than keep for single-source project/routine.

Cost (helper-reported, this run): DS review $0.00048 total
over 4 cells with review items (~$0.000004/persona-day,
heavy ×30×5 ≈ $0.0006/mo at replay volumes); GLM review
$0.0075 total (~16x DS, ≈$0.01/mo heavy) buying the
det-bound on 7 items. In product the review pool merges
into the existing escalation call; no new call type.
Helper cost reporting varied ~5x between two runs of the
same script — treat absolutes as order-of-magnitude,
ratios as labelled.

## Tests

`tests/test_gl_precision_balance.py` 5/5 (texture/override
floor matrix, review routing, texture keep/uncertain
demotion + hash no-override, strong single-source review
→ confirm-withdraw/overturn-uncertain with authored St
Mary override retained, pre-GL override un-stick).
Neighbours: GC + GH + FU + integration-37 18 passed;
GL+GC+GH batch 16 passed. One version pin updated
(gl-nightly-v7). Targeted only (≤2min batches), no full
suite, no smoke. Ruff on changed files: 3 pre-existing
errors remain, none introduced.

## Smoke must prove

- Precision toward oracle ceiling (mean ~.33 class on
  c37-shaped cells, typ/fresh p2 ~.45/.40) with F1 held
  or rising per kind; denominator 11–27 class, not the
  c36 collapse (6) and not c37 junk restoration (42).
  ≥.5 remains the bar but is ceiling-blocked (.369
  oracle) until duplicate-surface/ask-card denominator
  is its own lane — report both numbers, never launder.
- No hash place / merchant project / digit handle /
  descriptive routine ratified or entity/life-projected;
  ratified-unmatched down; judge-dropped texture does not
  resurrect as candidate between nights (withdrawn counts
  up, candidate junk down, standing re-judge egress down).
- St Mary/Sunshine/Kumon-class facets still survive
  (authored/multi-source override, review, uncertain→ask);
  role F1 off 0 in p2, project F1 reported with union-
  proposal absence named, not hidden.
- Review pool: overturn rate + DS texture-rescue rate
  reported (rescued junk vs true); ask pile not doubled;
  drop_review never cards pre-review; leak 0; cold/
  unratified model calls 0; judge/escalation cost split.

## Risks

- Authored-source exception could card a named project
  whose only evidence is recurring email/calendar texture
  (newsletter-shaped); judge drop + authored override is
  the GH bet, bounded by shape floor + user decision.
- DS review rescues single-source texture (3/7 replay);
  precision cost bounded by pool size (~1/cell/14d), F1
  cost if it drops true thin projects (Robot Arm 1/1).
- Sticky texture drop delays a facet whose label stays
  below-floor/descriptive until labeller renames it;
  named-shape resurrection + re-judge path unchanged.
- Duplicate-surface denominator caps precision below .5
  regardless; do not chase it by over-dropping.
