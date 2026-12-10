# Conversation memory and privacy

**Status:** implemented, tested on SQLite and PostgreSQL/pgvector, and exercised
against a live extraction model. Attention policy and historical reprocessing
remain later milestones.

## What a conversation is

A conversation is durable continuity. It is not a second memory store. The
original user message is preserved as immutable evidence, and only that user
message can become memory. Assistant messages are never evidence about the user.

The reading pipeline is the same one used for notes:

1. one exact `EvidenceDocument`/`EvidenceSpan` for the user message;
2. one versioned `MemoryReading` with grounded observations;
3. one attributed `MemoryClaim` per grounded observation;
4. the existing claim reconciliation layer.

Conversation readings never create commitments, reminders, tasks, review items,
or `UserContext` declarations. A commitment-shaped sentence in chat is evidence
of what the user said, not an obligation the system invents. Conversation
corrections also cannot silently mutate an existing commitment; they are
preserved as conflicting evidence for a later explicit user action.

## Privacy modes

Each conversation has one mode:

- `contribute` — completed user messages are eligible for extraction and their
  grounded claims can be recalled.
- `private` — no extraction job is created, no reading or claim is created, and
  the conversation is excluded from the assistant's conversation-search tool.
  Chat continuity inside that conversation still works; it does not mean
  ephemeral storage or provider-side non-retention. Messages may still be sent
  to the configured AI provider and retained in chat history.

New conversations default to `contribute`. Migration `032` sets existing
conversations to `private` so upgrading cannot retroactively extract memory
from conversations the user already had.

The mode is enforced at every boundary:

- turn completion only queues a reading job when the conversation is
  `contribute`;
- the reader re-checks mode, role, completion status, and retraction under a row
  lock before extraction;
- switching to `private` deletes the conversation's derived readings, claims,
  evidence spans/documents, search projections, derivation lineage, jobs, and
  outbox entries;
- `search_conversations` excludes private and retracted turns;
- the conversation's area is carried onto evidence, readings, claims, and
  policies through the existing context system.

## Retraction and deletion

- **Retract one turn:** marks `retracted_at`, removes its derived memory, and
  keeps the original turn in conversation history. Other turns and independent
  note evidence are untouched. Retracted turns are excluded from conversation
  search and future assistant history.
- **Delete a conversation:** removes all derived memory and then deletes the
  conversation and its turns.
- **Change to private:** removes all derived memory but keeps the conversation
  itself, including its user/assistant turns for continuity.
- **Change back to contribute:** queues durable reading jobs for completed,
  non-retracted user turns.

Deletion is intentionally scoped. A note claim about the same topic is not
touched, and a shared canonical target is invalidated only when no independent
support remains.

## HTTP surface

- `POST /api/v1/ai/chat` accepts `memory_mode` and `conversation_id` and returns
  `conversation_memory_mode`.
- `PATCH /api/v1/assistant/conversations/{id}/memory` with
  `{"mode": "contribute" | "private"}`.
- `POST /api/v1/assistant/conversations/{id}/turns/{turn_id}/retract`.
- `DELETE /api/v1/assistant/conversations/{id}`.
- `GET /api/v1/assistant/conversations` includes `memory_mode`.
- `GET /api/v1/assistant/conversations/{id}` includes `retracted_at` so the UI
  can mark retracted turns.

The web chat now keeps its `conversation_id`, offers a visible
**Contribute to memory / Private — do not remember** control, and calls the mode
endpoint when changed.

## Verification

- SQLite: **382 passed, 5 skipped** (three live tests skipped by default).
- PostgreSQL/pgvector: **384 passed, 3 skipped**.
- Conversation-specific tests: 11, covering user-only evidence, exact spans,
  no tasks/reviews/notifications, private exclusion, mode changes, retraction,
  deletion, durable jobs, and owner-scoped HTTP controls.
- Live conversation acceptance: passed against the configured extraction model.
  The run produced grounded claims for the dentist intention, the sister/café
  report, and the tentative cybersecurity interest, created no commitment,
  review item, or notification, rejected the assistant turn as evidence, and
  kept a private conversation unextracted.
- Fresh multi-turn live evaluation: 3 user turns (uncertain robotics interest,
  conflicting advisor/website schedule, explicit withdrawal), 5 grounded
  observations, 5 claims, 1 correction/contradiction link, all expected
  concepts, 0 tasks, 0 Inbox items, 0 notifications. Retracting the first turn
  removed only that turn’s derived reading; later turns and a private
  conversation remained isolated. Report:
  `server/evaluations/conversation/live/last_run.md`.
- Web lint and production build: pass.
- Alembic head: `033`.

## Not claimed

This is one fresh multi-turn conversation, not a broad evaluation corpus, and it
does not establish that every quoted/hypothetical sentence is classified
correctly by every model. Historical reprocessing and the real-life pilot remain
separate gates. Conversation memory is quiet by default; the shared attention
policy is documented in [ATTENTION_POLICY.md](ATTENTION_POLICY.md).
