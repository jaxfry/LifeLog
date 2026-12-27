# DT — attribution_weak wiring into capture-derived inference

Base `935a1f0` (integration-24), branch `mega/impl-dt`, local only,
nothing pushed, synthetic only. R15/R10 / DH residual: the
`attribution_weak` tag (ceiling 0.69, seeds_personal_structure=false)
was recorded but no structure-inference consumer read it. Gate stays
**0/20** — no sim, no full suite.

## What changed
- **Tag reader** (`shared_device.attribution_weak_tag` /
  `capture_inference_ceiling`): presence is the signal; malformed/
  empty tags fail closed weak, stored ceilings clamp to ≤0.69,
  `seeds_personal_structure` always false. Tag is server-owned
  (`attribution_weak` added to reserved context hints — clients can
  neither forge nor strip it). Explicit owner correction
  (`batch_correct`) clears the tag: a decided capture seeds/caps
  like a strong one; other/unknown stays quarantined by actor.
- **Units** (`inference_signals`): capture-derived synthetic events
  carry the normalized tag; weak facets split into their own units
  (never merge into a strong neighbour, never laundered by one),
  flagged `attribution_weak` + `inference_ceiling`, shared=true.
- **Seed wall** (`run_inference`): detectors run on non-weak units
  only. Weak captures seed no personal structure and cannot inflate
  a strong candidate's days/score. Result reports
  `seeding_units`/`attribution_weak_units`.
- **Ceiling 0.69, capture-derived only** (DK general provenance
  ceilings stay named holds): defense-in-depth candidate guard caps
  existence at the tag ceiling for any candidate carrying weak units
  (ratified/user-named never re-capped); weak-only candidates stay
  tentative + unasked any kind (`attribution_weak_only` hold in
  provenance/evidence_holds, `_proposed_or_candidate`,
  `proposal_quality_holds`). Membership of a weak unit in an
  already-seeded structure caps p at the ceiling, stamped in
  components; explicit user pin outranks the tag.
- **Retroactive**: pre-DT proposed/candidate structures whose
  recorded `StructureEvidence` targets are entirely weak captures
  demote to candidate, cap at ceiling, stamp the hold (sensitive
  sweep still runs; ratified/user/strong-evidence rows untouched).
- **Walls unchanged**: owner hedged naming, broadcast/grant/model
  count-only held tiers, quarantine for named-other, sensitive/
  partition/grant/model egress — untouched and re-pinned in the
  fixture test. Weak obligations still surface to the owner (DH).

## Tests (experiment venv, targeted only)
- New `test_megaloop_dt_attribution_weak_wiring.py`: **4 passed**
  (tag parser fail-closed/clamp + reserved hint; weak facet splits
  from strong unit + holds/tentative; shared-device fixture —
  housemate cue-less recurring weak clips seed no Ruth/Harbour
  structure or card, named-other Robin seeds nothing, strong Peter
  control seeds, owner names hedged while broadcast/grant/model/
  bogus stay count-only; legacy weak-only proposed demotes/caps
  0.9→0.69, membership p capped exactly 0.69 stamped, owner
  correction clears tag).
- Neighbours: DH+DK+BX+nurse-people **28 passed**.
- Ruff clean on touched files except pre-existing SIM201 in
  `inference.py` membership margin rule (not this lane's line).

## Residuals
- Model-nightly evidence still includes weak owner/self captures
  (model wall unchanged by design); a model card seeded from weak
  evidence only becomes structure on explicit owner accept, which
  is a ratification, not silent seeding.
- Legacy structures with no recorded evidence rows cannot be
  proven weak-only and are left alone.
- Sim impact unknown: cue-less/about clips no longer seed people/
  project structure until strong evidence or owner correction;
  needs next sim/integration verdict. Gate 0/20 honest.
