# FF — gate deterministic proposal surfaces

Base EZ `2e82a08`, worktree mega-impl-ff, branch
`mega/ff-deterministic-gate`. Local/synthetic/no-push. Gate 0/20
unchanged; no smoke rerun (manager sequences).

Board: FF gates the deterministic denominator EZ left ungated —
claim cards the source lane supersedes, merge asks about
candidate/withdrawn junk and transitive triangles, duplicate
candidate assertions; c32 counterfactual .087→~.14 p1, .18→~.25
p4 (labelled, matched held); gate 0/20.

## Denominator inventory (scorer `score.py`, c32 evidence replicated)

Proposed = entities (non-app/self) + life areas + inbox cards
(excl. source_obligation/reader_abstention/missed_reminder/
capture_failure/inferred_structure) + live structures
(candidate/proposed/ratified/dormant/ended; one echo per counted
name skipped). c32 totals 46/28/46/38, matched 4/4/8/7,
precision .087/.143/.174/.184.

| surface | c32 count | origin | gate before FF | FF |
|---|---|---|---|---|
| `claim_confirmation` cards | 35 (11/10/9/4; 34 system-superseded, 1 accepted closure) | deterministic reconciliation, conclusion <0.8 | none — minted, then source lane superseded it | **abstain at mint** when source lane owns shape or identical confirmation pending |
| `structure_merge` + `entity_merge` cards | 22 (8/2/3/9) | deterministic pair generation + nightly model verdict; entity path purely deterministic fuzzy | EC one-card-per-pair (adjudication path only) | pairs only from proposed/dormant/ratified; **one outstanding merge ask per record** (strongest first); entity path sibling/busy check |
| candidate mechanical structures | 19 | deterministic detectors, quality holds (descriptive-only / label-below-floor / provenance) | held tentative, never carded, scorer-counted | exact descriptive duplicates + subset circles **collapse to merged**; singletons stay tentative (recoverable, honest) |
| proposed detector structures | ignorer 28/19 llm-labelled | deterministic detector clusters, labeller renames only — **EZ judge never sees these** | proposal_quality_holds | weaker marked twin of a live keeper **abstains from its own ask** (`duplicate_of_live_structure`); row stays proposed/counted |
| ratified structures + entities + life areas | typical entities 20/12, areas 3/2 | user-ratified projections | user decision | exempt (user-only); entity mint **reuses on exact identity-key overlap** only |
| `ask_pipeline` cards | 2 | deterministic ask generation over structures | EC label/card/duplicate abstentions + stale withdrawal | unchanged |
| `obligation_extraction_uncertain` | 0 in c32 | model reader + deterministic resolver | EC redaction/already-tracked gate | unchanged |
| nightly model proposals | — | cheap model propose | **EZ judge** (verdict-only, fail-closed) | unchanged, tests unregressed |
| other inbox kinds in code (memory_proposal, classification, shape_proposal, entity_resolution, claim_conflict, commitment_*, attribution_correction, proposed_action, note_actions, academic_*, progress_inference, subject_continuity, capture_processing_failure*) | 0 in c32 denominator | mixed model/deterministic | per-lane gates | inventoried, not gated here — no c32 evidence they move precision; *scorer excludes `capture_failure` but product kind is `capture_processing_failure`, a latent denominator leak if captures fail in smoke |

Judge extension verdict: detector proposals have no screened
evidence packet (labeller packet is label/kind/days/source-kinds
only) and unratified/no-model owners must keep the deterministic
path (DK: broken provider never blocks an ask), so a fail-closed
model judge there would weaken the no-model product. Deterministic
evidence thresholds instead, per surface above. No new egress.

## Gates shipped

- `reconciliation.py`: `_source_lane_owns_obligation` mirrors
  `review_source_obligation_claim`'s gates (obligation/track
  proposed_action, observation kind, non-direct-user, no closure
  language) — past those gates that lane always returns its card
  or the owning duplicate, so the confirmation card was pure
  duplicate assertion. Abstention recorded on claim
  (`proposal_gate`) + gate log; claim stays `review`, never
  auto-accepted. Direct-user/S1 and closure shapes still card;
  identical pending confirmation abstains (consent-form x2).
