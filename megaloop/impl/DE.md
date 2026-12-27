# DE — ignorer S1 push (smoke c21 ignorer)

Local/synthetic only, nothing pushed. Base `mega-impl-de` @2e59cae
(integration-21). Inputs: `megaloop/sim/RESULTS-smoke-c21-ignorer.md`
+ c21 typical, AT/DD/CZ2 reports. No sim re-run (D6); scripted
ignorer shape only, manager re-smokes.

c21 ignorer p3/p4: brief due 1.0/1.0 (mostly count-hedge credit),
push S1 0/4 and 0/3 FAIL, silent S1 0, attribution card pending
undecided the whole run, all final commitments `suggested`
(12 p3 / 9 p4). Typical push S1 1.0 was decision-dependent.

## Diagnosis (run evidence, not speculation)

1. **Attribution pending is the whole story for held S1s.** Every
   final commitment in both cells is `attribution_pending` +
   `quarantined`. CZ2 direct-suggested entries exclude quarantined
   rows (`commitment_quarantined` / link quarantine) and the AT
   ladder candidates come from `pending_escalations`, so neither
   ever names a held S1 — correctly, titles must not leak. The
   only held push surface was DD's append-only count hedge; p4
   never had a named digest to append to, so it pushed nothing
   all run. Scheduler is not the cause: sweeps ran (p3's 3 pushes
   carried the appended held count).
2. **Confidence/tier stamps would have blocked the lead anyway.**
   The rows carry no `interpretation_confidence`, column
   confidence None (confirmed-source) or 0.55 (weak attribution
   cap), and `s1_metadata` with tier None, `eligible_named_s1`
   False, consequential in the stamp only, conclusion confidence
   0.63–0.78. A non-held twin could digest hedged inside 48h
   (unknown confidence) but never lead (lead gate reads entry
   confidence, which was None), and direct entries carried no
   `s1_metadata` for tier ordering/displacement.

## Fix: protection must not require a decision

1. **Non-held suggested S1 — named hedged lead/digest (AT
   ladder).** `_suggested_commitment_entries`: a title+due-matched
   `s1_metadata` conclusion stamp ≥0.70 proves the reading gate
   (conclusion = interpretation × factors ≤1, so interpretation
   ≥ conclusion) and sets entry confidence, earning the due-3
   named lead under the existing caps/quiet/night budget. A
   weaker stamp proves nothing either way: confidence stays
   unknown (digest hedged inside 48h, no lead) instead of
   excluding the row on the 0.55 attribution-cap column. A known
   weak interpretation (<0.70) still holds the row entirely.
   Consequential now reads the stamp only when it matches this
   title+due; the matched stamp rides the entry for tier
   ordering/displacement. No tier stamp is required to lead
   (AT gate is consequential + confidence; tier A remains only
   for displacement/exemption).
2. **Held S1 — bounded standalone count push.** `held_due_signal`
   now reports `undecided_count`. In `sweep_inbox_escalations`,
   held-due still appends to a pending named digest when one
   exists (DD). With no digest to append to, an undecided pile
   due ≤48h (signal window overdue..tomorrow) earns ONE
   standalone count-only urgent push in the day's digest slot —
   same idempotency key, so bounded 1/day, re-sweeps update it,
   a delivered/dismissed digest is never resurrected or doubled,
   and the same proactive daily/weekly caps, attention-off wall,
   and quiet/night clamp apply exactly. Title/body/payload carry
   count + window only (`standalone_held_due: true`, no items);
   held titles/labels never appear. Post-reject still-held piles
   keep counting for brief/append but never stand alone.
3. **Silence never ratifies**: rows stay `suggested` +
   attribution-pending, no ask charged by either rung, caps exact
   (cap 0 / attention off suppress the standalone too).

Precision note: the standalone held push is the c20 precision
risk, now warranted and bounded — undecided only, due ≤48h only,
1/day, and only when no named digest exists to carry the count.
Typical users who decide attribution (or have any named digest
that day) never see it.

## Tests

New `server/tests/test_megaloop_de_ignorer_s1_push.py` (6, red
first: 3 failed in the c21 shape): ignorer held S1 standalone
count push (no titles/labels, 1/day, next-day fresh, nothing
ratified); bounds (attention off, cap 0, night sweep fires 08:00
local); post-reject + far-due never standalone; append wins when
a named digest exists; non-held c21-shape row leads named/hedged
due-3 09:00 local with no decision; weak stamp digests/no-lead,
weak interpretation holds.

Updated to DE semantics (intent preserved): DD held-push test
(standalone bounded + append conversion), CZ2 guards test
(count-only standalone, no leaked titles), integration-21 exact
held-signal dict (`undecided_count`).

After fix (experiment venv): DE+AT+DD+CZ2+CM+BW+DC+DA+DB+BY+CA+
integration20+integration21 **80 passed**. Ruff clean on touched
files. Full suite not run.

## Residuals / not claimed

- No sim re-run: push S1 recovery for the ignorer depends on the
  scorer crediting a count-only held push (it cannot title-match
  a held S1 by design) and/or on attribution being decided; the
  named-push path is proven only for non-held suggested rows.
  Manager re-smoke must judge held-push precision under the
  1/day bound and whether count credit applies.
- Held S1s still never push by name — that is the quarantine
  wall, not a gap; the standalone count is the maximum surfacing
  without a decision.
- Rows whose only confidence is a sub-0.70 conclusion stamp get
  digest/brief naming but no lead until an interpretation score
  or stronger stamp lands upstream.
