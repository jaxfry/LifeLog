# CP — BS xfail live rows: row15 hypothetical + row20 second signal (cycle 16)

Base `945a30a` (integration-15) on `mega/impl-cp`, local/synthetic
only, no push. Inputs: impl/BS.md (C12-9 packs), verify/CL.md §7
(28 strict xfails, all in `test_megaloop_bs_recall_unmeasured.py`).
Scope: the two live false-positive/unscreened rows only. Result:
**10 strict xfails turned green honestly** (row15 hypothetical ×1,
row20 unscreened ×9); **18 remain xfail** with reasons unchanged
(row6 ×5, row15 natural-phrasing recall ×6, row20 church-website
false positive ×1, row22 ×1, row24 ×5).

## Row 15: hypothetical obligation false positives — fixed

Root cause (BS): `_OWED` swallowed sentence-initial capitalised
"If" into the counterparty ("If Maya"), so the prefix-only negation
window never saw the guard. Same hole for "Maybe/Suppose Maya
owes…" and for thresholds ("If the tank drops below 7" → metric
"If the tank"); a long parenthetical also outran the 40-char window,
and a directly-attached conditional tail ("Maya owes me $50 if she
can pay") minted an asserted debt.

Fix in `shape_extraction.py`: the guard is now clause-scoped
(`_negated(text, start, end)`), precision-first as the module already
declares. A guard word (if/maybe/suppose/unless/whether/not/never/
might/possibly/…) anywhere earlier in the same sentence rejects —
commas do not reset the clause, `.`/`;`/`:` do — as does a guard as
the match's own first token, or a directly-attached `if`/`unless`
tail. Asserted obligations still mint, including "Maya owes me $50,
remind me if she hasn't paid" (debt asserted, reminder conditional)
and a guard in a prior sentence. Tradeoff, accepted: an unrelated
guard earlier in a long sentence ("I don't remember when we talked,
but Maya owes me $50") now also suppresses the proposal — a missed
proposal is cheap, a minted hypothetical is not.

## Row 20: sensitive second signal — fixed, union-only

BS verdict was "second signal justified, fail-closed union, lexicon
floor kept", local because sending sensitive text out to ask whether
it is sensitive is itself egress. Implemented exactly that in
`amendments.py::sensitive_category_for`: after kind/lexicon/
conditional rules all say unscreened, a local deterministic second
signal runs — accent-folded token stems (oncolog-, chemotherap-/
chimiotherap-, griev-, methadon-, dialys-, bereav-, sobriet-, deuil…),
exact tokens where stemming would overreach (chemo ≠ chemist, sober,
grief, FR psy), and compositional pairs whose parts are innocuous
alone (union+organizing/dues/picket, job+hunt, looking+job,
visa+renewal/extension, work+permit, recovery+sponsor, séance+psy,
plus FR pairs). It is morphological/compositional, not the nine
fixture strings memorised: oncologist, chemotherapy, chimiothérapie,
sobriety, bereavement, union dues, picket line, looking for a job,
visa extension, work permit all screen; credit union, Visa card,
job site, Union Station, chemist, séance de cinéma stay unscreened.
Union-only by construction (reached only on an unscreened verdict),
so no egress path weakens; no work-kind exemption, same as "therapy"
already — these terms describe the person's situation, not a
workplace (worker-vs-patient conditional for clinic/hospital
unchanged, controls still pass).

Egress strengthening found on the way: `model_layer.py`
`REMOTE_BLOCKED_SENSITIVE` named categories the screen never returns
("politics"/"finance" vs politics_union/finances; job_search,
immigration, legal, disability, ethnicity, relationship,
pregnancy_fertility absent), so screened evidence in those
categories still left for a remote model. It now blocks the screen's
whole `SENSITIVE_CATEGORIES` vocabulary plus legacy aliases, with a
packet test proving union/visa/job-hunt evidence is excluded
pre-egress. The row20 church-website false positive stays xfail:
buying it back would mean context exemptions in the screen, i.e.
weakening egress, which this lane must not do. Accepted new false
positives of the same kind (e.g. "sober second thought", an oncology
project label) fail closed.

## Tests

Baseline BS pack: 35 passed, 28 xfailed. After: BS pack + packet/
screen/extractor controls **80 passed, 18 xfailed** (10 flipped, 30
new variant/control cases). Broader affected suites
(`test_amendments`, `test_antihardcode_round2`, `test_model_layer_bf`,
`test_anylife_surface`, plus the antihardcode-counterexamples
visa-renewal calibration test, unchanged): **36 passed**.
Ruff (experiment venv): changed app/test files clean except 13
pre-existing findings in `model_layer.py` (B023 closure) and the BS
test file (RUF100/E501 on untouched lines); no new findings.
Full suite not run.
