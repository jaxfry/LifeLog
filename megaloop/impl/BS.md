# BS — Recall paraphrase/open hardening + unmeasured-row packs (C12-8/9)

Base `653a412` (integration-11), local/synthetic/fake-model only, no push.
Inputs: experimental BD (retrieval-first QA 9/9, whole-log caveat),
impl AS (code abstention gate), LLM-AUDIT rows 3/6/15/20/22/23/24/25.

## C12-8: paraphrased/open recall over retrieved subsets

BD proved verbatim lookup over the whole 20–25k-token log; AS gated
before phrasing but lexically. Measured first, on a 20-case pack
(question + retrieved subset of ≤2 records, never a log): pre-BS the
gate passed **1/11** paraphrase/synonym cases (10 false abstentions —
AS's named tradeoff, now quantified) and correctly abstained 8/9
(the miss: direction reversal, "Maya promised me…" answering "what did
I promise Maya?").

Fix, all in `recall_gate.py` + wiring, abstention contract untouched:

1. **Curated synonym classes** support salient-term coverage only
   (dentist/dental, appointment/visit, doctor/physician, buy/purchase,
   car/vehicle, trip/holiday, move/relocate, photo/picture,
   email/message, rent/lease, salary/pay, house/home, flight/flew,
   promise/commit/agree, lend/loan, send/sent, name/named/called,
   job/work, wedding/married). Antonyms are never class-mates
   (buy≠sell).
2. **Anchors stay literal.** Names/places/weekdays/months/numbers use
   the old literal check; a synonym can never stand in for Toronto,
   April, or Maya. Near-miss abstention is unchanged by construction.
3. **Converses with direction guard.** lend↔borrow supports only when
   the owner is not the one performing the converse act ("Marcus
   borrowed my drill" answers "who did I lend my drill to"; "I
   borrowed a drill" abstains).
4. **Direction-reversal veto.** "<someone> emailed/promised me" with no
   owner-as-actor statement vetoes term support, named anchor or not.
   Owner-as-actor anywhere settles direction ("I emailed him; he
   emailed me back" still passes).
5. **Promise construction.** "I told Maya I would send…" supports
   promise/commit/agree — BD's open question ("what did I promise X?")
   in its natural record shape. First-person future only; "Maya told
   me she would" does not match.
6. **Retrieval widened** (`expanded_query`): chat search and voice
   retrieve append paraphrase alternates (originals first), because a
   lexical retriever searching "dentist appointment" never surfaces the
   "dental clinic" record for the gate to pass. Subset simulation in
   tests: raw query top-3 misses the record entirely (zero overlap),
   expanded query surfaces it and the gate passes.
7. **Quote coverage unified** (`sentence_coverage`): voice quoting and
   the cited-quote fallback now use the gate's synonym/direction-aware
   coverage instead of literal-only, so a paraphrase that clears the
   gate is not dropped at quoting time.

Measured after: **17/20** on the same pack — paraphrase 8/11,
abstain-side **9/9** (near-miss anchor/month/city, absent attribute,
3× direction reversal, antonym). The 3 residual false-abstains are
pinned in tests as honest limits: the attribute term itself was
paraphrased away (kitchen→cooking, park→left/garage, doctor's *name*
absent from evidence). Loosening classes to catch those (kitchen≈
cooking) would buy recall with false passes; semantic retrieval or a
model second signal over the subset is the measured next step.
Canonical abstention wording byte-unchanged, still term-free; model
still never called below threshold (AS integration probes re-run).

Not measured: cheap production model phrasing over subsets (no live
model in this lane; fake-model/AS probes only), semantic-retrieval
ranking quality, non-English paraphrase.

## C12-9: counterexample packs for unmeasured rows

`server/tests/test_megaloop_bs_recall_unmeasured.py`: fixtures against
the real deterministic functions. Controls assert current correct
behaviour; `xfail(strict=True)` fixtures encode the behaviour a
replacement must have — a fix flips them to strict-XPASS failure until
the marker is removed, so verdicts cannot silently rot. 29 xfail
fixtures, all currently failing as documented (first run).

- **Row 6 open-loop extraction — verdict: hybrid stands, extractor is
  the weak part, and it errs both ways.** Paraphrased commitment
  ("you'll have it from me before the weekend, promise") and French
  invisible; retraction in the same message ("actually no — don't
  wait on me") and quoted third-party speech still mint
  owe_deliverable; any "?" (incl. "lol what??") mints owe_reply at
  0.65. Proposal-only + ledger + push bar contain the damage, as the
  audit said; model extraction must be scored on retraction/quotation
  fixtures, not just recall.
- **Row 15 shapes — verdict: hybrid stands; one live false positive.**
  Natural phrasing invisible (every other Tuesday, spelled numbers,
  "when pay lands", "nearly empty", "fifty dollars", French) as
  admitted — but "If Maya owes me $50" *mints* owed_to_me: the
  negation window misses sentence-initial "If" before a capitalised
  name, and counterparty becomes "If Maya". Hypothetical-guard fix is
  deterministic and should not wait for the model lane.
- **Row 20 sensitive screen — verdict: second signal justified,
  fail-closed union, lexicon floor kept.** 9/9 novel/euphemistic
  labels pass unscreened (oncology, chemo, sober-since, grief group,
  methadone, "chez le psy", union organizing, job hunt, visa renewal);
  worker-vs-patient conditional works (employment clinic shifts
  unscreened, routine clinic screened); one false positive (project
  "Church website redesign" → religion). Misses compound into BF
  egress exactly as audit warned. Second signal must be local/
  lexicon-first — sending sensitive text out to ask if it is
  sensitive is itself egress.
- **Row 22 claim reconciliation — verdict: hybrid adjudication
  justified; deterministic guards are sound.** Same-subject,
  different-subject, and subjectless-safe defaults all correct. But
  update (Thu→Fri) and negation (not Thu) are indistinguishable to
  value/polarity rules — both merely "not same value" — so
  supports/updates/contradicts cannot be decided deterministically
  at this layer. Model adjudicates pairs, code applies transitions,
  consequential conflicts stay user-decided.
- **Row 23 attribution — verdict: walls fail-closed, but default-self
  is the hole; highest stakes, fix before model propose.** Unknown/
  other/inferred/low-confidence all queue checks correctly. But
  owner/self with *no* attribution source or confidence is trusted
  silently — shared-device text under legacy defaults never queues,
  and no function reads textual cues ("Robin here"). Ambiguity must
  route to unknown/check deterministically first; model cue-reading
  is propose-only on top.
- **Row 24 ontology/timeline — verdict: hybrid stands; raw
  preservation works, canonical vocabulary is the loss.** Unknown
  types coerce to concept with raw preserved and counted (control
  passes). Life-central predicates (allergic_to, lives_with,
  owes_money_to) still coerce to relates_to; free-form timeline
  category "caregiving" coerces to "other"; marker lists force
  "mixed" (calculus+reddit) over the model's stated category.
  Preserve-raw + map-at-read bounds damage; schema proposal lane is
  the fix, not a bigger closed set.
- **Row 25 progress/next-step — verdict: unmeasured, still.** No pure
  function to fixture (`suggest_next_step` is DB-bound; progress
  inference is event-bound). Pack needs DB fixtures with
  open-but-idle and non-English first-step cases before any quality
  claim; damage remains nag-grade/proposal-shaped, lowest priority
  of the seven.

## Tests

`server/tests/test_megaloop_bs_recall_unmeasured.py` (34 passed +
29 xfail-strict verdict fixtures) run with AS suite
`test_megaloop_as_recall_gate.py` (26, incl. fake-hallucinating-model
zero-call abstention probes): **60 passed, 29 xfailed** (sibling bf
venv, synthetic only). First BS run under concurrent import load
errored at DB-fixture setup (34 errors, sqlalchemy) while all 29 xfail
fixtures behaved; clean re-run above is the result of record.

Full suite not run. Ruff unavailable in sibling venv (as AS noted).
