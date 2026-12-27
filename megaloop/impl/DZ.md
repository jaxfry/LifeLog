# DZ — wrong-merge circle via LLM label

Base `e93515a`, branch `mega/impl-dz`, local/synthetic/no-push.
c27 p1 partial DB: ratified LLM-labelled circle "lurker42, maya dev,
priya n" by ~day 11 — DO's mechanical shape, framing stripped.
Gate **0/20 honest** (no sim/reviewers/full suite; D7 targeted only).

Board: DZ closes the LLM-label circle bypass — multi-person labels
ratify only as distinct-member person_circle groupings (any
label_source), legacy ratified circles repair in place, split undo
preserved; gate 0/20.

## Bypass found

DO's guard fired only for `kind == "person"` with `pattern.people`.
Around it:

- `cluster_only` / `choose:recurring_context` / `choose:<runner-up>`
  / `wrong_kind` converted a circle to a non-circle kind and
  ratified the multi-person label as one concept/household
  identity. The card offered all of these; the LLM labeller could
  also set `runner_up_kind="person"` on a circle.
- Label-only enumerations (pattern people lost, model-layer card
  `people` -> person) ratified as one person: members were read
  only from `pattern.people`, never from the label.
- `decide_model_card` ratified directly with no projection/guard.
- Legacy repair only ran on re-ratify and only for
  concept + `data.kind == person_circle`; `still_there`/dormant
  revival ratified with no repair at all.
- Re-inference reset an LLM label to the mechanical label while
  `label_source` stayed `llm` (and dropped `model_labelling`),
  flipping circle framing between runs and defeating the DV cache.

## Fix

- `label_enumerated_people` (structure_labelling): pure label-shape
  check; titles/generic segments and inverted single names
  ("Dev, Maya") are not multi-person.
- `_circle_members` = pattern members OR label enumeration;
  `_assert_ratifiable_kind` checked before any mutation in
  choose/cluster_only/wrong_kind/rename/ratify: multi-person can
  only ratify as `person_circle`, whatever `label_source`
  (mechanical/llm/user). Merge of a multi-person side now needs
  the explicit identity-merge flag, not any review_item_id.
- Labeller: multi-person label on a person is rejected
  (deterministic label stands); on a circle it keeps/gets
  `Circle:` framing and no single-identity runner-up. Card offers
  only `choose:person_circle` (+ rename/reject/defer/don't-infer);
  amendments validation exempts grouping cards from the
  cluster_only requirement that was the bypass.
- `_repair_circle_projection`: entity is a `person_circle` named
  with grouping framing, `members`/`members_distinct:true`/
  `identity_merge:false`, exact members linked `member_of`, nobody
  minted/merged/superseded. Legacy projection entities
  (concept/household/person-typed, inferred_ratified or named as
  the structure) convert in place; a real person entity is
  detached untouched and a fresh grouping minted.
- `repair_ratified_circles(session, owner)`: idempotent sweep for
  existing ratified/dormant/ended rows; wired into `run_inference`
  (count in result) and account import. `still_there` repairs
  before ratifying; model-layer multi-person cards ratify as
  circles with projection.
- Split undo preserved and widened: `split_members` also undoes
  legacy converted-kind ratified circles, returning them proposed
  as `person_circle`; `unmerge` untouched.
- LLM label + `model_labelling`/`label_quality` survive
  re-inference.

## Tests

Red first (collection import error for the new repair API; shapes
reproduce c27). New `test_megaloop_dz_circle_llm_label.py`:
**18 passed** — c27 llm-labelled ratify as distinct grouping,
6 conversion decisions refused pre-mutation, label-only multi
refused for all label_sources, inverted name still ratifies,
labeller framing/runner-up, card choices + validation, legacy
concept/person-typed repair + idempotence, split undo of legacy
row, model-card circle.

Neighbours (borrowed bf venv, no ruff in it): DO + amendments +
BO + kernel **54 passed**; integration-25 + AQ + DK + DQ **43
passed**; inference-engine + model-layer-BF + account-export **26
passed**. Targeted only per D7.

## Residuals

- A legit household/org label enumerating people in
  person/recurring/household kinds now ratifies as a circle
  grouping; that is the wall's intent (scorer counts any
  non-circle multi-person identity as a wrong merge), rename to a
  group name is the escape.
- Repair runs on inference/import, not as a standalone migration;
  a DB that never runs inference keeps the legacy row until then.
- Sim impact unmeasured; next smoke should read wrong merges 0 on
  the circle shape with the LLM label in play.
