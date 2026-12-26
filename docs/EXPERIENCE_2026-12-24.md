# The LifeLog experience contract — 2026-12-24

LifeLog's thesis is **being able to stop remembering things without
worrying that they'll be forgotten**. Photograph the board, put the phone
away, and trust LifeLog to remember what matters, tell you when it
matters, and show you why. It is not a dashboard you maintain or a memory
layer other software queries; those exist only in service of that trust.
Every surface below is judged by one question: *could the owner stop
holding this in their head?*

This document is the contract as of the 2026-12-24 night run. Evidence:
a 16-case trust harness went from **1/16 on the pre-run baseline to 16/16**
(board-date reading, Inbox visibility/correction, unreadable captures,
brief trimming, rejected-item resurfacing), and a 14-day lived simulation
(22 boards, 158 messages) supplied the failure list the work was built
against (52% board-date accuracy, 23 missed reminders, brief ~950 tokens
with due-today present in only 22/41 briefs, pending count stuck at 0).

## The contract

1. **Capture is fire-and-forget, failure is loud.** A photo/note/clip is
   saved first, original preserved. If it cannot be read — no vision
   model configured, budget reached, provider down, unreadable image,
   stuck worker — that becomes a high-priority Inbox item ("Couldn't read
   this photo — retake or type it in") with retry / type-it-in / dismiss,
   never silent limbo. Deterministic config/budget failures surface
   immediately instead of burning silent retries. `GET
   /api/v1/health/processing` reports vision/OCR/LLM configured-ness and
   stuck counts (booleans and counts only, no secrets) so setup problems
   are visible before photos vanish. Duplicate photo uploads return the
   existing capture instead of duplicating obligations.
2. **Dates are read like a human wrote them, uncertainty is shown.**
   "Fri Jan 8", "Jan 13", "Jan. 8", "Jan 8, 2027", ordinals, relative
   dates resolve; "1/9" is provisional with both candidates flagged;
   a past date is flagged, never silently rolled forward; a
   self-contradicting date ("Mon Jan 8" when Jan 8 is a Friday) commits
   no date and shows candidates. The verbatim phrase is the ground truth;
   a model-normalized expansion is only consulted when its components are
   already in the verbatim text, and is flagged.
3. **One Inbox is the trust surface.** Every obligation from a board
   photo, email clip, calendar entry, or reported quote arrives the same
   way: title, verbatim quote, parsed date with status/flags/candidates,
   confidence, and a link to the original — *before* accept. The date can
   be corrected at accept (the correction flows to commitment + reminder;
   the original reading stays in the audit). Bulk accept only takes
   confident items (resolved, non-past, unambiguous, confidence ≥ 0.8)
   and reports every skip. A restated obligation shows its moved deadline
   ("Deadline moved: Jan 12 → Jan 14 — accepting updates the existing
   item, no duplicate"); an uncertain match is a possible-duplicate
   warning and is never bulk-accepted or auto-merged.
4. **Reminders say whether they can actually fire.** Scheduled on the
   server ≠ on the phone. Each reminder moves
   `awaiting_phone_sync → synced_to_phone → fired/presumed_fired`, and
   unacked past its time becomes `missed`: headline-first in the brief, a
   high-priority Inbox item, and a dashboard banner. The delivery ledger
   (`GET /api/v1/notifications/ledger`) records fetch vs sync-ack vs
   fired separately. Late accepts get immediate catch-up reminders;
   past-deadline accepts get overdue catch-up instead of none.
5. **The brief is speakable and honest about what it omits.** Compact
   wake brief (~130 tokens for a typical morning) keeps due lines last
   in trimming; `max_chars` is a hard cap. Counts are exact and
   scope-correct (106 pending reads 106; a School grant never sees
   whole-life counts). `pending_inbox_count` is always present — 0 means
   checked-and-clear. Obligations that don't fit are counted in
   `overflow`/`overflow_line` ("+3 more due today"), never silently
   dropped. Protected (overdue/today/tomorrow) lines outrank redundant
   counts; pending/missed/overflow counts never yield. Rejected
   obligations never resurface as active threads (the "lemons" guard),
   threads decay with age, and suppressed topics
   (`/api/v1/brief/suppressions`) mute a subject in brief + recall,
   revocably. Compact and calm completeness compose (merge of
   `c55602e`, 2026-12-25): the full brief additionally carries
   `timezone` (explicit caller zone > planning profile > latest capture
   > UTC), `calendar_today` (today's non-cancelled, in-scope events),
   `summary` (exact overdue/due-today/calendar/upcoming/total/answered/
   pending counts over *all* open commitments, before the shown cap),
   per-commitment `urgency`/`is_overdue`/`is_due_today` tags, and
   `truncated` when the shown list or budget counted anything away.
   Highlights speak missed reminders and unaccepted obligations first,
   then every overdue/due-today line plus today's remaining calendar,
   capped at 8 lines with the rest counted ("+N more scheduled or due
   today"); overflow/needs-review/unreadable/pending counts follow.
   The compact wake shape stays speakable: it carries slim remaining
   calendar lines and the timezone, `truncated` only when true, and
   Solace applies the same 8-line cap at the speech layer. Note
   `counts` buckets by owner-local calendar date while `summary`
   overdue is instant-exact, so a deadline earlier today counts as
   due-today in `counts` and overdue in `summary`. Whole-life
   `pending_inbox_count` excludes area-tagged items, matching
   `current_workload`'s `pending_decisions` so brief and Today agree.
6. **Recall answers exactly, with receipts.** Deadline questions get a
   deterministic, owner-local date-window answer: all matches, total,
   truncated flag, uncertain dates flagged with source refs, dateless
   obligations counted, citation line per hit. No LLM is required to
   answer "what's due Friday?"
7. **Ownership is real.** Export restores: `POST /api/v1/account/import`
   verifies checksum + manifest before writing, remaps ids, and never
   restores grants or secrets. Forgetting a commitment
   (`DELETE /api/v1/commitments/{id}`) propagates to reminders, workload,
   brief, and export, leaving a content-free tombstone. Proactive
   surfacing is capped (default 1/owner/day), agent writes are audited
   (`GET /api/v1/account/audit`), and grants are scoped, expiring, and
   revocable — revocation is immediate.

## Run it

Local pilot (canonical): `uv run --no-project python scripts/pilot.py
start`, open http://127.0.0.1:18080 (login in `.pilot/LOGIN.txt`), API on
:8000. See [PILOT_QUICKSTART.md](PILOT_QUICKSTART.md). To prove the
contract on a real device, follow [PROVING_RUN.md](PROVING_RUN.md).

## Configuration required

Copy `.env.example` to `.env` (pilot: `.pilot/config.env`). The ones that
decide whether the thesis holds:

- `SECRET_KEY` — non-default, required outside debug.
- `VISION_MODEL` — a vision-capable model (tested example:
  `google/gemini-2.5-flash-lite`) plus a provider key
  (`OPENROUTER_API_KEY` or equivalent). **Empty means photos are never
  read** — and now that is loud: each photo becomes a
  `model_not_configured` Inbox item and `/health/processing` reports
  `vision_configured: false`, instead of silent pending.
- `ASSISTANT_MODEL` — text roles inherit it when their own var is blank.
- `AI_DAILY_BUDGET_USD` (optional) — when reached, unread captures fail
  loudly with a budget reason rather than queueing silently.

## Known limits (2026-12-24)

- **No APNs/push.** A phone that never syncs cannot be woken; the system
  now says so everywhere (sync state, missed items, ledger) but cannot
  fix it. Reminder firing still depends on the iOS client syncing and
  scheduling locally.
- **iOS compile unverified** in this environment; the client contract
  (sync ack, fired report, `client_id`) was reviewed, not built.
- **Postgres migrations 041/042 verified** (2026-12-25 audit, real
  PostgreSQL 16.16 + pgvector): full chain from empty DB to head 042,
  downgrade/upgrade round-trip, `alembic check` no drift, live API
  writes to both new tables. One PG-only test failure remains
  (`test_ops_latency` candidate-count contract is dialect-dependent;
  exact hit still ranks first).
- **Web UI builds and tests pass** (2026-12-25 audit: `npm run build`,
  vitest suite, SPA boots against the migrated backend; one pre-existing
  lint error in `ConnectedClientsTab.jsx`). No real-browser click-through
  yet — console errors and visual layout are unverified.
- Export→restore targets a fresh account (non-empty target is refused);
  restore does not bring back grants/secrets, by design.
- Compact brief at very small budgets truncates titles before dropping
  protected lines; a 500-char brief with a missed reminder + overflow
  may show fewer due lines than the same budget without them — the
  counts that remain are the trust-critical ones.
