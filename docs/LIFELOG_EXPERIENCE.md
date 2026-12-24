# LifeLog helps you pick up where you left off

You can put something down without having to keep the whole story in your head.
When you come back, LifeLog helps you remember where you were, what changed and
what you still need to find out. You can see where each answer came from and
correct a mistake without rewriting the past.

## Why this should exist

A person interrupts a project to deal with a family visit, school or a change
of plans. Months later, the hard part is reconstructing the context. Which
version did we agree on? Did I finish the work or actually send it? Was the
date confirmed? The clues may be in a photo, a conversation, two different
calendars and a sentence written on the way out the door.

The archive is valuable when it reduces the effort of answering those
questions. Collecting another day of activity, generating a summary or filling
a list of tasks is insufficient evidence of that value. A useful result can
also be a quiet memory that surfaces only when asked for.

## What a good return feels like

In April you sketch an irrigation system for the balcony. You mention two parts
to prepare and an induction session whose date you don't know. In October you
report that the prototype is half built. A delayed import includes a similar
greenhouse kit.

1. **Leave a trace.** A note, a file with a caption or a permitted source can
   start the story. Preserve the words, time and authorship. No project setup
   is required. A question can be saved without being sent to an assistant.
2. **Come back.** Today pairs two dated accounts of the same prototype. Where
   supported, it shows a short change such as “Progress · not started → half
   complete”. A greenhouse kit with a similar name stays separate. Activity
   samples remain available in Timeline.
3. **Recover context.** Open the story to see reported state, evidence,
   questions, linked work and other subjects mentioned in the same passage.
   A question from April is historical. It may already have an answer.
4. **Ask or add.** Open a draft against this subject. Reading the page costs
   no model call. On send, the server checks access again and attaches a small
   selection of citable evidence. A direct update stays with its subject even
   while interpretation is pending.
5. **Repair.** If two projects were confused, separate the later observation.
   If a task was inferred incorrectly, keep the memory and stop its pending
   reminders. A correction should be easier than recreating the original.

## A question can wait for its answer

Someone asks “Where did I put the spare mailbox key?” while packing up a
flat. Months later they write “I tucked the spare mailbox key inside the blue
tea tin.” They have already done the hard part twice. Asking them to run the
right search at the right time would make them do it a third time.

Remember saves the question without opening chat. With AI processing enabled,
the background reader compares new evidence with authorized earlier memories,
including notes, extracted passages and events. When a new original arrives,
Today can bring back the question beside a dated quote. Two plausible
accounts can appear together. A scheduled event shows the scheduled time.
An earlier note shows the original date even if it arrived today.

If you move your passport and write down its new location, LifeLog can
compare it with the answer you kept. **Use this instead** changes the saved
answer. **Keep previous** dismisses the suggestion. A delayed import from
before the move cannot displace the newer location.

**That’s it** keeps the pair together. Reopen it from the question or the
recent answers in Memories. **Not related** hides that suggestion. Either
choice can be undone in place. A kept answer remains a personal choice about
a passage. It never resolves an official review, changes a deadline, sends
a notification or starts a model run. The web chat draft lets the person
choose whether to send the question with its source.

Try this with a file, too. Attach an invoice with “How much was the kiln
rental?” as its caption. After extraction, a line such as “Kiln rental
$48.00 including tax.” can show up next to the caption. The person can
check the original, including a page number or recording offset when available.

## When to interrupt

| Situation | Useful response |
| --- | --- |
| “My brother has a driving test tomorrow.” | Remember the event. Leave my list and Inbox alone. |
| “Remind me to renew my passport tomorrow.” | Show the tracked item, date precision and the actual scheduled reminder, if any. |
| The same task acquires a different deadline | Show the current and proposed details together. Keep the existing decision in force until resolved. |
| “Finished the report.” | Ask for confirmation before changing an identified task. Keep preparation and delivery separate. |
| Two accounts disagree or a source is unavailable | Show the uncertainty or failure. Offer inspection or retry. Avoid a false all-clear. |
| No authorized evidence | Say what is missing. Leave room for the person to decide what to share. |

## Can I trust it enough to stop copying dates?

Photograph the board once. Check which assignments apply to you, then come
back later to see the dates and reopen the photo if one looks wrong. A
date without a time should stay a date. A task being tracked and a reminder
being scheduled are separate promises. The [photo pilot](CONTINUITY_PILOTS.md)
checks the first promise and identifies where the second still needs testing.

Continuity should survive a change of client too. The same pilot describes
how a fresh Solace simulator can show a possible answer from LifeLog without
an account login, conversation history or its own copy of the archive. The
owner chooses a question note and can withdraw future access.

