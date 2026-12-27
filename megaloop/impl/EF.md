# EF — cheap-model structure quality: arm-B packet shape in-product

2026-12-27. Worktree `mega-impl-ef` base `56c3169`, local/synthetic,
no push. Helper-only pinned `deepseek-v4p1-flash-1214`
(reasoning `none`, temp 0) for the probe; caps/egress walls intact.
Gate **0/20**.

Board: EF brings arm-B shape to nightly packet (L1 clusters, weekday/time, kind/confidence definitions, completeness+cap20, ≤5 asks, support-aware possible, known-label re-card backstop); cheap probe on labelled c24 pack slices meanF1 .781 old → .835 EF (frontier pack .852), propPrec .771→.632; gate 0/20.

## Question and gap audit

c28 cheap directional meanF1 .570/.468/.315/.553 (mean .477),
ratified 19/15 typical good, ignorer proposed pile large, vs
frontier arm-B pack .852. What the in-product packet lacked vs
arm-B (L3+L1+L2, distrust seed, ≤5 asks, confidence words):

| Arm-B pack | In-product BO packet |
|---|---|
| L3 flattened events, date+time, structured fields (payee/server/playlist/place_type/from-to) | events+notes, **date only**, `_event_text` dropped payee/merchant/channel/server/playlist/team/place_type; snippet 280 chars; 30d window capped last-400 items |
| L1 clusters: count/distinct-days/first/last/sample refs | none |
| L2 seed + distrust | present, but JSON with UUIDs/internal kinds, no state |
| Prompt: completeness over volume, kind list, confidence definitions, cite 2–5, note w/ schedule/place/people, ≤5 asks | "fewer, surer… abstain instead of proposing", no kind/confidence definitions, no citation depth, **no asks field, no count target/cap** |
| Validator/scorer: duplicates charged | possible/guessing all filtered; no rank, no near-duplicate dedupe, no per-run cap |
| One-shot, no re-ask | card source_ids packet-hash-derived and only *rejected* backstopped: **every new packet re-carded pending (ignorer pile) and accepted labels** |

## Changes (`ef-nightly-v3`)

- Packet: L1 repeat clusters (≤32) computed **from kept items
  only, after walls/sensitive screen** (cluster cannot carry
  content evidence could not); window header; weekday+time render;
  compact L2 seed lines (no UUID/JSON, state+evidence_days, internal
  kind vocabulary explained); compact corrections.
- Evidence adapter: structured label fields whitelisted (same list
  `inference_signals` uses), GPS place+place_type (raw GPS still
  never egresses), `occurred_at` to the minute.
- Prompt: arm-B shape — kind definitions (handles are people,
  never invent surnames), confidence-word definitions, completeness
  bounded by cap 20 (typical 10–18, ranked), cite 2–5 across
  days/sources, anti-texture rules (app/portal checks, listening,
  bills, chat-server membership, transit stops), one entry per
  facet, ≤5 asks, do-not-re-propose known. Distrust seed and merge
  adjudication (last-event-wins etc.) unchanged.
- Validator: `possible` cards only with support (≥2 refs across
  ≥2 days or ≥2 sources, kind≠other; guessing still never cards,
  merge/S1 exemption unchanged); rank by confidence/support;
  near-duplicate proposal dedupe (same kind, token containment or
  Jaccard ≥.8; people and user-only exempt); hard cap 20/run,
  overflow demoted recorded; asks parsed ≤5 deduped, returned +
  audit-counted, **never carded by nightly** (ask pipeline owns
  carding).
- Pile backstop: `collect_corrections` now includes pending;
  `run_nightly` demotes already-known pending/accepted/rejected/
  dismissed labels (label-only fallback across kind shifts).
  Caps, lane budget gate, egress ledger (now +cluster count),
  sensitive consent and walls untouched.

## Cheap-model A/B probe (labelled, synthetic)

c24 packs p1–p4 (14d, seed 42), evidence = L3 lines as packet
items (last-400 cap, sensitive screen on), L2 = pack proposals,
no merge pairs/corrections. A = BO prompt/render reconstructed
(date-only, JSON seed, no clusters) + BO possible-filter.
B = EF v3 first cut. B2 = EF after probe-driven tightening
(anti-texture, handles-as-people, cap 20, clusters 32); B1's
completeness alone amplified texture (evening app-checks, bills,
listening) and dropped handle-people. Scored with
`experimental/scorer.py` on validator-accepted structures;
one run/arm/persona, directional (provider nondeterminism at
temp 0 not excluded).

| Persona | A old F1 | B EF-v1 | B2 EF final | A prec/n | B2 prec/n | B2 asks |
|---|---|---|---|---|---|---|
| p1-student | .786 | .781 | **.801** | .667/18 | .600/20 | 3 |
| p2-nurse | .648 | .538 | **.679** | .667/9 | .615/13 | 3 |
| p3-freelancer | .931 | .943 | **.960** | 1.0/11 | .688/16 | 3 |
| p4-parent | .760 | .865 | **.898** | .750/8 | .625/16 | 3 |
| **Mean** | **.781** | .782 | **.835** | .771/11.5 | .632/16.3 | 3.0 |

Frontier arm-B same packs: .852, propPrec .615, n 18.5, asks 4.
B2 is near frontier F1/precision shape on these slices; A was
surer but thinner (p4 people F1 0 → .8; p2 .648→.679 despite
124/398 items sensitive-excluded health/union, project F1 0 in
both arms — egress-wall cost, consent-gated, not weakened).
`possible` with support: B1 7/9 matched — honest thin facets,
kept. Cost B2 ~$0.0039/persona-14d one-shot (17.5–20.8k in /
1.6–2.2k out tok, ~8s), ~+22% input vs A (clusters+prompt);
nightly incremental cost is a smoke measurement, not this.

**Main c28 lesson:** old packet on L3-rich slices already scores
.781 cheap, vs c28 in-product .477 — prompt wording is not the
main gap. Evidence starvation/dilution is: adapter field loss
(partly fixed here), 280-char snippets, last-400 over 30d at sim
density (~14d effective), coarse source kinds, plus unprobed
merge pairs (≤40/call) competing in the same call and nightly
re-carding. Next lever if smoke still lags: evidence selection/
compression (repeat-collapse to fit more distinct days under cap)
and merge-pair budget split, measured in smoke, not assumed.

## Tests

New `test_ef_cheap_structure.py` (5): clusters/window/time/walls
(canaries excluded from clusters too), possible-support vs
guessing, rank/dedupe/cap/asks, near-duplicate keeps stronger +
people exempt, pending never re-cards across packets.
Targeted batch EF+BF+BO+DL: **35 passed**. BO prompt/snapshot
assertions updated to v3. Full suite not run (D7 diet).
Web/iOS untouched.

## Risks / unmeasured

- Probe slices are L3-rich and pair/correction-free; smoke
  (model-on cheap, frozen candidate) is the verdict for c28
  comparability. One run/arm: B2−A +.054 could shrink on rerun.
- propPrec drops vs A (.771→.632): more, thinner proposals.
  Cap/rank/known-backstop bound the pile; EA front-10 governs
  presentation. If ignorer pile still grows in smoke, lower cap
  or possible-support bar is the knob, with data.
- Asks are recorded/returned only; wiring them into the ask
  pipeline is follow-up, deliberately not a nightly side effect.
