# LifeLog: lifetime memory and dependable daily work

The next implementation priority is the
[lifelong boundary gate and complete School workflow](LIFELONG_CORE_AUDIT.md).
Its runtime audit found that School independence does not currently pass. Complete
the limited boundary work, then prove the full assignment-to-outcome loop before
expanding memory infrastructure or additional life areas.

## User contract and judgment

Preserve a rewindable history, measure recorded activity accurately, and maintain
a current workload across life. School is the first demanding use case. Most
announcements arrive in class; the user will **not record lessons**. Quick text,
photos and personal dictation share the capture capability. Saving should not
require a domain or course selection. Do not edit `web/`; MCP is a later interface.

Success is fewer forgotten obligations and fewer corrections. Keep the existing
shared originals, evidence, owner boundaries, commitments and narrow source
adapters. Put an assistant over these guarantees rather than giving a general
agent a separate task list or memory database. Use deterministic services for
dates, calculations and state changes. Model confidence cannot prove a deadline,
submission or attention. Conversations provide continuity; explicit declarations
provide current intent with a history of revisions.

## Completed repository work

1. **Preserve and stabilize.** `2ff8397` checkpointed prior School/capture work
   after baseline fixes: 278 passed, one skipped; Ruff clean.
2. **Save once.** `/api/v1/input` commits text and lexical recall before
   interpretation. Durable jobs/outbox/leases recover failures and interruptions.
   Receipts distinguish tracked, already tracked, saved memory, historical memory,
   unmatched completion and consequential ambiguity. Conflicting reuse of a key
   is rejected. Erased key hashes suppress later offline retries.
3. **School without recording.** Common explicit tasks, readings and reminders
   use shared commitments. Unique course names/aliases add School structure;
   unknown context does not block generic work. Dates use occurrence time and
   timezone. Repeats add evidence to one task; ambiguous or changed details use
   stable decisions. Successive revisions can produce new decisions after prior
   corrections. Completion reports cancel pending alerts/future blocks without
   asserting verified submission.
4. **One obligation.** Document extraction corroborates existing School work,
   delegates redundant base proposals, and reuses the shared commitment when
   adding School metadata. These are lenses over one workload.
5. **Truthful rewind.** Mixed capture/Event history uses occurrence time, stable
   pagination and source lineage. Recorded time clips windows, unions overlaps,
   and subtracts permitted observed AFK on the matching device, including neutral
   device observations without an area tag. Calendar plans do not count as observed
   activity. Activity totals stream the entire requested window rather than silently
   stopping at a row limit. Missing coverage remains explicit.
6. **Lasting context.** Owner-scoped conversations, failed questions and
   idempotent retries persist. Interrupted requests can recover; obsolete attempts
   cannot overwrite their replacements. Explicit goals/preferences/decisions have
   versions and withdrawal. Late data does not overwrite newer preferences;
   withdrawing a block preference resets its planning projection.
7. **A calm current view.** `/api/v1/workload` covers accepted shared commitments,
   decisions, dependencies, availability and a bounded next start. A start window
   is not a completion estimate. Past terms leave current views while memories
   remain stored. Explicit future deadlines carry forward after a term ends;
   manually deactivated courses/terms remain archived. Scoped School tools and
   plan simulations enforce policy.
8. **Quiet delivery.** Deadline requests are idempotent and respect configured
   quiet hours across all task creation/edit paths. Delivered/dismissed reminders
   retain their receipts through ordinary edits. Completion/correction cancels stale
   requests. Empty daily digests are suppressed. Class-recording nudges require
   opt-in, including already queued requests; recording permission does not block
   text intake/readiness.
9. **The actual iPhone path.** Quick text comes first in Capture and sends directly
   to input. The older iOS normalizer now accepts notes and can recover dropped,
   owner-attributed notes. Erased compatibility notes cannot resurrect on replay.
10. **Ground dates and preserve chronology.** Photo/document extraction resolves
    quoted date phrases from the original capture clock. Model timestamps alone
    cannot establish a deadline. One review can correct consequential details
    without altering source evidence. Delayed completion notes cannot complete
    work first announced later, and older deadline observations cannot override
    a newer accepted correction.
11. **Verification and operations.** Migrations `028` (durable personal core) and
    `029` (owner/occurrence indices), regression scenarios, personal readiness and
    the text-first runbook accompany the change. PostgreSQL checking found and
    fixed a foreign-key lock upgrade deadlock: five concurrent captures now produce
    one task with five source references. See [verification](RELIABILITY_VERIFICATION.md)
    for the actual checks and their limits.

## Repository verification completed

- Full SQLite suite, with only the two database-specific scenarios skipped;
  complete PostgreSQL 16/pgvector suite without skips.
- Empty PostgreSQL database migrated through `029`; `029` downgrade/upgrade and
  metadata comparison pass. These used actual vector columns.
- A real `pg_dump`/`pg_restore` into a separate disposable database preserved an
  original note, task, explicit goal, conversation and exactly 3,600 recorded seconds.
- Scoped aggregation across 33,005 observations covers the previous row cap and
  asyncpg parameter limit. Quiet reminder receipts, late notes, original-clock
  extraction, term transitions and worker ingestion have regression coverage.
- Ruff, changed Swift source parsing and the recorded School corpus pass. No
  `web/` changes after the checkpoint.

## Remaining rollout, in order

- Deploy with migrations, durable original storage, provider configuration and
  backups. Repeat the operations restore drill against that deployment: the
  disposable database check does not establish deployed storage durability.
- Sign/install the iPhone build. Exercise offline typing, retries, force quit,
  response loss, photos and optional personal dictation. Confirm notification
  permission and receipts. Lesson recording is not a release requirement.
- Run a real school week against actual short notes. Measure missed obligations,
  false tasks, duplicates, corrections and irrelevant alerts. The bounded text
  rules do not fully understand arbitrary natural language. A saved-memory
  receipt must never be presented as successful assignment extraction. Add an
  evaluated interpretation path where real missed cases justify it.
- Validate real photo/dictation extraction using configured providers. Preserve
  and expose unreadable/uncertain sources. Mock outputs do not prove provider quality.
- Validate optional source credentials/revisions only for sources actually used.
  Email ingestion is not a substitute for the classroom-announcement path.
- Expose capture, rewind, activity, workload, evidence, context and explicit
  corrections through MCP. Keep scoped reads and deliberate writes distinct.
- Load-test genuinely large personal histories and add rebuildable deterministic
  rollups if needed. Activity totals scan all matching observations in batches;
  latency still grows with the requested history. Relation-duration queries retain
  an explicit budget. AI summaries cannot substitute for missing measurements.

Inputs older than 90 days remain historical without creating today's tasks or
preferences automatically, except an explicitly future-dated obligation. A user
can explicitly create a current obligation from another old memory when it remains
relevant. Originals are preserved either way.

## Evidence boundaries

Fixture passes establish repository behavior, not effortless daily use. Signed
devices, real extraction quality, deployed backup/restore and real-week correction
rates remain separate evidence. August's School plan/report describe the previous
checkpoint; their recording-first priorities are superseded by this plan.

Preserved web tree: `fc5a2ed94d739d6cca6d387b1c37e2093c9addd7`.
