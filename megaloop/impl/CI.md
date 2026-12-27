# CI — one ratification card, wired to every existing proposal (c15)

Base `mega/impl-ci @8f9207f`, local/synthetic only, no push. Input:
REAUDIT-c15 ranked #1 (proposals with no ratification surface), AU/AZ/
BX/BO. No new inference: every card is an existing lane's proposal, and
every tap routes back to that lane's existing decision service.

## What a user meets now

- **One card component** (`web/src/components/RatificationCard.jsx`):
  plain-words sentence, evidence lines, detail lines (shifts, snippet),
  "Right: … / Wrong: …" consequences, silence line, Right/Wrong/Not now
  as min-h-14, text-lg taps with aria-labels carrying the consequence,
  focus rings, text-xl/2xl heading. Extra choices only where the lane
  needs them: roster row pick ("I'm Robin Ashford" IS the Right tap),
  attribution "Not sure".
- **Today** shows at most one card (one-card budget kept; the old
  life-map-only card is deleted, its proposals ride this card).
  Priority: school > attribution > roster > timetable > structure.
- **Inbox** shows all cards above review items (empty state no longer
  claims "nothing needs you" while cards wait), plus a roster door:
  paste roster text or pick a saved, already-read capture/photo, which
  proposes via the existing AZ endpoint and applies nothing until the
  card is answered. Unreadable roster: sentence shown, no card with a
  Right tap that could only fail.
- **Student**: school proposal is visible on Today/Inbox while School
  nav is still hidden (the c15 dead end). Right activates + links
  evidence (AU), Wrong sticks until new evidence, Not now snoozes 7d,
  silence leaves school off. Timetable cards follow once active.
- **Nurse**: stored roster proposal cards with shift lines (times not
  read are said so, never invented), rotation-change sentence,
  projected shifts flagged unapplied, row choice, Wrong drops +
  records the proposal id, Not now snoozes.
- **Attribution**: guessed person + evidence + snippet; Right/Wrong are
  explicit batch corrections (stick, proposal cleared, re-propose
  refused by AZ/BX machinery), Not sure keeps quarantine explicitly,
  Not now snoozes the ask while quarantine holds.
- **Structures/model**: life-map proposals (sensitive-gated, ask-ledger
  charged in `build_life_map`, BO model structures included) card as
  Right=ratify / Wrong=not_real / Not now=existing snoozing defer. The
  school activation structure is excluded here — one ask, once.

## Backend (only what was missing)

- `GET /ratification/proposals`, `POST /ratification/proposals/decision`
  (`services/ratification.py` + `api/ratification.py`), owner JWT only
  (never a scoped grant: cards carry snippets/roster rows). Listing
  triggers only existing checks (AU evidence proposal, AU timetable
  inference) the same way their own endpoints do; listing applies
  nothing. Decisions validate kind/decision, recompute attribution
  guesses server-side, and fail closed: sealed subject partitions are
  neither carded nor decidable (snippet never leaves the wall),
  other users' proposals invisible/indecidable.
- Deferrals that didn't exist: school snooze, timetable
  `deferred_until` (preserved across re-inference), roster defer/reject
  record, attribution defer (also honoured by the AnyLife queue).
- Two stickiness bugs found by the new tests and fixed:
  `build_life_map` ignored `snooze_until`, so a deferred structure was
  re-asked next load; timetable proposal dicts mutate in place inside
  the JSON pattern, so SQLAlchemy skipped the column in UPDATEs —
  defer/reject/ratify status didn't persist across sessions
  (`flag_modified` in infer/decide/defer).

## Tests (synthetic; borrowed venv/node_modules, load-starved VM)

- Backend `tests/test_ratification_ci.py`: **8 passed** across runs
  (school card before nav + Right activates; Not now/Wrong never
  activate; timetable card + defer + Right creates pattern; roster row
  choice + Wrong drops; attribution correction sticks + defer holds
  quarantine; sealed partition never carded/decidable; structure
  defer not re-asked; cross-user invisible). First full run 6/8 — two
  fixture errors (subject kind, term_id NOT NULL), fixed; the
  timetable defer failure was the real `flag_modified` bug above.
- Backend regression: school_activation + AZ frontdoor + anylife
  surface + onboarding_k **26 passed**. Ruff clean on touched files.
- Web `RatificationCards.test.jsx`: **7 passed** (school on Today
  one-tap, Not now, roster row pick, attribution Not sure, roster door
  paste, Inbox honesty, failed answer). Regression TrackerPixels +
  Dashboard **8 passed**; eslint clean on touched files. First web run
  OOM/timeouts under parallel-lane load (load avg ~20), rerun green
  with capped heap + longer test timeout. Full suites not run.

## Honest gaps

- iOS untouched (still uncompiled, c15 blocker #3); voice ratification
  unchanged (grant transport already existed).
- Roster photo path needs the capture already OCR-read; no auto
  roster detection from captures (that would be new inference).
- Attribution cards cap at 10 per list; legacy default-self captures
  (BS row 23) can fill that queue ahead of roster/timetable in Inbox
  order (Today priority still puts school first).
- Welcome mock (c15 #2) not touched by this lane.
