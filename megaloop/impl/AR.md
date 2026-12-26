# Megaloop CYCLE11 impl AR — brief due recall + push S1 recall

Branch `mega/impl-ar`, base `694216d` (integration-10). Local/synthetic
only, nothing pushed. Source: `megaloop/CLOSENESS.md`,
`megaloop/sim/RESULTS-c5.md` + c5 typical evidence
(`runs/c5-30d-typical/*-{ground-truth,evidence,briefs,score}.json`,
scorer `harness2/score.py`), AP/AJ lane reports.

## Diagnosis (from c5 evidence, not the gate table alone)

Brief due recall 0.91/0.89/1.0/0.95/0.88 and push S1 recall
nurse 0.86 / parent 0.83 / retiree 0.8 share one shape: **every miss is
exactly one obligation lost upstream of the brief/push surfaces.**
Admission (AP) and lead alerts (AJ) already work; nothing downstream
can name or push work that was never tracked, or that is tracked under
a wrong title.

| Persona | Missed obligation | What actually happened |
|---|---|---|
| student brief (2/21) | Finish Calculus problem set 5, due d23 | Reader extracted nothing from calendar or email (8%/source miss). Abstention hint fired, named no obligation, actor accepted it = "nothing to track". |
| nurse brief+push | Submit overtime claim form 2 (S1), due d12 | Two independent source cards (email clip + ingest), both rejected in one blind triage. Never tracked. |
| parent brief+push | Submit Hartman Dental payroll summary 1 (S1), due d8 | Email reader-missed; single ingest card rejected on due day. Provisional brief named it d7, gone d8. |
| retiree brief (2/16) | Bring choir sheet music folder 1, due d4 | Email-only, reader missed; generic hint accepted as nothing-to-track. |
| retiree push | Book Anne cardiology follow-up 2 (S1), due d25 | One source read correctly (card rejected), the other title-swapped to "follow-up 3" and was accepted: commitment/brief/push carried a nonexistent title (brief scorer prefix+date still hit; push numeric-token match missed). |

