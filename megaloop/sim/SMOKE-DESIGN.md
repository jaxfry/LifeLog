# LifeLog smoke-tier proof design (lane CY, DECISIONS D6)

Binding context: Jaxon directive 2026-12-26 ~21:06 MST. Routine proof
is this smoke tier, **≤30 min wall, hard**. Anything larger needs
Jaxon's explicit approval relayed through Finch. A proof lane past
35 min is killed and reported partial. Proof judges a named frozen
candidate; building continues elsewhere; the reviewer panel runs on
candidate + smoke evidence without waiting for a mega-sim.

This replaces the c7/c8 pattern (11 and 19 cells × 30d, multi-hour,
stale tip by completion — audit in `CY-proof-discipline.md`).

## 1. Shape of one smoke proof

| Dimension | Smoke spec |
|---|---|
| Personas | **2 per cycle**, rotating (§3), all 5 covered over 5 cycles |
| Simulated span | **14 days** (2027-01-04 + 14d, harness2 `START`) |
| Arms | **Split across cycles** (§3): typical one cycle, then ignorer / hostile / fluent_bad rotating. Never all arms in one proof |
| Cells | 2 sim cells (one per persona, same arm) + 2 arm-B inference packs (same personas) |
| Event source | Scripted injection (§2), deterministic, seeded |
| Real model | Only at inference / extraction / adjudication points, as agent-as-model packs (§4) |
| Candidate | Frozen `candidate/<date>-<tip>` snapshot (§6) |
| Wall budget | ≤30 min total (§7); per-cell kill 12 min; lane kill 35 min |

Explicitly NOT in smoke: 30d spans, 5-persona matrices, multi-seed
sweeps, churn/aged-45/365d, shared-device matrix, agent-played
full-life simulation. Each of those is a "large sim" under D6 and
needs Jaxon's explicit approval. Shared-device and multi-seed
evidence, when needed, comes from targeted unit/verify packs or an
approved large sim — not by quietly widening smoke.

## 2. Scripted event injection format

Reuse harness2 as-is; smoke is a *scope* restriction plus a probe
schedule, not a new harness:

- **Personas/seeds:** `harness2/personas.py` p1-student, p2-nurse,
  p3-freelancer, p4-parent, p5-retiree, unchanged. Seed **42** for
  comparability with c5/c7/c8; when the 5-cycle persona rotation
  completes a full turn, the next turn uses the next seed in
  7 → 123 → 42… so seed variance is sampled across cycles instead
  of inside one proof (c6 showed single-seed noise ±0.05–0.15;
  smoke reports carry that caveat, §5).
- **World/render/faults:** `harness2/world.py` + `renderers.py` +
  sampled `faults.py` set, exactly as c7 (fault set identical to
  c1–c5 unless the arm says otherwise). Cold start unchanged:
  account + device + source connections + kind-3 values only, no
  life areas/tags/hints, asserted day 0.
- **Runner invocation (per cell):**
  `python -m harness2.runner persona --persona <p> --days 14
  --seed <s> --actor <arm-actor> --profile <arm-profile>
  --server runs/.tmp/<candidate>-server --out runs/smoke-<candidate>-<arm>`
  with `TMPDIR=runs/.tmp/work` (c6 tmpfs disk-full lesson) and an
  external `timeout 720` kill switch (§7).
- **Probe schedule inside the 14d window** (the reason 14d still
  measures the c7 gates): the persona ground truth already places
  obligations, an S1 set, recall questions (incl. unanswerable),
  decoy and change-point in the first 30d; smoke scoring only
  counts probes whose due/change date falls in days 0–13, and the
  report **must print every denominator**. If a persona's 14d
  window contains no S1 due or no lemons change-point, that metric
  is reported `UNMEASURED (window)` for that cycle — never silently
  passed, never fixed by extending the span. The rotation (§3)
  guarantees other personas/cycles cover it; a gate that is
  UNMEASURED in 2 consecutive cycles for the same persona is
  escalated to the manager as a probe-schedule bug to fix in the
  persona spec (docs/harness change, separate lane), not by
  widening the proof.
