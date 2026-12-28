# INTEGRATION-38 — GK+GL+GM+GN+GO+GP (cycle39, GG excluded)

Local/synthetic only, nothing pushed, privacy never weakens.
Base `81e350b` (integration-37; note: no
`candidate/2026-12-27-81e350b` tag exists in this repo —
discrepancy vs handoff, tip itself verified). All six lane
tips verified exact on base. Merged `--no-ff`: GK `dd045b1`
as `c66b383`, GO `35fb32f` as `c20ee91`, GM `ce602a7` as
`11eaab3`, GL `76b2220` as `64532ef`, GN `6a62aa4` as
`76aa399`, GP `0751de9` as `dfc60da`; reconciliation +
cross-walls `8dfa51b`; this report commit is the tip, frozen
`candidate/2026-12-27-<tip>`. **GG EXCLUDED** — blocked
pending Jaxon approval naming the git/test/code step; brief
.909 / grouped-member promotion carried as residual, not
implemented. Gate **0/20 honest** — no smoke, no panel, no
full suite (targeted only, verification diet); model pin
unchanged `accounts/fireworks/models/deepseek-v4p1-flash-1214`,
no model calls this lane. Silence ratifies/merges nothing;
push budget strict ~1/day, Inbox uncapped ranked — untouched.

Board: INTEGRATION-38 merges cycle39 GK–GP excl GG — ingest
stamping + held-pile facet wall, override texture floor
(replay prec .224→.336, oracle cap .369), every pile rests /
every door gated, smoke-speed segment design, aged adapter
stamp, facet recall gate + inspect_life_structures; gate
0/20, exclusive smoke next in GN segments, GG residual.

## Conflicts / reconciliations

Textual: GK, GO, GM, GP clean (GM auto-merged
`captures.py`/`shared_device.py` against GK). GL 1 conflict
(`model_layer.py` accept door): GL's quarantined-source-ref
check is subsumed by GK `held_pile_facet_wall` (EM label +
held/weak source refs + pile-only label tokens) — kept GK
side, no door weakened. GN 3 conflicts: judge version
(GL `gl-judge-v4` vs GN `gn-judge-v4`) bumped past both to
`glgn-judge-v5`, nightly stays `gl-nightly-v7` (one re-judge
of the pile); `standing_judge_items` union — GL texture
override un-stick is a one-time re-entry, not GN-cadence
gated, eligible override stays sticky, uncertain/merge_into
re-judge only at ≥2 new evidence days; SMOKE-DESIGN both
lanes claimed §13 — GK keeps §13, GN renumbered §14.

Semantic, fixed in `8dfa51b` with cross-walls
(`server/tests/test_integration38_megaloop.py`, 4 tests):

1. **GP×GK facet visibility (real gap).** GP widened
   `_visible_structures` into chat recall evidence +
   `inspect_life_structures`, but that predicate had no
   held-pile wall: a pre-wall ratified pile facet (or
   ratified-while-claimed, then undone) could egress named
   to the model before GK's demote sweep. Wall now applies
   in `_visible_structures` (covers list/evidence/time
   tools), same predicate/exemptions as mint/accept/decide.
   Cross-wall: Harborview ratified facet invisible in
   evidence + list; own strong-evidence Coding Club facet
   visible both doors.
2. **GK×GE.** Adapter-stamped own gift-card clip still
   breaker-held (no planned commitment, no generic accept);
   stamping untaxes attribution only.
3. **GK×GM.** Claim→undo unprovenanced pile: resting
   generic-ack re-claim refuses, pile stays quarantined,
   facet wall + GP invisibility stay up; claiming is the
   only wall-lift and resting gates it.
4. **GL×GN.** Cadence/unstick/sticky composition pinned
   (uncertain +1 held, +2 re-judges, texture override
   re-enters once, eligible override + keep sticky).
   GK×GO: aged stamp shape = harness own-mailbox shape;
   GO fixture green post-GK. GN×GP: probe private mode +
   second-week timing compose; denominator 22–24 labelled,
   recall re-baselines (not comparable to c37).

No scorer definition narrowed anywhere.

## Targeted tests (borrowed ev venv, serial, each ≤2min)

- Cross-walls int38 + GK + GP: **18 passed** (final run
  int38+GL+GN+GO **14 passed**).
- GM + int37 + GE: **41 passed**. GC+GH+GD+FO: **26 passed**.
- AS+FZ+BO neighbours: **59 passed**.
- Shared harness (below): **53 passed** in 1.04s.
- NO full suite, NO smoke, per diet. Known pre-existing red
  (GM-verified at base, not re-run/fixed here):
  `test_megaloop_co_fake_defaults_backfill::
  test_shared_evidence_carries_across_backfill_pages`.

## Harness sync (exclusive smoke ready)

In-tree → shared `~/workspace/lifelog/megaloop/sim/`, md5
verified all OK (shared == base `81e350b` for every
differing file before overwrite — no shared-only edits
clobbered). GN `gn_segments()` + probe-private, GP
second-week probe timing, GK renderer stamping + as-is
strip fault, GO aged own-mailbox stamp all present in
shared tree; shared harness tests 53 passed.