Root causes, in order: (1) reader miss -> hint that cannot become an
obligation; (2) single-tap ratification gate on dated source work --
one blind reject (typical actor rejects 15% sight-unseen) silently
drops an S1; (3) reader title mutation trusted over its own verbatim
quote; (4) escalation digest push title was generic ("N possible
deadlines"), naming nothing actionable; (5) lead alert = main - 24h
could land in post-night-shift sleep on a different roster day.

## Changes

- **Coverage rescue card** (`abstention.py`, `escalation.py`,
  `inbox.py`, `mcp_server.py`): when an uncovered/abstained line states
  title + explicit calendar date verbatim ("X is due 2027-01-27",
  "X due Jan 8, 2027"), the hint becomes a provisional obligation card:
  title names the work, accept tracks it through the manual-entry path
  (dedupe, privacy policy, lead+main reminders, source
  `coverage_rescue`), dismiss is respected, expiry extends past the due
  window, bulk-dismiss never eats it. It joins provisional brief naming
  and the escalation digest under the same safety screen as pending
  source cards (sensitive/conflict excluded, partition-annotated,
  deduped against a same title+due source card). Weekday-only,
  undated, question, and cancellation/completion lines keep the
  generic quiet hint. This is format parsing of a verbatim line, not
  meaning inference: no date or no verbatim title, no card.
- **Corroboration auto-track** (`inbox.py`): a dated obligation
  asserted by two independent captures/sources with identical title +
  due date tracks without waiting for a tap, under the owner's
  automatic action policy only. Either side may be a source card or a
  coverage-rescue card (nurse email+ingest, parent rescue+ingest,
  student calendar-rescue+email-rescue). Sibling resolves as
  corroborated; commitment stamped `corroboration_tracked`, explicitly
  not `user_confirmed`. Guards: same life area, distinct captures (a
  re-read is not a second source; two capture-less rows never
  corroborate), no cancellation/conflict/sensitive blockers beyond a
  sub-0.8 reader score, subject-partitioned captures never corroborate
  across the wall, and a prior user rejection/dismissal of the same
  obligation vetoes auto-track forever (fresh evidence may ask again,
  never override a no). `review`/`off` policy: no auto-track.
- **Quote-governs title snap** (`inbox.py`): proposed title absent
  verbatim but quote holds a same-length phrase differing in exactly
  one token (digit swap / near-typo) -> quote phrase becomes the title
  on card, claim, commitment, brief and push. Ambiguous or paraphrase
  titles are untouched (existing grounding flags govern).
- **Named digest push** (`escalation.py`): escalation digest title is
  the first deadline's title (+ "+N more possible deadlines"); body
  keeps the "not confirmed" hedge. The lock-screen line now carries
  the obligation.
- **Roster/shift-aware lead** (`commitments.py`): lead alert is shifted
  out of the owner's anchored sleep window (personal-day segments),
  bounded before the main alert, so a nurse's day-before lead does not
  buzz post-night-shift sleep when the due day is a day off.
  Coverage-rescue commitments get the lead+main pair like
  confirmed-source work.

Privacy walls intact: rescue/corroboration respect capture
processability, subject partitions, life-area scoping, suppression
patterns, and sensitive-category exclusion; no new data leaves the
owner scope. Brief token gate: provisional naming already budgeted by
AP (one provisional line counts toward the adaptive cap; trim yields
provisional-not-due-soon before due-tomorrow); dedupe prevents
double-naming. Night pushes: digest timing unchanged (sweep moment),
lead/main sleep-shifted; no new night surface.

## Tests

New `server/tests/test_megaloop_ar_brief_push.py`: title snap unit +
card/commitment/push title; corroboration tracks without tap
(lead+main, honest provenance), prior-rejection veto, review-policy
never auto-tracks, rescue+source and rescue+rescue corroboration;
rescue extraction verbatim-only (weekday/question/cancelled excluded),
rescue provisional entry + named digest + accept tracks with
lead+main, dismiss respected, plain hint stays quiet; lead shifted
out of roster sleep.

AR suite 12 passed. Regression batches (experiment venv):
escalation_guard/AJ/AP/finalfix_b15/loop_c1_ocr/antihardcode
57 passed + 1 failure (coverage summary now quotes the verbatim
source line; re-run green in next batch);
ab_ask_ignorer/inbox_trust/commitments 28 passed + 1 failure
(digest title now keeps the "(not confirmed)" hedge; re-run green);
ab ignorer + AR rescue + ratification/brief_quality/context_and_inbox
42 passed. Ruff clean on touched files. Full suite not re-run.

## Predicted sim movement (not measured; c6 sim is the proof)

- Brief due: student Calculus 5 (two rescues corroborate -> tracked,
  named d22/d23), nurse overtime 2 (corroborated -> tracked), parent
  payroll 1 (rescue+ingest corroborate -> tracked), retiree choir 1
  (single rescue: provisional-named d3/d4 while pending; accept tracks
  it) -> all personas ~1.0 on c5 shapes, token median unchanged in
  structure (provisional lines replace overflow, deduped).
- Push S1: nurse/parent tracked with lead+main; retiree cardiology
  title snapped to follow-up 2 (and two sources corroborate) ->
  1.0 on c5 shapes. Push precision: digest titles now match real
  obligations instead of counting as generic false pushes; no new
  push volume except lead alerts for rescue-tracked work.
- Residual risk is honest: a single-source, single-capture S1 whose
  only card is rejected still does not push -- that is the owner's no
  being respected, and no surface may override it. Corroboration and
  rescue shrink that to genuinely single-evidence work. Reader misses
  on undated/weekday-only lines still rely on the generic hint.

## Not claimed

- Sim not rerun in-lane; predictions above are from c5 evidence
  shapes, c6 is the proof. Ignorer/hostile actors not re-measured
  (provisional naming + corroboration should help the ignorer most:
  value no longer gated on triage for corroborated/rescue work).
- PG/iOS/APNs/real OCR/LLM/device unverified as before.
