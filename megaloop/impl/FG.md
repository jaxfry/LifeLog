# FG — longitudinal identity defects from aged c32 (FC)

Base c1531e4, worktree mega-impl-fg, branch mega/fg-aged-identity.
Local/synthetic/no-push. Gate 0/20. No sim rerun (FC driver at
smoke c33). Shared narrow subject identity
(`services/subject_identity.py`): content tokens minus
generic/cadence words; match = smaller set contained in larger,
≥2 tokens, ≥half coverage. Below that bar nothing merges,
suppresses, or retires.

## 1. Ratified routine immortal → decays honestly
- `decide_model_card` accept stamps `last_evidence_at` from latest
  resolvable source_ref evidence, else card creation (never fresh
  now restarting silence); `_ratify` stamps if NULL.
- `run_inference` backfills legacy NULL clocks, labelled
  `last_evidence_derived_from`: evidence rows → ratified_at →
  created_at. Never "now".
- Twin identity: detector candidate restating a ratified subject
  (same kind, subject_match) touches the ratified row instead of
  minting a twin; an already-minted unratified twin merges into
  the ratified keeper, evidence clock transfers
  (`merge_reason=ratified_subject_twin`, history kept).
- Decay visible, not silent: ratified→dormant (not ended/deleted,
  was_ratified kept, valid_until untouched), count returned
  (`ratified_dormant_transitioned`), existing dormant_reask card
  asks "Still at X?"; silence keeps dormant, never unratifies.
  Live anchor with fresh evidence stays ratified (tested).

## 2. Rejected decoy re-proposed → cross-detector tombstone
- Model-card reject now writes a `not_a_structure` UserConstraint
  tombstone (was: card status only, detectors never read it);
  detector `not_real` payload gains the same fields. Labelled
  `re_evidence_threshold=none_user_revocation_only` (§9).
- `_suppression_for` + model nightly backstop match subject
  identity across detectors/kinds/label variants at any
  confidence. Already-minted twins withdrawn with named reason,
  pending cards retired (dismissed, history kept) at reject time
  and in a run_inference tombstone sweep
  (`rejection_tombstone_withdrawn` count).

## 3. Cancelled obligation overdue → closure retirement
- Closure announcement retires pending provisional cards/rescues
  and suggested commitment rows for that subject
  (`closure_retired` stamp, dismissed not deleted); multi-rescue
  cards keep other live rescues. Tracked planned work untouched:
  still waits for the user's closure-card verdict.
- Defence in depth: `provisional_entries_for_items` drops entries
  matching a closure-retired subject, so a re-minted
  old-evidence card is neither named in `unaccepted_due` nor
  counted in overflow.

## Brief naming ratified structure (diagnose only)
Not trivial, not changed: compact brief excludes structure items
entirely (`mode != "compact"` gate in mcp_server), which is why
aged briefs named nothing planted. Full brief does name ratified
structure via `brief_structure_payload` with a 7-day freshness
gate — but NULL `last_evidence_at` passed that gate forever;
fix 1 closes that. Naming ratified structure in compact mode is
a token-budget product decision for the manager, and until then
compact stale-mention zeros remain vacuous.

## Tests
`tests/test_megaloop_fg_aged_identity.py` 5/5: subject-match
restatements+neighbours, model accept clock, aged ratified/twin/
live-anchor day90 scenario + dormant ask + brief naming,
rejection tombstone (twin withdrawn, card retired, re-evidence
suppressed, neighbour free, late twin swept), cancelled
retirement + re-minted card yields no provisional entry.
Neighbours: model_layer_bf+escalation_guard+ad_brief_closure
35/35, inference_engine 12/12, inference_wiring 13/13.
Residual: subject_match is token containment, not semantics —
a restatement sharing <half tokens still twins/re-proposes;
aged rerun (c33) is the proof.
