# BO — structure+merge adjudication wired end-to-end (C12-2/3)

2026-12-26. Worktree `mega-impl-bo` @653a412 base, local/synthetic,
fake model only, no push. Inputs: experimental BC (L2 seed+distrust),
BD (variance, possible-filter), BJ (merge traps), LLM-AUDIT rows
1/2/7/9/10, impl BF (model layer) + AQ (precision merges).

Architecture landed: **deterministic = walls, candidate generation,
exact/unique-match pre-merges, status flags; LLM adjudicates every
non-exact merge/status; user decides every merge.** Similarity
(Jaccard, containment, subset, same-phrase, same-label) now only
generates candidate pairs, everywhere it previously merged.

## BF nightly adjudication, end-to-end

- `services/nightly_adjudication.py` (new): evidence adapter
  (events + note captures, 30d) carrying `subject_id`,
  `subject_kind`, `partition_state` (from Subject consent) into
  `EvidenceItem`s so the BF packet builder fails closed pre-egress —
  unknown lineage quarantined + counted, sealed/revoked/ended/
  pending dropped, other subjects out of self scope, raw GPS never
  egresses (place label only). L2 seed = current deterministic
  structures via `candidates_from_deterministic` with evidence refs
  re-resolved through the kept set. Scheduler entry
  `run_model_nightly_all_owners` (per-owner isolation, commit per
  owner), gated `MODEL_NIGHTLY_ENABLED` (default off; enabled with
  no key = stub abstains). `main.py` cron job 03:45, after the
  03:15 deterministic pass so the seed is fresh.
- Prompt `bo-nightly-v2`: L2 seed rendered as
  `<l2_seed_unverified>` with BC's distrust warning ("unverified,
  many are wrong; rejecting a seed is normal" — blind seeding was
  never the measured condition), BD verbosity discipline (drop
  other/tentative/texture, abstain instead of possible/guessing),
  merge-pair adjudication instructions incl. same-title-distinct,
  AM/PM phrase, branches, namesakes/subset names, ambiguous bare
  mentions abstain, status timeline last-event-wins.
- Confidence-word possible-filter in code: possible/guessing
  structure proposals demoted (`low_confidence_word`, recorded,
  never carded); consequential merge/S1 user-only items still card
  at any word. Merge verdicts actionable only at certain/likely.
- Calibration snapshots: ask-ledger snapshot now carries provider,
  model, prompt_version, prompt_hash, packet_hash, confidence_word,
  kind/label (structure cards) and verdict (merge/conflict cards);
  `inference_calibration.fit_confidence_words` fits word rates per
  (model, prompt_version) with a 10-verdict floor (rate None below).
- BF cards were undecidable (source_id is a packet-hash uuid, the
  generic decide path expected a structure): `decide_model_card`
  ratifies/creates the structure on accept, closes the ask row with
  the verdict; rejected kind+label is a deterministic re-proposal
  backstop in `run_nightly`, on top of packet corrections.
- `interpretation_status` (model-down queue/stale banner) now rides
  the life-map payload.

## Similarity merges → candidate pairs

- `services/merge_adjudication.py` (new): deterministic pair
  generation — structures (same label/phrase, project containment,
  circle Jaccard, person subset/near-identical/shared form, place
  containment/branches, dedupe marks), commitments (same-title two
  records, possible-duplicate flag, title similarity ≥0.55, with
  ordered status timeline + capture evidence refs, never across
  subject partitions), entities (non-exact lookalikes; exact
  canonical keys stay on the existing entity_merge card path).
  Pairs ride the nightly packet (side labels/context/timeline
  re-screened + redacted pre-egress; sensitive side drops the pair).
- Verdicts: `same` (certain/likely) → consequential user merge card
  (`structure_merge`/`commitment_merge`/`entity_merge`, ask-charged
  merge_split with calibration snapshot, idempotent, never
  auto-applied); `conflict` → first-class `identity_conflict` card
  **plus** open conflict state on both records (due dates/status
  untouched — the system sits in conflict until the user resolves
  keep-both/merge); `different` → durable known-different split
  constraint, merge-candidate marks cleared, pair never re-flagged;
  abstain/possible/guessing → recorded, nothing changes.
  Decide handlers merge (structure via `decide_structure`,
  commitment via superseded_by + merged_into + reminder retire,
  adjudicated-cancelled status honoured), keep-both, defer.
