# INTEGRATION-36 — FU+FV+FW+FX+FY+FZ+GA+GB (cycle37)

Local/synthetic only, nothing pushed, privacy never weakens.
Base `d69464b` (integration-35, frozen
`candidate/2026-12-27-d69464b` unmoved). Merged `--no-ff`:
FU `92f91b3` as `6c37bcd`, FV `828e5b0` as `8b84658`,
FW `f8dd0a4` as `19c9a56`, FX `0460145` as `b0441e1`,
FY `643fcd6` as `3ff93d4`, FZ `db0323e` as `0cf7a00`,
GA `b3bce2e` as `fb32acd`, GB `a17a1b5` as `f31ebd4`;
reconciliation + cross-walls `332cb59`; this report commit is
the tip, frozen `candidate/2026-12-27-<tip>`. Gate **0/20
honest** — no proof smoke, no full suite (freeze/smoke
exclusive next), targeted tests only, each batch ≤2min.
Full-suite state quoted exactly: GB full at `d69464b` was
2344+2red both fixed on GB branch (2344 passed, 2 failed,
29 skipped, 18 xfailed, pytest 937s/wall 949s; FJ alias
export drop + FA/int13 pin drift); post-merge full suite NOT
run here.

Board: INTEGRATION-36 merges cycle37 FU–GB — standing pile
judged + carding gate, ignorer decay/forgiveness + ask-load
gate, confirmed-claim actors/scoped undo, cold timely lead
protection + counted gate, attributed overflow + A7/A1 aged
fixes, 132q recall battery + MCP margin, held-out arms,
exit/alias/egress fixes; gate 0/20, smoke exclusive next.

## Conflicts / reconciliations

