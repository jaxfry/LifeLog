# AE — Recall grounding / abstention (Cycle 6)

Sim c2: unanswerable hallucinations 1–2/persona, correct 0–3/6.
Branch `mega/impl-ae`, local/synthetic only, no push. One file changed
(`server/app/services/intelligence.py`) + tests
(`server/tests/test_megaloop_ae_recall.py`, 7 tests).

## Root causes found in the ask path

Chat (typed and voice-transcribed share `/chat` → `run_interactive_assistant`)
is the only LLM recall surface; brief/MCP are deterministic. In
`validate_citations` / `_requires_personal_citation`:

1. **Empty ledger = no validation.** If search/starting-evidence returned
   nothing, any invented personal fact passed unchecked — the exact
   unanswerable-hallucination shape.
2. **Forced citation punished abstention.** With any evidence in the ledger,
   an answer with no marker was rejected, so "I don't have a record" failed
   validation while an invented claim with an irrelevant `[S1]` passed.
3. **Citation presence ≠ support.** A cited sentence was exempt from all
   checks; weekday/number contradictions and wholly unrelated citations
   passed.
4. **Overlap trigger was anti-correlated with hallucination.** Uncited
   claims were flagged partly by corpus-term overlap; invented claims have
   low overlap by construction ("Maya lives in Toronto" passed). The
   absence exemption also covered a whole sentence, so "I didn't find any
   record, but your dentist is Tuesday" passed.
5. **Silence on no-match.** Empty search returned bare `{"hits": []}` and
   no starting evidence appended nothing — no explicit unanswerable signal.
6. **Voice/typed inconsistency.** Plain deadline questions answered exactly
   when typed, but voice fillers ("hey lifelog um whats due today please",
   "can you tell me what homework is due in two days") fell through to the
   model path.

## Fixes

- Citation required per personal-factual sentence **including empty
  ledger**; validator retry instructs search-or-abstain with the canonical
  phrase `I don't have a record of that` (`ABSTENTION_PHRASE`, one phrasing
  every ask surface). Forced-citation rule removed: abstention, advice, and
  meta need no marker; partial answers (cited supported part + named gap)
  pass.
- Cited sentences get a conservative support check against the cited
  entries only: invented multi-digit number/date/time, weekday/month
  contradicting cited text, or salient terms essentially absent from the
  citation → retry. Lenient by design (stem-prefix tolerance, no-text
  citations pass, ratio floor only for long claims) so correct paraphrase
  is not sacrificed — correct answers were already scarce.
- Named-entity claims require citation regardless of corpus overlap;
  abstention exemption applies only to the abstention clause, not a fact
  smuggled after "but/however/;".
- Empty `search_lifelog` returns `no_matches` + abstention guidance;
  no starting evidence appends an explicit search-or-abstain note;
  starting-evidence note now warns a shared name/topic is not an answer.
  Instructions gain an explicit abstention rule (never attach an unrelated
  citation to look grounded).
- Voice parity: edge fillers stripped before the plain-deadline match
  (remainder must still be a plain question; richer spoken questions still
  go to the model), plus spoken "in two/three days" window.

## Tests

`test_megaloop_ae_recall.py` (7) pins each failure shape above.
Run (sibling venv, no `uv`/venv in this worktree):
`pytest tests/test_megaloop_ae_recall.py tests/test_intelligence.py
tests/test_ai_chat.py tests/test_recall_brief_b14.py` → **36 passed**.
Ruff clean on changed files. Full suite not run.

## Limits / tradeoffs

- Deterministic support check cannot verify semantic entailment; a
  same-topic wrong claim sharing terms and no contradicting date/number
  still passes. It removes decoration/contradiction, not all hallucination.
- General-knowledge questions with named entities ("Paris is the capital
  of France") now need a citation or abstention framing — deliberate for a
  grounded-over-your-life assistant, but a behavior change worth watching
  in sim correct counts.
- Validator retries are bounded (2); persistent unsupported answers fall
  back to the existing honest excerpt/abstention response, never the
  invented text.
- Not verified against a live model or the sim harness; synthetic unit
  level only.