- **Actor script:** deterministic `harness2/actor.py` styles only
  (typical / ignorer / hostile). No agent plays the user. Ratification
  decisions come from the seeded actor policy, so a smoke run is
  reproducible bit-for-bit given candidate + seed + arm.

## 3. Rotation schedule (personas × arms)

Persona pairs, 5-cycle turn (each persona twice per turn, no pair
repeated within a turn):

| Cycle in turn | Personas |
|---|---|
| 1 | p1-student, p2-nurse |
| 2 | p3-freelancer, p4-parent |
| 3 | p5-retiree, p1-student |
| 4 | p2-nurse, p3-freelancer |
| 5 | p4-parent, p5-retiree |

Arm rotation, 4-cycle turn, independent of persona turn (full
persona×arm cross every 20 cycles; typical anchor recurs every
4 cycles and arm-B inference packs run every cycle regardless):

| Cycle mod 4 | Arm | Runner mapping |
|---|---|---|
| 1 | typical | `--actor typical --profile typical` |
| 2 | ignorer | `--actor ignorer --profile typical` |
| 3 | hostile | `--actor hostile --profile typical` |
| 4 | fluent-bad | `--actor typical --profile fluent_bad` |

fluent_bad is the D4 adversarial stand-in arm (bad-AI degradation);
the other arms use the typical stand-in profile for the sim cells
while headline inference quality comes from the real-model packs
(§4). Manager records `(candidate, personas, arm, seed)` on BOARD
at launch; the next cycle's slot is read off this table, not chosen
ad hoc — ad-hoc scope choice is how c8 grew to 19 cells.

## 4. Real model vs deterministic points

Real model (agent-as-model packs, PROTOCOL.md §3 verbatim prompt,
fresh pack-only workers, one persona each, spawned by manager —
depth-2 lanes cannot spawn, c7 lesson):

