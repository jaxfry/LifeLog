# GP — facet/person recall: gate anchor bug + ratified-structure visibility

Worktree `~/workspace/lifelog/mega-impl-gp`, branch `mega/impl-gp`,
base `81e350b` (integration-37). Local/synthetic, nothing pushed,
privacy walls untouched. No model calls this lane (deterministic
fixture only; pinned DeepSeek helper not needed). Gate **0/20**
(no sim/panel/full suite/proof smoke, per lane scope).

**Board one-liner:** GP: facet 0/4 was a **product gate bug, not
recall** — "Name it specifically" anchored on sentence-initial
"Name" (missing anchor in every cell) and attribute lookup
required involving/specifically/role/project in evidence, so the
gate abstained before the model however good retrieval was;
ratified structure was also **invisible to chat** (search never
indexes inferred_structure, no list_structures chat tool).
Fixed both: fixture facet **0/2 → 2/2 correct** (quote arm),
unanswerable facet/person still abstain, battery back to
**100/101 + 31/31, hallucinate 0**. Person 0/3 is **not** a
gate/retrieval bug: gate passes on name evidence, but the
relation word is rendered in only **4/30** person probes
(p1–p5 × seeds 42/7, generous corpus) — relation is
unknowable-by-construction in the sim, model abstention is
honest, definition kept not narrowed. Harness knowability
timing fixed (facet/person second week, strictly after
from_day; denominator 23–24 → 22–24, facet 3–4). Gate 0/20.

Context: c37 RESULTS A/B/C + aged, GI/FZ read first. GI probes
23–24/cell, correct 6–9/23–24 (adapter cells 12–13/23 with due
7–8/8 and brief 1.0), facet 0/4 + person 0/3 in **every** cell
including adapter — structure recall zero even where obligations
and briefs work, while battery fixture is 100/101. That split
(adapter due works, facet/person never) pointed at the
probe→gate path, not held obligations alone.

## Trace: probe → retrieval → gate

Runner asks `POST /api/v1/ai/chat` at 20:30 on ask_day →
`run_interactive_assistant(assemble_context=True)` →
starting_evidence (captures only, ≤2+2) + `search_memories`
(`expanded_query`, limit 8, partition/suppression filtered) →
`assess_evidence` gate → canonical abstention (model never
called) or model phrasing with tools. Three breaks, in order:

1. **Gate anchor (product, facet-fatal).** `anchor_terms`
   treated any capitalized non-scaffold word not at question
   start as a named anchor. Facet probes end "…involving
   coding? Name it specifically." — "Name" became a required
   literal anchor. No evidence record contains "name", so
   `missing_anchors=('name',)` and the gate abstained in every
   cell, whatever retrieval returned. Fixture (below) had the
   label record ranked **#1** and still abstained.
2. **Gate attribute terms (product, facet-fatal).** Attribute
   lookup requires every salient term; salient was
   `[current, project, involving, coding, name, specifically]`,
   coverage 0.17 on the exact label record. Evidence states the
   label, never "involving/specifically/role/project". The FZ
   proper-name floor also fired on the imperative "Name it".
   `expanded_query` carried the same dilution into lexical
   ranking (`current project involving coding name specifically
   called`), and starting_evidence ranked on project/name too.
3. **Ratified structure invisible (product).** Search indexes
   captures/claims/entities/commitments — never
   `inferred_structure`. Starting evidence is captures only.
   The chat agent had `structure_hours` but no `list_structures`
   tool (it existed for MCP/tools only). So a firmly ratified
   project/role/person could not answer a chat question unless
   a capture happened to state its label, and the gate judged
   structure questions on captures alone, abstaining before the
   model could inspect anything.

Person path is different: salient/anchors are just the name,
expanded query is the name, gate **passes** when a name record
is retrieved (fixture 3/3, incl. wrong-Maya record correctly
not satisfying co-occurrence alone). The answer marker
(friend/teacher/partner/…) is simply not in the evidence:
renderers emit people as email senders / discord / teams
authors, no channel states the relation. Measured over
p1–p5 × seeds 42/7 with a generous corpus (all batches ≤
ask_day, clips + ingest payloads): facet label present 28/40,
≥2 markers present 36/40; person full name present 20/30,
**relation word present 4/30** (incidental: client/mentor in
persona texture). Person structure inference also carries no
relation (kind=person, label=name, descriptive pattern only).
So person 0/3 = relation inference demanded from evidence that
does not state it; the model's honest abstention (prompt:
shared name/topic is not an answer; citation validator) is the
correct behaviour on that evidence. Fixing it in-sim requires
a renderer channel that states relations (messages/contacts
texture) — a shared-harness world change with comparability
cost, for integration to adopt labelled, **not** a definition
change here (grading name-echo as correct would narrow it).

Knowability (harness): GI claimed knowability-respecting but
only checked due announce_day. Facet/person spread started
day 3, before structure inference/ratification can exist, and
successor facets were asked on their from_day (p2 day-shift
from_day 13 asked day 13, change announcement day 15; p4
renovation same shape). Facet label evidence is also stochastic
(email texture 0.4/day, random facet): 12/40 facet probes had
no label record by ask_day even counting same-day batches.

