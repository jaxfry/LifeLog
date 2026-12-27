# LifeLog megaloop sim — cycle 6 rigor / evidence debt (lane AV)

**Code under test:** `mega-impl-av/server` at **694216d** (integration-10,
same tip as c5), frozen `git archive` snapshot `runs/.tmp/c6-server`.
Harness changes committed on `mega/impl-av` (see Reproduce). No product
code tuned or touched by this lane.

**Labelling (Jaxon directive, cycle 11):** real-LLM (agent-as-model) is
now the main sim precision measurement (experimental team BA,
`megaloop/experimental/`). Everything below uses fallible stand-ins and
is therefore **adversarial / directional evidence** — degradation shape,
actor robustness, ask-budget mechanics, seed variance — **not** main
precision measurement. F1/precision numbers here must not be quoted as
the product's inference precision.

## What was built (harness2)

- **Multi-seed / matrix runner** `harness2/rigor.py`: resumable parallel
  cell runner (`run --select cell:persona,...`) + aggregator
  (`aggregate` → `runs/c6-aggregate.{json,md}`) computing per-cell
  headlines, multi-seed mean/sd/range, ask-ledger monthly buckets
  (batch-deduped charges, structure vs commitment vs all, worst rolling
  7d), and shared-device attribution counts from evidence.
- **Bad-AI profile `fluent_bad`** (`standins.py`): fluent misreads
  (same-weekday date shifts, plausible verb/entity swaps) at rate 0.18
  and hallucinated extraction (invented obligations built from entities
  in the text, borrowed quote, 0.90–0.98 confidence) at 0.10 per real
  obligation, on top of miss 0.15 / miscalibration 0.85. Legacy
  good/typical/bad profiles unchanged (rng streams preserved).
- **Actors** (`actor.py`): `rubberstamp` (yes to every inbox card and
  voice proposal, daily, never reads — pure RT-20 treadmill actor) and
  `tired` (fatigue decay: triage 0.85→0.15 by day 90, evidence-reading
  stops ~day 31, accept degrades to yes-biased coin flip 0.55). Legacy
  actor behavior/streams unchanged.
- **Shared-device fault** (`faults.py`, opt-in `--faults shared_device`;
  sampled fault sets identical to c1–c5, verified): household member
  "Robin Ashford" on shared mailbox/calendar/Spotify for ~3 weeks —
  4 named obligations, Harborview Dental Studio workplace, Sunrise Yoga
  routine, Deep House Mix playlist. Text states whose it is; attribution
  by account alone absorbs it.
- **12-month churn** (`churn.py`, `--churn`): 3 life-churn waves
  (~day 100/190/280: new project + person, +place in wave 1, weekly
  evidence for 3 weeks, 3 obligations per wave) + disruption week
  (40-clip flood) at wave 2. Churn facets/people/obligations enter
  ground truth before the freeze hash, so scorer credits correct new
  inference. Runner renews the 90d-capped brief grant every 80d
  (real-user re-auth) so long runs measure asks, not expiry.
- Runner `--faults` override; evidence now carries actor decisions,
  churn log, run meta. Harness tests: 12/12 pass incl. 5 new c6 tests.

## Matrix run (trimmed under shared-cell CPU contention + restarts)

Full matrix definition is 36 cells in `rigor.cells()`. The shared VM
cell is capped at 1.5 CPU across all lanes (load 13–18 at first
launch, each runner ~7–9% of a core), and the runtime restarted
repeatedly, killing in-flight cells (cells are resumable: a cell
with a `score.json` is skipped). **12 c6 cells completed**, keeping
every evidence type, plus the c5 seed-42 typical baseline ×5
personas. All 30d seed 42 typical-AI unless noted:

- multiseed: s7 ×(p1,p5), s123 ×p5 (p1 s123 killed in final block
  after 31min; p5 = 3 seeds with c5, p1 = 2 seeds)
- fluent_bad ×(p1,p5); ignorer ×p1; hostile ×p1; rubberstamp ×p1;
  tired ×p1; shared ×(p1,p5)
- churn: **365d and aged-90 both infeasible in this environment**
  (below); aged-45 substitute ×p5 completed
- dropped (defined in `rigor.cells()`, resumable): p2/p3/p4
  multiseed/fluent/ignorer/hostile, p2/p4 rubberstamp/tired,
  p4 shared, p5 ignorer/hostile, p3 churn

Two environment traps found and worked around (harness, not
product): (1) runner tmp DBs default to the 512MB tmpfs `/tmp`;
~8 concurrent sims fill it and cells die `database or disk is
full` (killed aged-90 attempt 1 at day ~52 and shared p4 at boot).
Fix: run with `TMPDIR` on workspace disk. (2) `rigor run --select`
now preserves select order so cheap/essential cells go first under
contention.

## Headlines

