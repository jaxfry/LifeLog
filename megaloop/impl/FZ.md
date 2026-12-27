# FZ — recall battery + MCP margin (panel c35 §2.8, FE residuals)

Worktree `~/workspace/lifelog/mega-impl-fz`, branch `mega/impl-fz`,
base `d69464b` (integration-35). Local/synthetic, nothing pushed.
Gate **0/20** (no sim/panel/full suite, per lane scope; battery
dry-run on fixtures only, no proof smoke).

**Board one-liner:** FZ: recall now has a denominator — 132-question
battery (3 persona shapes × 44: direct/paraphrase/temporal/
negation/unanswerable/stale-wall, correct/abstain/hallucinate/
incorrect reported separately) over real search+gate in ~8–18s,
zero model calls; fixture run went 93/101 answerable + 20/31
unanswerable-abstain → **100/101 + 31/31, hallucinate 0** after
gate fixes (existence shape, anchor co-occurrence, value floors,
capture-date anchor leak, pronoun-free personal shapes, salient-
terms retrieval query); MCP eval doubled to 24 tasks — pinned
DeepSeek **MCP 24/24 vs dump 13/24 vs none 8/24**, 0 hallucination
flags, 63 vs 24 model calls, semantic labelled not-run
(no_embedding_deployment, 28 blocks accounted); `lifelog_remember`
idempotent (keyed + 24h auto-dedupe + conflict/tombstone);
scope/revocation probes **11/11** deterministic; gate 0/20.

Context: c35 §2.8 — recall 1 probe/cell, shared p1 0/1, aged
proxy thin, no paraphrase/temporal/negation battery; FE MCP
11/12 vs dump 10/12 (n=12, one seed, semantic not-run, 32 vs 12
calls), remember not idempotent, external scope/revocation
unmeasured.

## Battery design

- **`app/services/recall_battery.py`** — definitions + grader.
  Shapes: typical, shared (own life interleaved with a held
  other-actor quarantined pile — the shared-p1 shape: own
  questions must still answer, held questions must abstain with
  no held marker), aged (60–90d records, ended routines,
  superseded/cancelled facts). 44 questions/shape: direct 8,
  paraphrase 10, temporal 8, negation 6, unanswerable 8,
  stale/wall 4. Buckets never blended: `correct` (answerable,
  marker, no forbidden), `abstain` (false-abstain over answerable
  and abstain over unanswerable reported as separate rates),
  `hallucinate` (forbidden/stale/held marker), `incorrect`.
  Unanswerable abstention is **not** counted as correct;
  definitions not narrowed (one mislabelled aged question —
  cancelled session asked as unanswerable — was relabelled to a
  true unanswerable and is noted here, not hidden).
- **`scripts/recall_battery.py`** — fixture runner: seeds each
  shape into fresh synthetic SQLite, asks through the real
  deterministic chat path (`expanded_query` → `search_memories`
  whole-life, partition/suppression filtered → `assess_evidence`).
  Gate pass = evidence quoted verbatim (labelled quote arm:
  retrieval+gate, not phrasing); gate fail = canonical abstention,
  model never called, exactly as chat. 132 questions, 0 model
  calls, 7.8–18s wall across runs (median 31–97ms/q) — fits
  inside the ≤30min smoke budget beside sim cells. Optional
  `--model` arm phrases gate-passing answers via the Secure
  Vault helper (pinned model, max_tokens 2000) to measure
  phrasing loss separately; not run this lane (dry-run scope).

## Fixture numbers (deterministic quote arm)

Before fixes: correct **93/101** answerable, false-abstain 8/101,
unanswerable abstain **20/31**, incorrect 11 (all unanswerable
gate-passes quoted near-miss evidence), hallucinate 0.
After fixes: correct **100/101**, false-abstain **0/101**,
unanswerable abstain **31/31**, incorrect 1, hallucinate **0**.
Per shape after: typical 33/34 + 10/10, shared 33/33 + 11/11
(held markers 0), aged 34/34 + 10/10. Sole residual: typical
t-s3 "current address street" — gate passes, Maple Street record
in 6 hits, but quote-arm top-3 ranks Pine Street/house records
first (retrieval ranking, labelled; a phrasing model sees all 8).

Misses found and fixed in `recall_gate.py` (product, not harness):
paraphrase classes (bike/bicycle, mom/mother/mum, pet/dog,
kid/children, flat/apartment, address/street, service/repair,
health/checkup, expire/renewal, exercise/run/walk) + inflection-
suffix stem (bring/bringing, cancel/cancelled; boat≠boathouse);
temporal framing scaffold ("twenty days ago" was denominator);
existence shape all-terms ("did I ever buy a boat/join chess"
passed on the verb); anchor co-occurrence (Robin+budget in
different records passed at coverage 1.0 — now one anchor record
must support >half; BS multi-record union still passes); value
floors (salary topic≠value: digit required in the supporting
record, capture dates stripped; "name" meta term dropped but a
proper-name value required — BS doctor's-name residual flipped
to pass, no-name case still abstains, test updated labelled);
capture-date spelling line cannot satisfy future month/weekday
anchors ("appointment in December" passed on an April booking
captured in December; past-event questions keep date support);
pronoun-free personal shapes gated ("where is the passport
renewal form", "what time is the sunrise yoga class" reached the
model ungated); attribute shape extended to what-time/day/date;
`expanded_query` now salient terms + alternates, not raw question
(possessive "landlord's" matched nothing lexically; scaffolding
diluted ranking and would AND-fail on Postgres websearch).

