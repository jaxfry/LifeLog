# Email/calendar obligations + moved deadlines (B7, 2026-12-24 night run)

Thesis: stop remembering without worrying — regardless of source. The board
path worked; the non-board path leaked. Sim baseline (T2): 7/11 email and
1/1 calendar obligations never became commitments (incl. UBC application,
AP CS milestone); a moved lab-report deadline duplicated instead of
updating.

## Diagnosis (proven by failing-first tests)

1. **Provenance mislabelled.** Every text capture — note, voice, email clip
   (`POST /captures/clip`), calendar entry (`intent="calendar"`) — got an
   evidence document with `authorship="user"`, `parser="user_text"`. The
   reader was told a teacher's email was the user's own writing.
2. **The gap between two paths.** Direct-user obligations auto-track only
   when asserted/unattributed/`direct_user` (`reconcile_reading_actions`
   gate). Source obligations reach the Inbox only for non-user-authored
   documents (`_review_source_obligations`, the board-photo path). A
   correctly-read email obligation is `modality="reported"` with
   attribution, in a document labelled user-authored → skipped by the
   first, never offered to the second. It vanished with only a coverage
   rejection note. Same for calendar deadlines and for third-party
   obligations quoted inside the user's own notes.
3. **Reader prompt bias.** Instructions asked for "explicit first-person
   obligations" only, inviting abstention on third-party deadlines.
4. **Moved deadlines.** `confirm_source_obligation` matched exact title
   only, and on a match *kept the old date* (no update without a manual
   correction). Title variants or an already-completed original created a
   duplicate commitment instead.
5. **Sim-harness artifact (separate, not product).** Part of the T2
   7/11 is the harness reader seam: `sentence_with()` collapses newlines
   in the email header, so the registry quote is not a verbatim substring
   of the fed text and the scripted reader never proposes it. A sim rerun
   will still show those as lost until the harness quote is fixed; the
   product leak above is proven independently by
   `tests/test_email_calendar_obligations.py` with verbatim quotes.

## Fix

- **Route-aware provenance** (`intake.capture_text_provenance`): clip and
  calendar captures are `authorship="source"` (`clip_text` /
  `calendar_text`); notes/voice stay user-authored. Pre-existing
  mislabelled documents are corrected on next evidence ensure (content
  untouched), so a re-read routes correctly.
- **One Inbox trust surface** (`inbox.review_source_obligation_claim`):
  board, email, calendar, and reported-in-note obligations all surface as
  `source_obligation` items with verbatim quote, parsed date + flags,
  source capture link, moved-deadline note. Confident items bulk-accept;
  reminders schedule on accept. Safety net in
  `reconcile_reading_actions` routes reported/attributed obligations from
  user notes here instead of dropping them.
- **Calendar decision: one-tap/bulk, not auto-track.** A calendar entry's
  explicit ISO timestamp is deterministic evidence and supplies the due
  expression verbatim when the reader proposes an obligation without one
  (routine events with no obligation proposal create nothing). Auto-track
  stays reserved for the user's own asserted obligations; third-party
  deadlines always get the user's confirmation, bulk when confident.
- **Reader prompts** (incremental + note reading): third-party obligations
  imposed on the user are proposed as `commitment`, `modality="reported"`,
  attribution named; never abstain for non-authorship.

## Moved-deadline matching rules (conservative)

`commitments.find_obligation_match`, owner- and Life-Area-visibility
scoped, open (`planned`/`in_progress`) commitments only:

- **Confident**: exact normalized title, OR content-token Jaccard ≥ 0.8
  with ≥ 3 shared tokens, identical numeric tokens (problem set 7 ≠ 8,
  milestone 2 ≠ 3), unique best candidate (margin > 0.15). Stopwords
  (`submit`, `the`, `assignment`, …) ignored, so "Chemistry titration lab
  report" matches "Submit Chemistry titration lab report".
- **Uncertain**: Jaccard ≥ 0.55 with ≥ 2 shared tokens, or no unique best.
  Preview flags `possible_duplicate`, blocks bulk-accept, and accepting
  tracks separately (`possible_duplicate_of` recorded). False merge is
  worse than a visible duplicate.
- **On accept (confident, date changed)**: existing commitment's date
  moves, old date → `due_history`, `moved_deadline` audit (from/to, claim,
  capture, similarity), old reminder superseded by the new one, no
  duplicate. The new source's privacy policy is never copied onto
  existing work (could widen visibility).
- **Preview** (`obligation.moved_deadline`): `{commitment_id, title,
  match, similarity, from_due_date, to_due_date, date_changed}` plus
  `moved_deadline` / `possible_duplicate` flags, computed live at read
  time. Item summary also states the move at creation.
- Direct-note restatements use the same confident similarity in
  `matching_capture_commitments` (same policy signature required); a
  changed date still goes through note-actions review before applying.
- Two or more exact-title open commitments = ambiguous identity: preview
  flags `ambiguous_match`, confirm fails loudly (pre-existing contract),
  bulk isolation reports the failure; never picks one.
- Completed/cancelled originals are **not** reopened or merged into; a
  reappearing assignment after completion tracks as new work. (The sim's
  early auto-completion was a wrong-date artefact, fixed by wave-1 dates.)

## Before / after on sim examples

| Example | Before | After |
|---|---|---|
| AP CS milestone email (comm-079) | no commitment, no Inbox item | Inbox item, quote + parsed date, confident, bulk-accept → commitment + reminder |
| UBC application email (comm-017, reported in note form) | dropped | Inbox item, not auto-tracked |
| Calendar UBC deadline (comm-144) | no commitment | Inbox item with exact due_at from entry timestamp, accept → commitment + reminder |
| Titration lab report moved (comm-026→048) | duplicate / old date kept | preview "moved", accept updates existing, old reminder cancelled, history kept |
| Voice "remind me…" (comm-012) | auto-tracked | unchanged, no Inbox item |

## Leftovers

- Sim harness quote/newline seam fix needed before T4 rerun can show the
  email improvement (harness lives outside this worktree).
- No client UI change: `obligation.moved_deadline` is in the API payload;
  web/iOS rendering of the moved line is follow-up.
- Real calendar sync via extensions already projects `suggested`
  commitments with revision review (`commitment_reconciliation`); this
  slice covers calendar-as-capture. Unifying the two is future work.
- Uncertain matches have no "merge into X" choice yet; user tracks
  separately or rejects. A merge choice is the natural next step.
