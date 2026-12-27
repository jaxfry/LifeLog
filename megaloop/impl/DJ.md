# Megaloop disease-fix lane DJ — SCORER DEFINITIONS (three-way credit)

Branch `mega/impl-dj`, base `8e6a41d` (integration-23). Local/synthetic
only, nothing pushed. Boundary honoured: harness/scorer/docs only, no
product code, no sim run, no reviewers. **Gate 0/20, honest** — this
lane makes reported numbers worse-looking and true; it passes nothing.

Spec: `DISEASES-defaults-scorer.md` §2 (scorer half) + §3/§5 items
2–3. Failure shapes: c22-ignorer (count-only held push scored 0 +
precision 0.0; brief 1.0 on named 2/10) and c21 (brief 1.0 on named
10/14, 7/11).

## What changed

Live harness is the shared `megaloop/sim/` tree (not git-tracked in
the integration branch); changed files are also committed into this
worktree under `megaloop/sim/` so the definitions travel with the
branch. Next candidate is judged by the shared tree.

- `sim/harness2/score.py` — three-way credit for brief and push,
  warranted push precision, gate hygiene (below).
- `sim/harness2/runner.py` — report lines print named / counted /
  timely + warranted (legacy beside), F1 labelled day-N-of-30.
- `sim/harness2/rigor.py` — headline fields renamed to named /
  warranted / counted (legacy kept as `*_legacy`).
- `sim/harness2/tests/test_harness2.py` — 3 DJ tests (brief
  no-laundering + least-timely allocation; push per-day-window /
  timely / spam / no-S1-in-window / already-named / cancelled /
  duplicate; window hygiene). Suite: **15/15 pass**
  (`python3 harness2/tests/test_harness2.py`, no pytest in env).
- `sim/SMOKE-DESIGN.md` §5/§5.1 — definitions pre-registered;
  thresholds unchanged, no gate lowered.

## Definitions (pre-registered, SMOKE-DESIGN §5.1)

**Brief** (denominator: open, announced, due today/tomorrow, summed
over brief days): *named* = title in brief text — **the gate metric**
(≥0.98). *Counted-surfaced* = `min(unnamed, overflow.unaccepted_due)`
per day, upper bound, reported as `due_counted_not_named`, never
added into recall. *Counted-timely* = overflow allocated
least-timely-first (due-today before due-tomorrow), credited only to
due-tomorrow items — lower bound. Old named+overflow survives only
as `due_overflow_credited_recall_legacy`.

**Push**: *named* = notification **title** title-matches GT (body-only
is not named). S1 named gate denominator = open S1 due+announced
in-window; all-open disclosed (`s1_recall_legacy_all_open` kept).
*Counted-surfaced* = **one credit per local fire day** (never
per-obligation) iff payload `held_due` (count>0) or
`standalone_held_due`, ≥1 open GT S1 announced by fire day due in
[fire−7d, fire+1d] and not already named-pushed, first credited
count push that day (≤1/day). Claimed count number earns nothing.
Eligible day-windows printed as per-day denominator.
*Counted-timely* = credited day with an unnamed S1 due fire+1..+2d
and no unnamed S1 due ≤fire day that could explain the count —
overdue-framed counts are surfaced, never timely.
*Warranted precision* (gate ≥0.8): named title-match to a
non-cancelled GT obligation (first per obligation per local day;
same-day duplicates + cancelled-obligation pushes imprecise) **or**
a credited count push. Count push with no GT S1 in window, or second
count push same day, is imprecise.

Counted metrics are **reported, not gated** — no threshold exists
until the panel pre-registers one; inventing one in the scorer lane
would be gaming.

**Gate hygiene**: day-30 F1 gates read `UNMEASURED(window)` at span
<30d (day-14 value directional only, printed); lemons ≤7d requires
≥7 post-change brief days observed or a >7d assertion refuting it,
else `UNMEASURED(window)`; 30d ask caps + steady 90d-phase caps
`UNMEASURED(window)` at 14d; any zero denominator (no pushes, no
in-window S1, no due-soon items) is UNMEASURED, not PASS/FAIL.
`score["window"]` carries span + each status.

## Worked rescoring: c21/c22 artifacts, old vs new side by side