Textual (union, both sides kept): FU×FV `inference.py`
(judge-gate lane check + decay-cooldown block, same anchor);
FV/FW/FX/FY append-only `test_harness2.py`; FX×FY
`brief_quality.py` render_compact held fold (FX
`held_due_count` label AND FY `held_wall` count-only
overflow item); FW×GA `arms.py` (claim arms + held-out arms,
closing brace restored) and `score.py` (FV `_ask_load` +
GA `_caps_block`). FZ and GB merged clean. A stray untracked
in-tree `aged_driver.py` (byte-identical to the shared copy,
superseded by FY's) was removed before merging.

Semantic, fixed in `332cb59` with cross-walls
(`server/tests/test_integration36_megaloop.py`, 7 tests):

1. **FU judge × FV decay — no double-withdraw.** Both act
   only on pending cards: FU drop retires the card
   (`retired_reason=judge_drop`), FV sweep then withdraws 0
   and never stamps decay over judge accounting; reverse
   order, FV decay stamp survives a later FU drop
   (`cards_retired=0`, structure withdrawn `judge_drop`).
   Resurrection guards compose: judge-drop stays withdrawn
   until >1 new evidence day/user naming (FU, inference
   rebuild); decayed det card stays unminted until
   `reask_after`/newer evidence (FV cooldown).
2. **FU keep × FV cooldown (real conflict, fixed).** A
   judge-keep stamped *after* a decay withdrawal lifted the
   FU carding gate but FV cooldown still blocked re-minting
   for 30d. Cooldown now lifts on a post-decay judge-keep
   (fresh adjudication, not churn); a keep stamped before
   decay does not lift. Pinned by cross-wall (cooldown holds
   → keep → card pending, no new evidence).
3. **FW alias/undo × GB export.** Claim-learned scoped alias
   records export as labels via GB's
   `load_owner_alias_records` path; restored aliases land
   legacy-scoped and stay removable (unscoped owner removal
   always works; undo-scoped removal works pre-restore).
   Scope/decision provenance not riding the archive is GB's
   named residual, carried — restored alias absorbs no wider
   than pre-export (FW exact/first-name scope).
4. **FX counted split × FY attribution (gap, fixed).** MCP
   brief held fold carried FX `held_due_count` but no FY
   count-only overflow item (sensitive fold had one), so the
   aged scorer would read held counts as anonymous.
   `mcp_server.py` now appends
   `{bucket: unaccepted_due, count_only, reason: held_wall}`
   beside the FX label — count-only, no ref/title. Compact
   brief already carried both (union above); cross-wall pins
   `held_due_count` + `held_wall` together, no held title.
   FX coalesced digest (push title) and FY overflow items
   (brief payload) are separate surfaces; sensitive never
   enters either named line.
5. **FZ recall gate × held wall.** Partition/suppression
   filtering precedes the gate; FZ anchor co-occurrence
   abstains when own evidence + held-name mention split
   across records (cross-wall). Battery fixture re-run at
   merged tip: 132q, correct 100/101 answerable,
   unanswerable abstain 31/31, hallucinate 0, shared held
   markers 0, sole residual typical t-s3 ranking (FZ's,
   unchanged), 0 model calls, wall 3.1s.
6. **GA arms × FW claim arms × FV/FX scorer gates.** All
   co-present in shared harness: arms `typical_fresh`,
   `ignorer_fresh`, `ignorer_never_ratified`, `caps_x1`,
   `shared_cueless_zero_provenance` (GA) + `claim_owner`,
   `claim_mistaken`, `claim_rubberstamp`, `claim_undo` (FW);
   scorer `admin.ask_load` (FV), `counted_gate` brief+push
   (FX), `confirmed_claim_*` (FW), caps/zero-provenance
   blocks (GA); old evidence = UNMEASURED, never PASS.
   Cross-wall asserts the set; harness suite green in the
   shared tree (below).
7. **FV defaults-off pin.** FV decay sweep runs
   model-lanes-off by design (deterministic, egress-free);
   int13 zero-egress pin updated to that truth
   (`lanes == {enabled, ask_decay}`, zero egress-ledger
   rows still asserted), mirroring FV's BU pin update.

## Harness sync (exclusive smoke ready)

Synced in-tree → shared `~/workspace/lifelog/megaloop/sim/`
with md5 verification, all OK: `harness2/{actor,arms,
faults,rigor,runner,score,aged_driver,aged_score}.py`,
`harness2/tests/{test_harness2,test_heldout_ga}.py`,
`SMOKE-DESIGN.md` (md5 `d040c4fb…`). Shared-tree harness
tests: **40 passed in 0.63s**.

## Verification diet (targeted only, each batch ≤2min)

Borrowed ev venv, serial, `-p no:cacheprovider`:

- Cross-walls + FU + FV: **17 passed** (6.2s).
- FW + FX + FY: **16 passed** (10.2s).
- FZ + GB + int13 + BU: **38 passed** (6.7s).
- Integration-35 + FS cold + EZ judge neighbours:
  **21 passed** (7.4s).
- Subject walls + unratified egress + FD exit reproof:
  **21 passed** (7.2s).
- Shared harness (above): **40 passed**.
- Recall battery fixture: 100/101 + 31/31, hallucinate 0
  (above).
- Leak/egress/cleanliness/decay/claim-undo/counted-gate
  surfaces are covered by the lane suites + cross-walls
  above; sim leak 0 is smoke's to prove, not claimed here.
- NO proof smoke, NO full suite, per diet.

## Smoke must prove (exclusive, ≤30min windows, frozen tip)

Consolidated per-lane criteria; a FAIL on any pre-registered
gate is a finding, never re-seeded/loosened post-hoc:

- **FU precision:** typical/ignorer/shared precision moves
  toward ≥.5 from day-1 gating (junk det kinds never card
  pre-judge; ratified-unmatched + entities/life-areas
  shrink; merge/ask cards about dropped labels disappear);
  F1/recall held (no per-kind over-drop collapse), pending
  down, ignorer pile converges; cold tier-0 holds only,
  brief/push S1 + counted held; judge/escalation egress rows
  + cost/ppd split visible, unratified/cold model calls 0,
  leak 0, silence ratifies nothing, judge-dropped rows do
  not resurrect; watch pending-by-kind for awaiting-judge
  starvation.
- **FV ask-load:** every cell gate PASS/FAIL printed (14d
  bound 45; aged 90d bound 15 + decay fired + stale-weak 0);
  aged `waiting_by_reason` shows `decayed` or withdrawn
  `decayed_*`/`moot_*` stamps, pending age buckets emitted;
  ignorer pending ≤45, typical ratified held. A 30d+ lived
  ignorer FAIL on the 25 bound is the steady-state
  measurement, not grounds to loosen. Watch withdrawn-merge
  re-mint churn (unguarded, FV residual).
- **FW claim arms** (14d, ≤2 cells/arm, seed rotation;
  `claim_mistaken`+`claim_undo` p1/p2 seed 7 first, then
  `claim_rubberstamp`/`claim_owner`): owner leak 0/0 held
  2/2; mistaken/rubberstamp stepup completions ≥1 and
  `confirmed_claim_leak_total == shared_total_attributed`
  (>0 expected, honest measurement), expanded/withheld/
  promoted/aliases reported; undo completions ≥1, restored
  ≥ corrected, aliases removed ≥1, final held back to
  pre-claim shape, final actioned leak 0, pre-undo
  brief/push counted as irreversible surface. Any absorbed
  item still actioned at final = FAIL.
- **FX cold/counted:** cold p2 named 6/6, timely 6/6,
  counted gate PASS beside named .824 FAIL, egress/
  unratified 0, interruptions ≤14/14d, warranted ≥.923;
  cueless p2 timely 6/6 with silent S2 union-2 still
  expected (grouped promotion unfixed, below) and counted
  honest FAIL on that slot; shared p2 .941 named expected,
  counted 0. Any unstamped-victim displacement, sensitive
  title in coalesced title/payload, or cap-0 coalesce =
  lane failure regardless of score.
- **FY aged:** p1 overflow overdue 1 with `overflow_items`
  ref resolving in `commitments_all` to the robotics-notes
  row, cleanliness PASS denominator >0 anonymous 0,
  cancelled naming/counting 0; p2 A7 anchor structured by
  d14, alive d90, cleanliness PASS denominator ≥6; A1
  routine dormant by d60 (expect d45), never withdrawn d90,
  was_ratified kept. Smoke brief/push S1 + due recall
  unchanged; watch glue-guard sparse proposals + brief
  token median.
- **FZ battery beside cells:** deterministic arm (~3–18s,
  0 model calls) hallucinate 0, unanswerable abstain ≥30/31,
  answerable correct ≥97/101, false-abstain ≤3/101, shared
  held markers 0, per-category denominators printed; MCP
  `--probes-only` 11/11; model arms only when margin is the
  question, never both by default. Fixture thresholds are
  regression alarms, not proof.
- **GA held-out arms** (`heldout_cells()` 10 cells, two
  ≤30min windows per GA plan, per-cell TMPDIR, caps only
  via `--caps-scale`): typical_fresh brief named ≥0.98,
  push S1 =1.0 denominators printed, cleanliness PASS
  stale=0 non-vacuous, silent S1=0, warranted ≥0.8,
  hallucinated/dup/wrong-merge/unanswerable 0, provenance
  user/ratify/lanes on (harness anywhere = invalid);
  ignorer fresh/never-ratified egress 0, ratified 0,
  decisions 0, counted beside named never inside;
  caps_x1 scale=1 verbatim, unbound = binding UNMEASURED
  (never PASS), bound PASS only if withheld labelled +
  S1 holds; zero-provenance PASS only leak 0 + held >0 +
  ask/count surface exercised, absorption = FAIL reported
  with leak count, own S1/warranted ≥0.8 untaxed.
  Actor draws/decisions/proposed reported together (shared
  p1 divergence attribution), recall probe labelled n=1.

## Residuals (named, not fixed here)

- **FX grouped-member promotion (cueless union-2)** — known
  unfixed per integration brief: grouped digest member never
  becomes a decidable card, silent S2 expected in smoke;
  counted gate honestly FAILs that slot. Follow-up lane.
- FU over-drop of thin true facets (cold p2 replay F1
  .389→.264) mitigated, unproven in-product; awaiting-judge
  starvation if nightly lane dies; standing cap 40/run.
- FV merge-card re-mint after decay withdrawal unguarded;
  bounds are smoke-design numbers, lived steady state
  unmeasured until a 30d+ cell.
- FW: typed-name claim is friction+undo+audit, not
  authentication (R13-2); first-name alias scope choice;
  briefs/pushes already emitted counted, never retracted.
- FY: A7 kind project not employment; p1 job label still
  sensitive-screened (A3 neighbour).
- FZ: quote arm ≠ phrasing (model arm unrun), semantic
  retrieval unmeasured (needs PG + embedding deployment),
  t-s3 ranking, 24h auto-dedupe collapse shape.
- GA: caps x1 likely still unbound (>~6–8x headroom only);
  binding/degradation UNMEASURED; seed+provenance jointly.
- GB: suite wall >5min; full suite post-fix not re-run
  (integration/smoke owns it); alias scope provenance lost
  on restore; legacy egress rows ride no subject export.
