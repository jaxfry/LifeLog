# Where LifeLog should invest next

12 December 2026 · Product research and proposed personal pilot

**Make it possible to put something down for weeks, come back and continue correctly in under a minute.** Start with one assignment and one personal project. The minute is a target to test. The longer-term asset is an owner-controlled account of what happened, what changed and why a particular conclusion still holds.

This builds on the [experience brief](LIFELOG_EXPERIENCE.md) and [earlier study of personal agent workflows](MODERN_AGENT_WORKFLOWS.md). It assumes the goal is personal use across life stages, with School as the first demanding case. No customer interviews or real-life usage records were available for this analysis.

## A concrete product decision

Imagine this sequence. On Monday you save the chemistry instructions and stop halfway through the graph. On Wednesday you paste an update from the teacher. On Thursday you open the assignment.

> **Chemistry report · You stopped at the graph**
>
> Your Monday note says the measurements are in the spreadsheet. The teacher's Wednesday update says the graph needs error bars. It also lists Friday as the deadline. Your saved deadline is Thursday.
>
> **Open spreadsheet** · **Compare deadlines** · **See teacher’s update**

This is a proposed interaction. The link requires evidence identifying the spreadsheet and permission to open it. A pasted update is user-supplied evidence. The existing deadline stays in effect until the discrepancy is resolved. If the update merely says the class *discussed* a deadline on Friday, omit the proposed deadline altogether.

The same behavior should work when you reopen a balcony project months later. Show the last design choice, the newly arrived part specification and the drawing you were using. If you were only reminiscing about building it with a friend, keep the memory available without inventing a project to manage.

**The test of value is whether you can do the next thing without reconstructing the story.** A user who opens the right file immediately and leaves LifeLog has succeeded.

## What changed in the AI landscape

