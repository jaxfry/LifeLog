# DK — confidence-gate collapse + inference proposal stack

Base `8e6a41d` (integration-23), branch `mega/impl-dk`, local only,
nothing pushed, synthetic only. Spec: `megaloop/DISEASES-gates.md`
§1/§2/§8/§9 (+§10 merge cap, §11 ambiguous-date naming).
Gate: **0/20 honest** — no sim, no reviewers, no full suite run.

## 1. One naming predicate (was: replicated 0.70, 3 quantities)

New `server/app/services/naming_gate.py`:
- `hedged_nameable(title, modality, polarity, interpretation_confidence,
  grounded/grounding_score, flags)` — grounding + modality/polarity +
  a coin-flip floor (`READING_FLOOR=0.50`) on the *reading* only.
  Conclusion/authority/modality multipliers are not an input, so a
  clean S1 (interpretation 0.78, conclusion 0.647) cannot die on them.
  Unknown reading names hedged; measured <0.50 holds; 0.69 names
  exactly like 0.70 (cliff gone both ways).
- `proven_reading_confidence(...)` — known interpretation governs;
  stamp/column conclusion ≥ floor is a lower bound proving the
  reading; weaker (0.55 attribution cap) is unknown, not weak.
  Replaces the three duplicated ≥0.70 proof blocks.

Wired into: escalation provisional safety + suggested-commitment
entries + lead eligibility (consequential + predicate; caps/quiet/
night unchanged), stakes classification eligibility + provisional
lead candidates, inbox acceptance-card minting, shared-device held
count weak check (audience/quarantine logic untouched, DH),
note-reading correction flagging (grounding+floor only; uncertain
corrections still flag — uncertainty is why the review card exists).
Ambiguous dates now name hedged on their provisional date in
suggested entries (§11); conflict/unknown still hold.
`PROVISIONAL_MIN_CONFIDENCE` / `LEAD_MIN_CONFIDENCE` deleted.

Audience boundary kept: predicate decides *reading*, never audience.
Partition/quarantine/grant/broadcast/sensitive/suppression checks
remain at every caller exactly as before; held titles still never
reach grant/broadcast surfaces.

## 2. Inference proposal stack (was: .70/.80 + .69 ceilings + deletion)

- Deleted: `PROPOSE_THRESHOLD`, `CONSEQUENTIAL_THRESHOLD`,
  `INBOUND_CEILING`, `SINGLE_SOURCE_CEILING`, `LABEL_QUALITY_CEILING`,
  onboarding `PROPOSAL_THRESHOLD` eligibility. `propose_threshold_for`
  now returns the one quality floor 0.40 for every kind (snapshot/
  ledger compat). `apply_evidence_ceilings` is a deprecated shim
  returning existence **unclamped** + named `evidence_holds`.
- `evidence_holds()` (amendments): single_source,
  no_user_side_evidence, inbound_only, shared_attribution_only,
  automated_sender_only — recorded on pattern+components, shown as
  counter-evidence. Descriptive-only / weak-label / merge-candidate
  are likewise named holds; merge twins are no longer capped
  tentative (§10).
- No silent deletion: `detect_all` keeps below-0.35-label candidates
  (`label_below_floor`); legacy sweep demotes junk/below-floor to
  candidate with `proposal_holds`, never withdrawn; org-echo keeps
  state/score with a merge hold.
- Quality gate (`proposal_quality_holds`, the whole gate):
  descriptive-only, below-floor label (places/user/model labels
  exempt), below forming floor, and **consequential identity on
  inbound/shared/automated-only evidence** (the old ceiling as an
  honest boolean — a job only other people asserted is never asked).
  Everything else proposed is asked in calibrated value rank under
  the unchanged ask budget + outstanding cap + card completeness +
  sensitive consent. Weak-but-real labels (0.35–0.55) propose with
  hedged kind-open phrasing; 0.55 is phrasing only.
