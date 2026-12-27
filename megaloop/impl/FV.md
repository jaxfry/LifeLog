# FV — ignorer pile decay/forgiveness + ask-load gate

Branch `mega/impl-fv`, base `d69464b` (integration-35), local/
synthetic/no-push. Context: c35 ignorer pending 42/31 waiting
21/10 (p4 regrowth), cold 26/20, steady-state UNMEASURED, aged
14/45d decay bucket never fired c33–c35 (`waiting_by_reason={}`
every checkpoint). Gate honest 0/20; no proof smoke (exclusive
later), targeted tests + aged-style unit scenario only.

Board: decay tiers on confidence at reachable floors, nightly
forgiveness sweep actually withdraws forgiven/moot rows accounted,
high-value persists front→waiting→bounded, ask-load gate
pre-registered in code+scorer. Inbox uncapped ranked, push ~1/day
untouched, silence ratifies/merges nothing.

## Root cause (exact path, reproduced on c35 shapes)

- **Floors below the value scale.** `_decays` required
  value<0.35 (>14d) or <0.8 (>45d, non-consequential), but value =
  confidence × unlock (structure 1.5–3, merge 2+). Weakest model
  card (possible routine) values 0.945; aged p2 person/place cards
  1.3–2.1; routine conf0.5 = 1.5. No structure/merge card could
  ever decay at any age. Only unlock-1 kinds could (claim conf0.5
  decays at 60d — the bucket's only reachable shape).
- **Suppression partitions first.** `plan_asks` removes suppressed
  rows before decay is evaluated; aged p1 every row was
  `answered_by_data` (7→5), so decay saw an empty live set.
  Det cards also expire at mint+14d → suppressed `expired`
  (non-consequential) before any decay tier; consequential cards
  were exempt from both expired-suppression and the 45d tier.
- **14d window cannot cross a >14d gate.** Ignorer/cold waiting
  was `rank_overflow` only by construction; decay contributed 0
  in every smoke cell, and aged pile (≤7) never overflowed either.
- **Nothing ever withdrew.** Planning is presentation only;
  suppressed/decayed rows stayed `pending` in DB forever (aged p1
  5 answered rows pending at d90) — warehoused debt counted in
  every pending total. That, not front size, is the pile.

## Implemented

- **Planner decay tiers on confidence** (`ask_quality.py`, the
  normalized value): weak (conf<0.50) → waiting after 14d;
  likely-and-below (conf<0.70) after 45d; any non-exempt after
  90d. Consequential no longer exempt (waiting is counted +
  pull-expandable, subject undecided); attribution/named-S1/
  high-priority/live-due-window exempt at any age. Stale
  suppression ceiling moved to the same scale (45d, conf<0.70).
  Accounting adds `pending_age_buckets` + `oldest_pending_days`.
- **Forgiveness sweep** (`ask_suppression.sweep_ask_decay`,
  nightly via `run_model_nightly_lanes`, deterministic/egress-free
  so it runs model-lanes-off): withdraws weak >45d, mid >90d,
  any non-exempt >180d, plus moot rows (already-decided twin
  immediately; answered/expired after 7d grace) as accounted
  dismissals stamping `payload.decay{reason,at,by:
  system_not_user,age_days,confidence,reask_after=+30d}`.
  Sensitive/attribution/S1/high/live-due never withdrawn.
  Structure/commitment/claim rows untouched — silence decides
  nothing. Fresh/high-value untouched: the 14d ratification
  window and uncapped ranked front are exactly DG's; no ask cap
  returns (decay only ages out what silence already ignored).
- **Re-ask cooldown** (`inference.surface_proposals`): a decayed
  det card does not re-mint/reopen next night (upsert reopens
  dismissed cards); returns after `reask_after` or on evidence
  newer than the decay stamp. Model/ask-lane cards already
  tombstone dismissed subjects (EF/ED), unchanged.
- **Pre-registered ask-load gate** (`ASK_LOAD_GATE` +
  `ask_load_gate()` in code, mirrored in harness `score.py`
  `admin.ask_load` + GATES row; scorer reads evidence only):
  pending bound 45 (≤14d, anti-regrowth vs c35 ignorer 42) /
  25 (30d) / 15 (90d); at span ≥45d decay must have fired
  (decayed cards + withdrawn `decayed_*` rows >0) with no weak
  non-exempt ask pending past 45d; `decay_rate` reported.
  Old evidence without `inbox_plan` = UNMEASURED, never PASS.

## Measured (fixtures, no smoke)

- Aged c35 shapes: p2 person conf0.65 @76d → `decayed` (was
  front, value 1.3); place conf0.70 @76d stays front, decays
  >90d; possible routine @20d → decayed. Certain conf0.85:
  front @60d, waiting @100d, withdrawn @181d (bounded persist).
- Sweep fixture 8 pending → 3 withdrawn (`moot_answered_by_data`,
  `decayed_stale_90d`, `decayed_low_value_45d`), 5 kept incl.
  certain@100d, attribution, sensitive, answered-yesterday
  (grace); structure still `proposed`; idempotent re-sweep 0.
- Aged-style scenario, 42-row ignorer pile (conf mix
  12×.35/10×.5/12×.65/8×.85, no answers, no new generation):
  d14 pending42 front10 waiting32 rank_overflow; d30 decayed12;
  d60 withdrawn12 pending30; d120 withdrawn34 pending8 all
  decayed waiting; d200 pending0. Gate: PASS d14 (bound only),
  FAIL d30–90 on bound (42→30 > 25/15 — a lived ignorer pile
  this size must fail until generation converges; aged sparse
  design is the PASS/FAIL surface), PASS d120+.
- Gate unit: c35 ignorer 42@14d PASS bound/decay-unmeasured;
  46 FAIL; aged 5@90d decay-never-fired FAIL (the c33–c35
  shape now fails loudly); decayed+withdrawn PASS rate 1.0.

## Tests (targeted, borrowed sibling venv, serial)

- New `test_megaloop_fv_ask_decay.py`: 6 passed (aged shapes,
  bounded persist + exemptions, forgiveness tiers, gate, sweep
  accounting/silence-decides-nothing, det cooldown→new-evidence
  re-ask). BU lane-set pin updated (decay runs defaults-off).
- Neighbors DP/EA/EE/EY/FL: 40 passed. DG+BU: 8 passed + BU
  pin fixed and re-run green. Harness FV scorer test added;
  harness tree is partial in worktrees (pre-existing, EA noted)
  so scorer verified standalone on c35/aged/FV shapes instead.
  Ruff unavailable in sibling venv; `py_compile` + diff-check
  clean. Each run ≤2min.

## Residuals / next smoke must-prove

- Smoke criteria (pre-registered): every cell ask-load gate
  PASS/FAIL (14d bound 45; aged 90d bound 15 + decay fired +
  stale-weak 0); aged `waiting_by_reason` must show `decayed`
  or withdrawn `decayed_*`/`moot_*` stamps in evidence, pending
  age buckets emitted; ignorer pending must not exceed 45 and
  typical ratified must hold (decay touches nothing ≤14d or
  conf≥0.70 ≤45d). A 30d+ lived ignorer cell is expected to
  FAIL the 25 bound until generation volume converges — that
  FAIL is the steady-state measurement c35 lacked, not a
  reason to loosen the bound post-hoc.
- Merge-card re-mint after decay withdrawal is unguarded
  (merge minting has no dismissed tombstone read here); watch
  withdrawn-merge churn in smoke. Model-card decay tombstone is
  forever for exact label (EF), so a decayed model subject
  returns only via det/ask lanes or variant label.
- Bounds are smoke-design numbers (14d anti-regrowth, tightening
  30/90d), not a lived steady-state claim; generation rate ×
  lifetime at lived scale remains unmeasured until a 30d+ cell.
