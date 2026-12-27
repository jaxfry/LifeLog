# CV — roster discovery + ratification queue priority (c16)

Base `mega-impl-cv @945a30a` (integration-15), local/synthetic only, no
push. Input: REAUDIT-c16 ranked #3 (nurse roster discovery buried in
Inbox paste/pick) + #7 (attribution queue ordering), CI honest gaps
(attribution cap 10, legacy default-self fills queue ahead of
roster/timetable), AZ roster machinery, BN proposal-only discipline.

## What a user meets now

- **Photograph a roster like anything else.** When a saved photo/scan/
  file capture has been read and is roster-shaped, listing proposals
  auto-proposes it (same trigger contract as the existing school/
  timetable checks). The card lands on Today (priority #2, under
  school) and Inbox with plain evidence: "LifeLog noticed this in a
  photo you saved on <date> and read. You didn't have to label it."
  plus the structural reason, shift/row lines, never-invented times,
  and row pick ("I'm Robin Ashford") as the Right tap. Proposal only:
  listing creates zero commitments; ratify is still the only apply
  path; Wrong drops and sticks; Not now snoozes 7d.
- **Roster-shaped is structural, no job vocabulary**
  (`roster.roster_shape_evidence`): a multi-person grid (>=2 named
  rows of dated codes), the document's own legend used on >=2 dated
  shifts ("N = 19:00-07:00"), or >=4 dated time ranges with one
  window repeating >=3 times. Bare codes with no legend never
  auto-propose (a homework list parses as dated "shifts" — that shape
  stays manual-door only), and one-off appointments fail the repeat
  bar. Typed notes are not auto-scanned; paste/pick door remains.
- **Discovery guards, fail-closed**: existing stored proposal never
  overwritten (manual door wins, defer stays snoozed); only owner's
  own document captures — other-actor and sealed-partition captures
  skipped; rejected proposal ids, already-ratified identical rosters,
  and captures already checked at their current text (bounded marks
  on the profile, text-hash keyed so a re-read can re-qualify) are
  never re-asked. One roster ask at a time; scan bounded to newest
  50 read document captures.
- **Door surfaced without burying**: Today shows a compact one-line
  roster door (expands to the full paste/pick door) whenever no
  roster card is visible — not a second ask, one-card budget intact.
  Inbox keeps the full door under the cards; door copy now says
  photographing works. Capture save invalidates
  `ratification-proposals`, so a freshly read roster can surface on
  Today without a manual refresh hunt.
- **Attribution no longer starves the queue**: priority is now
  school > roster > timetable > attribution > structure (was
  attribution second). Attribution cap 10 -> 3 per list; genuine
  quarantine (proposal/unknown/other) first, oldest first; legacy
  default-self (owner/self, no proposal) fills at most 1 slot.
  Payload carries `attribution_waiting`/`attribution_shown`; Inbox
  says "N more whose-is-this questions waiting — they surface a few
  at a time…". Sealed partitions are neither carded nor counted.
  Ask budget: Today still one card; structure asks still charged in
  `build_life_map`; roster discovery adds at most one proposal.

## Tests (synthetic; borrowed venv/node_modules, load-starved VM)

- Backend `tests/test_roster_discovery_cv.py`: **6 passed** — shape
  gate (grid/legend/repeating ranges yes; homework/appointments/bare
  codes no), photographed grid auto-proposes with evidence + row
  pick, applies nothing, Right applies 2 shifts, no re-ask after
  ratify; non-roster/other-actor/typed-note never auto-propose;
  defer snoozes without duplication, Wrong sticks; manual proposal
  not overwritten; flood test (12 legacy + 2 genuine + roster photo):
  roster first, attribution capped 3, genuine before legacy,
  waiting=15/shown=3. First run 5/6 — waiting count was 15 not 14
  (roster photo itself is default-self; test corrected, behaviour
  intended).
- Backend regression: ratification_ci (8) + az_anylife_frontdoor (5)
  — **19 passed** combined with CV.
- Web `RatificationCards.test.jsx`: **9 passed** (7 CI + compact
  Today door expands; roster card replaces door, Inbox waiting line,
  roster above attribution). Regression TrackerPixels **7 passed**.
  eslint clean on touched files; no ruff binary in borrowed venvs
  (py_compile clean). Full suites not run.

## Honest gaps

- Discovery runs on proposal listing, not at OCR completion: the card
  appears next Today/Inbox load after the capture is read (capture
  save now invalidates the query). No push/receipt-time card yet.
- Single-row bare-code roster photos (no legend, no grid) still need
  the manual door — deliberate false-positive guard, stated above.
- Attribution waiting count is bounded by the existing 1000-capture
  scan (now oldest-first for queue fairness).
- iOS untouched (uncompiled, c16 blocker #1); voice unchanged.
