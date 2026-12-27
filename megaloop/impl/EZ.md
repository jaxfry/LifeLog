# EZ — cheap-tier precision: judge layer wins, shipped

Base c1531e4, worktree mega-impl-ez, branch mega/ez-cheap-precision.
Local/synthetic/no-push. Gate 0/20 unchanged; no smoke run (manager
sequences).

## Head-to-head (packs-c24 p1–p4, 14d seed 42, pinned
deepseek-v4p1-flash-1214 via helper only, temp 0, n=1/persona/arm,
wall 38s; runner experimental/ez_run.py, raw experimental/ez/)

| arm | meanF1 | propPrec | structs | asks | wrong merges | $/run | latency |
|---|---|---|---|---|---|---|---|
| a single cheap propose | .777 | .559 | 19.0 | 4.5 | 3 | .00483 | 9.6s |
| b a + judge/abstention | .773 | **.754** | 12.25 | 2.25 | **0** | .00760 | 17.6s |
| c heavy-cheap 2 slices + dedupe | .702 | .425 | 26.5 | 7.25 | 3 | .00710 | 18.8s |
| d tier escalation | unmeasured: helper exposes no model list; only the pinned model is sanctioned, no guessed model names | | | | | | |
| frontier arm-B c24 (ref) | .852 | .615 | — | 4.0 | 0 | — | — |

Per-persona b vs a propPrec: p1 .588→.600, p2 .450→.800,
p3 .722→.900, p4 .476→.714. Judge verdicts: keep 49, drop 26,
merge_into 1 of 76. QA 34/36 both a and b (c QA 10/36 is a slice
artefact: answers taken from slice 2 only, not a product claim).

## Reading
- Judge is the win: precision +.195, F1 flat (−.003), asks halved,
  wrong merges eliminated. It over-drops some truth (p1 people
  1.0→.75, p3 routine .571→.400) — net F1 flat, precision is what
  the panel objected to.
- Slices lose on everything: re-derivation duplicates facets across
  halves and deterministic dedupe cannot merge restatements.
  More cheap context ≠ precision; adjudication is.
- False economy confirmed (R11): judge adds $0.00277/run. Nightly
  daily ⇒ +$0.0028/ppd on c32's $0.00255 ⇒ ~$0.0053/ppd, still
  ~1/4–1/8 of the 1–4¢ lean budget. +8s latency is background.
- Denominator honesty: pack propPrec counts model structures only.
  c32 smoke .087 counts entities + life areas + inbox proposals +
  all structures, so smoke precision will move less than +.195;
  deterministic junk surfaces are not gated by this lane. Cheap
  pack quality (.777/.559) vs frontier (.852/.615) also says the
  in-product gap is mostly packet/surface, not model tier.

## Shipped (product path, not experiment-only)
server/app/services/model_layer.py, PROMPT_VERSION ez-nightly-v4:
- run_nightly: after validator + known-backstop, a second cheap
  call (purpose nightly_judge, ez-judge-v1, 3072 tok) verdicts
  every non-user-only proposal against its cited evidence +
  clusters, before any card is minted. Judge packet ⊂ screened
  nightly packet (no new content egress; privacy never weakens),
  still egress-ledgered content-free.
- Deterministic application (apply_judge_verdicts): verdicts only,
  judge cannot invent/rename/widen; no verdict = demoted;
  merge_into non-survivor = demoted; unknown-label verdicts
  ignored; user-only merge/S1 never judge-dropped; asks batched
  ≤3; abstentions recorded. Product judge is verdict-only (the
  measured pack judge also echoed survivors — stricter here).
- Fail closed: judge down/invalid ⇒ run queues, zero cards, T0
  unaffected. Usage (tokens/cost/latency) aggregated into the
  run audit/return; judge counts in model_run_complete.
- FakeModelClient + harness FakeCheapClient: unscripted fake =
  permissive keep-all judge (labelled), scripted verdicts pass
  through verbatim incl. invalid, so pre-judge tests still
  measure propose and fail-closed stays testable.

## Tests
tests/test_ez_judge.py 5/5 (verdict application, merge-to-non-
survivor, cited-evidence-only prompt, drop-before-card + judge
egress audit, invalid judge queues). Neighbours: test_model_
layer_bf + test_ef_cheap_structure (17/18 first run, the 1 was
the EZ invalid-judge test pre-fake-fix), test_merge_adjudication_
bo + test_dq_model_on 19/19 (prompt-version pin updated).
No full suite/smoke per D6/D7; manager sequences smoke — expect
cards/asks down, precision up by less than the pack delta.
