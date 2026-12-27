# FR — c34 typical ratified / shared brief regression diagnosis + twin identity fix

Local/synthetic only, nothing pushed. Base `5ee7382`
(integration-34, FH+FI+FJ+FK+FL+FM). Gate **0/20 honest** — no sim
rerun, c33/c34 evidence diff + targeted tests only.

Board: FR diagnosis: c34 typ p2 ratified 10→5 + pending 13/7 +
shared p1 brief 1.0→.929 + F1 down are mostly single-seed
actor-RNG/model divergence triggered by card-count changes
(FK/FL), not FM scrub or FK mint gate; one deterministic FL
defect found+fixed — weaker-twin keeper resolved by label alone
held facets against same-label rows of another kind (Kumon
routine held by ratified place, both cards retired, proposed
forever), now identity-key resolution in inference+ask lanes,
adjudicated-different pair order fixed, model weak-twin demote
only vs live pending/accepted keeper and weak same-batch only;
walls unchanged, gate 0/20.

## Diagnosis (evidence: RESULTS-smoke-c34*.md + runs 39119fa vs 5ee7382)

Typical p2 ratified 10→5, pending 0→7, decisions 26→14:
decomposed, the five lost ratifications are Circle (surfaced
Jan 16 both runs, decided c33, never triaged c34), Monthly call
(surfaced Jan 17 c33 → Jan 18 c34, packet hash/refs differ —
model proposed a night later), and three Nurses Lounge routine
variants (one actor accept→reject flip, one card system-dismissed
Jan 12 with the row relabelled Place CFEE/withdrawn, one never
formed). Missed reminders accepted 8→2/pending 4 are late cards
the actor never triaged (decisions stop day 9 c34 vs days 11+13
c33). The harness actor consumes one RNG stream for triage-today
and every accept/reject (`harness2/actor.py`), so any card-count
change — FK removing the invented quarterly card, FL retiring
twin cards — reshuffles every later triage day and flip. That is
the mechanism; it is sim noise amplified by correct convergence,
not a product wall eating ratifications. Typical p1 pending
11→13 is the same shape (Westbrook/Coding Club cards pending,
ratified actually 18→19).

Shared p1 brief 1.0→.929: the miss is "Bring robot arm parts to
Coding Club 2" counted-not-named day 10, then actor-rejected
(source card + commitment_acceptance, day 10) and cancelled.
FM scrub is not implicated — the item was counted, stale stayed
2 = c33, cancelled stale 0. FK is not implicated — title is
grounded, card minted Jan 13. Pending pile day 10 was 14 vs 5
c33 because model proposal volume rose (proposed 18→29,
llm-labelled structures 7→14, Anime Lounge ×3 + Priya/Samp/
Lurker ratified — that is also the F1 drop: routine fp 3→6,
people fp 0→6; typ p1 routine fp 3→5). FL demote/batching did
not cause the volume; it is model divergence downstream of the
same reshuffled accept sequence. No deterministic brief-surface
defect found; chasing .929 by weakening FK/FM walls would be
fitting noise.

Deterministic defect found (FL): weaker-twin keeper resolution
was label-only in both `inference._weaker_twin_keeper` and
`ask_generation._held_duplicate`, ignoring the mark's
`with_identity_key`. Shared p1 routine "Kumon Centre weekdays"
marked against a project keeper (`project:project:kumon centre`)
was held by the ratified *place* "Kumon centre": ask card
withdrawn Jan 14, det card retired Jan 15
(`superseded_by_structure` = the place), no merge card ever,
structure proposed forever (c33: accepted, ratified). Typ p1
"Coding Club" routine likewise held against ratified education
"Westbrook Secondary" via an org_role identity key. A
true-identity ratified keeper owning its facet is AQ/EY doctrine
(integration-34 FL×FI test pins it) — a same-label row of
another kind/detector is a different subject and must not hold
the facet. Also: adjudicated-"different" check required the
keeper id at the end of `pair_key`; keeper-first pairs still
retired. Model lane, same limbo shape: "possible" containment
twin of a system-dismissed known subject demoted every night
forever (verdict check was likely-only), and same-batch demote
had no weak-evidence restriction — a certain variant demoted
beside a stronger sibling (and demoted the likely keeper in
the red test).

## Fix (identity/ownership correctness, walls unchanged)

- `inference.py`: `_weaker_twin_keeper` resolves an
  identity-named keeper only via `_structure_identity_keys`
  match (id match still stands; label fallback only when the
  mark carries no identity key). Adjudicated-different holds
  wherever the keeper id sits in `pair_key`. Proposed-keeper
  and true-identity ratified-keeper convergence unchanged —
  FL ignorer pile behaviour preserved.
- `ask_generation.py`: `_held_duplicate` same identity +
  adjudication rules, so the ask lane neither abstains on nor
  withdraws a facet held only by a wrong-kind label twin.
- `model_layer.py`: weak-twin demote only against a live
  pending/accepted known subject (FG rejection tombstone still
  bars variants of a user-rejected subject via the verdict
  branch), and same-batch demote is weak-evidence only
  (possible, or likely ≤1 ref); certain/multi-ref variants card
  and the planner batches presentation.

No cap added, Inbox uncapped, silence ratifies nothing, FK mint
gate and FM brief scrub untouched, attribution/named-S1 walls
untouched.

## Tests (targeted, borrowed venv serial)

- New `test_megaloop_fr_twin_ownership.py` (7, red first 6/7):
  Kumon wrong-kind label twin keeps det card; ratified
  true-identity keeper still owns facet (doctrine pin);
  ratified keeper + pending merge card still retires;
  adjudicated-different keeper-first asks itself; ask lane
  held facet generates; model possible twin of dismissed
  subject cards; model certain same-batch variant cards.
  **7 passed** (with FL file 16).
- Neighbours: FL+EY+FF+model_layer_bf+integration33/34+FK+FM
  **65 passed** (incl. FR); EA/EC/ED/EO/DP/FG **37 passed**.
  Ruff: changed files clean except pre-existing errors on
  untouched lines (inference SIM201, model_layer SIM102/I001).
  `git diff --check` clean.

## Residuals / next smoke must-prove

- Counterfactual labelled, not a rerun: shared p1 Kumon routine
  keeps a decidable card (ratified 18→19 if actor accepts as
  c33); typ p1 Coding Club routine unheld. Typ p2 ratified and
  shared brief .929 are expected to move with seed/RNG, not with
  this fix — next smoke should not claim FR recovery from a
  single-seed bounce; multi-seed typical/shared is the honest
  read. Ignorer pending must hold ~42/27 (proposed-keeper
  convergence untouched; if a held ignorer routine was held
  only by a wrong-kind label twin it will re-ask — that is a
  distinct question returning, counted honestly, not pile
  regrowth by cap removal).