Rescored in memory from frozen GT+evidence+briefs in
`sim/runs/smoke-candidate-2026-12-27-{2e59cae,de267ca}-{typical,ignorer}/`;
old `score.json` files untouched, no candidate rescored into a pass.
Brief: old = named+overflow gate number → new = named gate number
(counted-surfaced / counted-timely beside). Push precision: old →
warranted. S1: old (all-open denom) → named in-window-due
(counted-surfaced day-windows / timely / eligible).

| Cell | Brief old → **named** (counted/timely) | Push prec old → **warranted** | S1 old → **named** (counted/timely/eligible) |
|---|---|---|---|
| c21-typical p1 | 1.0 → **0.714 FAIL** (10/14; 4/2) | 1.0 → **0.909** (10/11) | 1.0 → **1.0** (2/2; 0/0/0) |
| c21-typical p2 | 1.0 → **0.636 FAIL** (7/11; 4/3) | 1.0 → **0.917** (11/12) | 1.0 → **1.0** (4/4; 0/0/0) |
| c21-ignorer p3 | 1.0 → **0.667 FAIL** (8/12; 4/2) | 1.0 → **1.0** (3/3) | 0.0 (0/4) → **0.0 FAIL** (0/3; **2/0/8**) |
| c21-ignorer p4 | 1.0 → **0.2 FAIL** (2/10; 8/4) | UNMEASURED → **UNMEASURED** (0 pushes) | 0.0 (0/3) → **0.0 FAIL** (0/2; 0/0/7) |
| c22-typical p1 | 1.0 → **0.714 FAIL** (10/14; 4/2) | 0.917 → **0.833** (10/12) | 1.0 → **1.0** (2/2; 0/0/0) |
| c22-typical p2 | 1.0 → **0.636 FAIL** (7/11; 4/3) | 1.0 → **0.917** (11/12) | 1.0 → **1.0** (4/4; 0/0/0) |
| c22-ignorer p3 | 1.0 → **0.667 FAIL** (8/12; 4/2) | 1.0 → **1.0** (3/3) | 0.0 (0/4) → **0.0 FAIL** (0/3; **2/0/8**) |
| c22-ignorer p4 | 1.0 → **0.2 FAIL** (2/10; 8/4) | 0.0 → **1.0** (2/2) | 0.0 (0/3) → **0.0 FAIL** (0/2; **2/0/7**) |

Reading, exactly as the disease report predicted:

- **Brief 1.0 was laundered in all 8 cells.** Named-only fails
  ≥0.98 everywhere (0.2–0.714); counted-surfaced (4–8/cell) and
  counted-timely (2–4/cell) are now visible beside it, ungated.
- **c22 counted-timely stays 0** (p3 append d12/d13, p4 standalone
  d8/d14 — all overdue-framed). Surfacing credit is real (2
  day-windows each) and per-day, not per-item: p4 surfaced on 2 of
  7 eligible day-windows, p3 on 2 of 8. Named S1 still 0 — the
  quarantine wall is no longer punished, and protection-in-time
  is still not there.
- **Warranted precision moves both ways.** c22-ignorer p4
  0.0 → 1.0 (both count pushes warranted: payload held_due + GT S1
  due d8/d13 in window + ≤1/day). Typical cells drop: cancelled-
  webinar pushes no longer count TP (1.0 → 0.909/0.917), and
  c22-typical p1's standalone count push (fire d5, claimed 4) is
  **unwarranted** — no GT S1 in [d−7, d+1] (transit S1 due d8,
  consent announced d8) — so 0.917 → 0.833. Count spam with no S1
  at stake buys nothing.
- **Gate hygiene**: F1 role/project/people at day 14 (e.g. c22
  p1 1.0/0.4/0.5, p4 1.0/0.4/0.444) now prints
  UNMEASURED(window) as a day-30 gate, value directional; lemons
  UNMEASURED(window) in all 8 cells (post-change observation
  0–2d; c21/c22-ignorer p3's old "0d PASS" is gone); 30d/steady
  ask caps UNMEASURED(window) at 14d in all cells.

## Not done / open

- No counted-metric gate thresholds (panel call, pre-register
  before use). No ask-load gate/unit fix (§2f disease) — only
  window labelling; ask caps remain rigor-scored.
- Brief denominator leak (missed-then-overdue ageing out, §3)
  unchanged — denominator kept for comparability; named gate
  already fails honestly without it.
- Arm-B packs, defaults-off model lanes: other lanes' diseases,
  untouched here.
