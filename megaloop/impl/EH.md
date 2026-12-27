# EH — media egress gate + measured euphemism recall

Worktree `~/workspace/lifelog/mega-impl-eh`, base `56c3169`
(integration-28). Local/synthetic, nothing pushed, helper-only.
Gate **0/20** (no sim/reviewers/full suite, per lane scope).

Board: EH media now local-only unless every sensitive category consented (was ledgered `unscreenable_media` and sent remote); euphemism-pack recall 8/30 → 29/30 measured, FN/FP named; gate 0/20.

## Panel items (R09/R10)

1. Media ledgered `unscreenable_media`, not screened/blocked.
2. Lexicon floor: novel euphemism egress.
3. Screen recall unmeasured.

## What shipped

### 1. Media egress: local-only or all-category consent
Unscreenable media could contain any sensitive category, so
partial consent cannot clear it — remote media requires **every**
category consented (`media_blocked_categories` in
`egress_ledger.py`; consent absent/no-owner = all blocked).
Consent walls never weaken: text rules unchanged, media strictly
tighter than before.

- `call_llm` (`ai.py`): adversarial media detection — `image_url`,
  `input_audio`, `file`/`file_data`, Anthropic-style
  `image`/`document`+`source`, `video`, base64 data-URI smuggled
  in a text part or bare string, unknown part types and non-dict
  parts all fail closed as media. Remote provider skipped without
  all-consent, local provider serves; none local →
  `SensitiveEgressBlocked` (existing fallback paths trigger).
- `transcribe_audio`: same gate for audio (was the clearest
  ledger-and-send path); local transcription serves, else raises.
- `AccountedModel` (`usage_accounting.py`): binary/image/audio/
  document parts (media_type/part_kind/data-URI dumps) gated the
  same way before the wrapped request.
- Ledger reasons owner-visible: withheld rows carry
  `sensitive_screening=unscreenable_media_blocked`, `media_kind`,
  off categories, and a plain `withheld_reason` ("audio cannot be
  screened … consent is off for: …; nothing was sent"); egress
  rows carry `media_all_consent` / `unscreenable_media_local` +
  `egress_reason`. Summary adds `withheld_media_calls`,
  `media_remote_calls`, `media_local_calls`, appends the media
  sentence to `withheld_reason`, and coverage text now states the
  local/all-consent promise exactly. Aggregation never folds a
  media withhold into a text aggregate (screening in match key).

### 2. Text screen second signal, measured
Synthetic 30-item euphemism pack (category-correct detection),
measured at base: **8/30 (27%)**. EH expands the CP second signal
compositionally (union-only, still local/deterministic): phrases
("bun in the oven", "came out to", "on the wagon", "my shrink",
"maxed out", "quietly interviewing"…), pairs (sponsor+my/called,
court+date, mass+sunday, spectrum+assessment, papers+sorted,
organizing+warehouse…), stems/tokens (insulin, wheelchair,
probation/parole, rosary/shabbat/ramadan). After: **29/30 (97%)**
on this pack. Surviving false negative named and pinned:
"seeing someone about my head". Benign near-miss pack 22 items:
**2 false positives**, named/pinned ("clean the kitchen since
Tuesday", "probation period at the new job") — accepted
fail-closed CP trade. This is a floor measurement on this pack,
not completeness: a novel euphemism outside it can still egress
in text; the ledger still says `consent_checked`, never "clean".

## Tests (targeted)
Runner `experiment/server/.venv/bin/python -m pytest` from `server/`.

- New `tests/test_megaloop_eh_media_egress.py`: **18 passed**
  (partial consent never clears; 9 adversarial media shapes;
  remote image withheld→local with reason/summary; no-local
  raises, all-consent restores remote with reason; transcription
  withheld→local and no-local raises with zero provider calls;
  AccountedModel media blocked; pack recall 29/30 FN named;
  benign FP 2/22 named).
- Neighbours DL+CN+BS+amendments+ai_service: **112 passed,
  18 xfailed**. Tuesday native-audio + CE + BF: **19 passed**.
- Two existing remote-transcription tests (CN, tuesday) updated
  to grant all-category consent — they exercised the old
  ledger-and-send contract EH removes.
- Ruff on touched files clean except pre-existing F402 in
  `egress_ledger.py` (loop-var shadow, noted since EB).

Total run: **149 passed, 18 xfailed, 0 failed**. No sim, no
reviewers, no full suite. Gate remains **0/20**.

## Residuals / behaviour change
- Default state (no consent) + only a remote model: vision OCR /
  transcription now withhold instead of egressing. Image OCR
  already falls back to local OCR (`ModelProvidersUnavailable`
  catch in artifacts); scanned-PDF OCR and audio jobs fail loud
  with the withheld ledger row as the owner-visible reason.
  Remedy is all-category consent or a local model — deliberate,
  that is the R09/R10 fix, but it is a real capability change
  until the owner chooses.
- `ai_files.analyze_file` passes no owner/source file, so its
  image path is consent-absent → local-only until threaded.
- Text recall beyond the pack remains unproven by construction;
  media gate does not depend on it.
