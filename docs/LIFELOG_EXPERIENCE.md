# LifeLog: history that becomes useful understanding

LifeLog receives observations from many sources: computer activity, messages,
documents, photos, recordings, notes, and future devices and integrations. Its
promise is to preserve a person's history, make it understandable and searchable,
connect it across time, and use it to help. Manual capture is one input, not the
product's organizing principle.

The daily experience has three connected surfaces:

1. **Your day:** readable, chronological history across sources. Interpretations
   sit alongside their original observations. Unprocessed records remain visible.
   Plans and observed activity remain distinguishable. Search spans the archive.
2. **Ongoing subjects:** projects, people, ideas, work and questions drawn from
   shared memory. A subject can matter without becoming a task. Established
   identity joins its history; unresolved references remain separate. Opening a
   subject shows observations, evidence, known work and unanswered questions.
3. **One continuing assistant:** return to previous conversations, ask about a
   moment or subject, and carry context into the question. Remembered observations
   support answers; explicit user actions drive changes through existing services.

After any capture, show the actual persisted understanding and its evidence,
including partial results and remaining processing. Do not generate another model
summary merely to display records the system already has.

Implementation uses existing Events, Captures, TimelineEntries, MemoryClaims,
evidence and conversations. These are base Capabilities. Source adapters continue
to own acquisition and proprietary normalization; none of these surfaces require
a particular extension or life area. No parallel memory store or schema is needed.

This increment connects history, subject inspection, capture understanding and
conversation continuity in the web application. It does not claim new sensor/email
connectors, autonomous research, or learned long-term behavior. Those should enter
through the same contracts and earn their place through useful daily outcomes.

## Implemented experience

- Home brings today's history, ongoing subjects, recorded work, capture and
  continuing conversations together. It is not a task-only dashboard.
- Timeline combines independently loaded original observations and interpreted
  activities. Linked source events are inspectable within their interpretation;
  remaining records stay visible. Matching adjacent app/browser/status samples
  are compacted for display only, without inferring continuous work or duration.
  Day queries include overlapping activities and entries with no end time.
- `/memory` lists subjects across shared claims. `/memory/:id` shows exact
  subject history, current linked commitment statuses, evidence and recorded
  questions. Only established entity identity joins multiple observations.
  Unresolved references keep their own stable claim links. The update composer
  preserves an explicit subject reference as new source evidence.
- `/search` searches the shared archive through existing retrieval, including
  captures, files, events, conversations and interpretations that are indexed.
- `/captures/:id` opens the original, media previews/downloads, actual persisted
  understanding, evidence and recovery controls. The same feedback appears after
  text, photo, audio or file capture. AI failure does not hide the original.
- Chat restores persisted conversations, their citations, privacy mode and area.
  Earlier turns and older conversations can be loaded. Requests use stable IDs
  for retries. Changing accounts clears cached personal views.

Read-only `/experience` endpoints supply paginated subjects, capture understanding,
conversation summaries and conversation pages. They reuse existing owner and
disclosure checks. Exact subject inspection shares `inspect_situation` with the
assistant. No migration or extra AI request is needed to render these views.

## Review handoff

Frontend production build and ESLint on changed frontend files passed. Changed
Python files passed syntax parsing. Ruff could not run because its executable
is absent from this environment. No automated tests were added or run for this
increment, as requested. The changes have not been deployed or validated against
a live archive.

Subject lists page through recent interpretations and support archive-wide literal
search; subject detail currently shows at most 100 observations. Interpretation
quality and identity resolution still depend on the existing pipeline. Existing
older history is not silently reinterpreted. Search exposes up to 40 ranked matches.
New connectors, continuous learning from outcomes and autonomous investigations
remain separate work; these views do not imply those capabilities now exist.
