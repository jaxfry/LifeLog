# BN — C12-1 extraction LLM + date gate

2026-12-26. Worktree `mega-impl-bn` @653a412 (integration-11),
local/synthetic, no push, fake model only, no real keys.
Source: BH audit + LLM-AUDIT rows 4/5/14, BF model layer, AR rescue.

## What shipped

- **Reader schema** (`note_reading.ReadingAction` + prompts in
  `note_reading.py`/`incremental.py`): `status`
  active|cancelled|uncertain, verbatim `due_expression` +
  `due_expression_normalized`, `date_candidates`, `uncertain` flag
  (validator syncs flag/status, either wins), `flag_reason`,
  `responsible_party` self|other|unknown.
- **LLM extraction via BF layer** (`obligation_extraction.py`, new):
  scoped/redacted packet via `build_evidence_packet`, prompt
  `bn-extraction-v1` (BH rules: final-date-only, cancelled listed,
  abstain-by-flagging, cc/other/optional excluded, no date arithmetic
  beyond candidates). BF `ModelClient.complete` gained an optional
  `prompt` override (Fake/Stub/DeepSeek; nightly default unchanged).
  Model-down/unparseable => `queued`, zero proposals, rescue floor
  remains. Sensitive/sealed packet => `withheld`, no call content.
- **Deterministic gate** (`gate_proposals`): cancelled => disposition
  only; other-person => excluded; uncertain, ungrounded quote/phrase,
  rival candidates, or resolver ambiguous/conflict/unknown/past =>
  `card_uncertain` with candidates, **committed date always None**.
  Active+grounded+clean => resolver's date commits (model date
  corrected, flagged). `surface_uncertain_cards` lands idempotent
  ratification cards (`obligation_extraction_uncertain`) carrying
  candidates+reason, `auto_apply: False`, no committed date.
  Commit paths enforce it too: inbox preview nulls due fields +
  blockers for uncertain/cancelled; `confirm_source_obligation`
  refuses cancelled and commits no date for uncertain absent a user
  correction picking one; `reconcile_reading_commitment` returns None
  for cancelled, forces review + dateless for uncertain and for
  `recently_past_year_roll`.
- **Dec-18 year-roll fix** (`date_phrases.py`): no-year date whose most
  recent occurrence is <=60d past while committed reading is >300d out
  => `ambiguous`, flag `recently_past_year_roll`, candidates
  [recent-past, far]. "Dec 18" @Jan 4 => candidates 2026-12-18 /
  2027-12-18, provisional flagged; @Dec 24 stays `past`; explicit year
  never flagged; "Jan 8" @Dec 24 still resolves clean. `Jan l3` +
  normalized "Jan 13" survives as flagged provisional (BH escape hatch).
- **Regex vetoes demoted to hints** (inbox preview, row 4):
  negated/conditional regex-only => `*_regex_hint` flag, no bulk
  blocker (reader polarity/modality concurrence still blocks);
  other-person possessive regex does not block when reader says
  `responsible_party=self`; completed/announcement regex => hint only
  (reader intent blocks). Instruction-shaped and crossed-out-date
  blockers stay (security/grounding, not semantics).
- **Guarded rescue** (`abstention.rescue_obligations`, row 5):
  crossed-out (`[crossed out:`, `~~`, stroke overlay), superseded/
  moved/rescheduled/renewed lines, cc-only (line marker or To+Cc
  context, wired at both call sites), other-person possessives, and
  Dec-18-roll lines never rescue; same title at two dates rescues
  neither. French patterns added: `à remettre le 12 janvier`,
  `remis le 20 janvier 2027`, `échéance le 3 mars` (+ FR month parsing).

## Tests

`server/tests/test_bn_extraction.py` — 10 passed: Dec-18 roll/past/
explicit-year/Jan-8, Jan-l3 normalization, rescue BH FP shapes +
cc-context + French, gate commit-vs-card/cancelled/exclude/ungrounded,
schema sync, fake-model extraction + uncertain card idempotence,
model-down queue.
Regression: date_phrases_boards + megaloop_ar + model_layer_bf
61 passed; inbox_trust + antihardcode_counterexamples 20 passed.
Ruff clean on touched files. Full suite not re-run.

## Not done / next

- No scheduler/capture wiring calls `extract_obligations` yet; the
  reader path (note_reading/incremental) carries the schema, and the
  standalone extractor is the BH-shaped entry point for board/inbox
  batches. Wiring + egress ledger row per extraction call is the
  integration step (BF nightly already ledgers its calls).
- BH acceptance still owed: fresh pack-only workers + actual cheap
  model rerun; frontier numbers remain ceilings. Real board photos
  (vision) unmeasured.
- `local_ocr.dated_lines` hedge denylist unchanged: removing it
  without an uncertain channel there would silently pick first dates;
  hedged lines are the reader/extractor's job now.
- Uncertain-card accept currently routes via manual entry/correction
  (pick a date); a one-tap candidate picker UI is not built.
