# INTEGRATION-39 — PR1 + GG (precision pivot cycle 1 + brief)

Local/synthetic only, nothing pushed, privacy never weakens,
no scorer narrowing, no smoke (exclusive after freeze; SS
smoke-speed lane still running separately). Base `48975b3`
(integration-38) verified; lane tips verified exact on base:
PR1 `66b8c66`, GG `c3bafb0`. Merged `--no-ff`: PR1 as
`72305cf`, GG as `5506842`; reconciliation + cross-walls
`93b3a24`; this report commit is the tip, frozen
`candidate/2026-12-27-<tip>`. Gate **0/20 honest** — no
smoke, no panel, no full suite (targeted only, diet; batches
kept light beside SS lane, timings labelled below).

Board: INTEGRATION-39 merges PR1 canonical
one-proposal-per-facet (pack .694/.868, seed+canon .724/.897
vs c38 .281/.524; replay .375/.546) + GG brief
admission/grouped promotion/cold timely (due-today/tomorrow
cap-exempt both brief paths, grouped member front card,
digest title ≤3, coalesce rides tomorrow host; cold .824
sensitive count-only unnamed); PR1xGG twin-promotion guard
fixed; gate 0/20, exclusive smoke next, SS hang fix +
life-area echo product call pending.

## Conflicts / reconciliations

Textual: none (disjoint files). Semantic, one real gap fixed
in `93b3a24` with cross-walls
(`server/tests/test_integration39_megaloop.py`, 4 tests):

1. **PR1×GG twin promotion (real gap, test failed pre-fix).**
   Digest batching in `plan_asks` runs before the dedupe
   lanes, so a same-identity twin inside a digest group was
   promoted by GG into a second front card — resurrecting the
   duplicate surface PR1 folds at proposal time. Promotion
   now skips a member near-duplicate of the representative or
   of an already-promoted member (stays grouped, one front
   card per identity); distinct due-soon members still
   promote, accounting exact.
2. **PR1×GG brief admission compose.** Canonical fold shrinks
   proposal surfaces (project + routine twin → one) while
   due-today/tomorrow brief (13/13) and provisional (7/7)
   naming is cap-exempt, ancient excluded — neither drop
   compounds the other.
3. **Held-pile/sensitive × re-derivation.** Attribution-weak
   (held pile) and sensitive (`politics_union`) evidence
   never enter the packet the canonical prompt re-derives
   from; own evidence does. Cold egress wall untouched.
4. **Silence never ratifies.** Dismissed correction binds
   nothing in `canonicalize_structures`, rejected never
   returns, accepted label/kind sticks; GG promotion is
   presentation only and ratifies nothing.

Cross-walls re-run green beside: held-pile facet wall + GP
visibility, GE gift-card breaker, GM resting (int38 file),
FX/FS cold downstream. Push budget untouched (coalesce adds
no interruption; promotion is Inbox ordering). Life-area
echo **not folded** — product call pending, per order.

Wiring honesty: product path = prompt `pr1-nightly-v8`
(cap 18, ledger semantics) + `validate_proposals`
cross-kind identity fold + ask-generation identity dedupe.
`canonicalize_structures` itself runs only in
`pr1_measure.py` (pack arm), not yet in the nightly product
path; standing deterministic pile still exists beside model
cards (PR1 cycle-2 residual). Pack numbers are one-shot
hindsight, replay is end-state counterfactual — neither is
in-product proof.

## Targeted tests (borrowed experiment venv, serial, light)

Timings include SS-lane load; each batch ≤2min by design.

- int39 cross-walls + PR1 + GG: **17 passed** (pytest 9.79s,
  wall 18.3s). Pre-fix int39: 1 failed / 3 passed (twin
  promotion), 10.36s.
- int38 + GE + GM: **42 passed** (12.99s, wall 20.8s).
- FX + FS cold neighbours: **14 passed** (7.69s, wall 13.0s).
- NO full suite, NO smoke, per diet + exclusive-window rule.

## Harness sync

PR1 touched `megaloop/sim/` only with two new measure
scripts (no `harness2/` changes; GG touched no harness).
Synced in-tree → shared `~/workspace/lifelog/megaloop/sim/`
(new files, nothing overwritten), md5 verified identical:

```
df1d4676b7f42fd588ad99cf3dc3d046  pr1_c38_replay.py
d7fd4f8a7812791d3c5466fd16bf3737  pr1_measure.py
```

## Residuals

- **SS hang fix pending separately** — day-0 hang arms
  (claim/hostile/caps/rubber) UNMEASURED; claim segment
  waits for SS. GM resting/reclaim still unmeasured in-sim.
- **Life-area echo product call** — folding it replays
  .375→.415 prec at −.013 F1; lens deletion is Jaxon's call,
  not taken here.
- **Steady ask-load** — c38 steady pending 31–47 vs bound
  25, decay never fired 30d; PR1 ask dedupe may help,
  unproven until smoke. Ignorer pile likewise.
- PR1: det twins beside canonical model proposal not yet
  withdrawn (cycle 2); p1 decoy in raw-no-seed arm (keep
  seed + canonical validation); gift-card/hostile/claim
  cells UNMEASURED this cycle.
- GG: cold named .824 by-design sensitive count-only
  (counted PASS is the honest metric, panel call);
  coalesce consequential-only; `plan_pushes` coalesce
  still today-only UNMEASURED; digest title caps at 3.
- iOS/APNs/real-device/lived-use UNPROVEN, not gate
  blockers. CLOSENESS not updated — pending smoke.

## Exclusive smoke must prove (frozen tip)

- **PR1 in-product:** precision/F1 move off c38
  (.281/.524, 1/20 ≥.5) toward replay/pack class with
  denominator healthy (not collapse, not junk-inflated);
  ratified count held/up; ask pile shrinks (one ask per
  identity, no twin cards); project F1 p2 > 0 direction;
  wrong merges 0, decoy 0.
- **GG:** brief named 1.0 typical, cold counted PASS with
  sensitive count-only unnamed; **brief/cold timely 6/6**
  (overtime-2 shape names due-1 via tomorrow host, no new
  interruption); grouped due-soon member front decidable +
  counted; digest title names ≤3 members.
- **Walls:** held-pile leak 0 incl ratified structures,
  gift-card announce/commit/notify 0/0/0 discriminating,
  cold/never-ratified egress 0, push warranted/budget
  strict, silence ratifies nothing.
- **Pile:** ignorer pending/ask_load vs c38 (37/20, PASS
  14d) and steady ask_load FAIL x4 — decay firing or
  honest FAIL, never loosened post-hoc.
- Claim/hostile/caps cells only after SS hang fix lands;
  until then labelled UNMEASURED, not PASS. FAIL = finding.