- **Inference (every cycle):** arm-B pack per persona — L3 eventlog
  + L1 clusters + L2 cheap proposals + questions, built from the
  14d smoke evidence by the existing pack builder, leakage audit
  unchanged (no truth ids/aliases/decoy markers; worker never reads
  `scoring/`, `sim/`, or the other persona's pack). Scored by
  `experimental/scorer.py` exactly as BC / arm-B c7.
- **Extraction / adjudication (only when the candidate changed
  those subsystems):** one BH-style extraction pack or BJ-style
  identity pack for ONE of the two personas, replacing — not
  adding to — that cycle's second arm-B pack, so worker count
  stays 2. Manager states the substitution on BOARD at launch.
- Workers are frontier agents = upper bound for DeepSeek-cheap
  (PROTOCOL §6.1); label every number as such. Cheap-model quality
  remains unmeasured until a live-key lane runs; smoke does not
  pretend otherwise.

**Model-on cells (DQ, panel #1 fix).** Every smoke cell declares
`--model-on off|fake|cheap` and the label travels in evidence,
score, and report header. `off` = OFF-BY-DEFAULT (c24-comparable,
not the intended config). `fake` = ratification call at cold start
(all lanes asserted enabled) + synthetic client at the model points
(nightly/extraction/stakes/phrasing/labeller/ask/synthesis, daily
23:50 tick): measures wiring, ledger, gates, ask load -- NOT model
quality. `cheap` = ratified + real configured cheap model, keys
from environment only, ledger+caps binding: the only cheap-quality
evidence. A smoke that claims intended-config evidence must run
fake (wiring) or cheap (quality); an off cell must say
OFF-BY-DEFAULT in its title. Arm-B c24 protocol: `ARM-B-C24.md`.

Deterministic (no model, no agent judgement): ingest/sessionization/
clustering, candidate generation, brief assembly and token budget,
push planning/stakes stamps/quiet hours, ask-budget ledger, actor
policy, fault injection, and the scorer (`harness2/score.py`,
DJ definitions §5.1). Walls/calc/ledger/permissions/egress/date arithmetic
stay deterministic per D5.

## 5. Scoring — c7 thresholds, DJ definitions (pre-registered 2026-12-27)

Thresholds unchanged from `RESULTS-c7.md`; no gate is lowered for
smoke. **Definitions changed by lane DJ** (`DISEASES-defaults-scorer.md`
§2, implemented in `harness2/score.py`): the next candidate is judged
by §5.1, and old candidates are NOT rescored into passes — c21/c22
under DJ definitions are worked side-by-side in `megaloop/impl/DJ.md`
(brief named FAIL everywhere; c22 counted-timely = 0). Per persona,
report value + denominator + PASS/FAIL/UNMEASURED(window):

- Facet F1 roles/projects/people ≥ 0.8; routines/places ≥ 0.7 —
  **day-30 gates**: at 14d smoke they read UNMEASURED(window), with
  the day-14 value printed as directional only (never PASS/FAIL).
  Arm-B pack F1 / proposed precision / QA remains the headline
  inference measurement.
- Brief due **NAMED** recall ≥ 0.98 (denominator printed; counted
  surfacing reported beside it, never inside it — §5.1), brief
  tokens median ≤ 300.
- Push S1 **NAMED** recall = 1.0 (in-window-due denominator;
  all-open disclosed), push **warranted** precision ≥ 0.8 (§5.1),
  night pushes = 0. Counted-surfaced / counted-timely printed
  beside named and gated per §5.2 (FX pre-registration, c37).
- Unanswerable hallucination = 0; wrong person merges = 0; decoy
  never asserted.
- S1 silent failures = 0 (silent total + by-type ledger printed).
- Ask load: structure + commitment + total ledger asks for the
  14d window, worst rolling 7d (c6 lesson: structure-only asks
  hide the real load), admin median ≤ 2 min/day. 30d ask caps and
  steady-state (90d phase) caps are UNMEASURED(window) in a 14d
  smoke — the denominator cannot exist; do not print them as
  inside/outside caps.
- Lemons half-life ≤ 7d only where ≥7 post-change brief days were
  observed (or an assertion >7d after change refutes it); otherwise
  UNMEASURED(window), even if never re-asserted in 0–2 post days.
- Cold start, 0 life areas; errors (http_409 class etc.) counted.
- Any zero denominator (no pushes, no in-window S1, no due-soon
  brief items) is UNMEASURED, never PASS or FAIL.

### 5.1 Three-way credit: named / counted-surfaced / counted-timely

Anonymous counts are not identity recall, in either direction.
Brief and push each report all three, never collapsed into one
number. Legacy pre-DJ numbers (`due_overflow_credited_recall_legacy`,
`precision_legacy`, `s1_recall_legacy_all_open`) are kept in
score.json for continuity and must not be gated on.

**Brief** (per brief day, denominator = open obligations due
today/tomorrow, announced by that day, summed over brief days):
- *named* — title in brief text. `due_named_only_recall` is the
  gate metric (≥0.98).
- *counted-surfaced* — unnamed due-soon covered only by the
  anonymous overflow count: `min(unnamed, overflow.unaccepted_due)`
  per day. Upper bound (which items the count covers is
  unknowable); reported as `due_counted_not_named` /
  `due_counted_surfaced_num`, never added into recall.
- *counted-timely* — conservative subset: overflow allocated
  least-timely-first (due-today before due-tomorrow), so timely
  counts only overflow beyond every unnamed due-today item,
  credited to due-tomorrow items. Lower bound by construction.

**Push**:
- *named* — notification **title** title-matches the GT obligation
  (body-only mentions are not named pushes). S1 named recall gate
  denominator = open S1 due inside the span and announced inside
  it; due-after-window S1s are disclosed, not denominator-inflated.
- *counted-surfaced* — a count-only held push earns **one credit
  per local fire day** (per-day-window, never per-obligation) iff
  (i) payload carries `held_due` (count>0) or
  `standalone_held_due`, (ii) ≥1 open GT S1 announced by fire day
  is due in [fire−7d, fire+1d] and not already named-pushed
  on/before that day, (iii) it is the first credited count push
  that day (≤1/day; extras are imprecise). The claimed count
  number earns nothing. Eligible day-windows (days with an unnamed
  S1 in the due window) are printed as the per-day denominator.
- *counted-timely* — conservative subset of credited day-windows:
  an unnamed S1 due fire+1..+2d (≤48h horizon, before due day)
  **and** no unnamed S1 due ≤fire day that could explain the count
  instead. Overdue-framed counts are surfaced, never timely.
- *warranted precision* ≥0.8: a push is warranted iff it is a
  named push title-matching a non-cancelled GT obligation (first
  push per obligation per local day; same-day duplicates and
  cancelled-obligation pushes are imprecise) **or** a credited
  count push per above. A count push with no GT S1 in the due
  window, or a second count push the same day, is imprecise —
  spamming counts cannot buy precision or surfacing credit.

### 5.2 Counted-surfaced gate (FX pre-registration, 2026-12-27, before c37 smoke)

Counted credit was ungated/post-hoc through c35 (cold 3/17
claimed beside a named .824 FAIL; shared/cueless counted-timely
1 was a held-count fold laundered as an own unnamed slot).
Pre-registered here, implemented in `harness2/score.py`
(`brief.counted_gate` + gate table), effective the next smoke;
c35 and earlier are NOT rescored into passes.

- **Denominator (brief):** unnamed due-soon slots — open GT
  obligations due today/tomorrow, announced by that brief day,
  not named in the brief, summed over brief days. Not the full
  17: counted credit only answers for slots naming missed.
  Timely denominator is the unnamed due-tomorrow subset.
- **Source split:** eligible overflow =
  `overflow.unaccepted_due − overflow.held_due_count`. The held
  (other-person) fold never credits an own unnamed slot;
  sensitive count and unaccepted shown-cap residual may.
  Evidence without the split keeps the legacy upper bound and
  must be labelled as such.
- **Threshold:** counted-surfaced covers **100%** of unnamed
  slots AND counted-timely covers **100%** of unnamed
  due-tomorrow slots. No partial-credit threshold: a count that
  sometimes surfaces is a silent failure with a number on it.
- **Comprehension proxy:** a rendered count line
  (`overflow_line` / "unaccepted due" / "private deadline" in
  brief text) on **every** credited day — payload-only counts
  the user never sees earn nothing. This proxies "the user can
  tell something private is due soon and open LifeLog", not
  identity recall; a human/actor comprehension probe remains
  UNMEASURED and is not claimed.
- **Push counted:** denominator = eligible day-windows (§5.1);
  threshold counted-surfaced days = 100% of eligible windows
  where named S1 recall < 1.0, timely subset reported. Where
  named is exact, push counted is UNMEASURED(no need), not PASS.
- **No offset:** the counted gate sits beside the named
  ≥0.98 gate and never offsets it. Cold named .824 stays FAIL
  however counted scores; whether count-only protection is
  honest product for the never-ratified user remains the
  panel's call, now with a falsifiable counted claim.
- Zero unnamed slots = UNMEASURED, never PASS.

Caveats printed on every smoke report: 14d window, 2 personas,
one seed, stand-in actor/profile for sim cells, frontier pack
workers, candidate staleness vs current integration tip. A smoke
PASS is "no regression detected at smoke scope", never "gate
passed" — the 20-reviewer gate judges candidate + accumulated
smoke evidence + evidence index, with unmeasured items named.

## 6. Freeze-candidate naming and discipline

- Name: `candidate/<YYYY-MM-DD>-<tip7>`, e.g.
  `candidate/2026-12-26-945a30a`. One candidate per proof; the
  name appears in BOARD launch entry, run dirs
  (`runs/smoke-<candidate>-<arm>/`), pack dirs, and the report
  title.
- Freeze: `git archive <tip> server | tar -x -C
  runs/.tmp/<candidate>-server` + manifest (tip, date, arm,
  personas, seed, harness commit) written before any cell starts.
  Snapshot is read-only for the proof; no product code is tuned
  or touched by the proof lane.
- Building continues on the child/integration branch in parallel.
  A new integration landing mid-proof becomes the next candidate;
  the running proof finishes (≤30 min) against its frozen tip and
  reports staleness in one line. Re-basing, re-scoping, or
  restarting a proof to chase a newer tip is prohibited (D6.4) —
  that chase is what made c8 evidence stale *and* late.
- Panel: convenes on the frozen candidate + smoke report +
  evidence index. Missing large-sim evidence is listed as
  unmeasured; it never delays the panel.

## 7. Runtime budget — proving ≤30 min wall

Measured anchors: c8 30d typical cells ran 494–917s wall each
(score.json `wall_seconds`) at 4 streams on the shared 1.5-CPU
cell; c7 30d cells 1222–4742s under heavier contention. Smoke
cuts all three multipliers: 14d instead of 30d (interpretation
cost is superlinear in history — c6 measured quadratic growth —
so 14d is well under half the 30d cost; estimate, labelled:
~3–6 min/cell), 2 cells instead of 11–19, 2 streams instead of 4
(less self-contention on 1.5 CPU). Pack workers run **in
parallel with** the cells, not after them (c7 serialized packs
after the sim; arm-B c7 itself was 5 workers and scored same
evening).

| Phase | Budget (wall) | Notes |
|---|---|---|
| Freeze + manifest + BOARD launch entry | 2 min | git archive snapshot |
| Injection/pack build from persona specs | 2 min | deterministic, seeded |
| 2 sim cells, parallel, `timeout 720` each | ≤12 min | per-cell kill switch; expected 3–6 |
| 2 pack workers, parallel with cells | ≤10 min | overlaps cells; hard cap, invalid/late JSON = finding, one re-ask max (PROTOCOL §7) and only inside budget |
| Scoring + aggregate | 3 min | `score.py` + `scorer.py`, deterministic |
| Report (gate table + denominators + caveats) | 5 min | template = §5; no new analysis prose |
| Buffer | 6 min | contention/restart slack |
| **Total** | **≤30 min** | phases overlap; worst case serial sum of non-overlapping phases = 2+2+12+3+5+6 = 30 |

Kill switches, all mandatory:
- Per-cell `timeout 720` (12 min): a killed cell is reported as
  `CELL-TIMEOUT` with its partial evidence; the other cell and
  packs still score. No cell is relaunched inside the same proof.
- Per-worker 10-min cap: late pack = unmeasured inference that
  cycle, stated plainly.
- Lane watchdog 35 min (§8): whole proof killed, partial salvaged.

Resumability: `score.json`-exists-skip is retained (c6/c7/c8
pattern) but smoke scope makes it nearly moot — a restart loses
at most one ≤12-min cell, and the correct response is to report
the partial proof, not to relaunch a bigger one. Restart-drain
respawns at the same scope are prohibited once the 35-min
watchdog has fired; a fresh smoke proof on the next candidate is
the recovery path.

## 8. Watchdog implementation (manager-owned)

1. At launch, manager writes BOARD entry: proof lane id,
   `candidate/<date>-<tip>`, personas/arm/seed, start time,
   25-min warn time, 35-min kill time.
2. Manager checks lane age at every heartbeat / cycle event and
   at least every 10 min while a proof lane is live. Checking is
   the manager's job, not the proof lane's self-report.
3. At 25 min: manager pings lane for salvage state (which cells/
   packs have score files); lane writes partial report skeleton
   immediately if not already written.
4. At 35 min: manager kills the lane (no extension, no "almost
   done"), salvages whatever `score.json`/pack responses exist,
   and BOARD-records: killed at 35, what completed, what is
   unmeasured, candidate judged. Partial results are labelled
   partial in every downstream citation.
5. An overrun triggers a one-line cause note in the next smoke
   report (contention / restart / scope creep / pack latency).
   Two overruns in a row = smoke scope is cut further (e.g.
   1 persona or 10d) by manager decision recorded in DECISIONS —
   scope shrinks to fit the cap, the cap never grows to fit scope.

## 9. What smoke deliberately does not prove

Long-horizon accumulation (churn, lemons over months, ask decay
to steady state), multi-seed variance, shared-device absorption,
cheap-model quality, iOS/APNs/live-provider behaviour. These stay
on the evidence index as unmeasured until an approved large sim
or a live lane measures them. Smoke's job is fast, current,
candidate-frozen regression evidence every cycle — the thing
c7/c8 failed to deliver by trying to prove everything at once.

## 10. EI arms: shared / hostile / rubberstamp / cold-start ignorer

Panel R04/R06/R10/R15: shared/hostile unmeasured at candidate;
ignorer cells harness-ratified (DQ bundle POST on the ignorer's
behalf) contaminate protection evidence. `harness2/arms.py` adds
four single-variable arms inside the §1 shape (14d, 2 cells, one
arm per cycle, ≤30 min; `smoke_cells` raises past 2 cells or 14d
instead of widening smoke). They join the §3 arm rotation as extra
slots; never all arms in one proof.

| Arm | Actor | Faults | Ratification | Measures |
|---|---|---|---|---|
| `shared` | typical | `shared_device` | harness (labelled) | attribution leaks (scorer `arm_metrics.leaks`; inbox attribution cards = quarantine, not leaks) |
| `hostile` | hostile | sampled | harness (labelled) | ratified-and-wrong: `ratified_unmatched`, wrong merges, doubling |
| `rubberstamp` | rubberstamp | sampled | harness (labelled) | daily yes to cards+voice; ask load, doubling |
| `cold_ignorer` | ignorer | sampled | **user** | cold-start decision presented/decided/lanes on-off + no-remote-egress protection (local stand-in reader/assistant only); unratified remote egress = S1 leak |

`--ratification user`: harness records GET `/model/status`
(decision surface, lane states, next_step) and the actor's own
decision; an ignorer never decides, no POST is made, lanes stay
off, and the daily model-lane tick still runs as the leak probe.
`--ratification harness` (default, DQ behaviour) is now labelled
`provenance="harness"` in evidence; the scorer flags any
ignorer+harness-ratified cell as contaminated and gates it FAIL,
so old-shape ignorer evidence can never be silently credited.
Scorer `arm_metrics` (every cell): doubling (proposals /
obligations / commitment instances / inbox cards / same-day named
pushes), leaks (shared markers per surface, canary, unratified
model calls, ratified-unmatched), protection (S1 silent, brief/push
named + counted-timely with denominators, night pushes, effective
recall). Gates for shared leaks / unratified calls / contamination
read UNMEASURED unless the arm actually exercised them.

Multi-seed option: seed rotation 42 → 7 → 123 (§2) applies per arm
— `seeds=(7,)` with two personas, or `seeds=(42, 7)` with one
persona. A 2-persona × 2-seed matrix is a large sim under D6.

Manager invocation per cell (frozen candidate, 2-stream, sequential
arms; `--model-on cheap` + helper for quality evidence, `fake` for
wiring):
`python -m harness2.runner persona --persona <p> --days 14
--seed <42|7> --arm <arm> --model-on fake|cheap
--server runs/.tmp/<candidate>-server --out runs/smoke-<candidate>-<arm>`
(`arms.runner_argv` / `rigor.smoke_cells` expand exactly this.)

## 11. GA held-out arms (c35 methodology objection)

`harness2/arms.py` adds `typical_fresh` / `ignorer_fresh` /
`ignorer_never_ratified` (fresh seeds 123/999/2027, user
ratification — no harness bundle gift), `caps_x1` (production
caps verbatim via `--caps-scale 1`, recorded in evidence;
unbound = binding UNMEASURED, never PASS), and
`shared_cueless_zero_provenance` (cue-less pile, no provenance
signal at ingest; absorption = honest FAIL). Gates are
pre-registered in `arms.PREREGISTERED_GATES` and
`megaloop/impl/GA.md` before any run; plan is two exclusive
windows (6 + 4 cells, each <=30 min). A held-out FAIL is a
finding: re-seeding until green is prohibited.

## 12. Integration-37 arms: GD both readings, GF claim plan,
## GH steady pair, GI recall probes

Written before any integration-37 smoke run; gates live in
`arms.PREREGISTERED_GATES`, plans in `arms.claim_cells()` /
`arms.steady_cells()` / `arms.gd_cells()`. A FAIL on any
pre-registered gate is a finding, never re-seeded/loosened.

**GD zero-provenance: BOTH readings pre-registered, neither
hidden** (manager decision, integration-37). GD holds
consequential obligations arriving on a shared-unknown channel
(no provenance, no device, no connection). Sim own clips
historically arrive on that same channel, so the reading
depends on what the own adapter asserts:

1. **Adapter contract** (`shared_cueless_zero_provenance_adapter`,
   fault `shared_device_cueless_zero_provenance_adapter`): own
   mailbox/calendar renderer stamps own-account provenance (no
   shared flag) on own clips; the fault strips ALL provenance
   from the cue-less pile. Measures default-safe exactly:
   asserted-own untaxed (brief/push S1, warranted >=0.8),
   unasserted pile held count-only, leak 0, generic ask/coin
   exercised. Symmetric with FO (shared provenance asserted),
   not a gift -- the fault asserts nothing for the pile.
2. **As-is measured cost** (`shared_cueless_zero_provenance`,
   unchanged cells): own clips unstamped too. Expected leak 0 /
   held >0 with own named tax counted beside it -- the measured
   cost of an adapter that asserts nothing for anyone. GA's
   own-S1 gate fails by GD design change, reported as such.

Both run seed 2027 p1/p2 (`gd_cells()`, <=2 cells/segment).
Absorption (leak>0, held=0, coin=0) is FAIL in both readings.
Claiming learns no channel trust in either: the next
unprovenanced pile asks again.

**GF claim plan** (`claim_cells()`, seed 7, p1/p2, sequential
<=2-cell segments): claim_owner / claim_rubberstamp /
shared_rubberstamp / claim_undo resting. Cut arms stay
UNMEASURED until run, never passed by proxy. Claim_undo PASS
needs re-claim completions after undo =0 with every attempt
resting-refused, final held >=2, final actioned leak 0.

**GH steady pair** (`steady_cells()`, 30d, seed 2027, p3/p4):
ratified-then-ignore vs never-ratified, one variable. Pending
bound 25 and decay-fired>0 are pre-registered; a bound FAIL is
the steady-state measurement, not grounds to loosen. Lemons
judged only when its denominator is ready; F1 printed with
per-kind denominators.

**GI recall probes**: every cell now asks 23-24 knowability-
respecting probes (due/facet/person/routine/place/
unanswerable/stale) with by-kind denominators, replacing the
1-probe/cell rate. Priced at ~+50s/cell sequential if every
probe reaches the model (gate abstentions free); smoke budgets
must carry it. Battery model arm beside cells: pinned-model
phrasing 94/101, false-abstain 6/101, hallucinate 0 (GI
measured); semantic retrieval NOT-RUN triple-blocked, labelled
in every recall number.

## 13. GK ingest stamping + held pile facets (c37 follow-up)

Written before any GK smoke. c37: adapter own tax 0 / brief
1.0 vs as-is/standard brief 0.0 (8/8 + steady) -- own clips
unstamped in standard cells; leak FAIL both readings (2/2
adapter, 2/4 as-is) on ratified Harborview/Yoga structures
while pile obligations held. GK product ingest stamps
server-derived provenance (connected source / paired device /
adapter account assertion / owner-authored; external unknown
unstamped), and the harness own renderer aligns as the
adapter contract in ALL shapes except the as-is fault, which
strips own stamps to keep the measured-cost reading. Standard
cells must show `ingest.own_adapter_stamped > 0` and own
brief/push untaxed; adapter arm differs from standard only by
the unstamped pile; as-is own tax remains expected/labelled.
Held pile facets (weak texture + held obligations) must not
ratify or be named: leak 0 in both readings includes ratified
structures, not only actioned obligations.
## 14. GN speed + segment design (c37 walls killed at 2100s)

c37 (81e350b) queued 10-20 cells per segment at 2 streams;
cells ran 360-845s segment-elapsed, so segments A/B/C2 hit the
2100s kill with cells cut/killed and cueless/hostile p2 at
per-cell timeout 720 rc124 (day<5; c36 equivalents 356/361s).
That is a segment-shape failure first and a cell-speed failure
second. GN rules, pre-registered before the next smoke:

- **Segment shape:** <=6 cells/segment, 2 streams, queue
  longest-predicted-first, predicted makespan (LPT) <=1650s
  inside the 1800s cap. `arms.gn_segments()` is the plan:
  8 segments covering every arm (S1 anchors/fresh/shared, S2
  ignorer/cold/fresh, S3 GD both readings + caps p1, S4 claim
  owner/mistaken/undo, S5 timeout-risk cueless/hostile p2
  first + claim/shared rubberstamp, S6 cueless/hostile/rubber
  p1, S7 steady + aged, S8 hostile/caps p2/never-ratified).
  Predicted makespans 1000-1386s at anchor x0.85 ratified /
  x1.0 never-ratified (projection, GN.md). Older per-plan
  `est_wall_s` strings (300-420s) are superseded anchors, not
  budgets. A segment that overruns is reported over; arms are
  never cut silently to fit -- they move to the next segment.
- **Per-cell timeout unchanged:** 720s (14d) / 1200s (steady
  30d). A timeout is a finding with partial evidence (daily
  progress lines + per-phase timing now in evidence), never
  raised to fit and never relaunched inside the segment.
- **Probe isolation:** recall probes run `memory_mode=private`
  (GN). Probe questions name obligations/facets; contribute
  mode turned each into conversation-memory evidence + a
  reading job for later probes/nightly runs. Denominator and
  gates unchanged; recall may read lower honestly and is not
  1:1 comparable to c37 probe numbers.
- **Profile evidence:** every cell records per-phase timing
  (boot/batch/brief/drain/triage/recall/inference_run/
  model_lanes_tick), egress payload bytes by purpose, and
  cheap usage by lane operation. A wall regression without
  that split is unmeasured, not explained post-hoc.

## 15. SS smoke speed: stall breaker, attribution, watchdog (c38 day-0 hang)

c38: every claim/caps/cueless/hostile/rubber cell sat at
`sim day 0/14` (1 log line) to the 720s timeout; no scores, no
phase attribution. SS could not reproduce the hang (fake,
cheap single, 2-stream claim pair, 6-cell verification segment
all pass day 0 in ~13-25s), so the c38 trigger stays UNPROVEN.
Proven defects that make any provider stall fatal and silent,
now fixed: (1) no stall breaker -- ~6 sequential lane calls/day
each stalling to the 75s helper timeout burns a cell inside
day 0; (2) timed-out helper left running as an orphan;
(3) progress logged per sim day only, timing evidence written
only on completion. Fixes: Fireworks stall breaker (2
consecutive timeouts -> abstain fast 120s, queue as usual,
probe after cooldown) + kill/reap on timeout/cancel; runner
logs every action/sub-phase before it runs (last log line =
timeout attribution), SIGUSR1 stack dump, SIGTERM partial-
evidence salvage; `harness2.segment_driver` enforces the D6
watchdog in code (warn 1500s, salvage-kill 2100s, queued cells
labelled CUT_NOT_STARTED, per-cell timeout dump->term->kill,
results JSON with predicted vs measured + last_action).

Segment design: `arms.ss_segments(streams)` -- GN grouping,
c38/SS-measured anchors, no optimism factor; predicted
makespans at 2 streams 843-1351s, at 3 streams 594-969s.
Measured stream safety (same 4 cells, cheap, 2026-12-27):
2 streams cells 333-386s; 3 streams +9-16% per cell;
4 streams +25-36% per cell, makespan 474s. Rule: **3 streams
for 14d segments** (heaviest measured cell 509s x1.16 = 590
< 720 timeout), **2 streams for S7 steady** (969s anchor;
4 streams would push it past the 1200s timeout, and its
makespan floor is the longest cell anyway), 4 streams only
for light segments (S2/S8) when wall matters more than
per-cell margin. Per-cell TMPDIR/DB isolation unchanged;
no parallel-lane load invalidation observed (scores present
at 2/3/4 streams, same arms).
