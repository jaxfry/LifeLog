# FL — ignorer pile convergence + shared p2 catch-up lead

Local/synthetic only, nothing pushed. Base `39119fa`
(integration-33). Gate **0/20 honest** — no sim rerun, targeted
tests + c33 evidence analysis only.

Board: FL converges the ignorer pile EY left behind — held-duplicate
routines no longer re-card through the ask lane, pre-marking twin
cards retire accounted, weak model twins demote, head-label
batching; shared p2 provisional lead gets a catch-up rung; Inbox
uncapped, silence ratifies nothing; gate 0/20.

## Diagnosis (c33 evidence)

Ignorer p3 pending 46→**50**, waiting 27→**31**, even though EY
cut cards 44→43 and member_rows 75→61. Composition of the 50:
det inferred_structure 23 + model_layer 11 + missed_reminder 5 +
source_obligation 4 + ask_pipeline 4 + merge 3. It is not
pairwise duplication any more; it is three generators asking
about the same subjects, plus model cards now living (EY sweep
fix) without admission convergence to match:

- **Ask lane bypassed the FF hold.** All 4 pending ask_pipeline
  cards p3 (3/3 p4) are routines stamped
  `proposal_holds=[duplicate_of_live_structure]` with a
  merge_candidate mark — FF already decided keeper + merge card
  own the question and abstained det-side, but
  `generate_ask_candidates` never read the hold and carded the
  weaker twin anyway. Triple-ask per subject (project det card +
  routine ask card + merge card: Acme Brand Guidelines,
  Designers Den, Nova Team).
- **Pre-marking det cards never retired.** FF abstains from
  minting; a card minted before the twin marking landed stayed
  pending forever (Portfolio Site Rebuild routine beside its
  project + merge card p3; Hartman Dental Office routine p4).
  Mutual same_routine_phrase marks (Acme Client routine ↔
  Portfolio routine) also both stayed carded.
- **Model admission was possible-only.** EY demoted "possible"
  containment variants; c33 model cards are all "likely", and
  single-ref likely twins carded beside asked subjects ("Nova
  packaging mockups" 1 ref beside Nova Packaging, "Leo Park"
  1 ref beside Leo Park (Nova), "Coworking studio work block"
  1 ref beside same-batch "Coworking studio"). That is the
  pending regression: model pile replaced model churn.
- **Planner batching was exact-label.** Routine labels carry a
  schedule descriptor ("Acme Brand Guidelines · Weekdays
  11:49-17:00 · Place B94E") that never matched the project
  label, and containment variants never batched, so waiting
  cards stayed one-per-generator.

Shared p2 (seed7): brief .941 (16/17) miss is **Prepare union
bargaining notes 2** — dropped entirely, no card/commitment/
brief mention (S2, email+teams second instance; silent
dropped_obligation). Push S1 5/6 miss is **Submit overtime
claim form 2**: suggested commitment + pending source card
created Jan 13 17:30 Toronto, due Jan 16, brief named it
provisional Jan 15–17, stakes tier B — but every provisional
lead rung (due−3/4/5d 09:00) was already past at surfacing, so
no lead ever fired. Silent 2 = cancelled vendor webinar still
planned + union notes 2 dropped. Union extraction drop is an
upstream reader shape (FA lane), not convergence; FL does not
claim it.

## Fix (convergence/retirement/admission, never a cap)

- `ask_generation.py`: held-duplicate structures (FF hold +
  live keeper by id/label; stale hold with keeper gone does not
  block) abstain `structure_duplicate_of_live`, and pending
  ask_pipeline cards for them withdraw accounted
  (`duplicate_of_live_structure`, system_not_user, structure
  stays proposed).
- `inference.py`: `surface_proposals` retires a pending det
  card whose structure is a marked weaker twin of a live
  keeper, accounted `superseded_reason=
  duplicate_of_live_structure`. Strength/adjudication guard:
  mutual marks retire only the weaker side, a weaker keeper
  never retires the stronger ask, adjudicated-different pairs
  re-ask. Waiting-loop FF hold uses the same guard; stale
  proposal_holds clear when a card mints.
- `model_layer.py`: weak-evidence convergence — possible (any
  refs, EY) or likely ≤1 ref containment twin of a pending/
  accepted subject demotes `already_known_subject`; same-batch
  containment pairs demote the weaker side (word rank, refs,
  label length) and re-propose next run once the keeper is
  known. Certain and likely ≥2 refs against a prior subject
  still card.
- `ask_quality.py`: head-label identity (descriptor after
  " · " is evidence, not subject; local plural stemming) +
  containment batching (smaller ≥2 tokens, diff ≤3) — members
  individually decidable, distinct same-head subjects
  (Nova Foods vs Nova Team) never batch.
- `escalation.py`: provisional-lead catch-up rung when the
  latest lead rung is already past at surfacing and the
  catch-up fire lands ≤ due−2d (outside the 48h digest window,
  AT/DE contract preserved), quiet/night clamped, same one
  push budget, budget-blocked future rungs stay blocked.

Inbox uncapped; push budget unchanged in size; attribution/
named-S1 front+never-suppressed untouched; silence ratifies
nothing (retirements/withdrawals are system dismissals, rows
and structures undecided).

## Tests (targeted, borrowed venv serial)

- New `test_megaloop_fl_ignorer_pile.py` (9, red first 7+1):
  head-label/containment batching, 30 distinct subjects all
  ask accounted, ask-lane abstain + withdraw held duplicate,
  det weaker-twin retirement, mutual marks keep stronger,
  model likely-1-ref twin demote, same-batch variant demote,
  provisional-lead catch-up inside window. **9 passed.**
- Neighbors: EY/EA/DP/ED/FF **39 passed**; EC/model_layer_bf/
  EE/EO **30 passed**; integration-32/33 + DG **11 passed**;
  AT/DE/CA push **28 passed** (with FL file 37). Ruff: changed
  files clean except 3 pre-existing errors in
  inference/model_layer untouched lines. `git diff --check`
  clean.

## Residuals / next smoke must-prove

- Counterfactual on c33 shape (labelled, not a rerun): p3
  pending 50 −4 ask-lane held −1 det weaker twin −3 model weak
  twins ≈ **42**, waiting 31 down further by head-label
  batching; p4 38 −3 −1 −2 ≈ **32**. Typical ratified must
  hold (retirement only touches marked weaker twins; model
  demote is weak-evidence only) and precision should rise
  (weak twins out of proposed). Shared p2 push S1 5/6→6/6 if
  catch-up allocates; brief .941 stands until union-notes
  extraction (FA) lands. Missed-reminder pile (5/4 ignorer)
  and distinct-label project variants (Nova Foods/Team/
  Packaging as separate proposals) remain — those are distinct
  questions, ranked not capped.