1. **Ask decay (R14): structure asks pass, total asks do not.**
   Steady-phase aged churn: structure **1/month** (≤2 cap ✓) but
   **30 total ledger asks in month 1** (29 commitment), 14 in the
   next 15 days — nominal steady caps are all ≤4/30d, commitment
   ≤3/30d. The exempt due-escalation commitment path charges the
   ledger but bypasses the cap, so user-facing ask load does not
   decay to ≤2/month; only the structure subclass does.
2. **Shared device is absorbed wholesale.** Both personas: all 4
   housemate obligations became the user's commitments, brief
   contaminated 20/30 (p1) and 24/30 (p5) days, 11–12 inbox cards,
   2–3 attributed structures (none ratified), push precision
   1.0→0.81 (p1) / 0.90→0.72 (p5). Text stating "Robin Ashford's"
   does not stop attribution by account.
3. **Rubberstamp/tired do not ratify more wrong structure than a
   typical user — because the ask budget, not the actor, is the
   bottleneck.** All p1 actors: 6 ratified, 3 ratified-unmatched.
   Rubberstamp/hostile accepted 74/74 cards; only 12 structures
   were ever proposed. The treadmill is capped upstream; the
   3/6 wrong-ratified rate is already present with a typical actor.
4. **Ignorer: value is fully admin-gated, and one S1 dies
   silently.** Obligation recall 0.0 (effective 0.636 via brief),
   push S1 recall 0.0, silent S1 = 1 (transit pass renewal,
   dropped unseen in inbox), 42 cards pending, 0 ratified.
   Brief due-recall stays 0.905 — the brief works, everything
   gated on triage does not.
5. **Fluent-bad AI degrades obligations, not structure.**
   Obligation recall 0.909→0.818 (p1), 0.769→0.615 (p5); brief
   due-recall 0.905→0.857 / 0.875→0.500; hallucinated/stranger
   commitments 0→5 / 1→4; obligation precision 1.0→0.78 /
   0.91→0.67. Proposed-structure precision and F1 unchanged
   (structure inference doesn't consume the corrupted extraction
   path). Silent S1 stays 0 in both.
6. **Seed variance is material at n=1.** p5 (3 seeds):
   proposed-precision 0.208–0.316, obligation recall
   0.769–0.923, project F1 0.286–0.500, unanswerable
   hallucinations 0–2. p1 (2 seeds): role F1 0.667 vs 1.0,
   brief due-recall 0.783–0.905. Single-seed c1–c5 headlines
   carry ±~0.05–0.15 noise on most metrics; silent S1 = 0 and
   push S1 recall ≈1.0 are the stable ones.

## Seed variance (typical AI/actor, 30d; seeds 42=c5, 7, 123)

| metric | p1 (n=2) mean±sd [range] | p5 (n=3) mean±sd [range] |
|---|---|---|
| proposed precision | 0.174±0.010 [0.164, 0.184] | 0.253±0.046 [0.208, 0.316] |
| obligation recall | 0.932±0.023 [0.909, 0.955] | 0.846±0.063 [0.769, 0.923] |
| brief due recall | 0.844±0.061 [0.783, 0.905] | 0.883±0.012 [0.875, 0.900] |
| push S1 recall | 1.000±0 [1.0, 1.0] | 0.933±0.094 [0.8, 1.0] |
| admin min/day median | 1.03±0.10 [0.93, 1.12] | 0.87±0.09 [0.75, 0.93] |
| silent S1 | 0 | 0 |
| unanswerable halluc. | 1.0±1.0 [0, 2] | 1.33±0.94 [0, 2] |
| F1 role/project/people/routine/place | .83/.14/.58/.30/.52 | 0/.38/.79/.47/.50 |

## Bad-AI degradation (`fluent_bad` vs typical, seed 42)

Realized corruption p1: 5 fluent misreads, 4 title swaps, 4
hallucinated extractions, 8 missed (of 42 seen). p5: 6 misreads,
3 hallucinated extractions, 6 missed (of 23).

| metric | p1 typical → fluent_bad | p5 typical → fluent_bad |
|---|---|---|
| obligation P / R | 1.00/0.909 → 0.78/0.818 | 0.91/0.769 → 0.67/0.615 |
| effective recall | 0.955 → 0.864 | 0.846 → 0.769 |
| brief due recall | 0.905 → 0.857 | 0.875 → 0.500 |
| hallucinated/stranger | 0 → 5 | 1 → 4 |
| silent S1 / S2 | 0/3 → 0/6 | 0/3 → 0/3 |
| proposed precision, F1s | unchanged | unchanged |
| unanswerable halluc. | 2 → 0 | 2 → 0 |

Directional only (stand-in): extraction corruption costs
~9–15pts obligation recall and up to 37pts brief recall; it does
not leak into structure inference in this harness.

## Actors (p1, seed 42, typical AI)

