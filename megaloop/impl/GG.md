# GG — brief admission/naming + grouped-member promotion + cold timely

Base `48975b3` (integration-38), worktree `mega-impl-gg`, branch
`mega/impl-gg`. Local/synthetic only, nothing pushed/deployed,
no model calls, no scorer narrowing. Gate **0/20**.

**Board one-liner:** GG: brief .909/cold timely traced to
admission caps + grouping, not naming — due-today/tomorrow lines
exempt from BRIEF_NAMED_CAP and provisional [:5] (whole-life +
subject briefs), digest-grouped due-soon member promotes to own
front decidable card, digest push title names up to 3 members,
digest coalesce rides tomorrow's allocated host when today's
pushes already fired (c38 overtime-2 Jan17→Jan15 timely shape)
and after today's digest delivered; sensitive/held stay
count-only, push budget unchanged (coalesce adds no interruption).

## Trace (end-to-end, c36–c38 evidence)

- Typical brief .909 (c36) already 1.0 in c38 (GK legit flow);
  the recurring drop shape is admission: `admit_obligations`
  cap 12 counts the 13th due-tomorrow line away before trim
  yields ambient detail, and provisional `unaccepted_shown[:5]`
  (mcp_server + subject_brief, identical code) counts the 6th
  due-soon unaccepted line away. Identical failure across
  surfaces = fix not reaching every path.
- Cold p2 .824 (14/17, c38): all 3 unnamed slots are
  "Prepare union bargaining notes" (sensitive politics_union),
  count-only in the grant brief by design; counted gate PASS
  (surfaced 3/3, timely 2/2, line rendered), egress 0. Naming
  it would weaken privacy — **not done**. Named .824 remains
  honest FAIL beside counted PASS; panel decides.
- Cold timely 5/6 (c38): overtime-2 due Jan 16, provisional
  lead Jan 13 (due-3), digest coalesce landed Jan 17 on the
  consent push. Coalesce required a pending host firing
  *today*; sweeps run after today's allocated pushes fire, so
  Jan 14/15 found no host. FX fixture passed because its hosts
  were still pending at sweep time — fix not reaching the
  real sweep timing.
- Grouped member (FX union-2): commitment-digest batching in
  `plan_asks` groups every non-named-S1 commitment card;
  a due-soon member behind the representative is never a
  front decidable card. Digest push title named only the top
  member, so grouped members were counted-not-named on push.

## Fix

1. `brief_quality.admit_obligations_attributed`: due-today/
   tomorrow named entries exempt from named cap; cap bounds
   all other groups; ancient decay unchanged. Render char
   budget still counts overflow whole (explicit cap contract).
2. `brief_quality.select_unaccepted_shown` (new, shared):
   due today/tomorrow provisionals always name; cap 5 bounds
   due-in-2/recent-overdue fill; ancient >7d never names.
   Used by mcp_server and subject_brief.
3. `ask_quality.plan_asks`: digest-grouped member due
   overdue-recent..due+3d (date-compared; due parses
   end-of-day) promotes to own front card (`promoted_due`,
   always-front, beats rank_overflow). Presentation only —
   rows/charges/walls untouched; sensitive member stands
   alone on owner Inbox, brief/push still count-only.
   Near-duplicate/same-proposal groups do not split.
4. `escalation._digest_title`: names up to 3 broadcast
   members, remainder counted. Sensitive never enters.
5. `escalation._reconcile_digest_coalesce`: when earliest
   member due after today, tomorrow's pending allocated host
   is a valid timely rung (today preferred); due-today/
   overdue never rides tomorrow. Cap-blocked path passes
   earliest_due; already-surfaced-today path now also
   coalesces fresh broadcast members (excluding those named
   in the delivered digest). Cap 0 strips, attention-off
   strips, explicit hosts skipped — unchanged.

Deterministic walls untouched: GK held-pile, GM resting,
GE breaker (gift-card 0), cold/never-ratified egress 0,
push ~1/day strict (coalesce = no new interruption),
Inbox uncapped ranked (promotion is ordering/presentation).

## Before/after (fixture/replay, no smoke)

- 13 due-tomorrow admitted: 12/13 (.923) → **13/13**.
- 7 due-soon provisionals shown: 5/7 → **7/7**; ancient excluded.
- Grouped union-2 shape: grouped behind rep, not front →
  **own front card**, far member stays grouped, accounting
  exact (15/15).
- Digest title 2 members: 1 named → **2 named**.
- Cold Jan 14 sweep, today fired, Jan 15 host pending,
  overtime-2 due Jan 16: no coalesce (c38: Jan 17) →
  **coalesced onto Jan 15 host (due-1 timely)**, no new
  notification, sensitive title absent from host title/body.
- c38 cold counted gate already PASS; unchanged by design.

Tests (borrowed experiment venv, ≤2min batches):
GG 6 + FX 4 = **10 passed**; DP/EA/EY ask **22 passed**;
DR/AP/FS **19 passed**; integration38+GK+GE+GM **47 passed**.
Ruff: 2 pre-existing mcp_server findings (I001/SIM114),
none in GG lines. No full smoke, no full suite.
Day-0-hang arms (claim/hostile/caps) UNMEASURED — smoke-speed
lane owns; GG does not touch them.

## Residuals

- Cold named .824 by-design sensitive count-only; counted
  PASS is the honest metric, panel call.
- Coalesce eligibility still consequential-only
  (`_displacement_entry`); non-consequential due-soon member
  waits for digest slot/brief.
- `plan_pushes` (stakes_gate) coalesce still today-only;
  sweep path fixed, plan path UNMEASURED for tomorrow host.
- Digest title caps at 3 named members; 4th+ counted.
- In-sim proof requires next smoke: cold timely 6/6,
  cueless grouped member decidable + counted, brief named
  1.0 typical/cold-counted PASS, egress 0, interruptions
  not up.
