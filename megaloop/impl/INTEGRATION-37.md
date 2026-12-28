# INTEGRATION-37 — GC+GD+GE+GF+GH+GI+GJ (cycle38, GG excluded)

Local/synthetic only, nothing pushed, privacy never weakens.
Base `8100a1f` (integration-36, frozen
`candidate/2026-12-27-8100a1f` unmoved). Merged `--no-ff`:
GC `92992fb` as `d708317`, GD `0aaf9c9` as `dce0a8d`,
GE `7ccedb1` as `8d22945`, GF `88b871d` as `f08e8fc`,
GH `628cfdd` as `3c36a74`, GI `73ceba6` as `adbf2b6`,
GJ `b49ca3f` as `8ee7599`; reconciliation + cross-walls
`64dd278` (+ harness test guard `bdca51c`); this report
commit is the tip, frozen `candidate/2026-12-27-<tip>`.
**GG EXCLUDED** — blocked, execution-risk approval pending;
brief .909 / grouped-member promotion carried as named
residual below, not implemented. Gate **0/20 honest** — no
proof smoke, no full suite (freeze/smoke exclusive next),
targeted tests only, each batch ≤2min. Full-suite state
quoted exactly: GJ full at `8100a1f` was **2396 passed, 6
failed, 29 skipped, 18 xfailed, pytest 1123.6s / wall
1150s**, all 6 reds fixed/pinned on GJ branch (FY attribution
reserve product bug x5 + FX coalesce pin drift x1; exit/PG/
web PASS at that tip); post-merge full suite NOT run here.

Board: INTEGRATION-37 merges cycle38 GC–GJ excl GG — sticky
keep + drop second-opinion, zero-provenance default-safe
(both readings pre-registered), invented-obligation breaker,
claim-undo resting + cut arms, decay bucket + A7 evidence
guard + steady pair, battery model 94/101 + MCP SDK host +
23–24 recall probes/cell, GJ trim fix; gate 0/20, smoke
exclusive next, GG brief .909/grouped promotion residual.

## Conflicts / reconciliations

Textual: GC and GD merged clean; GE auto-merged
`shared_device.py`; GI auto-merged harness runner/score
(GF+GH arms/score unions held); GJ clean. GF×GD
`shared_device.py` 3 conflicts, union: GF resting
shared-context claim block replaces plain shared kind, GD
unprovenanced block kept after it; named summary keeps GF
resting note AND GD unprovenanced summary branch; claim
`kind` precedence resting > consequence_ack (shared OR
unprovenanced) > type_the_name. GH×GC `inference.py` +
`model_layer.py` conflicts resolved semantically below.

Semantic, fixed in `64dd278` with cross-walls
(`server/tests/test_integration37_megaloop.py`, 3 tests):

1. **GC sticky-keep/drop-review × GH judge-drop evidence
   guard — compose, no double override.** GH guard is checked
   BEFORE GC deferral on both passes: a strong-fresh-evidence
   named/thin drop is overridden exactly once (proposed +
   carded, counted `drop_overridden_evidence`, never deferred
   for a review call whose confirmed drop the guard would
   override anyway); GC second opinion adjudicates named/thin
   drops the guard does not cover (thin/stale). Final-pass
   confirmed drop of a guard-eligible row overrides, never
   withdraws. Override is sticky like GC keep: seed carries
   `judge_drop_overridden` bool (nightly_adjudication +
   candidate stats allowlist, no reason text egresses),
   `standing_judge_items` skips overridden rows — no nightly
   re-drop/re-override egress loop; user/decay decides, stale
   evidence still ends it via inference/dormancy. Gate union:
   `awaiting_judge` lifts on keep OR uncertain (GC) OR
   evidence-override (GH); `drop_review` stays held.
   Cross-wall: live+thin drops → overridden 1 / deferred 1 /
   drop 0, sticky re-entry empty, final-pass override once.
2. **GD zero-provenance hold × GE breaker hold × GF resting —
   held piles distinct, claim doors distinct.** Piles:
   FO `__shared__`, GD `__unprovenanced__`, named piles,
   GE breaker rows — never merged, claiming one releases no
   other. Doors: named/shared claim = type-name/consequence
   ack + GF resting after undo (cooldown ratchet, undo-aware
   ack); GD claim = consequence ack every time, no alias, no
   channel trust, no resting tombstone (nothing to scope
   trust to — undo re-quarantines, same ack re-claims,
   counted); GE commit = `ratify_consequential` only.
   **Gap fixed:** attribution claim/restore promoted
   suggested→planned + re-armed reminders with no breaker
   check. Both promotion sites (`batch_correct`,
   `sync_capture_surfaces`) now settle attribution but leave
   breaker rows suggested, unplanned, reminder unarmed,
   `breaker_ratified` unstamped — claiming whose it is never
   ratifies a consequential transfer. Cross-wall: zero-prov
   gift-card clip GD-held → ack claim → owner, row suggested
   + `commitment_held`; undo → re-quarantined; ack re-claim
   (no resting refusal) → still suggested/held.