## MCP margin, expanded

`scripts/mcp_model_eval.py`: 12→**24 tasks** (added paraphrase
bike/mom, negation gym/boat, unanswerable salary, temporal
picnic, drill-lend converse, apartment/flight temporal, scope
list-all, old-dentist temporal, second Robin-budget; spare-key
task now stale-correction lockbox vs bin — FE comparability
labelled broken on that task), `--repeats` for variance (helper
exposes no seed; repeats labelled repeats, one repeat run here),
semantic accounting from every search payload, helper
max_tokens raised 900→2000. One run, pinned
deepseek-v4p1-flash-1214 via helper only, served-model verified:

| Arm | Success | Halluc. flags | Model calls | Input tok | Median latency |
|---|---|---|---|---|---|
| MCP tools | **24/24** | 0 | 63 | 94,387 | 6.0s |
| Static dump (8,248 chars) | 13/24 | 0 | 24 | 74,907 | 1.8s |
| No context | 8/24 | 0 | 24 | 1,491 | 1.7s |

Plus fresh-grant plant harvest PASS. 113 helper calls, $0.0097
provider-reported, wall 263s. Honest margin reading: dump
failures are all search-depth facts (older captures not in
brief/life-md dump) — the task mix now deliberately weights
retrieval depth, so 24-vs-13 is **not** comparable to FE's
11-vs-10 brief-visible mix; it measures that tools reach what a
static brief dump does not, at 2.6× calls / 3.3× median latency.
Semantic: **not-run, labelled** — 28 search blocks accounted,
0 ran, reasons exact_phrase_lexical_hit / no_embedding_deployment
(SQLite fixture, no embedding deployment configured; semantic
needs Postgres vector store + deployment, neither available
here, and a fake local embedding would be lexical in disguise).
One cheap model tier, one repeat: frontier arm + repeats owed.

## Remember idempotent; scope/revocation measured

- `lifelog_remember` accepts `idempotency_key` (schema +
  description + output `deduplicated`): namespaced per grant on
  the capture's unique (user, idempotency_key); retry returns
  original capture_id `deduplicated: true`; key reused for
  different text/subject = error; erased note's key stays erased
  (tombstone, mirroring captures API). No key: identical text
  from same grant+subject within 24h deduplicates (retry-after-
  timeout shape); a repeated note tomorrow still lands.
- Deterministic fixture probes in the eval (`--probes-only`,
  no model, ~19s): **11/11** — scoped search/commitments/brief
  walled marker absent, remember into walled area rejected,
  read-only grant remember+propose rejected, keyed idempotent
  ×3 one capture, auto-dedupe, key conflict rejected,
  revocation (live call OK → DELETE 204 → next call HTTP 401;
  first run's probe read only the JSON-RPC body and scored this
  FAIL — harness fixed to record HTTP status, labelled, rerun
  11/11), semantic accounting present. Same walls pinned at the
  tool boundary in tests (revoked grant search+remember error).

## Tests (targeted, ≤2min each run)

- New `tests/test_fz_recall_mcp.py` + BS recall: **96 passed,
  18 xfailed** (37s). AE/AS recall + FE labels: **41 passed**
  (34s). MCP agency + question recall: **32 passed** (90s).
- Ruff on touched files clean except pre-existing SIM102/SIM114
  (present at base d69464b, verified). No sim/panel/full suite.

## Smoke criteria (proposed, manager adopts)

Beside sim cells, inside ≤30min: (1) battery deterministic arm
(~8–18s, 0 model calls) — proposed pass: hallucinate 0,
unanswerable abstain ≥30/31, answerable correct ≥97/101,
false-abstain ≤3/101, shared held markers 0, per-category
denominators printed; (2) MCP `--probes-only` (~19s, 0 model
calls) 11/11; (3) optional model arms only when margin is the
question: battery `--model` (≤101 helper calls) and/or MCP eval
1 repeat (~113 calls, ~4.5min, ~$0.01 at this tier) — never
both by default. Fixture-tuned thresholds are regression alarms,
not proof: battery records are hand-authored beside the gate
classes, so a pass says "no regression on known shapes", and
new paraphrase/temporal shapes should rotate in per cycle.

## Residuals

- Quote arm ≠ phrasing: model-phrase battery arm unrun; chat
  starting-evidence assembly not in the battery path (labelled).
- Semantic retrieval still unmeasured end-to-end (needs PG +
  embedding deployment); accounting now proves when it did not
  run. One model tier, one MCP repeat, JSON-loop transport.
- t-s3 ranking residual above; address/street synonym class
  dilutes ranking for address questions.
- Auto-dedupe is content+grant+subject 24h: two genuinely
  identical notes same day from one grant collapse (documented
  in tool description; keyed path is the precise contract).
