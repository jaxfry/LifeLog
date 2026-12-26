# T — Kill tracker pixels + nav/Today collapse (Cycle 4)

Branch `mega/impl-t`, base `76d0f0c`. Web only; no server/API/schema
change. Every data field still arrives and is stored exactly as before —
only the judgment surfaces are gone. Addresses REAUDIT-c3 ranked #2/#3
(items 7, 8, 12, 16, 18, 26, 30).

## Killed

- **Productivity N/10** (`DailySummaries.jsx`): whole stat-card grid
  removed (score, mood emoji, activities count). Mood survives as one
  plain sentence ("The day felt tired."); summary/activities/open-loops
  text unchanged.
- **Overdue counts + red grading**: School stat cards (Open work count,
  Overdue count, Best next step) deleted; overdue rose border/text on
  work cards neutralized; "What needs attention"/"Nothing urgent" →
  "Open schoolwork"/"Nothing open right now." `overdue_count`/
  `is_overdue` still in payloads, used only for due-date ordering on
  Today (renamed `isDueByToday`).
- **Minutes/capacity self-report**: School "Minutes worked"/"Log work"
  → "I worked on it" (no number); effort estimate display + AddWork
  min/max estimate fields removed (still sends `null`s); breakdown
  `estimated_minutes` and progress `amount/unit` no longer rendered;
  WorkDetail Minutes input + "Time logged so far" removed, progress
  posts `{note}` only (server defaults amount/unit); "Suggested start ·
  N min" → "Suggested start" (Today + School). Capacity copy gone;
  `daily_capacity_minutes`/`planned_minutes`/`block_minutes` remain
  invisible API defaults so planning/focus data is unchanged.
- **Focus-session chrome**: layout header "Continue focus session →"
  and its 10s poll deleted; School banner "FOCUS SESSION / N minute
  intention" → "WORKING ON"; WorkDetail "Finish focus block" →
  "Finish for now". Starting/finishing work itself still works.
- **Study plan grid → brief sentence**: one line ("A possible time for
  X: <when>." + Keep that time) and a quiet "Suggest times for the
  week" action. No block list, durations, or capacity rationale.
- **Today surveillance confetti**: LiveDayPulse ("X tracked
  automatically today", observation count, per-app durations) and the
  Ask/recent-chats section removed from Today (data still in Timeline;
  Ask is a primary nav door). Today = hero capture, one life-map
  ratification card, Up next, calendar, Today's story/return points.

## Nav collapse (`Layout.jsx`)

Four primary doors: **Today, Capture, Ask LifeLog, Things to do**.
Everything else under one closed "More" disclosure (opens only when
the current route lives there). Extensions/Data Explorer/Daily
Summaries/Analytics render only behind a **Developer tools flag, off
by default** (`localStorage lifelog:developer`, toggle inside More);
routes still work by deep link. Inbox badge query + badge rendering
deleted entirely — no count is fetched for nav.

## Life-map proposals on Today

New `LifeMapProposalCard`: at most **one** proposal under the hero,
confidence in words, evidence summary, Right/Wrong/Not now one-tap
(same `lifemapAPI.decide` as LifeMap page), link to full life map.
Empty/error renders nothing — no homework empty state. LifeMap page
keeps the full draft; Today is now a ratification home, Inbox is not.

## Inbox: no badge, consequences framing

- Header: "Only when it matters" — only things where getting it wrong
  changes what LifeLog does; "nothing here is counting down."
- Today surfaces a decision only for consequence kinds
  (`missed_reminder`, `capture_processing_failure`); generic decisions
  no longer banner. "N waiting", "N decisions waiting", "Inbox clear",
  and missed-reminder counts all removed.
- Bulk: "Track all N clear obligations" → "Track the clear ones";
  success copy count-free. Capture-failure attempt count removed.
  Empty state: "Nothing here needs you."

## Confidence % → words

New `utils/confidenceWords.js` (≥0.85 "I'm fairly sure…", ≥0.6 "I
think this is right, but it is worth a check", else "I'm not sure…").
Inbox obligation preview was the only confidence-% surface; it now
renders words. Numeric confidence stays in data.

## Tests

- New `TrackerPixels.test.jsx` (7): confidence words; nav = 4 doors,
  More closed, developer off→on; Daily Summaries renders no
  Productivity//10 with score in payload; Inbox words + count-free
  bulk; proposal card shows one + ratifies, renders nothing when
  empty; School with `overdue_count: 3` renders due work with no
  overdue/minutes/capacity/study-plan pixels + plan sentence.
- Updated tests that encoded the old surfaces: Dashboard (consequence-
  only, no count), FirstUse (More nav + 4 doors, tracked-time absence,
  no conversations fetch on Today, inbox empty copy), WorkDetail
  (no Minutes input, "Finish for now").
- Full web suite: **42/42 passed** (`vitest run --testTimeout=30000
  --maxWorkers=2`). At default 5s timeout/parallelism on this 1.5-CPU
  box, 3 unrelated typing/timeout flakes appeared (different tests
  each run, scrambled keystrokes); they pass with the longer timeout.
- ESLint clean on touched files; `npm run build` succeeds.

## Not done / residual

- Analytics pie-chart share % remains (composition, not confidence;
  now developer-flagged). Settings reminder maze, Sources OAuth form,
  iOS — other lanes/items, untouched.
- `planned_minutes: 15` / capacity defaults are still sent to APIs as
  internal defaults; if the server later makes them optional, drop
  them there too.
