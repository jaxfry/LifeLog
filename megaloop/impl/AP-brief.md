# Megaloop CYCLE10 impl AP — brief due recall to gate

Branch `mega/impl-ap`. Local/synthetic only, nothing pushed.
Source: `megaloop/sim/RESULTS-c4.md` gate table + c4 brief evidence
(`runs/c4-30d-typical/*-briefs.json` vs ground truth, scorer
`harness2/score.py`: due today/tomorrow, announced, still open;
hit = title prefix + due date, or full title, in brief text).

## Diagnosis (from c4 evidence, not the gate table alone)

Brief due recall 0.71/0.78/0.92/0.95/0.88 vs 0.98 gate, at token
medians 197–222 vs the ≤300 gate — the brief had headroom it never
spent. Admission (AD) already ranked today > tomorrow > recent
overdue, but `render_compact` trim undid it:

- The adaptive cap trigger counted only overdue+today (+calendar).
  A morning loaded with due-tomorrow lines stayed at the 900-char
  cap, and trim popped tomorrow whole: `overflow due_tomorrow`
  1–3 on 11/30 student mornings, 3 nurse, 2 freelancer.
- Trim popped `due_tomorrow` **before** `overdue_recent`, inverting
  admission rank, and a later provisional (`unaccepted_due`) line
  never yielded: c4 student day 11 named a provisional due in 2d
  while the committed due-tomorrow lab report overflowed.
- Every admission-caused miss in c4 typical is this shape:
  student 6/6, nurse 4/4, freelancer 2/2 misses were committed
  due-tomorrow lines counted in overflow, not named.
- Not admission: parent's one miss (accepted-not-committed payroll)
  and retiree's two (choir folder still in inbox/uncommitted,
  brief only 442–568 chars, no overflow). Those lanes must land
  for parent/retiree to reach 0.98; denominators are ~17–21, so
  one miss alone caps recall at ~0.94–0.95.

## Changes (`server/app/services/brief_quality.py`, compact only)

- Adaptive load counts due-tomorrow (and one provisional line,
  ~170 chars with ref) alongside overdue/today/calendar; cap
  raises 900 → up to 1200 chars (~300 tok ceiling) when load > 4.
  Briefs that already fit 900 are byte-unchanged, so the median
  only moves on mornings that were dropping due lines. C4 bound:
  growing the 11 student overflow mornings by 1–2 lines each
  (capped 300 tok) puts the median ~240–250, still under gate.
- Trim yields in admission order: later/dateless anywhere, then
  provisional lines not due within 48h (count + overflow stay —
  escalation honesty), then oldest recent-overdue, and only then
  due-tomorrow whole/counted. Due-today titles still never shorten
  at speakable budgets; overflow is always counted, never silent.

## Tests

New `server/tests/test_megaloop_ap_brief.py` (5 tests): c4 student
day-11 shape (tomorrow named, provisional count survives, ≤300
tok), tomorrow-heavy nurse shape, explicit-cap trim rank
(recent-overdue yields before tomorrow, all counted), light
morning keeps 900 cap, 12×tomorrow ceiling (≤1200 chars, named +
overflow = 12).

One existing bound updated with rationale:
`test_recall_brief_b14.py` wake fixture (3 today + 3 tomorrow —
the exact c4 failure shape) capped wake at 225 tok by overflowing
tomorrow; now asserts the 300-tok gate ceiling and ≥6 named.

Regression batches (experiment venv): AP + AD brief closure (22),
brief_quality/brief_completeness/wake_brief/finalfix_b15/
recall_brief_b14/slow_time_z/today_completeness/escalation_guard
(92 passed, 1 failure = the b14 bound above, then fixed),
recall_brief_b14 + AP + commitments/inbox_trust/context_and_inbox
(51). Ruff clean on touched files.

## Not claimed

- Sim not rerun. Predicted from c4 evidence: student/nurse/
  freelancer due recall → ~1.0 (all their misses were admission),
  parent ~0.95 and retiree ~0.88 unchanged until the
  accepted-not-committed / inbox-commit lanes land. Token median
  predicted ~205–250 per persona, under the 300 gate. Cycle-5 sim
  is the proof.
- Ignorer brief due (0.91/0.56/0.75) is ratification gating, a
  different lane; this change does not name unaccepted work as
  committed.