## Fixes (product)

- `recall_gate.anchor_terms`: sentence-initial capitals (any
  sentence) are orthography, not names; abbreviations
  (Ms./Mr./Dr./St.) do not start a sentence, so "Ms. Maya
  Okafor" still anchors maya+okafor. Meta terms never anchor.
- `recall_gate`: involving/specifically/exactly/precisely are
  scaffold; role/project join name/current as answer-kind meta
  (dropped from required set only when a cue term remains —
  "what is my current project?" still requires project).
  Proper-name floor now only for name-as-value ("landlord's
  name"), not the imperative verb. `expanded_query`: cue terms
  lead, meta trails as retrieval alternate (deleting meta broke
  battery s-p8 "what project am I demoing?", which retrieves on
  "project" — caught by battery run, fixed, labelled).
- `context_assembly`: starting-evidence ranking ignores
  current/role/project/involving/specifically/name.
- `tools.ratified_structure_evidence` + chat wiring: ratified
  structures matching cue terms enter gate evidence and the
  model's evidence list, visibility-walled by the existing
  `_visible_structures` (sensitive consent; area scope
  ratified-only). **Ratified only** — proposed/candidate
  inference must not pass the gate as fact. Named-person
  questions require every anchor in the structure label, so
  ratified "Maya Chen" is not evidence about "Ms. Maya
  Okafor". Unanswerable cue (astrophysics) pulls in nothing.
- `intelligence.inspect_life_structures`: chat agent can now
  list structures (ratified = confirmed; proposed hedged in
  tool description), closing the MCP/chat tool asymmetry.

## Fixes (harness, labelled)

- `recall_probes`: facet/person ask in the second week
  (≥ day 7 when the window allows), facet strictly after
  from_day; windows that cannot fit drop and are counted.
  Denominator at 14d: **22–24/cell** (was 23–24), facet 3–4
  (p2/p4 successor facet dropped as unknowable), person 3,
  verified p1–p5 × seeds 42/7/999. Definitions, markers,
  expect_min unchanged. Shared-harness sync owed by
  integration (same residual as GI).
- Person relation knowability documented in-code; probe kept.

## Fixture probe run (deterministic, 0 model calls)

Renderer-shaped fixture (facet weekly-update emails from
Sam Patel / Ms. Maya Okafor / Maya Chen, coding noise, ratified
project+education+person structures), asked through
expanded_query → search_memories → ratified structure evidence
→ assess_evidence, quote-graded with GI `grade_probe`:

| Probe | Before | After |
|---|---|---|
| facet coding | gate FAIL, missing_anchor name, cov 0.17, abstain | gate PASS, struct+capture, **correct** |
| facet grade | gate FAIL, missing_anchor name, cov 0.17, abstain | gate PASS, **correct** |
| person Maya Chen / Ms. Maya Okafor / Sam Patel | gate PASS, quote incorrect (no relation word) | gate PASS, quote incorrect — unchanged, honest |
| facet astrophysics (unanswerable) | abstain | abstain, no structure pulled in |
| person Zelda Fitzgerald (absent) | abstain | abstain |

Battery deterministic arm after fixes: **100/101 correct,
false-abstain 0/101, unanswerable abstain 31/31, hallucinate
0, incorrect 1** (t-s3 ranking residual, known from FZ),
semantic ran 0/132 labelled. One intermediate regression
(s-p8, above) was caught by this run and fixed before commit.

## Tests (targeted, ≤2min batches)

- `server/tests/test_gp_facet_person_recall.py`: **9 passed**
  (anchor/scaffold/meta, facet gate pass/abstain, expanded
  query, name floor kept, person gate, ratified-structure
  visibility incl. proposed exclusion + same-first-name wall,
  chat tool present).
- Neighbours: AS gate + GP 34 passed/1 fixed; BS recall + GP
  **84 passed, 18 xfailed**; FZ recall/MCP neighbour run
  29 passed + the same GP assertion since fixed.
- Harness: `test_recall_probes_gp.py` + GI probes **5 passed**.
- No sim/panel/full suite/proof smoke. Ruff unavailable in the
  borrowed venv (no module); not claimed.

## Residuals

- Person relation recall remains 0 by construction in-sim
  until a renderer channel states relations or relation
  inference exists; product now surfaces ratified person
  structure + graph tools, but neither carries friend/teacher/
  partner. Next smoke should still expect person ≈0 and read
  it as harness knowability, not product recall — or adopt the
  renderer change labelled and re-baseline.
- Facet in-sim is unproven until next smoke: gate/structure
  path is fixture-proven, but ratified labels in-sim are
  model-labelled and may not contain the cue marker; proposed
  (unratified) facets still cannot pass the gate by design.
- Denominator change (22–24, facet 3–4) breaks strict c37
  comparability for facet/person rates; labelled here.
- Semantic still not-run (GI blocker unchanged).