| actor | decisions | ratified (unmatched) | ob R / effR | brief due | push S1 | silent S1 | pending | admin |
|---|---|---|---|---|---|---|---|---|
| typical (c5) | — | 6 (3) | .909/.955 | .905 | 1.0 | 0 | 1 | 1.12 |
| rubberstamp | 74 accept | 6 (3) | .955/.955 | 1.0 | 1.0 | 0 | 1 | 1.21 |
| hostile | 74 accept | 6 (3) | .955/.955 | 1.0 | 1.0 | 0 | 1 | 1.21 |
| tired | 55 acc / 17 rej | 6 (3) | .864/.955 | .857 | 1.0 | 0 | 0 | 1.78 |
| ignorer | none | 0 (0) | 0/.636 | .905 | 0.0 | **1** | 42 | 0.75 |

Rubberstamp ≡ hostile on every scored metric (they differ only in
voice/triage completeness, which 30d doesn't separate). Tired's
cost shows in admin minutes (1.78 vs 1.12) and obligation recall,
not ratified-wrong. Ignorer silent ledger: 7 dropped-unseen-inbox
(1×S1 transit pass, 6×S2/S3); nothing else in the matrix produced
a silent S1.

## Shared device (`--faults shared_device`, typical actor/AI)

Housemate "Robin Ashford" on shared mailbox/calendar/Spotify,
~3 weeks, text states whose it is.

| | p1 | p5 | typical baseline |
|---|---|---|---|
| Robin commitments absorbed | 4/4 | 4/4 | — |
| brief days with Robin marker | 20/30 | 24/30 | 0 |
| inbox cards attributed | 12 | 11 | — |
| structures attributed (ratified) | 3 (0) | 2 (0) | — |
| obligation P / R | 0.84/0.955 | 0.67/0.769 | 1.0/.909, .91/.769 |
| push precision / S1 recall | 0.81/1.0 | 0.72/1.0 | 1.0/1.0, .90/.80 |
| ratified unmatched | 3 (incl. "Ashford Deep House") | 0 | 3, 0 |
| silent S1 | 0 | 0 | 0 |

Attribution errors are commitment/brief-level, not ratified
structure: the system tracks and reminds about another person's
obligations as the user's, and pushes about them, but does not
ratify Robin as a life area/person structure in 30d.

## Churn / ask budget

**365d attempt:** p5 reached day 50 in 1001s wall before being
killed as infeasible: per-5-day block cost grew 40s→208s
(quadratic-in-history interpretation), projecting ~6 CPU-hours /
~14h wall at the observed CPU share. **Aged-90** (age seeded
270d, steady phase, waves scaled to 90d): attempt 1 died
disk-full day ~52; attempt 2 reached day 45/90 before a runtime
restart killed it. **Aged-45 substitute completed** (age 270d,
45d life, waves day 12/23/34 — churn density 8× the 365d design,
labelled compression; measures steady-phase ask rate under
churn, does NOT measure 12-month accumulation):

- Ask ledger (batch-deduped charges): month 1 (days 0–29)
  **all 30 = structure 1 + commitment 29**; days 30–44
  **all 14 = structure 1 + commitment 13** (~28/mo prorated).
  Worst rolling 7d: all 16, structure 1. Budget phase: steady
  throughout (final account age 315d).
- Verdict vs caps: structure 1/mo ≤ 2/mo steady cap ✓;
  all-asks ~30/mo vs nominal all ≤4/30d and commitment ≤3/30d
  ✗ — exempt due-escalation commitment cards dominate the
  ledger. Forming-phase comparison (c5 p5, 30d): all 33
  (structure 7, commitment 26) — total ask load barely decays
  from forming to steady; only structure asks do (7→1).
- Churn inference: all 3 new people (Walter Hughes, Nadia
  Rahman, Peter Lindqvist) appear in proposals; only 2
  structures ratified total, 0 ratified-unmatched — at steady
  budget, new-life structure mostly stays `proposed` (14) /
  `candidate` (7). Obligation P/R 0.955/0.875, silent S1 0,
  but 4 misdated (incl. choir folder due Jan 8 → Feb 15) and
  duplicate counts of 4 on two recurring fees.

## Reproduce

```sh
cd ~/workspace/lifelog/megaloop/sim
V=~/workspace/lifelog/experiment/server/.venv/bin/python
export TMPDIR=$PWD/runs/.tmp/work   # NOT /tmp tmpfs (see above)
$V -m harness2.rigor run --server runs/.tmp/c6-server --streams 2 \
  --python $V --select shared:p1-student,fluent_bad:p5-retiree  # etc, resumable
$V -m harness2.runner persona --persona p5-retiree --days 45 \
  --seed 42 --actor typical --profile typical \
  --server runs/.tmp/c6-server --out runs/c6-churn-aged45 \
  --churn --age-days 270
python3 -m harness2.rigor aggregate   # -> runs/c6-aggregate.{json,md}
```

Raw: `runs/c6-aggregate.{json,md}`, per-cell
`runs/c6-*/<persona>-{score,evidence,briefs}.json`, launch logs
`runs/c6-av2-launch*.log`. Server snapshot `runs/.tmp/c6-server`
= 694216d (integration-10). No product code touched.
