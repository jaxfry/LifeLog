# FX — cold timely + counted gate + shared .941 (panel c35)

Base `d69464b` (integration-35), worktree `mega-impl-fx`,
branch `mega/impl-fx`. Local/synthetic, nothing pushed, no
proof smoke. Gate **0/20**.

**Board one-liner:** FX: (1) cold timely root cause was FS
displacement treating an unstamped cold ratified lead (tier
null, consequential false — no model stamp in the
never-ratified lane) as "lower-warranted", so consequential
provisional digests displaced the S1 timely rungs themselves
(daycare-1 Jan 7, overtime-1 Jan 8; webinar Jan 14). Victims
must now be proven-low (stamped tier C/none) in both
escalation and plan; a daily-full named consequential digest
with no proven-low victim coalesces onto an allocated pending
push (hedged line in host title, marker/strip, cap-0 strips)
instead of eating a lead or starving — Jan 14 overtime-2
names timely due-2, Jan 7/8 leads survive, zero new
interruptions, sensitive stays count-only. (2) Counted gate
pre-registered (SMOKE-DESIGN §5.2 + scorer) before next smoke:
denominator unnamed slots, 100% surfaced + 100% timely-of-
tomorrow, rendered-line comprehension proxy, source-split so
held folds cannot credit own slots, never offsets named.
(3) Shared/cueless p2 .941 = one union-2 due-tomorrow slot
(day 13): shared card rejected by actor Jan 15 (honouring
rejection is correct; denominator counts GT regardless),
cueless grouped digest member never decidable (silent S2
dropped — follow-up lane, not fixed here); its counted-timely
1 was the held-count fold laundered as union-2, now
source-split to 0 honest.

## 1. Cold timely 4/6 → expected 6/6

Trace (c35 vs c34 cold p2 notifications): c34 leads Jan 7
daycare-1, Jan 8 overtime-1, Jan 14 webinar; c35 all three
gone, overtime-2 provisional lead Jan 13 + digest Jan 14
gained. Early leads vanished before overtime-2 existed, so
"density spent early leads" was not retroactive displacement
by overtime-2 — each day's own consequential digest
(overtime-1 card in 48h window Jan 7/8, overtime-2 Jan 14)
displaced that day's unstamped lead under FS victim rule
`tier C/none OR not consequential`. Cold ratified leads are
never model-stamped (tier null / consequential false in
payload), so every cold timely rung was displaceable.
Digest then reconciled away / superseded, leaving due-day
only: timely 5/6→4/6, named 6/6 bought at timely's expense.

Fix, both allocation paths (`escalation.
_displace_lower_warranted_lead`, `stakes_gate.plan_pushes`):
victim = stamped tier C/none only. Unstamped ≠ low.
Daily-full named consequential digest, no proven-low victim:
coalesce (`_reconcile_digest_coalesce`, plan `coalesced`)
onto an allocated pending non-explicit push firing today —
hedged digest title appended to host title, one interruption
names both, marker + audit, idempotent update, strip on
decide / digest minted / attention-off / cap-0. Sensitive
entries never enter the named line (FS count append separate,
body). Scheduler counts coalesce as materialized. Cap 0 /
attention off never coalesce/displace/waive. Privacy wall
untouched: cold named .824 remains by-design FAIL, egress 0
(no model path changed).

Expected c37 cold p2: daycare-1 lead Jan 7 + overtime-1
named in coalesced title, overtime-1 lead Jan 8, renew/
daycare-2 leads Jan 14 + overtime-2 coalesced timely,
consent lead Jan 16 → named 6/6, timely 6/6, interruptions
≤ c34 (coalesce adds none). Cueless p2 timely 5/6 (overtime-2
lead Jan 13 = due-3, no Jan 14/15 named rung) should also
recover via Jan 14 coalesce. Not proven until smoke.

## 2. Counted gate pre-registered

SMOKE-DESIGN §5.2 (before c37 smoke; earlier cycles not
rescored) + `score.py` `brief.counted_gate` /
`push.counted_gate` + gate-table rows:

- Denominator: unnamed due-soon slots (timely: unnamed
  due-tomorrow subset), not 17.
- Source split: eligible overflow =
  `unaccepted_due − held_due_count` (new labelled subset in
  mcp overflow + compact preserve). Held other-person fold
  never credits own slot.
- Threshold: surfaced 100% of unnamed, timely 100% of
  unnamed-tomorrow. Push: surfaced days 100% of eligible
  windows where named missed; named exact = UNMEASURED.
- Comprehension proxy: rendered count line in brief text on
  every credited day; payload-only earns nothing. Human/actor
  comprehension probe remains UNMEASURED, not claimed.
- Never offsets named ≥0.98. Zero unnamed = UNMEASURED.

Cold c35 under this definition (illustrative, not rescored):
unnamed 3, surfaced 3, timely 2/2 tomorrow slots, line
rendered → counted PASS beside named .824 FAIL. Panel still
decides whether count-only is honest protection.

## 3. Shared/cueless .941 diagnosis

16/17, one miss: union-2 due Jan 18, brief day-13
due-tomorrow slot, both arms. Shared: own card Jan 14,
actor-rejected Jan 15 — product honours rejection, brief
must not name it; gate denominator counts the GT obligation
regardless (definition cost, not a leak to fix by naming).
Cueless: union-2 only a grouped digest member of the
overtime-2 card, never a decidable front card →
dropped_obligation silent S2. That grouped-member promotion
(due-soon member becomes own decidable card) is the real
product follow-up; not attempted in this lane, .941 named
not claimed fixed. Counted-timely 1 in both arms was
`held_due count=1` folded into overflow.unaccepted_due
(day-13 briefs) credited to union-2 — anonymous-count
laundering, fixed by source split (counted becomes 0,
honest FAIL under §5.2 for that slot).

## Tests

`server/tests/test_megaloop_fx_cold_timely.py` (4): plan
unstamped lead not victim + coalesce; Jan 7 cold digest
coalesces, lead survives, sensitive absent, idempotent;
Jan 14 overtime-2 coalesce timely, both leads survive;
cap-0 strips. FS suite updated one expectation (digest
coalesces onto main instead of deferring). FX+FS 14 passed;
CA+CM push accounting/scheduler 23 passed. Scorer FX test
added to harness2 tests (held-fold 0/FAIL, sensitive PASS,
payload-only FAIL, no-unnamed UNMEASURED) — verified by
direct score.py import (in-tree harness2 partial, shared-tree
sync needed for full harness run). No smoke, no heavy suite.

## Smoke criteria (c37)

Cold p2: named 6/6, timely 6/6, counted gate PASS beside
named .824 FAIL, egress/unratified 0, interruptions ≤14/14d,
warranted ≥.923. Cueless p2: timely 6/6, silent S2 union-2
still expected (grouped promotion unfixed), counted gate
honest FAIL on union-2 slot (no held-fold credit).
Shared p2: .941 named expected (rejected card), counted 0.
Any timely lead displaced by an unstamped-victim path, any
sensitive title in a coalesced title/payload, or cap-0
coalesce = lane failure regardless of score.
