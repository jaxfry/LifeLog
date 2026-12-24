# Quick capture: daily use and rollout

Save an original, inspect what LifeLog understood, and correct anything that
would affect your day. Search and manual tasks work without AI or School setup.
Automatic understanding needs an enabled reader, worker and configured model.
A note can remain a memory without creating work.

## Deploy this revision

Back up database/storage using the operations runbook. Install existing requirements
with `uv`, run `uv run alembic upgrade head` from `server/`, then restart API, worker
and scheduler together. Migration `028` adds conversations, turns, explicit context
and content-free erased-request tombstones. It does not alter vector types or remove
existing memories. Migration `029` adds owner/occurrence indices for history queries.
Revisions 035 and 036 add question decisions and grounded links. Retain
tombstones to prevent old offline requests from restoring erased captures.

Use `/api/v1/health/ready` for infrastructure and authenticated `/api/v1/readiness`
for capabilities, pending/failed jobs, model roles and source sync status. Ready
does not mean all class announcements were captured or OS notifications are allowed.

If the original is saved but the provider declines a reading for billing
reasons, check the provider account before retrying. On the web, open the
original, expand **Processing & recovery** and select **Retry processing**.
This queues the existing source for another reading without uploading it
again. The background worker must be running to finish the request.

Recover owner-attributed iOS notes dropped by the previous normalizer:

```sh
cd server
uv run python -m scripts.backfill_quick_notes --owner OWNER_UUID
uv run python -m scripts.backfill_quick_notes --owner OWNER_UUID --apply
```

The first command is a count-only dry run. Default scan limit: 1,000 batches;
set `--limit` explicitly for a larger migration. The operation is idempotent,
preserves occurrence time, uses exact stored ownership, and respects erased requests.
Notes older than 90 days stay historical, except explicitly future-dated obligations.

## Contracts for a future MCP

Paths require owner authentication; capture also supports the existing device
capture actor. Shared services remain authoritative.

| Intent | Contract |
| --- | --- |
| Quick text | `POST /api/v1/input`: text, original captured_at, timezone, unique idempotency_key |
| Original and receipt | GET /api/v1/captures/{id} with processing.understanding and processing.action_result |
| Photos/files/personal dictation | Existing draft/artifact/resumable upload contracts |
| Current work | `GET /api/v1/workload`, optional area_id and available_minutes |
| Rewind | `GET /api/v1/history` with time bounds and returned cursor |
| Recorded time | `GET /api/v1/history/time`; streams matching observations; inspect coverage and unknown durations |
| Resolve ambiguity | Existing `POST /api/v1/inbox/{id}/decision`; override proposed details |
| Goals/preferences/decisions | `/api/v1/assistant/context`: explicit POST, GET, DELETE |
| Continue chat | `/api/v1/ai/chat`: stable request_id and returned conversation_id |
| Erase original/derivatives | Existing capture DELETE; replay of erased key returns 410 |

The save receipt confirms preservation. Check the processing state before
assuming the reader has finished. A user may write naturally, combine several
topics, or attach a supporting file. The reader proposes meaning and cites
the original. Services check authority and policy, resolve supported dates
relative to the original observation time, and reconcile approved work.

Changed deadlines and reported outcomes require review. Unmatched completion
reports leave work unchanged. Completion alone does not prove submission.
An explicit reminder request needs a grounded quote and a schedulable date.
An unavailable model leaves the original intact and searchable.
Late notes preserve chronology: an older completion cannot finish newer work, and
an older deadline observation cannot undo a newer accepted correction. A future
deadline stays current after its term ends unless the course/term is deactivated.

Reminder edits preserve delivery/dismissal receipts for the same deadline. Changed
deadlines cancel stale pending requests. Configured quiet hours apply through the
same service for quick notes, document extraction, School and direct task edits.
Disabling class prompts also suppresses prompts already queued.

The assistant reads bounded tools and cites results. Conversation continuity is
not evidence, and chat does not silently execute task changes. MCP can expose
explicit commands without raw SQL, shell access or an independent task database.

## Verify on the actual phone

1. Type an assignment offline, force quit, reopen and reconnect. Verify one original,
   one task and the original-time deadline.
2. Repeat it, change its deadline and resolve the decision. Verify one task, date
   history and cancellation of stale alerts/blocks.
3. Report finishing it. Confirm the outcome in Inbox. Verify current work and pending alerts update.
4. Delete a saved note with a lost-upload-response simulation, then retry the old
   key. It must stay erased and the queue must acknowledge suppression.
5. Save a personal thought and an old note; neither should become a chore.
6. Disable AI and interrupt a worker. Text stays searchable; deferred work recovers
   without retyping. Media may be partially ready and must report that state.
7. Verify OS notification permission and delivery receipts. Recording nudges stay off.

For one school week, compare announcements with captured obligations and record
misses, false tasks, duplicates, corrections and unwanted interruptions. Each missed
important assignment or repeated correction becomes a failing scenario to fix.
Fixtures do not justify discarding the user's existing safety net before this trial.