| Evidence | Implication for LifeLog |
| --- | --- |
| [Google Daily Brief](https://blog.google/innovation-and-ai/products/gemini-app/next-evolution-gemini-app/) combines mail, calendar, priorities and follow-ups. [ChatGPT](https://help.openai.com/en/articles/10291617-scheduled-tasks-in-chatgpt) supports scheduled and eligible event-triggered tasks. [OpenAI’s release notes](https://help.openai.com/en/articles/6825453-chatgpt-release-notes) describe moving Pulse updates into tasks. | A daily summary is an easy baseline to compare against. Test whether LifeLog helps at the moment someone returns. A product change alone says nothing about users' reasons for adopting or abandoning a feature. |
| [Granola Briefs](https://www.granola.ai/blog/briefs-prepare-you-for-your-next-meeting-as-you-join) places prior context in the meeting note as the meeting begins. A [controlled programming study](https://www.microsoft.com/en-us/research/publication/evaluating-cues-for-resuming-interrupted-programming-tasks/) found that automatically generated cues helped people resume work. | Opening a specific task, file or subject is a strong, inexpensive timing signal. Test this in school and everyday life before attempting to predict intent from passive device activity. |
| [OpenAI describes background memory consolidation](https://openai.com/index/chatgpt-memory-dreaming/). [Screenpipe](https://docs.screenpi.pe/mcp-server) makes local screen and audio records searchable from multiple assistants. | Keep model providers replaceable. Invest in the portable history, corrections and source permissions that should survive a model or client change. Revisit broader capture only when missing evidence repeatedly blocks a useful result. |
| [From Recall to Forgetting, Findings of ACL 2026](https://aclanthology.org/2026.findings-acl.1337/) found agents frequently relied on invalidated memories. | A kept answer can become stale. Preserve its historical source, reevaluate the current answer after updates and make corrections survive a resync. |
| [LifeTrail](https://arxiv.org/abs/2612.09085) reports a substantial gap between retrieved and hand-selected evidence. Its more elaborate retrieval improved some questions and hurt updated facts. [MemoProAgent](https://arxiv.org/abs/2610.22671) separately tests having the right evidence and choosing when to intervene. | Evaluate retrieval, interpretation and timing separately. Before switching models, rerun a failed case with the correct passage supplied. If that fixes it, work on retrieval first. |
| In a [ten-day Memoro 2 field study](https://arxiv.org/abs/2611.41402), ten older adults valued many recalls but avoided recording some of their most sensitive interactions. | Voluntary notes, photos and precise source connections matter. Ask about moments where help was missing, including cases with no trace in the system. |

The last two rows reference recent preprints. LifeTrail uses multiple-choice questions, MemoProAgent uses video-based scenarios and the field study is small. None establishes a productivity gain for this pilot. Vendor documentation establishes feature availability or direction, not comparative effectiveness.

## What the current build can teach us

The current working tree includes [web question links](../web/src/components/QuestionLinks.jsx) and [iPhone question connections](../ios/LifeLog/MemoryDetailView.swift). The [return selector](../server/app/services/experience.py) prioritizes a recent subject with history. The [workload service](../server/app/services/workload.py) independently suggests a next step. [Today](../web/src/pages/Dashboard.jsx) can therefore show a returning subject, a possible answer and a suggested task about three different things. The person must still decide which matters.

I ran the [question matcher](../server/app/services/question_recall.py) through the local HTTP API using isolated SQLite fixtures. The 16 examples were deliberately chosen after reading the code. Each question was followed by one note. I labeled whether the note directly answered the question as a report, independent of whether that report was verified.

- Four of nine direct answers appeared. Five were missed, including a deadline expressed with different wording.
- Four of seven passages that did not answer the question also appeared. The system correctly labels matches as possibilities. Even a tentative match costs attention.
- An old question and a new exact answer paired on Today with 63 newer unrelated question captures. With 64, the pair disappeared from Today but was available when I reopened the old question. Reversing the order also mattered. An old answer and a new question paired in detail but stayed off Today.

These are diagnostic examples of one deterministic feature. They measure neither overall assistant quality nor real-world error rates. The [replay appendix](QUESTION_RECALL_PROBE.md) records every example, the timing checks and the method.

The practical problem is twofold. A passage may repeat the right words while expressing the wrong relationship. A useful match may also fall outside the recent window. A better language model can help with the first problem only when it receives the evidence.

## Recommended build order

### 1. Make the current task easier to resume

Start on the web work detail screen, then reuse the same response in subject detail and on iPhone. Put the last verified or explicitly reported state, one consequential change and a link to the exact original beside the existing next step. Use the latest meaningful user progress or explicitly recorded visit as the comparison point. If neither exists, use absolute dates and avoid claims about what the person has seen.

On Today, prefer an imminent consequence with a reliable date, then a newly answered explicit question, then a returning subject with a useful change. Let explicit user intent override that order. Test a single lead item, with the rest accessible on demand. Keep capture available, keep explicit reminders independent, and leave the space empty when evidence is weak. A silent day can be a success.

### 2. Improve matching in two separate steps

**Find the evidence.** On a new question, look back into permitted history. On new evidence, retrieve relevant earlier questions, including ones outside the latest 64 captures. Start with existing lexical and semantic retrieval and a bounded batch of candidates. Reuse the existing incremental processing and checkpoint machinery. Revisit candidate selection on corrections and source withdrawal. Avoid expanding the page-load query to scan the entire archive.

**Check what the evidence says.** Prefer structured source facts when available. For ambiguous pairs, try one bounded background model comparison with the question, candidate passages, relevant dates and identifiers. Require a specific answer span and a decision among direct support, conflict, related only and insufficient evidence. Reject fabricated spans deterministically. Test semantic support separately because a verbatim quote can still answer the wrong question. Recheck permissions and supersession when displaying the result. An inconclusive match can remain searchable.

Keep the current matcher as a control. Compare it with wider retrieval alone and with the extra check. Track model calls, processing time and cost per useful result. Never let a candidate mutate a deadline, mark work submitted or trigger an external action. A model outage should leave original evidence accessible.

### 3. Remove the biggest observed capture burden

The [pilot](PILOT_QUICKSTART.md) currently relies on manually pasted Teams assignments. [Microsoft Graph assignment delta](https://learn.microsoft.com/en-us/graph/api/educationassignment-delta?view=graph-rest-1.0) supports incremental class reads. The least privileged delegated permission, [EduAssignments.ReadBasic](https://learn.microsoft.com/en-us/graph/permissions-reference#eduassignmentsreadbasic), requires administrator consent. The school's willingness to grant access is unknown.

Check feasibility early. If permitted and manual re-entry is the main burden, build a read-only, class-scoped Source. If unavailable, test a single paste or screenshot that produces an editable preview with the original attached. Avoid retyping fields the evidence already supplies. Keep the distinction between reported completion, reported submission and a verified receipt. Only prioritize another source if actual misses point to it.

### 4. Expand assistance only where it earns attention

After an in-context suggestion repeatedly proves useful, test the same information at a predictable transition, such as opening Today before class. Evaluate any push in silent mode first by recording when it would have appeared. Follow the [attention policy](ATTENTION_POLICY.md). No new passive push channel is needed for this pilot. Keep private material out of previews, respect withdrawal, and suppress repeats until relevant evidence changes.

Longer term, a replaceable assistant could request a scoped account of a subject and prepare a draft or checklist. Keep the [intelligence boundaries](INTELLIGENCE_LAYER.md) intact. Memory, correction history and deterministic actions remain in LifeLog. Defer a second memory store, an autonomous agent loop, broad screen recording and a generalized connector program.

## A two-week decision experiment

Use the [existing local pilot](PILOT_QUICKSTART.md). Start with older material as well as new work, so the trial can test interruptions lasting weeks. Use the normal assignment list as a backup throughout.

1. **Days 1–3.** Record a few naturally occurring returns with the current workflow. Identify the source you actually needed, the time to find it, any stale conclusion and the effort required to feed LifeLog.
2. **Days 4–10.** Alternate comparable new episodes between the current flow and the proposed focused view. Avoid trying both on a story you just solved. Include a changed deadline, an interrupted personal project, an old unanswered question and a memory that should stay quiet. If a simpler search or assistant over the same authorized records does as well, choose the simpler implementation.
3. **Days 11–14.** Check what went missing by comparing against the originals, including days with no suggestions. Replay a late import, a disconnected source, an already-submitted assignment, a mistaken subject link and a withdrawn record. Verify that corrections persist. A disconnected source must never imply an all-clear.

For each episode record just the scenario, surface, seconds to the correct original, whether the next step was correct, extra maintenance time, and any bad or missing suggestion. Mark a recovery successful only if the user can identify the last decision and the next step or remaining uncertainty from the evidence. Keep evaluation notes local and optional. Do not reward clicks.

**Proposed decision rule for a personal pilot.** Aim for at least ten comparable episodes per condition and extend the trial if needed. Expand if the median successful recovery is under one minute and at least 30% quicker, with no reduction in correct recoveries and less total time spent after capture, verification and correction. These thresholds are product choices, not published norms or statistical proof. Stop expansion for a privacy failure, an unapproved action or a false claim of confirmed submission.

If time goes into copying information, prioritize acquisition. If correct evidence exists but is missing from the candidate set, improve retrieval. If the evidence is present and misread, improve interpretation. If the result is correct but ignored, study timing and placement. If none saves time or prevents a meaningful mistake, narrow the use case before adding capabilities.
