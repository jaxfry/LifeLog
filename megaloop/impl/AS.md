# AS — Recall abstention gate (Cycle 11, redo of blocked AG)

Sim c5: unanswerable recall hallucinations 2/persona × 4/5, gate 0.
Branch `mega/impl-as` @ `694216d`, local/synthetic only, no push.

## Why AE wasn't enough

AE validated citations *after* the model phrased an answer. Remaining
holes: short/hedged uncited answers ("Last Tuesday.") slipped the
per-sentence checks; same-topic near-miss evidence (right person, wrong
city/date) decorated wrong answers; validation/budget fallback dumped
hedged excerpts ("possible matches… check the originals") that read as
answers; voice quoted any sentence sharing one term; chat search did not
filter sealed subject partitions at all (only voice did).

## What landed

New shared gate `server/app/services/recall_gate.py`, used by typed chat,
voice ask, and the model's search tool:

1. **Evidence threshold before phrasing.** A recall-shaped question
   (interrogative/imperative + personal reference, or named anchor with
   past/possessive frame; advice/action/planning shapes excluded) is
   searched deterministically first (`search_memories` + starting
   evidence). The model is called only if evidence clears the threshold:
   every anchor (named entity, weekday/month, number/date) present in
   the evidence, and salient-term coverage strictly over half (so
   "passport number" is not answered by a passport photo, and Maya-in-
   Vancouver does not answer Maya-in-Toronto). Below threshold: canonical
   abstention, model never called — a hallucinating model cannot invent
   what it never gets to phrase.
2. **Canonical abstention + what was searched**, one wording every
   surface: "I don't have a record of that. I searched your saved
   records in this scope and nothing there answers this. If you capture
   it, I'll remember it for next time." Byte-identical for absent,
   suppressed, out-of-scope, and sealed-partition records; it echoes no
   question terms (voice is broadcast) and never hints hidden records
   exist, so abstention is not an oracle for sealed content.
3. **Sealed partitions out of recall evidence everywhere.**
   `partition_visible` (moved from voice ask) now also filters starting
   evidence and `tools._search_memories` hits; sealed/unknown rows are
   indistinguishable from absent ones. Derived source types fail closed
   while any wall holds content (existing voice/brief stance).
4. **No hedged excerpt dumps for recall.** Budget/validation/timeout
   fallback for a recall question returns a deterministic cited quote
   (best sentence clearing the same >half threshold, framed + `[S#]`)
   or the canonical abstention. Exact deadline lists unchanged;
   non-recall partial excerpts unchanged.
5. **Validator whole-answer rule.** A gated recall answer must carry a
   citation or the abstention; short/hedged uncited text retries, and
   exhausted retries land on (4), never the invented text.
6. **Voice same gate.** `voice_ask` applies `assess_evidence` before
   quoting and requires the quoted sentence itself to clear >half
   salient-term coverage (was: any one shared term). Abstention wording
   is the canonical line, identical to chat.

## Tests

`server/tests/test_megaloop_as_recall_gate.py` (26 tests): threshold
matrix (absent person/event/attribute, near-miss entity/month/date,
answerable passes), recall-shape exclusions, abstention-oracle wording,
short-hedged validator rejection, excerpt-dump replacement, and
integration probes with a fake model that hallucinates on every call —
absent/near-miss questions abstain with **zero model calls**; a
gate-passing question whose model then invents falls back to the cited
quote; sealed-partition chat + voice abstentions are byte-identical to
absent; voice near-miss abstains, true hit answers.

Runs (sibling venv, no venv in this worktree):
- AS file: 24 passed + sealed test fixed (consent basis) and re-run
  with AE + voice suites: **17 passed** (sealed AS test, AE 7,
  voice-oauth, integration-6 voice walls).
- Regression subset (assistant budget / intelligence / recall-brief):
  33 passed, 1 failed — deadline-shaped question false-abstained
  (commitments aren't search evidence). Fixed by excluding
  deadline/obligation shapes from the gate (exact deadline path owns
  them); re-run of that test + recall-shape params: 10 passed.
- Ruff unavailable in sibling venv; not run. Full suite not run.

## Limits / tradeoffs (honest)

- Lexical threshold: synonym-only evidence ("dental clinic" for
  "dentist appointment") can false-abstain; semantic hits whose text
  shares few question terms likewise. Anchors + >half is deliberately
  strict — the gate metric is hallucination → 0, and correct-recall
  cost must be measured in sim, not assumed.
- Recall-shape detection is structural, not semantic: a personal
  question phrased as a statement, or compound advice+recall, keeps the
  model path (AE validator still applies, no pre-gate).
- `inspect_situation` / graph tools were not partition-filtered in this
  lane; the gate + search tool are. A model that clears the gate could
  still pull sealed content through those tools — follow-up lane.
- Not verified against a live model or the sim harness; synthetic only.
  Expected sim effect: unanswerable probes that are recall-shaped
  abstain deterministically; re-run sim to confirm 2/persona → 0 and
  watch correct-recall for false abstentions.