- `merge_adjudication.py`: pair generation excludes
  candidate/withdrawn sides (merge ask about junk never asked to
  ratify — "Place F1EF" vs its descriptive routine). Pair re-forms
  if the candidate earns proposed. `apply_merge_verdicts`: one
  outstanding merge/conflict ask per record across pending + this
  batch, similarity-desc; transitive triangles (Hartman x3,
  Willow Creek x4) card strongest, rest abstain recorded on
  pattern + gate log and re-form after decision. Per-record
  dedupe, not a numeric cap: disjoint pairs all card, "different"
  verdicts always apply, merges stay user-only.
- `inbox.py`: deterministic entity-merge path gets the same
  sibling/busy check EC gave adjudication (c32 p1 carded the
  identical Coding Club question as structure_merge AND
  entity_merge). Own-pair re-upsert stays idempotent.
- `inference.py`: candidate exact descriptive duplicates
  (identical schedule/place string minted twice/persona) and
  subset-member candidate circles collapse to `merged` with
  keeper pointer + gate stamp — assertion dedupe of never-carded
  rows, not identity merge; named same-label projects/people
  untouched. `surface_proposals`: marked weaker twin of a live
  keeper abstains (`duplicate_of_live_structure`, recorded in
  proposal_holds; scoped DK S10 refinement — keeper card + merge
  card already ask both questions; twin surfaces if keeper is
  rejected). `_ratify`: entity reuse only on exact identity-key
  overlap (life-area rule); same-name distinct identity mints
  separately.

Silence never ratifies/merges anywhere here; no ask cap added;
privacy unchanged (no new egress, gate logs content-free).

## Expected smoke precision movement (counterfactual, not a rerun)

Removing only rows FF prevents, matched held at 4/4/8/7 (removed
rows were superseded duplicates / junk pairs / duplicate
candidates; a removed title claiming a truth solely is possible
in principle, none identified in c32):

| cell | c32 | removed (claim/merge/candidate) | counterfactual |
|---|---|---|---|
| p1 typical | 4/46 .087 | 11 / ~6 / 1 | ~4/28 **.143** |
| p2 typical | 4/28 .143 | 10 / 0 / 0 | ~4/18 **.222** |
| p3 ignorer | 8/46 .174 | 9 / 0 / 2 | ~8/35 **.229** |
| p4 ignorer | 7/38 .184 | 4 / ~5 / 1 | ~7/28 **.250** |

Plus EZ judge on nightly model proposals (not in c32 counts).
Residual denominator is mostly real assertions: ratified
projections triple-surface (entity+area+structure, scorer skips
one echo), proposed detector variants (Acme/Nova/Hartman
restatements), place-hex/single-source-person proposals with no
separating threshold in c32 features — those need packet/judge
quality or actor ratification, not another deterministic floor.
Precision will still read far below pack .754; that gap is now
mostly denominator definition + detector variants, labelled.

## Tests

New `tests/test_ff_deterministic_gate.py` 10/10: claim abstain +
direct-user/closure still card + duplicate-title abstain; merge
pairs exclude candidate/withdrawn, triangle cards once strongest,
different-verdict applies when busy, entity-merge sibling abstain
+ disjoint still cards; candidate descriptive/subset collapse
(named untouched), weaker-twin hold, ratify entity reuse exact
identity only. EZ judge 5/5 unregressed (15 with FF).
Neighbours: EC + BO merge + EA ask pile 25/25; inference
precision + AQ + EB + DO wrong-merge 45/45. Borrowed venv
(`mega-impl-ah`), no ruff in it; `git diff --check` clean.
No full suite/smoke per diet; manager sequences smoke — expect
claim/merge cards down sharply, precision up per counterfactual,
ratified/F1 unchanged (no gate touches ratification or S1).
