# EK — hallucinated obligations: title/routine gate on EC grounding

Local/synthetic only, nothing pushed. Base `47f2663` (integration-29).
Gate **0/20 honest** — no sim rerun, no reviewers, targeted tests only
(D7 diet). Diagnosis from c29 evidence
`megaloop/sim/runs/smoke-candidate-2026-12-27-47f2663-*-modelon-cheap-fireworks/`
vs c28 `56c3169`.

Board: EK cards invented/routine obligations EC grounding let commit —
title must be evidenced by its quote, dropped instance numbers restored
from quote for twin dedupe, recurring routines card, dateless twins
dedupe; genuine obscured still commits suggested; gate 0/20.

## Diagnosis: EC loosened the wrong thing loose, EF innocent

Hallucinated/stranger commitments: c28 0/1 typical, 0/0 ignorer →
c29 2/5 typical, 1/3 ignorer. Mechanism is exact: **bn_extraction
committed 0 obligations in all four c28 cells and 20 in c29** (EC
redaction-tolerant grounding + obscured-commit). 10 of the 20 are the
scorer-hallucinated ones (the 11th FP, p2 "Submit invented quarterly
report", is pre-existing `confirmed_source`, present in c28 too).
EF's nightly packet is not in this lane at all; cheap-model variance
supplied the reader errors, but every one is deterministically
catchable at the gate:

| shape | count | evidence |
|---|---|---|
| Numeral-stripped duplicate | 5 | Quote "Pay daycare invoice **1** is due [phone] (Friday)", title drops the number. `obligation_identity_match` requires numbers to agree, so the already-tracked twin (pre-existing in 4/5) was invisible and a duplicate committed. Only 2/5 came via the obscured-uncertainty path; 3 were plain active proposals whose quotes EC grounding newly passed. |
| Recurring routine as obligation | 5 | "Gym before school [phone]:30 - 15:10 Recurring calendar event." etc. (Saturday tutoring, Coach soccer, Daycare drop-off x2). Quotes ground verbatim; nothing checked routine-vs-obligation. Daycare x2 also exposed dateless identity requiring a shared source, so the second capture re-minted it. |

Grounding itself was correct — every quote is real. What EC exposed
is that the commit gate never checked the *title* against its quote,
and its elif chain let the obscured path skip quote scrutiny
entirely. Genuine EC wins are real too: 10/20 bn commits are true
obligations (3 via obscured path), and uncertain cards fell 51 → 2
across the four cells. Reverting EC would re-bury those; the gate
needed the missing semantic checks, not tighter grounding.

## Fix (`obligation_extraction.py`, `model_wiring.py`)

- **Title evidenced by quote** (`title_not_evidenced_by_quote` →
  card): every distinguishing number in the title must appear in the
  quote and a majority of content words must (morphology paraphrase
  counts, coach/coaching; invention does not). Kills invented title
  on a real quote, generic-boilerplate quotes ("is due [phone]
  (Friday)"), placeholder-hidden invention ("Reminder: [phone] is
  due…"), and invented instance numbers. Binds the obscured path too
  (elif chain restructured; EC obscured commit otherwise unchanged).
- **Numeral completion** (`title_completed_from_quote`): title token
  sequence in the quote immediately followed by a short number +
  "is" restores the distinguishing number from evidence — never
  invents — so identity matching sees the tracked twin and dedupes;
  with no twin it commits under its true full title.
- **Recurring routine cards** (`recurring_routine_not_obligation`):
  quote says recurring and states no due/deadline item → card, not
  commit. A specific due item inside a recurring event still commits.
  Nightly structure lane owns routines.
- **Anti-stitch grounding**: consecutive redaction segments must be
  within 64 source chars — a placeholder replaced one field, so a
  segment found a whole reminder later is stitching (next reminder's
  Saturday grounding this one's date), now `ungrounded_quote`.
- **Dateless twin dedupe** (`model_wiring._apply_extraction_result`):
  exact normalized title with both sides dateless is already tracked,
  no second suggested commitment (subject partition guard unchanged).
- Prompt v2 (both single + batch): exclude recurring routines unless
  a due item is stated; copy distinguishing numbers/names exactly.
  Gate is the enforcement; prompt is the hint.

Silence never ratifies: commits still land *suggested*, cards carry
no committed date, nothing auto-plans.

## Counterfactual replay (labelled, not a rerun)

Replaying the 20 c29 bn extractions through the new gate (source
reconstructed from each quote, `[phone]` → due date/hour): 5 routines
card (second Daycare card dedupes by uncertain-card identity), 5
stripped titles complete — 4 then dedupe against their pre-existing
twin, 1 ("Update portfolio case study 1") commits as the genuine
obligation it is — and all 10 genuine commits, including the 3
obscured-path ones, still commit. Counterfactual hallucinated
commits from this lane: 10 → 0, genuine suggested preserved 10/10
(+1 recovered). Residual, out of scope: p3 "File quarterly tax
instalment 1" committed misdated (due Jan 10, created Jan 11) beside
its Jan 17 twin — duplicate/misdate, not hallucination.

## Tests (targeted, D7)

New `test_megaloop_ek_hallucinated_obligations.py` (9, 7 red first):
genuine obscured commits, numeral completion (active + obscured),
invented title on real quote cards, generic/placeholder-hidden/
invented-number quote shapes card, stitched quote cards, recurring
routines card while due-item-inside-recurring commits, paraphrase
title commits, completed title dedupes against tracked twin
end-to-end, dateless exact-title twin not recommitted.

Run with borrowed venv (`mega-impl-ah/server/.venv`), serial:
EK+BN+EC **27 passed**; BU+DV+CZ1+integration-12 **34 passed**;
commitments+email/calendar obligations 17 passed, 2 failed —
both failures reproduce on unmodified base `47f2663` (stash-checked),
pre-existing, not EK. No full suite, no sim, gate 0/20.
