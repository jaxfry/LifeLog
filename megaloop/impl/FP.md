# FP — brief completed-recurrence cleanliness

Branch `mega/impl-fp`, base `5ee7382` (integration-34).
Local/synthetic, nothing pushed. Gate **0/20** (no sim run in this
lane — exclusive window later; no reviewers). Scorer unchanged.

**Board one-liner:** FP done base 5ee7382: c34 stale traced to
completed-instance naming on 3 surfaces + stem-only series
identity; completed instance now never named in brief (open/twin,
missed-reminder closure-pending, inbox-top closure card all
suppressed, counts kept), next recurrence named only as evidenced
instance due after closed sibling and disambiguated
("Bring robot arm [2] parts to Coding Club"), closure
retirement/tombstones instance-aware (instance 1 closure never
retires instance 2), explicit completion predicate governs despite
reader due_expression; FP 6 + FM 5 + neighbours 65+42 green; sim
proof owed, gate 0/20.

## Trace (c34 evidence, stale typ 6/1, shared 2, cold 3/3)

- Typical p1 stale 6, sole distinct "Bring robot arm parts to
  Coding Club 1" (completed day 4, observed): days 6–7 the
  completed instance itself in `open_commitments` — no closure
  card was ever minted for it (row still `planned` at final), so
  BY/FM closure-pending scrub never engaged; days 10–13 instance
  2 (announced day 9, due day 11) named in `open_commitments`.
- Typical p2 stale 1: day 13 "Prepare union bargaining notes 2"
  in `unaccepted_due` (due day 14; instance 1 closure accepted
  day 8-ish). Legitimate next recurrence.
- Shared p1 stale 2: "Submit Physics lab report 1" in
  `missed_reminders` days 7–8 while its closure card was pending
  (created day 6, decided day 14). Open list was correctly
  scrubbed; missed naming keyed only on closed *status*, and the
  row was still `planned` awaiting verdict.
- Cold p1 stale 3 / p2 stale 3: closure card itself riding
  `inbox_review.top` ("Done? Stop tracking: Finish Calculus
  problem set 1" days 5–6, "…Buy lemon juice for cleaning" days
  6/8/9) plus one missed-reminder naming (physics 1, day 7).
  FM had explicitly left the ask surface nameable.
- Series identity root: `subject_match` drops digits, so closure
  retirement/tombstones treated "…Club 1" and "…Club 2" as one
  subject (evidence-time guard was the only thing saving a
  batch-announced next instance); and long titles bury the
  instance number past any truncation head, so "…Club 1"/"…Club 2"
  read identically in brief text. Cancelled stale was 0
  everywhere — FI/FM closure suppression held; this was
  completed-recurrence identity, as c34 reported.

## Fix (deterministic suppression / series identity)

Doctrine: the completed instance is never named in a brief, on
any surface; the next recurrence is named only as itself — an
evidenced row/card due after the closed instance — disambiguated.
State still waits for the owner's closure verdict; only surfacing
stops. Counts that are reliability/decision honesty (missed
count, inbox count) keep their numbers.

- `brief_quality.series_instance/series_verdict/
  series_display_title/apply_series_identity`: identity is
  (stem, instance number, due). Same number as a closed instance
  = the completed instance, suppressed however it resurfaces;
  different number due no later than the closed instance is not
  an evidenced future recurrence, suppressed; different number
  due after it names with the discriminator moved into the
  visible head ("Bring robot arm [2] parts to Coding Club",
  "Prepare union bargaining [2] notes"; short titles whose number
  already shows pass verbatim, stored titles never change, first
  three words intact). No closed sibling = title untouched.
- `mcp_server.compile_context_brief`: closed instances collected
  once (closed rows visible in scope + pending closure cards +
  tombstones) and applied at open/needs-review (before counts/
  admission/highlights/brief-line, so one identity everywhere),
  calendar-today, provisional `unaccepted_due` (before count),
  missed reminders, and inbox top. Missed naming now also
  suppresses closure-pending and tombstoned instances (FM keyed
  on closed status only); next-instance misses disambiguate.
  Closure/reinstatement verdict cards are never named as inbox
  top — the next live ask owns the top, the closure ask stays
  counted and decidable in the Inbox (supersedes FM's ask-surface
  residual). Subject brief inherits series identity inside its
  partition (closed siblings there only, never across the wall).
- `inbox.closure_subject_match`: closure retirement, tombstone
  record/deactivate/match, and escalation closed-label defence
  are instance-aware — both titles numbered and numbers differ
  means different instances, never the same work; a number on
  only one side still matches a restatement.
- `inbox.review_source_obligation_claim`: an explicit closure
  predicate in the quote ("Completed today: X. No longer
  outstanding.") governs even when the reader attached a due
  expression (the completed instance's own due date restated) —
  that shape minted no closure card in typical p1. A bare
  completed read with a future due and no governing predicate is
  still the misclassified-live-obligation shape.

Residual, stated: recent-capture snippets/threads are evidence
recap, not obligation assertion, and were not a c34 stale path;
they are not scrubbed here. Push titles unchanged (brief
cleanliness lane; push S1 naming of a next instance is correct
as-is).

## Tests (targeted, borrowed venv; no sim)

- New `server/tests/test_megaloop_fp_completed_recurrence.py`:
  **6 passed** (display discriminator, verdict
  suppress/disambiguate/future-only, apply, instance-aware
  closure/tombstone match, end-to-end compile: completed +
  closure-pending instances nowhere in brief blob, next instance
  disambiguated due-tomorrow, missed count kept/naming empty,
  top = live ask with closure card counted; explicit completion
  with due_expression mints closure card for the exact row).
- FM file updated to FP doctrine (closure card title absent from
  brief blob): FP+FM **11 passed**.
- Neighbours: BY+AD+AJ+EX+FG+FI+brief_quality+escalation
  **65 passed**; subject walls+AP+DR+wake+completeness+CZ2
  **42 passed**.
- Ruff on changed files: 2 SIM114 (inbox pre-existing; inbox-top
  elif chain, left readable rather than combining await branches).

## Exclusive-window sim must-prove (not run here)

1. Typical/ignorer/shared/cold cells: brief_cleanliness PASS
   stale 0 non-vacuous (c34 typ 6/1, shared 2, cold 3/3), with
   brief named/push S1 held — next recurrences (robot 2, union 2)
   must still name/count toward due recall disambiguated, not
   vanish into overflow.
2. No regression: dup obligations 0, wrong merges/409 0, shared
   leak 0, counts exact (closed excluded, live counted, missed/
   inbox counts unchanged in shape).
