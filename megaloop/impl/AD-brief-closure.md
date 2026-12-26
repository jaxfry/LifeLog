# Megaloop CYCLE6 impl AD — brief admission/trim + closure + lemons

Branch `mega/impl-ad`, base `a37bc28` (integration-5). Local/synthetic
only, nothing pushed. Source: `megaloop/sim/RESULTS-c2.md` findings 4–5.

## Diagnosis (from c2 evidence, not the gate table alone)

- **Due recall 0.29–0.56, tokens 311–391**: the wake (compact) brief
  admitted open commitments oldest-overdue-first, capped at 16 named.
  By day ~14 the ancient-overdue pile filled every slot; due-today/
  tomorrow lines were shortened to 12–16-char stubs (`Finish Calcu…`)
  or dropped to overflow, while the adaptive cap ballooned to
  1600+140 chars (~435 tok) to fit the pile plus 3 missed-reminder
  detail entries (~330 chars of UUID refs). More brief, less of it due.
- **Cancelled obligation open everywhere**: the cancellation
  announcement is read as a *statement* claim
  (`Cancelled, no longer required: Attend cancelled vendor webinar`)
  with no proposed action/title, so `review_source_obligation_claim`
  returned `None` before the cancellation-card path. The card path
  itself was fine; it was unreachable for statement-shaped closure.
- **Ended facet briefed 16–18d**: the dead facet was asserted via
  stale overdue commitment titles (`Send Acme lo…`,
  `Bring soccer team snack roster 2`) named daily, not via the
  structures section (compact has none). Separately, ratified
  structures stayed brief-eligible until 45d dormancy
  (`STALE_DAYS`), far past the 7d lemons gate.

## Changes

### Brief admission/trim, obligations-first (`brief_quality.py`, `mcp_server.py`)

- New admission groups: due_today > due_tomorrow > overdue_recent
  (≤7d) > later_soon > overdue_ancient (>7d) > later/dateless
  (`admit_obligations`). Named cap grows past 8 only for urgent lines
  (today/tomorrow/recent-overdue, max 12), never for the ancient pile.
  Ancient overdue is **counted, not named** in the wake shape
  (`ancient_cap=0`), at most 2 names in the full brief; overflow
  counts per bucket as before. Display order unchanged
  (recent-overdue, today, tomorrow). Shaped commitments
  (interval/threshold/invoice state) never decay as ancient.
  Needs-review admission uses the same order.
- Full-brief highlights name recent overdue only (most-recent first);
  ancient overdue is a counted line / overflow, so it cannot push
  due-today lines past the 8-line spoken cap or assert ended facets.
- Compact trim reordered obligations-first: needs-review detail,
  missed-reminder detail beyond the first, awaiting-sync sentence
  (count stays), far/dateless obligations, calendar detail,
  unaccepted titles beyond the first, redundant counts/metadata, and
  last missed detail all yield before any due name. Tomorrow then
  recent-overdue names drop **whole, counted**, before any
  due-today/tomorrow title is shortened; shortening floor is 20
  chars and never touches due-today/tomorrow titles at speakable
  budgets (tiny explicit budgets keep B9 max-lines behaviour).
  Far obligations yield before today's calendar.
- Adaptive wake cap hard-capped at **1200 chars (~300 tok)**;
  awaiting-sync no longer raises it. Heavy mornings (8 due today)
  still name every due-today line whole inside the cap.
- Full-brief `trim_brief`: ancient overdue yields (counted) before
  needs-review/unaccepted titles, despite its protected due date.

### Cancellation closure detection (`inbox.py`, `escalation.py`, `reading_memory.py`)

- Deterministic `closure_candidate(text)`: narrow patterns where a
  closure predicate governs the candidate (`Cancelled: X`,
  `cancelled and no longer required: X`, `X has been cancelled`,
  `Done:/Completed today: X`, `X has ended`). A title merely
  containing the word (`Attend cancelled vendor webinar is due …`)
  is a live announcement, not a closure — pinned by test.
- Statement/no-title claims now reach closure detection in
  `review_source_obligation_claim`: candidate matched against open
  commitments with the existing graded matcher; confident/uncertain
  surfaces the same deliberate single-decision cancellation card
  (bulk-blocked, accept cancels + retires reminder, reject keeps
  tracking). No tracked match → no card. Reading-memory safety net
  routes statement claims with closure language (plain statements
  stay memory).
- Action-shaped path: cancellation language is judged on the quote
  with exact title occurrences stripped, so a restated announcement
  whose title contains "cancelled" no longer risks a cancellation
  card; closure-shaped titles (`Cancelled: X`) still count.
- Cancellation cards preview as the tracked work (not
  source-unavailable) and are excluded from ignored-Inbox escalation
  (a pending closure decision is not an unaccepted deadline).

### Structure end/dormancy brief exclusion (`inference_wiring.py`, `inbox.py`)

- `brief_structure_payload(..., now=...)` (brief caller passes its
  compile time) excludes ratified structures that are ended-likely,
  ended-announced, valid-until-past, or evidence-stale >7d
  (`BRIEF_STRUCTURE_EVIDENCE_DAYS`), unless a dormant confirmation
  refreshed them within 7d. State dormancy (45d) is unchanged; the
  life map and search still show the structure — only unprompted
  present-tense briefing stops.
- An explicit `X has ended` announcement stamps
  `pattern.ended_announced_at` on the label-matched structure
  (label-contained match only), excluding it from the brief
  immediately; state still waits for the user's dormant-ask verdict.

## Tests

New `server/tests/test_megaloop_ad_brief_closure.py` (17 tests):
admission vs ancient pile, c2 day-28 compact shape (today/tomorrow
whole, ancient counted, ≤300 tok), heavy morning 8×due-today ≤1200
chars, wake/full brief ancient counted-not-named, closure-candidate
cases incl. live-announcement false positive, statement cancellation
→ card → accept → cancelled + brief clean + preview/escalation
behaviour, no-match no-card, structure staleness/ended exclusion,
ended-announcement stamp.

Regression batches run (experiment venv, no uv in this worktree):
brief_quality, brief_completeness, wake_brief, finalfix_b15,
recall_brief_b14, inference_wiring, integration2_megaloop,
escalation_guard, today_completeness, commitments, inbox_trust,
context_and_inbox, loop_c1/c2 integration, megaloop_verify_c3_packs,
reading_memory — all passing after two fixes the batches caught
(calendar-vs-far-obligation trim order; one scoping test now compiles
at fixture time because stale-evidence exclusion is intended).
Ruff clean on touched files.

## Not claimed

- Sim not rerun: due-recall/token/lemons gate movement is predicted
  from the c2 evidence shape, not measured. Cycle-3 sim is the proof.
- Ignorer actor still gets no closure (card requires a decision) —
  that is finding 1 (ratification gating), a different lane.
- A rejected cancellation card stays rejected; the obligation remains
  tracked by user decision, by design.