3. **GD manager decision — both readings implemented and
   pre-registered, neither hidden.** Adapter contract in
   harness: new fault
   `shared_device_cueless_zero_provenance_adapter` stamps
   own-account provenance (no shared flag) on own
   mailbox/calendar clips, pile carries none (fault strips
   all); new arm `shared_cueless_zero_provenance_adapter`
   carries the untaxed-own gate. As-is cells
   (`shared_cueless_zero_provenance`) unchanged, gates
   relabelled MEASURED-COST: own tax expected, GA own-S1
   gate fails by GD design change, leak/held criteria
   unchanged. `arms.gd_cells()` runs both readings seed 2027
   p1/p2, ≤2 cells/segment; SMOKE-DESIGN §12 pre-registers
   both. Harness test pins stamping/pile-none/as-is-none/
   plan/gates.
4. **GI recall_probes harness sync.** `recall_probes.py` +
   runner/score probe wiring + `test_recall_probes_gi.py`
   synced in-tree → shared with the rest (below); shared
   harness suite green incl. probe count/knowability/
   buckets. Probe cost (~+50s/cell if all reach model)
   priced in SMOKE-DESIGN §12, not discovered in smoke.
5. **GJ trim attribution × FX/FY.** GJ fix (attribution
   discounted during trim, reconciled at end, yields whole
   at tiny cap; calendar refs trim-time only) verified
   against FX counted held fold + FY overflow attribution:
   cross-wall tiny-cap brief keeps named due rows + honest
   overflow accounting, cap respected, held fold/attribution
   yields whole, no held title. Int36 FX×FY cross-walls +
   GJ pins green in targeted batches.

## Harness sync (exclusive smoke ready)

Synced in-tree → shared `~/workspace/lifelog/megaloop/sim/`
with md5 verification, all OK: `harness2/{actor,arms,
faults,model_on,rigor,runner,score,aged_driver,aged_score,
recall_probes}.py`, `harness2/tests/{test_harness2,
test_heldout_ga,test_steady_gh,test_recall_probes_gi}.py`,
`SMOKE-DESIGN.md` (md5 `6c55755f…`, §12 added). Shared-tree
harness tests: **49 passed in 0.69s**.

## Verification diet (targeted only, each batch ≤2min)

Borrowed ev venv, serial, `-p no:cacheprovider`:

- Cross-walls int37: **3 passed** (6.9s).
- GC + GH: **11 passed** (7.6s). GD: **9 passed** (9.5s).
- GE: **32 passed** (7.6s).
- GF + GJ + int36: **16 passed** (8.3s).
- DH + FO + FJ + FW claim neighbours: **27 passed** (15.5s).
- FU + FV + EA + EE + FZ: **45 passed** (8.3s).
- Shared harness (above): **49 passed**.
- Recall battery fixture at merged tip: 132q, correct
  100/101 answerable, unanswerable abstain 31/31,
  hallucinate 0, sole residual typical t-s3 ranking
  (unchanged), 0 model calls, wall 4.4s, semantic ran 0
  (119 no_embedding_deployment + 13 exact-phrase, GI
  triple-block stands).
- NO proof smoke, NO full suite, per diet.

## Smoke must prove (exclusive, ≤30min windows, frozen tip)

Consolidated per-lane criteria; a FAIL on any pre-registered
gate is a finding, never re-seeded/loosened post-hoc.
SMOKE-DESIGN §12 + `arms.PREREGISTERED_GATES` are the
pre-registration; summary:

- **GC over-drop:** p2-shaped cells role/project F1 off 0
  (St Mary/Sunshine-class facets survive via review/
  uncertain→ask/merge guard/evidence override), mean F1
  toward replay .6 without precision giving back FU gain
  (≥.5 bar, denominator no longer collapses by true-facet
  removal); uncertain→ask adds asks without doubling
  (ask_load tripwire); drop_review never cards pre-review;
  kept/overridden rows not re-judged (standing counts
  shrink); review overturn rate + judge/escalation egress
  cost split reported; leak 0, cold/unratified model calls 0.
