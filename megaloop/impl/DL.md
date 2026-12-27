# DL — sensitive-scope narrowing + egress coherence

Worktree `~/workspace/lifelog/mega-impl-dl`, branch `mega/impl-dl`,
base `8e6a41d` (integration-23), commit `dd1afd9`. Local only,
nothing pushed, synthetic only. Gate: **0/20** (no sim/reviewers run,
per lane instructions; no full suite).

## What changed

### 1. Sensitive scope narrowed (label, don't ban, for the owner)
- Central helpers in `amendments.py`: `sensitive_categories_for`
  (all detected categories, not first), `canonical_sensitive_category`
  (aliases; unknown tags stay unknown), `sensitive_consent_allows` /
  `sensitive_blocks_remote` (consent `None` = absent/default-off;
  unknown category never consented), `owner_sensitive_annotation`
  (`sensitive_category`, `audience=owner`, `surface_privacy_tier=2`,
  `owner_only=True`, `broadcast_safe=False`).
- Owner surfacing un-banned: provisional escalation entries (card +
  direct suggested) and suggested-commitment acceptance cards now
  include sensitive titles, hedged ("not confirmed") and annotated.
  Explicit owner bulk-accept may accept them. Silence still ratifies
  nothing; corroboration auto-accept keeps its sensitive wall (not an
  owner verdict).
- Tier-0 wall kept: named provisional leads exclude `broadcast_safe
  =False`; the digest push carries sensitive entries count-only
  ("N possible private deadlines — open LifeLog to see", no title, no
  category, payload = count/ids/due dates only; prune keeps the
  count digest alive correctly). Push planning likewise: no named
  provisional/digest candidate, count-only digest candidate when
  sensitive-only so the scheduler still sweeps.
- Grant wall kept: MCP whole-life brief and subject-scoped brief
  exclude `owner_only` provisional entries entirely.
- Held-due counting: sensitive held rows now count (count-only
  signal; counting is not naming). Attribution naming untouched (DH).

### 2. Egress coherence (consent before remote packets)
- `build_evidence_packet(..., sensitive_consent=None)`: remote
  evidence/corrections/merge-pairs (incl. list values and reason)
  blocked per category without consent, restored with consent-on.
  Candidate `label_hint` now screened/stripped (previously egressed
  unscreened). Explicit unknown category tags fail closed even with
  all known categories consented. Sealed partitions / unknown
  lineage unchanged and not consent-restorable.
- Callers thread real consent: nightly adjudication, capture
  extraction (`model_wiring` + `extract_obligations`).
- Model-minted sensitive labels screened at minting:
  `validate_proposals(..., sensitive_consent)` demotes
  `sensitive_without_consent` (novel-label fail-closed; sensitive
  inference stays default-off even if the model is default-on — DI
  composes, never overrides).
- Stakes: remote prompt only under category consent; without it a
  local deterministic fallback tier (B/push ≤3d, else C, never A/none,
  stamped `source=local_fallback`, provider `local`) instead of
  unknown-tier silence. Fallback stamps are re-judged once consent
  or a local model allows. Withheld ledger row when nothing egresses.
- Brief phrasing: consent-on restores remote phrasing; otherwise the
  existing local template fallback, counted, plus a withheld row
  when all entries are sensitive-blocked.
- Legacy raw choke points screened, not just ledgered:
  `call_llm` (user-side text), embeddings, and the pydantic-ai
  `AccountedModel` wrapper detect categories, load consent before
  any provider attempt, skip remote providers without consent and
  try local ones (fallback), ledger one `model_withheld` row, and
  raise `SensitiveEgressBlocked` (subclass of
  `ModelProvidersUnavailable`, so existing fallback paths trigger)
  when no local provider serves. No owner/session = consent absent.
  Ask-pipeline wrapper no longer ledgers egress that the choke point
  will withhold.
- Ledger promise matches reality: egress rows carry
  `sensitive_screening` + detected `sensitive_categories` (closed
  vocabulary, never content); summary whitelists them; coverage text
  states the exact promise — detected sensitive text remote only
  under per-category consent, lexicon is a floor not a proof of
  absence, audio/image media ledgered `unscreenable_media` (explicitly
  not screened) at transcription/vision.

### Detector honesty
No new lexicon terms. The 9/9 BS novel shapes are caught by the CP
second signal (pinned in tests as detection, not completeness);
unknown tags and model-minted labels fail closed. A novel euphemism
the screen misses can still egress in raw text — the ledger says
`consent_checked` + detected categories, never "clean".

## Tests (exact counts)
Runner: `experiment/server/.venv/bin/python -m pytest` from
`mega-impl-dl/server` (`uv run pytest` does not resolve here).

- New `tests/test_megaloop_dl_sensitive_egress.py`: **10 passed**
  (owner see/accept hedged; push count-only no title/category;
  packet consent off/on/local; candidate-label + unknown-tag
  fail-closed; novel proposal demoted/restored; stakes fallback +
  consent restore; stakes withheld→egress ledger hash/bytes match
  exact prompt; legacy call_llm remote-blocked/local-fallback +
  ledger; legacy no-local raises + consent restores; 9/9 second
  signal).
- `test_model_layer_bf + test_stakes_gate_bq + test_cc_model_usability`:
  **33 passed**.
- `test_megaloop_db_suggested_surfacing + test_megaloop_dc_attribution_early`:
  **7 passed** (2 tests updated to the DL contract: sensitive card
  minted owner-only; sensitive held row counts 2→3 count-only).
- `test_integration17::test_cz_cp_hypothetical_and_sensitive_no_mint_push_egress
  + test_amendments`: **10 passed** (integration-17 updated: owner
  entries present labelled, push materializes 1 count-only digest,
  no title/category in blob; stakes prompt still clean).
- `test_integration15 -k egress`: **1 passed**.
- `test_cn_egress_visibility + test_ai_service`: **18 passed**.
- Ruff on all touched files: clean.

Total run: **79 passed, 0 failed**. No sim, no reviewers, no full
suite. Gate remains **0/20**.

## Residuals / boundaries honoured
- DG ask caps, DH attribution/audience (held naming, brief tier
  parameter), DI model defaults, DJ scorer, DK .70 gates: untouched.
  Owner-tier brief naming still rides inbox/escalation surfaces; the
  grant/ambient brief excludes sensitive provisional entries (DH owns
  an owner-audience brief tier if wanted).
- Consent-on does not restore: tier-0 named push (inference consent
  ≠ broadcast consent), structure labelling (sensitive structures
  still never leave for labelling), corroboration auto-accept.
- Media egress (transcription/vision image) cannot be lexicon-screened
  pre-egress; explicitly ledgered `unscreenable_media`, not blocked.
  Blocking owner-configured transcription/vision outright was judged
  beyond the audit verdict ("screen or explicitly ledger").
- Legacy raw blocking is a behaviour change: with only a remote
  model configured and no category consent, reading/embedding/ask
  over detected sensitive text now withholds (fallback/error) instead
  of egressing. That is the coherence the audit asked for; consent-on
  or a local model restores it.
- `AccountedModel` screening walks message content excluding
  system-prompt parts; tool-return content is screened.
