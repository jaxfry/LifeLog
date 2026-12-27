# CZ2 — brief/push suppression regression (c8)

Local/synthetic only, nothing pushed. Base `mega-impl-cz2` @945a30a
(integration-15; c8 ran @8f9207f integration-14, so BY/CA already
landed). Inputs: `megaloop/sim/RESULTS-c8.md`, BW/BU/BQ reports
(in-repo `megaloop/impl/`), BY/CA reports. No sim re-run; scripted
reproduction only (D6).

## Root cause evidence

Trace of one S1 (interpretation 0.78, conclusion 0.78×0.83=0.6474,
due tomorrow, BW steady budget exhausted) at HEAD, before fix —
4 of 5 new regression tests red:

1. **BY's gate-quantity fix covered one card kind.** BY taught
   `escalation._effective_confidence` to read interpretation
   confidence, but only `source_obligation` previews carry it.
   `claim_confirmation` previews synthesized
   `{confidence: item.confidence}` (conclusion, stamped at mint in
   `reconciliation._review_confirmation`) and never read the claim's
   interpretation/modality/polarity; `commitment_acceptance`
   previews likewise read item/record conclusion confidence only.
   Same cleanly-read S1: named hedged as a source card, silent as a
   claim/commitment card. Pre-BW the typical actor accepted the
   card into a planned row and bypassed the provisional gate; BW
   digest coalescing/deferral removed that bypass, exposing the
   gate on every digest member — ask caps pass (charges 30/mo→4)
   while brief due/push S1 fall, obligation recall holds (rows
   exist), silent S1 stays 0 in scorer terms (tracked, unnamed).
2. **Suggested commitments had no push rung without a card.**
   BU/BN extraction lands commit-disposition proposals as
   `suggested` with no provisional card. `ensure_due_reminder`
   skips suggested, `plan_owner_pushes` read only planned/
   in_progress, AT ladder read only pending cards. Brief read the
   commitment directly (named), push never fired. Push depended on
   the ask-card surface, exactly the c8 shape.
3. **c8 brief crash reproduced in shape:** `compile_context_brief`
   pending-rows select omitted `ReviewItem.payload` while the loop
   reads `row.payload["rescue_obligations"]` — AttributeError on PG
   (c8 multiseed s7 p1), silent no-rescue on SQLite. A pending
   rescue hint killed/emptied the brief instead of naming hedged.

BQ stakes gate / BY closure suppression were not the drop in
reproduction: unknown tier still names due today/tomorrow, closure
test (BY) still passes, guards test below pins quarantine/low
reading/unresolved date holding.

## Fix

- `escalation.provisional_entries_for_items`: claim cards read
  interpretation/modality/polarity from the linked claim
  (owner-scoped); commitment cards read them from the suggested
  row's data. Threshold unchanged (0.70); conditional/negated
  still excluded explicitly. Digest members brief/push hedged
  under BW budget exhaustion; ask charge still denied, ledger
  cards unchanged (≤4/30 steady arithmetic untouched).
- `escalation.pending_escalations`: also reads suggested
  commitments directly (`_suggested_commitment_entries`), hedged
  provisional entries deduped against card entries by commitment
  id and title+due+subject (duplicate rows name once). Walls:
  quarantine (flags + linked capture), closure-pending,
  conflict/unknown/ambiguous or needs-review date,
  conditional/negated, sensitive title, known reading confidence
  <0.70. Unknown confidence (extraction word only) may
  digest/brief hedged but cannot lead — lead still requires
  consequential-as-proposed + confidence ≥0.70. Subject partition
  openness carried through; sealed/quarantined never digest.
  This feeds digest sweep, lead scheduling, and
  `plan_owner_pushes` (digest member `commitment:<id>`) with no
  ask charge and no ratification. Brief path unchanged for
  suggested rows (already named via open_commitments — no double
  naming).
- `mcp_server.compile_context_brief`: select `ReviewItem.payload`
  in pending rows (c8 crash).
- Sweep priority-flip skips direct `commitment:<id>` entries (no
  card row to raise); stamp lookups already fail closed on
  non-UUID ids, so direct entries never displace or exempt.

Night/quiet guards untouched (BY digest clamp + lead guard still
pass); ignorer protection: deferred/never-accepted items name
hedged and digest-fire, status stays pending/suggested.

## Tests

New `server/tests/test_megaloop_cz2_brief_push_suppression.py` (5):
claim-card digest member under exhausted BW budget briefs +
digest-pushes hedged, ledger still 3 cards, item stays pending;
suggested-without-card briefs, plan_owner digest includes it,
sweep digest fires, stays suggested; commitment_acceptance lead
fires due-3d with exactly one entry (no double naming); brief
survives pending rescue hint and names it; guards — quarantined /
weak-reading / unresolved-date suggested rows never escalate.

Before fix: 4 failed, 1 passed (guards). After: CZ2 5 passed.
Neighbours (experiment venv): CZ2+BQ+CA 33 passed;
BW+BY+AT+brief_quality 28 passed; escalation_guard+AB+AJ+
integration14 27 passed; integration15+inbox_trust 20 passed.
Ruff clean on touched files. Full suite not run.

## Residuals / not claimed

- No sim re-run: brief due / push S1 recovery is proven on the
  scripted shapes above, not measured in harness2. Next cycle
  must confirm typical/ignorer/churn cells and watch push volume
  (direct suggested digest members are new push surface; daily/
  weekly proactive caps and one-digest-per-day still bound it).
- Direct suggested entries carry no stamped tier, so they never
  displace or earn the named-S1 ask exemption (fail-closed);
  nightly stakes classification of suggested rows (CA) can still
  stamp the row, but tier is not yet read into the direct entry.
- BN suggested rows with only a confidence word digest hedged
  inside 48h but get no due-3d lead until a numeric reading
  confidence/consequential signal is stamped upstream.
- Duplicate suggested rows still occupy brief admission slots
  (named once on push, possibly twice in brief); dedupe at
  extraction/merge (BO) remains the owner of that count.
