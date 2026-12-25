# B15 final-fix (sim-final trust-breakers)

Base `cf2ee41`. Tests: `server/tests/test_finalfix_b15.py` (12, failing-first:
11 failed / 1 guard passed before, 12 pass after).

## 1. Reader-abstention spam (23 items/14d, pending 14–28, 409 retries)

Root cause was not only the heuristic: `_already_tracked` checked
`Commitment.data["capture_id"]` (singular), but commitments store
`capture_ids` (list). Re-reading an already-accepted capture therefore
spawned a "nothing tracked" hint for tracked work, and nothing cleared it.

- `_already_tracked` reads `capture_ids` (+ legacy singular) and counts any
  surfaced obligation card for the capture (pending or decided).
- Hint self-clears when later processing finds the capture tracked, and when
  its source_obligation/note_actions item is decided.
- Heuristic stricter: due-phrase + date, or task noun + action verb + date.
  "Final exam schedule for Friday" / "Must be nice, see you Friday" no longer fire.
- Dedupe by text signature across captures (same text saved twice = one hint;
  a decided hint suppresses re-creation).
- `expires_at` = created + 7 days; `expire_stale_abstentions` sweep runs on
  Inbox list; priority low.
- `POST /inbox/bulk-dismiss` — hint kinds only
  (`reader_abstention`, `processing_quality`); obligations are skipped/reported,
  never bulk-eaten.
- Brief: abstention hints no longer inflate `pending_inbox_count`; separate
  `abstention_count` (compact: present when > 0; full: always).
- Decision semantics: `accept` on an abstention hint = acknowledged
  ("checked — nothing to track"), including legacy items whose stored choices
  lack accept. `manual_entry` creates commitments; `dismiss` dismisses.
  `capture_processing_failure` deliberately keeps retry/manual/dismiss only —
  an unreadable photo must not be accept-cleared silently.

## 2. Compact brief completeness (34/42 named, UBC absent Jan 15)

Jan 15 shape (8 due today incl. UBC 23:59, 2 tomorrow): before 5/8 named,
760 bytes, UBC overflow-only. After: 8/8 named, 1,077 bytes (~269 tok),
tomorrow counted in overflow.

- Adaptive cap on the wake/morning path only (`adaptive=True`,
  `max_chars >= 900`): >5 overdue/due-today raises the cap
  `900 + 110×(n−5)`, max 1600. Explicit small budgets (500) stay hard caps.
- Exact-time deadlines today sort before date-only ones, so a 23:59 deadline
  is never the alphabetical tail dropped (UBC is named even at cap 900).
- On heavy mornings tomorrow names yield (counted) before today titles
  shorten; title floor 12 (was 16) before any due-today name drops.
  Overflow counting remains the fallback beyond the adaptive cap.

## 3. Board-rephoto moved deadline duplicate (centripetal Jan 13 stale reminder)

Exact title, similarity 1.0 — but the item carried no `life_area_id` while
the existing commitment was School-linked, so the B10 untagged-source guard
downgraded the match to uncertain and accept duplicated it. Both captures
and the commitment were in fact School-linked.

- `find_obligation_match(..., source_capture_id=...)`: the guard now
  downgrades only when the commitment's linked areas and the source
  capture's linked areas do not overlap. Truly untagged sources still
  downgrade (B10 test unchanged); uncertain matches stay
  `possible_duplicate`, bulk-blocked, never auto-merged.
- Wired from preview, review-item creation, and confirm/accept, so the
  rephoto previews as confident moved-deadline, accept updates the existing
  commitment, and the stale reminder is superseded (exactly 1 pending).

## Deliberately not fixed

- Blurry `capture_processing_failure` accept still 409s by design (loudness).
- `_already_tracked` scans owner commitment `data` in Python (portable
  SQLite/Postgres); fine at personal scale, index if commitments grow huge.
- No full-suite run in this slice (targeted 83 + 61 + 11, harness 16/16);
  final integration owns the full suite + sim rerun.
