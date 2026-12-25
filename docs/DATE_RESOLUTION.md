# Date resolution

Deterministic resolution of date phrases people actually write on boards,
in `server/app/services/date_phrases.py`. The model locates a verbatim
phrase in evidence; this module owns calendar arithmetic. Uncertainty is
explicit — never a silent dateless task, never a silent guess.

## Status model

Every resolution (`DateResolution`, via `resolve_date_phrase_detailed` /
`resolve_obligation_deadline_detailed`) carries `status`, `flags`,
`candidates` (local ISO dates considered), and `reason`:

| status | meaning | date committed? |
|---|---|---|
| `resolved` | one defensible date | yes |
| `past` | one defensible date, already past at capture (`past_due` flag) | yes, flagged; no past reminder is scheduled |
| `ambiguous` | several defensible readings (numeric `1/9`) | provisional nearest-future reading, flagged with all candidates, so a reminder fires early rather than never |
| `conflict` | phrase contradicts itself (weekday vs month/day, relative vs explicit) | **no** — both candidate readings surfaced for review |
| `unknown` | no defensible reading | no — explicit needs-review |

`needs_review` (status ≠ `resolved`) means "surface to the user", not
necessarily "block tracking": ambiguous/past obligations track with their
flag visible; conflict/unknown block auto-tracking into Inbox review, and
if approved anyway the obligation keeps `date_status`/`date_flags`/
`date_candidates`/`date_needs_review` plus `original_due_phrase` in its
`data`. The same fields ride on source-obligation Inbox payloads (with a
human line from `describe_resolution` in the summary, so the parsed date is
visible before accept), note-action review payloads/summaries, academic
proposals, claims (`time_status`/`time_flags`/`time_candidates`), and
workload items.

## Rules

- **Abbreviations**: `Jan`/`Jan.`/`Sept.`/`Fri`/`Thurs`, any case, ordinal
  suffixes (`Jan 8th`), day-first (`8 Jan`, `8th of Jan`), explicit years
  (`Jan 8, 2027`, `Jan 8 '27`), numeric (`1/9`, `1/9/2027`), ISO, and
  weekday+date (`Fri Jan 8`) all resolve.
- **Year inference** (no explicit year): capture year, unless that date is
  >120 days before capture, then next cycle. `Jan 8` photographed Dec 24 →
  next January. `Dec 18` photographed Dec 24 → six days past, flagged
  `past`, *not* rolled a year. An explicit year is never rolled.
- **Weekday agreement**: weekday is checked against the resolved
  month/day (after year inference). Agreement resolves (`Fri Jan 8` →
  2027-01-08, a Friday). Disagreement is `conflict` with candidates
  [month/day reading, nearest named weekday to it] — neither token wins
  silently. The year is never rolled just to satisfy a weekday.
- **Numeric dates**: both month/day and day/month readings are considered.
  One valid reading (or both agreeing) resolves; a weekday that matches
  exactly one reading disambiguates (`Sat 1/9`). Otherwise `ambiguous`
  with provisional nearest-future reading (most recent past if none is
  future) and both candidates.
- **Relative**: `today`/`tomorrow`/`tonight`, bare/`this` weekday = coming
  occurrence including today, `next <weekday>` = coming occurrence or +7
  if that is today, `in N days/weeks` (digits or number words, `in a
  week`), `this/next weekend`, `this/next week` and `end of week` = that
  week's Sunday, `end of month`. A relative expression contradicting an
  explicit date or weekday in the same phrase is `conflict`.
- **Model normalization**: `due_expression` must remain verbatim inside
  `deadline_quote` (grounding guard unchanged). The model may additionally
  propose `due_expression_normalized` expanding abbreviations. It is only
  consulted when the verbatim phrase doesn't resolve cleanly, only when
  every component it asserts (month/day/year/weekday/relative word) is
  already present in the verbatim text (`normalized_is_grounded`), and its
  use is flagged `model_normalized` with the original uncertainty kept.
  A clean verbatim resolution always wins; an ungrounded normalization is
  flagged `normalized_rejected` and ignored. Verbatim quote stays evidence.
- **OCR fallback** (`local_ocr.dated_lines`): abbreviated, past, and
  ambiguous `due …` lines are suggested into Inbox review (flagged there);
  conflict/unknown lines are not suggested.

## Captured 2026-12-24 10:00 America/Vancouver

| phrase | result |
|---|---|
| `Fri Jan 8` | 2027-01-08, resolved |
| `Jan 13` | 2027-01-13, resolved |
| `1/9` | 2027-01-09 provisional, ambiguous (also 2026-09-01) |
| `Dec 18` | 2026-12-18, past |
| `Jan. 8` | 2027-01-08, resolved |
| `Jan 8, 2027` | 2027-01-08, resolved |
| `next Tuesday` | 2026-12-29, resolved |
| `tomorrow` | 2026-12-25, resolved |
| `Mon Jan 8` | conflict, no date (2027-01-08 or 2027-01-11) |
