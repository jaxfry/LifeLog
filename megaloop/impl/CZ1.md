# CZ1 — c8 crash + duplicate obligations

2026-12-26. Worktree `mega-impl-cz1` @945a30a (integration-15),
local/synthetic, no push. Inputs: sim RESULTS-c8 (partial salvage,
int14 8f9207f), impl BN/BO/BU/BW/BX reports. No sim run (D6);
unit/integration tests reproducing c8 shapes only. Borrowed
experiment venv (`uv` absent in VM, as prior lanes).

## 1. Crash: brief `AttributeError: payload` (multiseed s7 p1)

Root cause: `compile_context_brief`'s pending-inbox query projects
explicit columns (`id/kind/source_type/source_id/capture_id/
life_area_id/title`) into SQLAlchemy `BaseRow`s, but the
reader-abstention branch reads `row.payload` for
`rescue_obligations`. The projection predates the rescue check
(AR aecc8cd added the check after f6104ae's projection); the
short-circuit `row.kind == "reader_abstention"` means it only
crashes when a pending abstention is in brief scope — seed-specific,
which is why other cells and the brief suites stayed green.

Fix: add `ReviewItem.payload` to the projection
(`app/services/mcp_server.py`). Audited the brief's other row
projections (`notice_rows` already selects `payload`;
commitment/connector rows select every accessed column).

Regression: pending rescue abstention + plain abstention in scope →
brief returns, rescue counts as pending, plain as `abstention_count`.
Reproduced pre-fix with the exact c8 traceback.

## 2. Duplicate obligations (c8: silent 6–17/cell, Robin 8/8)

### Diagnosis by era change

- **BO (primary).** Similarity-confident matching was deleted in
  both mint paths: `find_obligation_match` (Jaccard ≥0.8 confident →
  exact-title-only) and `matching_capture_commitments` (same), plus
  `_titles_cover` exact-only so sibling cards were never retired.
  Every paraphrased restatement ("Chemistry titration lab report"
  → "Submit Chemistry titration lab report") then minted a fresh
  planned commitment; the reconcile path did not even flag it
  `possible_duplicate_of`, so duplicates were silent. Merge
  adjudication only resolves them if the nightly model is enabled
  (default off) and the user decides each pair.
- **BX (shared-device pairs).** Held minting deduped only by its
  own `shared-device:{capture_id}` mapping key: a plain copy minted
  before quarantine landed (or from a second capture — mail vs
  calendar) did not block the held `Robin Ashford: …` copy, and
  plain paths could not see the held copy back
  (`find_obligation_match` candidates excluded `suggested`; held
  title carries the name prefix). Result: plain + held, 8/8.
- **BU (double path, conditional).** Capture extraction mints
  `suggested` rows beside the reader path; its twin check was exact
  title + `data.due_date` only, and suggested rows were invisible
  to confirm matching, so accepting the reader card minted a plain
  twin. Flags default off, so c8 contribution depends on sim
  enablement — fixed as a wiring hazard regardless.
- **BW (amplifier, not a mint).** Digest coalesce/defer keeps
  sibling cards pending longer; bulk recheck recognised only exact
  duplicates, so paraphrase siblings were skipped in bulk and later
  accepted one-by-one into BO's duplicate mint.
- **BN (minor).** Rescue/manual dedupe was canonical-title + due;
  paraphrase/held-prefix titles duplicated there too.

### Fix: identity-key dedupe at every mint

New helpers in `app/services/commitments.py`:
`obligation_identity_match` = title core (content tokens, action
words and `Name:` label prefixes stripped; ≥0.8-similar rename with
identical numbers, or abbreviation rename) **+ same due date**,
with a shared source capture allowing one dateless side. Callers
add the subject-partition scope. Title alone never merges;
similarity alone never merges; same title/core at a different due
is uncertain/distinct (BJ), and several same-title records resolve
by due identity instead of `ambiguous_exact` when the due singles
one out. A unique exact title at a different due remains confident
only as the previewed, bulk-blocked moved-deadline user decision.

Applied at: `find_obligation_match` (now takes `due_date`;
`suggested`/held rows are candidates, returned with `quarantined`
so callers never name or promote them), `confirm_source_obligation`
(passes due; promotes a non-held suggested twin, never a held one),
`matching_capture_commitments` + reconcile (paraphrased context at
same due matches; subject partition enforced; a mint that merely
resembles open work is flagged `possible_duplicate_of`, never
silent; extraction-suggested twin promoted instead of duplicated,
held twin left untouched), `track_owner_obligation` (reuses/holds
a linked or identity-matching existing copy instead of minting the
held twin; links the capture so link-quarantine and batched
correction govern it even if the row was explicit), BU extraction
twin check, rescue/manual `find_duplicate_commitment` (+ subject,
held rows not promoted by typing), claim-projection reconciliation,
shape-proposal ratification, inbox preview/surface (pass due;
quarantined twin never named in preview, summary, or closure card),
and bulk-accept recheck (identity duplicates merge in bulk).

Quarantine not weakened: held copies absorb restatements without
promotion, naming, brief, or push; only attribution correction
releases them. Brief/push behaviour unchanged (BX/CB suites green).

## Tests

`server/tests/test_cz1_crash_duplicates.py` — **13 passed** (all 10
original shapes failed pre-fix): brief abstention crash; paraphrase
same-due confident / different-due uncertain; same-title distinct
dues resolve by due + ambiguous without due; subject partition;
numbered distinct work; confirm paraphrase merges; confirm against
held mints no plain twin and stays held; held mint reuses plain
copy from same capture and identity match across captures;
reconcile matching with paraphrased context; BU extraction twin;
manual/rescue dedupe with held staying held.

Neighbours (borrowed venv): BX+CB+BU+BN+BO+BW 46, brief
completeness/quality + email-calendar + inbox-trust 42,
integration14/15 + escalation + sim-regressions + context-inbox 41,
commitments + subject-walls + anylife-surface + amendments 31,
c1/c2 adversarial + audit-b10 + open-loops + ratification 75,
anylife surface/platform/frontdoor 24 — all passed. Ruff clean on
touched files. Full suite not run.

## Residuals

- Paraphrases beyond core/≥0.8 similarity at the same due (extra
  content words) still mint, now flagged `possible_duplicate_of`
  for merge adjudication instead of silent. Dateless paraphrase
  restatements from different captures likewise stay separate
  (identity needs due or shared source) — deliberate BJ trade.
- Existing duplicate rows already minted are not retro-merged;
  merge adjudication/user decision still owns those.
- BU contribution to c8 specifically is unproven (flags default
  off); BO+BX are sufficient to explain the measured shapes.
- No sim re-run per D6; next sim cycle should confirm duplicate
  counts and that brief/push suppression (BW era, separate lane)
  is not conflated with this fix.
