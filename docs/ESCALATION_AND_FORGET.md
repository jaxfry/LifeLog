# Escalation, delete-photo guard, forget residue (B11, 2026-12-24)

Closes swarm trust-breakers 2 (ignored Inbox), 6 (delete photo = delete
accepted work), 8 (forget residue in conversations). Thesis: stop
remembering without worrying — silence must be impossible.

## 1. Ignored-Inbox escalation

An unaccepted source obligation due within 48 hours or overdue is named,
not counted:

- **Brief (full + compact):** `unaccepted_due` entries (title, due_date,
  bucket overdue/due_today/due_tomorrow/due_within_48h, priority high,
  review_item_id) + `unaccepted_due_count`. Full brief highlights read
  "Not yet accepted: X due … — accept it in your Inbox or no reminder
  will fire" (headline when most urgent). Compact keeps the count always
  and the most urgent title under budget pressure; extra titles are
  counted in `overflow.unaccepted_due`, never silently dropped. Scoped
  exactly like `pending_inbox_count` (capture-anchor visibility, suppressed
  topics muted) — no cross-area title leak.
- **Inbox:** preview gains `escalation` + `days_until_due`; list ordering
  is priority-first. The sweep (`sweep_inbox_escalations`, run on Inbox
  list and on the worker dispatch cadence for owners who never open the
  Inbox) raises escalating items to `priority=high, consequential=true`.
- **Proactive surface:** one `inbox_escalation` digest notification per
  owner-local day naming every escalating title. It counts as **one**
  proactive action against `proactive_daily_cap` (audit
  `proactive_created`; re-sweeps append/update, `proactive_appended`).
  Cap 0 or attention off suppresses the interruption
  (`proactive_suppressed` audited once/day) but never the brief's honesty.
  Decided items leave the digest immediately; empty digests cancel.
- Late accept after the due date keeps B5 catch-up: overdue commitment +
  immediate catch-up reminder (verified in tests).

Deterministic: `now` injectable in brief compile and sweep; entries derive
from the same obligation preview accept uses.

## 2. Delete-photo sibling guard

`DELETE /captures/{id}` returns a report (200), never bare 204:

```json
{"deleted_capture_id": "…", "cascade_commitments": false,
 "commitments_preserved": 2, "commitments_deleted": 1,
 "preserved_commitment_ids": ["…"], "deleted_commitment_ids": ["…"],
 "conversation_turns_scrubbed": 0, "claims_scrubbed": 0,
 "search_documents_scrubbed": 0}
```

Semantics chosen (safest UX-compatible): **default preserve/detach**.

- Accepted commitments (planned/in_progress/completed and user-confirmed
  or not merely auto-activated) sourced solely from the capture survive:
  `capture_ids=[]`, `source_deleted=true` + `source_deleted_at` +
  provenance note, reminders/plan blocks intact, lineage edges from the
  erased graph severed so they stay visible in brief/workload.
- Shared-source commitments keep remaining sources (always preserved).
- Sole-source suggested / auto-activated-unconfirmed commitments delete.
- `?cascade_commitments=true` is the explicit full-forget route: accepted
  sole-source commitments delete with their reminders (shared-source
  still preserved).
- User-confirmed commitments are independent user records: source
  withdrawal (`memory_dependencies.invalidate`, claim-projection
  invalidation) no longer cancels/renames them.

## 3. Forget conversation residue

Forgetting a capture (either delete mode) or a commitment scrubs derived
copies in the same transaction (`services/conversation_scrub.py`):

- Needles: forgotten id, exact text lines, claim quotes/statements/titles,
  evidence span text, deleted commitment titles, plus distinctive tokens
  (long/digit/hyphen-bearing — canaries copied into a chat question).
- Conversation turns (content + structured `result`/citations) have only
  the forgotten spans redacted to `[forgotten]`; unrelated parts of the
  conversation survive. Export `conversations.json` is clean (tested
  end-to-end mirroring the swarm probe, canary absent from whole ZIP).
- Claims quoting forgotten text are invalidated + scrubbed; search
  documents quoting it are deleted (preserved commitments keep theirs).
- Escalation digests naming the erased capture/review items are pruned.
- Cycle 9 (AL, FINAL-c7 finding 9 / R06): the scrub now covers every
  owner-scoped copy class — raw-log payloads and event data (any
  extension; non-iOS note text previously survived in `RawLog.payload`),
  memory/daily summaries, timeline entries, notifications, review items,
  user-context, inferred-structure labels/patterns, open-loop secondary
  fields, AI-usage/derivation/ask-ledger payloads. Source disconnect-erase
  scrubs with needles from its own events/raw payloads (event-only
  sources had no pass). Shared content-addressed attachments linked from
  a surviving capture are retained for that capture and counted
  (`shared_blobs_retained`), never silently deleted or kept. Cascade
  deletes chunk/file/event-sourced measurements/relations and
  entity-merge snapshots. Every delete report/receipt carries
  `residue_disclosure` for the classes no local transaction can reach:
  provider-side copies, prior exports/backups, paraphrases without
  lineage or distinctive tokens, retained dedup/tombstone hashes.

## 4. Encrypted export option (AL)

`GET /account/export?encrypted=true` (and subject export) wraps the ZIP
in a `.llenc` container: scrypt (N=2^17) + AES-256-GCM in authenticated
1 MiB frames, passphrase via `X-LifeLog-Export-Passphrase` header
(≥12 chars, never stored). Plain temp ZIP is deleted immediately after
encryption; stale `lifelog-export-*` temp files (>1h, crash-stranded)
are swept on each export build. `POST /account/import` accepts either
form; wrong passphrase is a loud 400. Plain ZIP remains available
(anti-lock-in/open-format), so encryption is an option, not yet default.

## Leftovers

- Privacy-exclude (`exclude_capture_intake`) still cancels sole-source
  commitments; aligning it with preserve/detach needs a visibility call.
- Scrub scans owner turns/claims/search docs in Python (forget is rare;
  index-backed candidate selection is future work).
- Attention level `off` still silences the whole brief by owner choice;
  escalation digest respects it, priority rise does not.