- Model adjudication where wired: labeller gate no longer requires
  existence/label thresholds; `surface_proposals` runs it on ranked
  candidates *before* the quality gate (bounded examination
  `max(4·slots, slots)`), and an adjudicated label lifts the
  weak-label hold. Sensitive/user-named still never labelled.
- Onboarding proposals: proposed-state + rank + day-1 budget, no
  0.70 eligibility (0.70 remains a confidence-words band only).

## 3. Recall coverage (anchors keep, coverage replace)

`assess_evidence`: anchors still literal; direction-reversal now
vetoes (not merely fails to support), plus a tiny antonym/converse
opposite-fact veto (sold≠buy, owner-borrowed≠lend). Support by
shape: attribute lookups ("what/when is my X") need every salient
term (passport photo ≠ passport number; dentist office ≠ dentist
appointment); event recall needs ≥half (kitchen→cooking,
park→vehicle/garage now pass — the BS residual false-abstains).
Voice quoting and cited-quote fallback use the same predicate
instead of a copied >0.5 sentence-coverage threshold.
`canonical_abstention` byte-identical (pinned by test).

## Thresholds that remain, and why

- Naming `READING_FLOOR 0.50` — below coin-flip the reading is more
  likely wrong than right; even a hedge misleads. One quantity.
- Grounding fuzzy floor 0.95 — format enforcement, upstream mint.
- S1 ask-cap exemption `S1_MIN_CONFIDENCE 0.70` (amendments) and
  push displacement stamp ≥0.70 (escalation/stakes) — stronger
  actions (spending ask budget / cancelling another push), DG's
  machinery; deliberately not collapsed into naming.
- Inference forming floor 0.40, label floor 0.35 (hold, not delete),
  label phrasing 0.55+margin 0.15, existence honesty cap 0.95,
  group/texture/keyword scoring caps (ranking arithmetic, not
  vetoes), ask budget/outstanding/card/consent enforcement.
- Auto-track/bulk-accept 0.8, reconciliation auto-apply,
  subject-continuity identity ask 0.7, attention interrupt 0.75 —
  state-change/identity bars, out of DK scope, unchanged.
- Detector pattern fractions (weekday ≥0.7 etc.), entity-resolution
  similarity flag ≥0.72 — candidate generation, not decisions.

## Tests

New `tests/test_megaloop_dk_confidence_gates.py` (10 tests): clean
S1 named, 0.69/unknown cliff gone, weak/conditional/negated/
ungrounded held, escalation entries end-to-end, no ceiling clamp,
holds persist tentative, provenance hold consequential-vs-routine,
ranked surfacing with no deletion/clamp, labeller lifts weak label,
recall shape rule + vetoes, abstention byte-identical.

Existing tests updated where they pinned the disease (weak reading
fixtures 0.5/0.65 → 0.4; ceiling/clamp/deletion assertions →
holds/tentative; BS residual false-abstains → paraphrase pass).
Targeted batches run (bf venv; this worktree has no venv/ruff):
DK 10 ✓; amendments+AS+BS+onboarding, escalation+AT+stakes,
precision+AQ, engine, school/nurse, BY/CZ2/DF, merge/BO+BX+brief
quality, integration 12/14/20/21/22/23, wiring/AR/AP, note-reading
— all green after the fixture updates above. No full suite, no sim.

## Residuals / honest limits

- Proposal volume will rise (ranked, budget-capped at ≤3
  outstanding + decaying ask budget); precision of the newly
  askable weak-label band is unmeasured — calibration fit now has
  unclamped scores to learn from, but nobody has run it.
- Labeller is still only wired where callers inject it; with no
  labeller, weak-label holds persist tentative (recoverable).
- Recall shape rule is still lexical: attribute paraphrase
  ("doctor's name" → "Physician: Dr. Patel") still abstains, by
  design; semantic retrieval/model second signal remains future.
- S1 stamp mechanism (§5) and stakes re-judgement (§6) untouched.
- `apply_evidence_ceilings` shim kept for compat; delete after
  other lanes merge.