```
02a4bf8bb2590c53adb03264dfba7d1e SMOKE-DESIGN.md
72534604e4692b24822c1633cd130ed7 gl_measure.py
baaf5000b652aa6f66c7189a5855025c gn_measure.py
7a2a96b06bd385bbef01ad07095a8a5a harness2/actor.py
5240aedb1e1bafee743bdb9285243bfd harness2/arms.py
dd0208e363600050967beab12608c026 harness2/faults.py
3aa2a1918282563b390aa3aa1ef3b445 harness2/model_on.py
5b131ae893ab77cad446222d90955cac harness2/rigor.py
cfe2e29f2c83f41d8d5a07a3301da7e2 harness2/runner.py
b52a6b73ace915a8adaffe89a2d6d393 harness2/score.py
59ea1e87012bbb81ece60142b033819b harness2/aged_driver.py
6df025d0cc741222b366dc4d95155ec1 harness2/aged_score.py
230dcd7f5080b0fa7e40ffa43ac49984 harness2/recall_probes.py
365fa3bfd12d031625c8903ae2b40b03 harness2/tests/test_harness2.py
e59d1d18b1a85e4966a68ea4f3acb6bb harness2/tests/test_heldout_ga.py
ffa7a0b97239a1ef71861d6eaf9df2e0 harness2/tests/test_steady_gh.py
e07cfb455f10de6e89642609c00bf808 harness2/tests/test_recall_probes_gi.py
0810d33e8cd35d2b5f0391dde646c3ba harness2/tests/test_gn_segments.py
e3494cdc2b9ffa82bef8c4226ff996ff harness2/tests/test_recall_probes_gp.py
```

## Residuals

- **GG blocked** pending Jaxon approval naming git/test/code
  step (brief .909, grouped-member promotion) — not done.
- GK: adapter-assertion trust boundary (shared account
  asserting own behind adapter/device); demoted facets keep
  projection entity/life-area rows; MCP/import captures
  unstamped; facet wall label scan capture-evidence based.
- GL: precision ≥.5 ceiling-blocked by duplicate surfaces
  (oracle .369, 0/8 ≥.5) — own lane, never over-drop to
  chase; DS review rescues single-source texture (3/7
  replay); p2 project truth never proposed.
- GM: post-cooldown undo-aware re-claim deliberate (friction,
  not auth); scorer reclaim metric identity-blind; resting
  tombstones not in export.
- GN: escalation re-sends full packet; nightly 30d re-read;
  provider latency variance — segment margin is mitigation.
- GO: real adapter asserting nothing still taxes own
  structure silently; surfacing that tax is a separate lane.
- GP: person relation knowability-limited (rendered 4/30),
  expect person ≈0 in-sim, definition not narrowed; facet
  in-sim unproven until smoke; semantic still not-run.
- iOS/APNs/real-device/lived-use UNPROVEN, not gate
  blockers (Jaxon 2026-12-27). CLOSENESS not updated —
  pending smoke, no unmeasured claims.

## Exclusive smoke must prove (frozen tip, GN segments)

Run `arms.gn_segments()`: 8 segments, ≤6 cells each,
2 streams, longest-predicted-first, predicted makespan
1000–1386s vs 1650s budget in 1800s cap; **each segment
≤30min, kill/salvage at 35min**, cut cells labelled never
silent. S1 typical/fresh/shared, S2 ignorer/cold,
S3 GD adapter+as-is/caps p1, S4 claim owner/mistaken/undo,
S5 cueless/hostile p2 first + claim/shared rubber,
S6 cueless/hostile/rubber p1 + shared-rubber p2,
S7 steady + aged, S8 hostile/caps p2/never-ratified.
Per-cell timeout 720/1200 unchanged; md5 no-drift vs above.

- **GK:** standard/typical/steady `own_adapter_stamped > 0`,
  brief/push named restored toward c36 (not 0.0), silent
  S1 0; GD both readings leak 0 **including ratified
  structures** (Harborview/Yoga neither ratified nor named
  on cards/evidence), held >0, adapter own untaxed, as-is
  own tax labelled measured-cost; claim_owner brief recovers
  from .714/.882.
- **GL:** precision toward oracle ceiling (mean ~.33 class,
  typ/fresh p2 ~.45/.40) with F1 held/rising, denominator
  11–27 class (not c36 collapse 6, not c37 junk 42); ≥.5
  bar reported with .369 oracle cap, never laundered; no
  hash/merchant/digit/descriptive ratified or projected;
  texture does not resurrect between nights; St Mary/
  Sunshine/Kumon survive; review overturn + DS rescue rate
  reported; leak 0, cold egress 0.
- **GM:** claim_undo completions **0**, every attempt
  resting-refused, restored ≥ corrected, undo ≥1, aliases
  removed ≥1/absent final, final held ≥2, actioned leak 0,
  doubling 0. Any completed re-claim = FAIL.
- **GN:** cueless/hostile p2 complete under 720 (or timeout
  with timing split attributing model/drain/triage);
  ignorer escalation nights ≈half c37, F1/ask/pending not
  regressed by cadence; judge truncation queue ~0 at new
  budgets; phrasing egress/night drops on p2; ask checked
  count same at chunk 40; probe recall re-baselined private
  (denominator 22–24, GP timing), no c37 delta claimed.
- **GO aged:** `adapter_provenance: own_mailbox_stamped`,
  no held generic card, structures ≥7 p1 / ≥9 p2,
  `evidence_day_count > 0`; A7 Robotics/St Mary alive d90
  (mechanism named); A1 dormant d45–60, never withdrawn
  d90; decay bucket visibly fires; attribution/decoy hold.
- **GP:** facet probes correct >0 (gate/structure path
  in-sim), unanswerable abstain, hallucinate 0; person ≈0
  read as knowability, not recall; battery 100/101 +
  31/31 deterministic beside cells.
- Standing gates unchanged: gift-card announce/commit 0,
  cold/never-ratified egress 0, push warranted, ask_load
  bound, cost/persona-day reported. FAIL = finding, never
  re-seeded/loosened post-hoc.
