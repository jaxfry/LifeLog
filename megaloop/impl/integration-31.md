# INTEGRATION-31 — EP+EQ+ER

Local only, nothing pushed, synthetic only. Base `7f2d517`
(integration-30, tag `candidate/2026-12-27-7f2d517` unmoved).
Merged `--no-ff` sequentially: EP `c936a31` as `1b1ffae`, EQ
`15576cc` as `3b73cac`, ER `87c8012` as `f76725b`; cross-wall
tests `d3c616f`; this report commit is the tip, frozen as
`candidate/2026-12-27-<tip>`. Gate **0/20 honest** — no sim,
no reviewers, no full suite (D7 diet, targeted only).

Board: INTEGRATION-31 merges EP+EQ+ER — tier-B push floor,
duplicate-commitment retire/unwrap and evidence-first
attribution agree at the seams (floor admits the survivor, not
the retired duplicate; held Robin never brief/push-admitted);
harness actor/runner/tests synced to shared sim; gate 0/20.

## Conflicts

None textual (lanes touch disjoint files) and no semantic fix
needed: cross-walls below passed on the merged tree as-is.

## Cross-walls (`test_integration31_megaloop.py`, 4 tests)

1. **EP x EQ:** EO suppression retires the leftover
   claim_confirmation; tier-B/push=false nightly then admits
   exactly the one surviving commitment (lead+main), no twin
   row, card stays dismissed, no pending asks, pushes only
   for the survivor.
2. **EQ x EP:** wrapper-claim accept unwraps onto the dated
   twin (one planned row); tier B/push=false still pushes
   lead+main — retire/converge never drops the admitted copy.
3. **ER x EP:** held Robin pile, tier-B verdict planted via
   nightly: `ensure_due_reminder` None, zero pending pushes,
   grant brief carries no Robin title (count-only held_due;
   DH owner-tier hedged naming is the separate door), before
   and after prominent `attribution_not_mine`; row stays
   suggested/quarantined.
4. **Budget:** `proactive_daily_cap` default still 1 — EP
   widens admission, never the ~1/day push budget. Inbox
   uncapped/ranked untouched by these lanes.

## Harness sync (ER actor reaches smoke c31)

Established pattern: in-tree `megaloop/sim/harness2/` subset
is copied to shared `~/workspace/lifelog/megaloop/sim/`,
smoke runs from shared with `--server <frozen>`. ER's
`actor.py` was newly tracked in-tree and is a pure superset
of the shared actor (ER additions only, no shared-only
content lost). Synced `actor.py` (`448def23…`), `runner.py`
(`f175dee0…`), `tests/test_harness2.py` (`fcad088b…`),
md5-identical shared vs in-tree. Harness **22/22** in shared
tree, incl. hostile/rubberstamp still claim everything
(leak detectors unweakened) and typical/diligent/tired never
claim Robin across 20 seeds. Smoke lane needs no overlay —
shared sim already carries the ER actor; just point
`--server` at the frozen candidate.

## Verification (targeted, touched surfaces only)

- Server batch (int31, EP, EQ, ER, EL, EM, EO, int30, int24,
  DA, DH, AR, CA): **79 passed** in 18s.
- Harness shared tree: **22 passed**. Web/iOS: 0 files.
  `git diff --check` clean; ruff not in borrowed venv.

## Smoke c31 must prove (manager sequences; not run here)

- Push recovery typical S1: named back to 2/2 + 4/4 (c30
  1/2 + 2/4), push total toward c29 shape minus C-tier,
  warranted ≥.8 with B volume restored (EP).
- Duplicate obligations → 0/0 typical (c30 7/7), silent S2
  back to cancelled-only, claim_confirmation ~0 beside
  tracked subjects (EQ).
- Shared leak → 0 via `attribution_not_mine`
  (basis `attribution_named_other`), Robin pile stays held
  (ER); hostile/rubberstamp arms must still leak if run —
  detectors, not regressions.
- Brief named 1.0 held, wrong merges 0, http 409 0.
