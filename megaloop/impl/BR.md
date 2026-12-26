# BR — ask generation pipeline + DayStory (C12-6/7, BK rows 17/19)

Local/synthetic, fake model in tests, nothing pushed.
Source: `megaloop/experimental/audit-BK.md` verdicts 2–3: candidate
generation is the failure (39% answered-by-data; value rank alone
picked a suppressed-topic ask), DayStory LLM earns tokens over a
pre-filtered log with extractive fallback and omission as the metric.

## Ask pipeline (`server/app/services/ask_pipeline.py`, new)

Fixed stages, none of them a prompt instruction:

1. **Deterministic suppression + kind gate, pre-context.**
   `matches_suppression` (paraphrase neighbours included) over
   claim/evidence/why-checked/options; kind-2/3 only (§4.7), so a
   questionnaire candidate dies here. Suppressed candidates never
   reach the model — asserted in tests (Sam-merge shape: highest
   value, dropped, checker never sees it).
2. **LLM answered-by-data check.** One scoped batch call
   (evidence summary + candidate claims, `make_llm_answered_checker`
   over `call_llm`); checker is injected, tests use a fake. Fail
   closed: model error or a missing verdict drops the candidate this
   round (`answered_check_unavailable`) rather than risk the §4.7 P1.
3. **Value rank** `P × unlocks × cost_of_wrong` (§4.4), P clamped,
   deterministic tie-break.
4. **Template one-tap phrasing + compound lint.** Ratify =
   claim + `Evidence:` + `Checked:` + [Yes][Not quite][No];
   identity = one-line question + evidence, no Yes/No; choice =
   2–4 tap options. Lint: one `?`, no `and when/who/...` compound
   clause (the ~26/56 shape), claim ≤25 words, ask ≤45, evidence and
   why-checked required. Lint runs before the cap so malformed top
   candidates don't burn slots.
5. **Cap from principles, not prompt:** `ask_cap()` =
   min(§4.4 ≤3/week, `amendments.BUDGET_CAPS[phase].all_7d`) minus
   already-asked-7d. PROTOCOL 5-cap retired as policy per BK.
   Result carries per-stage drop reasons + metrics incl.
   `answered_rate` (the 39% number, now measured in production shape).

Not wired into a live generator: no existing candidate-generation
site emits P/unlock/cost metadata, so this is the selection stage
upstream generators call; inventing that metadata at ReviewItem
creation would be the honest-metadata failure BK warns about.
`proposals.next_proposal` keeps its ledger/budget path unchanged.

## DayStory (`server/app/services/day_story.py`, new + summarizer wiring)

- `prefilter_events`: suppressed-topic and ended events dropped
  before context assembly — neither LLM nor extractive can leak them.
- `build_day_story`: LLM over pre-filtered log (JSON story +
  citations + `dropped_commitment_ids`), then deterministic
  post-checks: citations exist/valid, no suppressed terms, novel
  numbers, ≤130 words, commitment/change/decision/confirmation
  events cited or explicitly dropped. Any failure or model-down →
  extractive top-6 salience, commitment/change forced in first,
  chronological, verbatim (leak-free by construction).
- `omission_metric`: commitment/change recall + omitted ids — the
  metric BK says to watch, returned on every result.
- Wired into `summarizer.generate_daily_summary` (the live DayStory):
  prompt contract now requires `commitment_claim_ids` /
  `dropped_commitment_ids` (cache contract bumped v3→v4); post-checks
  run on LLM output with leak/commitment-omission falling back to
  extractive over the already suppression-filtered entries+claims
  (other errors recorded in coverage metadata, not fatal — plain-text
  legacy summaries have no episode citations); model-down
  (`RuntimeError`) now yields a completed extractive summary instead
  of `failed`/invisible, with no input fingerprint so the next run
  retries the LLM rather than caching the fallback. Coverage metadata
  gains `story_mode`, `omission`, `post_check_errors`.

## Tests

`server/tests/test_megaloop_br_ask_daystory.py` (9 tests): suppression
before LLM/rank, answered-drop + value order + answered_rate,
fail-closed checker (error and missing verdict), principles cap,
template forms + compound/two-question lint + kind gate, DayStory
pre-filtered prompt, leak/invalid-citation fallback, omission metric
+ explicit-drop accounting + model-down, summarizer integration
(model down → completed extractive, suppressed entry absent,
`story_mode=extractive`, fingerprint None).

Run (mega-impl-bf venv python; `uv`/ruff not on PATH in this VM):
BR file 9 passed; `test_daily_summary` 5 passed (one earlier run
errored at setup for all 5 under parallel-lane load, rerun green;
baseline at 653a412 also 5 passed). Full suite not run.

## Residuals / not claimed

- Answered-check quality on the cheap production model unmeasured
  (BK validity limit); fail-closed bounds the damage to missed asks.
- P/unlock/cost metadata honesty is upstream's problem; ranker is
  only as good as those estimates (BK: metadata did the work).
- Summarizer novel-number/length/citation errors are recorded, not
  fallback-triggering; only leak + commitment omission are fatal
  there. `build_day_story` treats all post-checks as fatal.
- Extractive salience in summarizer = entry duration; commitment
  claims forced in. Highlight recall vs truth not re-measured.