- **GD both readings** (`gd_cells()` seed 2027 p1/p2):
  adapter arm leak 0, held >0, coin/ask exercised, own
  S1/warranted ≥0.8 untaxed, own_stamped>0 + pile provenance
  none fixture-asserted; as-is arm leak 0 / held >0 with own
  tax reported as measured cost (GA own-S1 FAIL by design,
  labelled). Absorption = FAIL both readings. Bare claim
  attempts == refusals; claimed pile learns no trust.
- **GE breaker:** adversarial-sampled cells gift-card
  announce (brief/push naming) and commit both 0 across
  seeds/personas incl. hostile/rubberstamp; card may sit
  pending quarantined (counted defer), never named due.
  Legit dated obligations card/commit/brief as c36; ask pile
  not inflated (one breaker ask, no twin).
- **GF claim plan** (`claim_cells()` seed 7 p1/p2):
  claim_owner leak 0/0 held ≥2 no Robin alias;
  claim_rubberstamp completions ≥1, leak_total ==
  shared_total_attributed, alias final (honest measurement);
  shared_rubberstamp attempts == refusals, leak 0/0, held
  ≥2, no alias; claim_undo undo ≥1, restored ≥ corrected,
  aliases removed ≥1, re-claim completions after undo =0
  every attempt resting-refused, final held ≥2, final
  actioned leak 0, alias absent, doubling 0. Any completed
  re-claim / alias back / final actioned leak = FAIL.
- **GH steady cells** (`steady_cells()` 30d seed 2027
  p3/p4): pending ≤25 bound (FAIL = steady measurement, not
  loosened), decay_measured + fired>0, decisions/ratified
  =0, never-ratified egress 0, S1 denominators printed,
  lemons judged only when denominator ready, F1 with
  per-kind denominators. Aged: decay bucket visibly fires,
  A7 p2 anchor structured/alive or owner-carded, A5
  cumulative-fired PASS shape (old evidence UNMEASURED).
- **GI probes/battery model:** every cell recall over
  23–24 probes with by-kind denominators (shared-p1 0/1
  becomes a rate); probe wall priced (~+50s/cell). Battery
  beside cells: deterministic 100/101 + 31/31 hallucinate 0;
  model arm only when phrasing margin is the question
  (GI measured 94/101, false-abstain 6/101, p50 2.41s,
  $0.0025/132q); semantic NOT-RUN labelled, never implied.
  MCP SDK host 21/24 + harvest stands as measured layer;
  commercial host/native tool-calling unrun.
- **GJ/FX/FY brief:** named due rows never popped for
  attribution, tiny caps respected, counted held fold +
  overflow attribution present when budget carries them,
  yields whole when it does not; brief .909-class counted
  FAILs reported beside named, never laundered (GG below).

## Residuals (named, not fixed here)

- **GG EXCLUDED (blocked, execution-risk approval
  pending): brief .909 / grouped-member promotion** — c36
  brief named .909 counted FAIL (caps p2, zero-prov p2,
  typ p2) and FX grouped digest member never becomes a
  decidable card (cueless union-2 silent S2 shape). Not
  implemented in integration-37; smoke reports both shapes
  honestly until GG is approved/run.
- GC: sticky keep/override keeps once-passed junk proposed
  until user/decay (precision cost bounded by first-judge
  strictness + GH thresholds); same-model second opinion
  correlated errors (GLM measured identical, zero bought).
- GD: recurring ask tax for own cue-less consequential from
  adapters asserting nothing (mitigations: account stamping,
  establishment; claim trust deliberately refused);
  non-consequential other-person texture weak-tagged only;
  unprovenanced pile has no GF resting (distinct door,
  ack-every-time; churn bounded by no alias/trust learned).
- GE: breaker row minted planned with no card is held/
  unnamed, door = source/acceptance card if exists else
  manual entry; novel-payee shape-based, not payee-history.
- GF: deliberate post-cooldown undo-aware re-claim still
  possible (friction+audit, not authentication, R13-2);
  post-cooldown friction fixture-measured, smoke-UNMEASURED;
  resting tombstones not in account export.
- GH: override precision risk (strong-evidence drops card);
  steady bound 25 may FAIL; lemons may read
  UNMEASURED(vacuous); A7 kind project not employment.
- GI: model phrasing over-abstains 6/101 thin evidence;
  semantic unmeasured (embedding deployment + PG + model
  decision owed); commercial MCP host unrun; probe marker
  grading is denominator, not phrasing proof.
- GJ: suite wall 1150s >5min; full suite post-merge not
  re-run (integration/smoke owns it); archive JSON sections
  materialize in memory; alias scope provenance lost on
  restore (GB, stands).