## Boundaries of the implementation

These are shared [Capabilities](PRODUCT_MODEL.md). Source adapters acquire
records. Life Areas filter the same memory. School is one demanding use case
alongside home, relationships and work. The [intelligence layer](INTELLIGENCE_LAYER.md)
owns grounded interpretation. Deterministic services own changes to tasks,
dates, reminders and review decisions.

- [Question recall](../server/app/services/question_recall.py) is a shared
  capability. The [background reader](../server/app/services/incremental.py)
  can recognize indirect or multilingual questions and link an answer in
  either arrival order. It must cite a continuous passage from each source.
  A user-authored question and a visible answer must both have been available
  to that run. At least one passage must come from the new batch.
- The reader receives relevant earlier observations and a bounded sample of
  prior questions. It can investigate further through scoped tools. This
  gives paraphrases a chance without requiring the same words, punctuation
  or language. It can still miss an older source or misinterpret a passage.
- Today draws from links created in the past 14 days. Opening a capture reads
  its saved connections. Neither operation runs a model. A model's interpretation
  remains a suggestion even when both exact quotes check out.
- Attention off suppresses the Today suggestion. Keeping an answer stores
  references and a digest. Each read checks both originals again. Private,
  deleted or superseded evidence cannot support it. Memories shows up to
  five recent kept answers. Open the question to revisit an older choice.
- Revision 035 stores decisions. Revision 036 stores source references,
  character ranges and the run behind each proposed link. Run
  `uv run alembic upgrade head` from `server/` and restart the API and worker
  together. Migration does not send any old material for interpretation.
  Previously unprocessed originals need a reading before they can participate.
- The reader may nominate specific observations worth revisiting. Today
  prioritizes those within a bounded set of recent, authorized subjects.
  The newest state represents each subject. When there are no nominations,
  a subject with established history gets the first place if available.
- Only established identities get a before and after comparison. Matching
  names can reduce repeated previews. They never merge records. A subject
  view reads up to 100 observations and up to 25 explicitly attached originals
  in that window. An attachment expresses where the user put it, without
  asserting every statement in it belongs to that subject.
- The web capture receipt distinguishes storage, interpretation, actual work
  and pending review. Typed captions on new multipart uploads are searchable
  evidence with the files. Existing metadata stays metadata. No old originals
  are reprocessed. Private and preserve-only material stays outside recall.
- Typed capture saves the original immediately. The configured reader
  proposes work, declarations, deadlines, outcomes and reminders. A model
  outage or an abstention cannot trigger a keyword-based action. A reported
  completion needs review. An explicit request for a reminder must have a
  grounding quote. A scheduled reminder does not prove delivery.
- The assistant selects tools according to the whole conversation. It can
  request additional enabled Life Area tools through its typed planning tool.
  Service permissions and usage limits still apply to every request.
- A fresh chat can carry the selected observation, up to four other reports
  and up to three typed updates. The selection is removable before sending.
  Timeline moments and supported search results can also open a draft
  against an exact record. The server checks the source for preview and again
  on send. A capture uses its typed words or the first available extracted
  passage. The assistant can inspect more evidence through its existing tools.
  Retrieval remains within conversation scope. It may find other relevant
  evidence. A name alone cannot establish identity.

## How to judge the next change

Use [the replay tests](../server/tests/test_return_experience.py),
[question recall tests](../server/tests/test_question_recall.py) and
[the continuity corpus](../server/evaluations/situations/continuity.json) to
check timing, ownership, ambiguity and correction. The scripted reader tests
the behavior around a model. It cannot tell us how often a live model is right.

The December 2026 diagnostic probe describes the retired on-demand matcher.
Use the [opt-in live evaluation](../server/tests/test_question_recall_live.py)
to exercise the configured reader with synthetic originals. Run it from
`server/` using `LIFELOG_RUN_LIVE_TESTS=1 uv run pytest -q -s tests/test_question_recall_live.py`
against an isolated test database. This sends the synthetic passages to the
configured provider and may incur charges. Keep new evaluation situations
out of the production instructions and measure false links as well as misses.

For a real-use trial, start with a project the person put down weeks ago. Ask
them to reconstruct the last decision, find its source and identify one thing
still unknown. Record time to the correct source, mistaken connections,
unwanted tasks or interruptions and whether a correction sticks after sync.
Repeat with a personal story that should never become work, a changed deadline
and a disconnected source. Ask what was missing when they came back.

Prioritize the next work by those failures. Likely candidates are better
selection for long absences, recognizing questions phrased differently
from their answers, and bringing the web inspection tools to the phone. Adding another
source should earn its place by improving one of these outcomes.