- Inference: token-subset people merge **deleted** (BJ cousin);
  initial-unique + exact-form pre-merges kept. `dedupe_candidates`
  collapses exact identity only — unit-Jaccard / same-phrase /
  project-containment / routine-contained / org-echo mark the
  weaker twin `merge_candidate`, capped tentative in `run_inference`
  (never proposed/asked) until adjudicated different. Circle
  permutations survive marked. Persisted reconcile: label/phrase
  identity keys removed (same label ≠ same structure), near-dup
  fuzzy merge replaced by candidate marking; org-echo legacy sweep
  marks instead of withdrawing.
- Commitments: `find_obligation_match` confident = unique exact
  title only; Jaccard ≥0.8 no longer confers confidence (uncertain
  candidate pair + possible-duplicate flag).
  `matching_capture_commitments` exact/cited only. Reading-memory
  claim→commitment linking exact-title only (both sites).
  `_titles_cover` card dismissal exact only; ended-structure stamp
  exact label only.
- Kept deterministic, deliberately: exact identity/anchor dedupe,
  initial-unique people, exact canonical entity keys (user card),
  routine occurrence clustering (candidate generation), geo-cell
  adjacency (measurement clustering of unnamed cells, not identity
  similarity), user-reject suppression overlap, pending-conflict
  flagging (safe direction), subject-continuity explicit-reference
  guard, grounding quote alignment.

## Cancel last-event-wins + reinstatement

- `Commitment.data["status_history"]` append-only timeline
  (status/observed_at/source/quote); cancellation-card accept and
  reinstatement record events with the announcement's observed_at.
- Reinstatement patterns ("X is back on", "Reinstated: X", "no
  longer cancelled", "will go ahead") checked before closure
  vocabulary in both statement and action paths: open record +
  pending cancellation card → card superseded/dismissed, tracking
  continues, no new ask; cancelled record → deliberate reopen card
  (accept reopens + re-arms reminder). Stale announcements
  (observed before the latest recorded status event) never card —
  stale cancel after reinstatement and stale reinstate after cancel
  both ignored. Partition-scoped exact-title matching only.

## Tests

`server/tests/test_merge_adjudication_bo.py` — 12 passed: subset
cousin + Leo Nova + ambiguous initials; AM/PM same-phrase routines
and containment projects become pairs; possible-filter with
merge-question exemption; L2 distrust prompt; verdict validation
(unknown pair, hallucinated refs, possible not actionable, conflict
status); word calibration per model/prompt + floor; reinstatement
shapes; similarity-uncertain vs exact-confident; nightly end-to-end
fake model (unknown-lineage canary excluded, L2 seed in packet,
possible filtered, routine pair different→durable split + never
re-flagged, same-title commitments conflict card + open conflict
state + due dates untouched, possible person-same abstained,
calibration snapshots on ledger, keep-both resolution); model-card
accept ratifies + ledger verdict; cancel→reinstate supersedes
pending card + stale cancel ignored; reinstatement reopens via card.

AQ tests updated to BO semantics (dedupe/reconcile/circles/people
assert candidate pairs instead of merges; circle fixture's
place-like "dee park" never qualified, renamed so permutations
actually form).

Affected suites (experiment venv python; `uv` absent in VM):
BF + AQ + AD closure 42 passed / 1 failed (circle fixture, fixed
above); inference AQ/engine/wiring + commitments + inbox-trust
65 passed / 1 failed — anchor-switch org twins (domain vs place)
both persisted and margin-capped each other's membership to
ambiguous, zeroing certain job hours. Fixed by marking same-label
majority-overlap twins as merge candidates in dedupe and excluding
merge-candidate twins from membership margin competition; the
failing test then passed alone and it passed on base, confirming
the regression and the fix. Onboarding/anylife/subject-walls/
nurse/school/precision/context-inbox: 41 passed. Full suite not run.

## Not done / risks

- No live model call; cheap-model adjudication quality is the
  unmeasured gap (BJ/BC/BD are frontier ceilings). Nightly stays
  default-off until egress terms verified + key configured.
- Legacy events default `subject_kind=unknown` and are quarantined
  from packets (fail-closed per AY); exclusion counts make this
  visible, but packet evidence will be thin until attribution
  backfills. Captures default self.
- Weaker twins capped tentative means duplicate-looking structures
  persist (candidate state) until adjudication runs; with the model
  off they accumulate as candidates, never asks. Volume vs the old
  silent merge is the deliberate wrong-merge-gate trade.
- Per-subject (proxy partition) adjudication not built; self scope
  only, matching deterministic inference.
- Entity pairs adjudicate to the existing entity_merge card;
  deterministic fuzzy entity suggestions still card directly
  (user-decided, never auto-merge) without waiting for a verdict.
