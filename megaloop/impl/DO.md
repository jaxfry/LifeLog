# DO — wrong-merge wall

Base `935a1f0`, branch `mega/impl-do`, local/synthetic/no-push.
Panel c24 R01/R15: wrong merges 1/1 typical. No sim/reviewers/full
suite. DK proposal flow + DG uncapped untouched.

## Diagnosis

Typical smoke: ratified `person_circle` "Circle: lurker42, maya dev,
priya n" (p1) / "Circle: fatima hassan, j whitfield, lurker42" (p2)
projected on ratify into ONE `concept` Entity carrying every
member's name — one identity for two distinct GT people, and
pair-able with person entities by containment. Structure
ratification silently did identity work. Second source:
`_person_identities` pre-merged similarity (initial-unique
"F. Hassan"→Fatima; bare name→unique email local part) before any
card, so ratifying that person ratified a merge nobody decided.

## Fix

- Circle ratifies as `entity_type=person_circle` (ontology type
  added), `data={members, members_distinct, identity_merge:false}`;
  exact existing person entities link `member_of`, never
  merged/superseded; unknown handles mint no person. Pre-DO
  concept circles repaired on re-ratify. Card says members stay
  separate; `identity_merge:false` + `members` on the card.
- `_person_identities`: exact identity only (same email / same
  canonical full name). Similarity stays distinct candidates and
  meets as a merge pair/card (BO adjudication, user-decided).
- Person structure carrying >1 distinct people cannot ratify —
  explicit merge decision required. Person↔circle/non-person
  structure merge needs `explicit_identity_merge` or an accepted
  merge card (`review_item_id`); merge-card accept now passes the
  flag. `kernel.merge_entities`: person/circle merges require
  `decided_by_user_id` (owner) or exact identity (canonical key /
  external identity).
- Split/undo: `split_members` retires a circle projection
  (entity + member_of superseded, structure back to proposed,
  members untouched); `unmerge` restores a merged structure +
  memberships, drops survivor merge-copies, reverses the entity
  merge, records known-different so the pair is not re-proposed.

## Tests

Red first: `test_megaloop_do_wrong_merge_wall.py` failed on
initial-unique join. BO disease pin updated (initial pre-merge →
distinct); kernel merge tests now pass explicit decision.
Final targeted run: DO + precision-AQ + nurse-people + BO +
kernel = **66 passed** (52s). Targeted only (startup ~60-80s/run in
this worktree; sibling bf venv, no ruff here).

## Residuals

- People recall may dip where initial/email forms carried a person
  over detector thresholds; they now need the merge card. Sim
  impact unmeasured (no sim this lane) — wrong-merge gate should
  read 0 on the circle shape, precision/F1 to re-measure.
- Superuser kernel merge API cannot merge non-exact people (no
  owner decision); owner merge-card path is the route.
- `split_members`/`unmerge` are decision-API paths; no dedicated
  UI affordance yet.
