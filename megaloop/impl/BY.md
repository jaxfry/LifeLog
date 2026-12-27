# BY — ignorer silent S1 / night push / stale brief (c7 findings 1+5)

Local/synthetic only, nothing pushed. Base `mega/impl-by` @8f9207f
(integration-14). Evidence: `megaloop/sim/RESULTS-c7.md` +
`runs/c7-30d-{ignorer,typical}` score/evidence/briefs JSON, AT/AR/BQ/BW
reports. No sim re-run in-lane; no threshold tuned to the sim.

## Root causes (from c7 evidence, not the gate table)

1. **Silent S1s were gated on the wrong confidence quantity.**
   Every c7 ignorer silent item — nurse Pay daycare invoice 4
   (conf 0.6474), Submit overtime claim form 4 (0.6557), freelancer
   Invoice client retainer payment 3 (0.6474), plus student Physics
   lab report 3 (0.664) and the S3 portfolio/lemon items — sits just
   under AT's 0.70 provisional gate, while every item that *was*
   named sits at ≥0.7055. Those confidences are *conclusion*
   confidence = interpretation × 0.83 reported-third-party authority
   (exact: 0.78×0.83=0.6474, 0.79×0.83=0.6557, 0.85×0.83=0.7055).
   Gating hedged naming at 0.70 on conclusion silently demanded
   interpretation ≥0.843 for every source obligation. The reader had
   read these cleanly (0.78–0.80, verbatim title+due quote); the
   authority discount — which hedged "possible deadline (not
   confirmed)" naming already prices in — was charged twice. Bulk
   accept already corrected this quantity split (inbox preview);
   escalation never got the correction. A second source card existed
   for several silent items but with the date phrase missed
   (`due_date: null`), so AR corroboration could not rescue them.
2. **Night push: digest rung had no night guard.** AT's lead clamps
   quiet hours + hard 21:00–08:00 guard; `sweep_inbox_escalations`
   set `scheduled_for=moment`. The c7 ignorer-student digest fired
   07:55 UTC = 23:55 America/Vancouver, the run's only night push.
3. **Stale mentions: closure-pending work named daily.** Tracked
   work with a pending "Done? Stop tracking?" card (source announced
   completion/cancellation, verdict outstanding) stayed in brief
   admission until the owner decided — forever for the ignorer
   (nurse stale 35, student 39), days for typical (student 33,
   median 269/max 296 tokens near the 300 cap). Structures already
   stop present-tense briefing on `ended_announced_at` while state
   waits for the verdict; commitments had no equivalent.
   Typical-student brief due 0.952 itself is *not* an admission
   failure: the one miss (Return library book bundle 3, due
   tomorrow) was a card the typical actor rejected — the owner's
   no, which no surface may override (AR residual). Admission
   already ranks today > tomorrow > recent-overdue; freeing
   closure-pending slots is what this lane can honestly do for
   tokens/stale.

## Changes

- `escalation.py` — `_effective_confidence`: provisional safety and
  lead eligibility read **interpretation confidence** when the
  preview carries it (threshold still 0.70); synthesized previews
  without one keep the legacy conclusion floor. Because
  interpretation carries no modality weight, conditional
  (`possible`/`uncertain`) and negated readings are now excluded
  explicitly. Sensitive/conflict/cancellation/identity gates
  unchanged; naming stays hedged, nothing ratifies, ask budget
  untouched, lead budget/quiet/night rules unchanged.
- `escalation.py` — `_clamp_provisional_fire` extracted from the
  lead rung and applied to the digest: quiet hours + 21:00–08:00
  guard defer to 08:00 owner-local. A night-clamped digest firing
  next morning spends that firing day's push budget (carry-over
  count in the sweep budget check; lead allocation already counted
  digests by firing day), so deferral cannot mint a second push.
- `brief_quality.py` + `mcp_server.py` — brief entries whose
  commitment has a pending closure card are marked
  `closure_announced` (owner-scoped query, commitment already
  passed brief visibility) and treated as closed for naming:
  neither named nor counted as overflow, highlights included via
  `named_in_brief`. Derived from the pending card, so rejecting it
  ("keep tracking") resumes naming next brief with no stamp to
  clear; reinstatement dismissing the card does the same. Exact
  open/pending counts unchanged — state still waits for the verdict,
  silence never closes tracked work.

Deliberately not changed: BW's tier-A ask-exemption confidence gate
(spending scarce ask budget is a factual-confidence question, and
AT protection no longer depends on it); the 0.70 threshold itself;
overdue decay windows (7d ancient / BQ tier rules) — shortening
unknown-tier overdue naming would trade ignorer rung-3 protection
for stale points.

## Tests

New `server/tests/test_megaloop_by_ignorer_brief.py` (6): c7 silent
shape (interpretation 0.78 / conclusion 0.6474) gets named hedged
lead + digest/brief entry, nothing ratified; low-reading /
conditional / negated still excluded; digest at 23:55 local defers
to 08:00 and spends next day's budget (morning sweep suppressed
`proactive_cap`, one digest total); digest quiet-hours clamp;
closure-announced entry not named/not counted (unit); brief stops
naming closure-pending work while today/tomorrow keep slots, state
stays `planned`, rejection resumes naming.

Run (experiment venv): BY 6 + AT 6 + AB + brief_quality = 29
passed. Ruff clean on touched files. Full suite not run.

## Residual sim proof owed

- Next sim cycle must confirm: ignorer silent S1 nurse 2→0 /
  freelancer 1→0 (mechanism: all three now pass the gate with
  interpretation 0.78–0.79; budget contention in a >5/week cluster
  remains AT's known residual), night pushes 1→0, stale mentions
  down (closure-pending naming removed; unobserved completions and
  reader-missed closure announcements still stale until decay),
  typical push volume/precision (more items now lead-eligible —
  typical triage cancels pre-fire, but watch lead leakage), brief
  tokens (closure slots freed; provisional naming volume up).
- Student brief due gate: still hostage to single-source rejected
  cards; no honest fix in this lane.
- Subject-partition brief (`subject_brief.py`) does not yet apply
  closure-announced suppression to its open-commitment list.
- BW tier-A stamping upstream still incomplete (BW residual);
  interpretation-vs-conclusion for that gate is an open question,
  noted above.
