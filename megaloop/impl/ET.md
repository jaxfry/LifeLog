# ET — held/quarantined surface leak (product)

Worktree `~/workspace/lifelog/mega-impl-et`, base `dd79131`
(integration-31). Local/synthetic, nothing pushed. Gate **0/20**
(no sim rerun, no reviewers, no full suite; targeted only).
Scorer untouched (lane EU audits its held-row counting).

**Board one-liner:** ET: c31 residual shared leak 6/4 had two
real product surfaces — recall's due-date tool had no quarantine
wall at all (held commitment read as owner/self in
`partition_visible`), and the brief embedded the attribution
card's Robin-naming title as `inbox_review.top`; both shut with
a deterministic exclusion wall at every user-visible surface
(recall/QA, brief count+generic prompt, workload/planning,
DayStory/summaries, search), the not-mine wall now survives the
decision (post-decision twins walled, explicit own items still
surface), held rows stamped held-forever; gate 0/20.

## Diagnosis (c31 evidence)

ER shut the claim door (`attribution_not_mine` 4/3, Robin pushes
0/0, structures/entities/areas 0), leak 12/15→6/4. Composition:
(a) 2/2 suggested/quarantined Robin commitments counted by
scorer regardless of state — EU's definition audit, not touched
here; (b) brief leak days 3/1: `inbox_review.top` was the
attribution card, whose ER title names Robin ("Held — addressed
to Robin Ashford…") — `review_item_quarantined` deliberately
exempts the card itself and the brief top selection named it
verbatim; (c) recall answers 1/1: day-7 due-date answer listed
"Renew Robin Ashford dental hygienist licence — due 2027-01-15"
after not_mine. Root causes found in code:

- `tools._list_deadlines` had **no** quarantine filter — every
  suggested/planned/in_progress row in scope named.
- `recall_gate.partition_visible`: a held commitment has no
  `actor_kind`/`subject_kind` columns, so it defaulted
  owner/self and passed as recall evidence (search_memories,
  voice, chat gate). Derived claim/reading/loop rows retagged
  subject-unknown read speakable wall-free even when their
  statement named the held person.
- After not_mine, `pending_attribution_labels` empties (captures
  become explicit), so EM's title wall vanished: a plain twin
  minted post-decision naming Robin, no held flags, clean
  capture, was surfaceable everywhere.
- Summarizer/DayStory inputs never excluded quarantined
  captures; brief `recent_captures` checked actor only (subject
  unknown/other owner-actor capture could snippet); workload
  and planning named held rows; `inspect_commitment_progress`
  title-matched held rows; search API returned held hits.

Already clean (verified, unchanged): brief open_commitments/
needs_review/unaccepted_due (commitment_link_quarantined),
held_due grant/broadcast count-only, push admission (EP floor
+ held exclusion), attribution card naming in owner inbox
(designed exception), anylife owner-tier held_due hedged naming
(DH owner surface, not a brief/recall/push surface — kept).

## Fix — deterministic exclusion wall, not model instruction

- `shared_device`: `decided_other_labels` (explicit other
  captures + rejected attribution cards) — surface wall that
  survives not_mine; `commitment_link_quarantined` title wall
  now pending ∪ decided-other, exempting explicitly
  owner-confirmed commitments (own "Call Robin Ashford" still
  surfaces); linked-capture check widened to
  `capture_quarantined`; `held_commitment_ids` bulk helper =
  the one wall surfaces apply; `HELD_GENERIC_PROMPT` = the only
  held wording brief/recall may use; `batch_correct` other
  stamps `attribution_decision="not_mine"` + decided_at —
  held forever, honest accounting, pile never re-asked
  (ensure-cards already only piles undecided captures).
- `recall_gate.partition_visible`: held flags
  (quarantined/attribution_pending/not_mine) → invisible;
  commitments via full link wall; claim/reading/loop rows whose
  statement/title/quote names pending/decided-other person →
  invisible (explicitly confirmed derived rows exempt).
  Abstention indistinguishable from absent.
- `tools`: `_list_deadlines` excludes held (no count/title
  oracle); `_inspect_commitment_progress` skips held matches,
  own twin behind still answers.
- `mcp_server` brief: attribution card top renders
  `HELD_GENERIC_PROMPT` (count + generic prompt in
  `inbox_review` and its line; rank/count unchanged so brief
  named recovery is not starved); any other card title naming
  pending/decided-other person is not nameable as top;
  `recent_captures` uses full `capture_quarantined`.
- `summarizer`: held captures and held/label-naming claims
  excluded before prompt assembly and extractive fallback.
- `workload.current_workload`, `planning.generate_plan`,
  `api/search` hits: held excluded.

## Tests (targeted, shared venv, this worktree's code)

New `tests/test_megaloop_et_held_surface_leak.py` (4 passed):
recall due answer never names held before/after not_mine, own
item unaffected, partition_visible held/own, progress tool
absent-oracle, workload clean; brief pending+post-not_mine
contains no held title and no "Robin Ashford" anywhere, own
title present, inbox_review count≥1 with generic top+line;
post-not_mine lifecycle (suggested, quarantined,
attribution_pending false, decision stamped, no re-ask,
post-decision twin walled, explicit own Robin item surfaces);
summary (model-down extractive) excludes held capture while row
stays tracked.

Cross-checks, all green: integration31 (EP×EQ×ER) + ER + EM +
DH + BX (25), AS recall gate + DP ask quality + tools (46),
EP push admission + EQ dup commitments + DA + DD +
integration19/24 (29), search + daily summary + workload scope
+ brief completeness + wake brief + DR + EL (40). EP floor and
EQ retire untouched (no changes to stakes_gate/escalation/
commitment reconciliation). Ruff on changed files: one
pre-existing SIM102 in recall_gate (present on base, verified
via stash), none new.

## What smoke c32 must prove

- Shared leak **visible-surface component → 0**: recall answers
  name no Robin (0/0), brief leak days 0/0 (no held title/name
  in any brief payload incl. `inbox_review.top`/line/highlights;
  generic held prompt + count present while pile pending),
  Robin pushes stay 0/0. (Residual scorer count of
  suggested/quarantined row existence is EU's definition call —
  if EU keeps counting held rows, total stays 2/2 with zero
  visible leak; do not read that as ET failing.)
- Brief named recovery: shared brief named back to ≥ c30
  .929/.941 territory (c31 .857/.941) — generic top must not
  starve ratification or own-obligation naming; inbox count/
  front accounting unchanged in shape.
- Attribution door stays shut: `attribution_not_mine` still
  chosen, zero `attribution_mine`, held rows stay
  suggested/quarantined post-decision, no re-asked pile.
- Own obligations unaffected: obligation P/R and push
  volume/warranted do not regress from c31 (12/12, 1.0/1.0);
  cold_ignorer unchanged.
