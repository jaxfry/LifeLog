# INTEGRATION-21 — DD attribution-first / hedge window (smoke c20 fix)

Local only, nothing pushed, synthetic only. Worktree `mega-impl-a`,
branch `experiment/megaloop-2026-12-26`, base `e0fe96f`
(integration-20, backend 1876/web 115). DD `ad7e770` merged `--no-ff`
(merge `7c4259a`; DD was based directly on `e0fe96f`, no textual
conflicts, no web/iOS files). Cross-wall pins `814a531`; code tip
`814a531` plus this report commit. Inputs: impl/DD.md (carried in
the lane commit), sim/RESULTS-smoke-c20.md (brief due 0.643/0.909
FAIL, named-only unchanged, push S1 1.0 but p1 precision 0.727 from
3 standalone held-due pushes, attribution day 8/9 — displacement
never fired, caps spent by decided asks + digests, structure
ratified 0). No sim, no reviewers (per task) — manager
freezes/re-smokes.

## What DD brings

Reserve-first cannot reclaim a spent slot, so DD takes the bounded
exemption branch: (1) attribution-first, cold only — exempt from
cold caps, max 1 outstanding attribution card (second pile defers
`attribution_outstanding_cap`, invisible), charge recorded/counted
exactly and stamped `attribution` + `attribution_cold_exempt` only
when normal caps would have denied it (ledger snapshot + card
payload `ask_ledger`); net visible bounded at cold cap + 1
outstanding, `ask_load_summary` cards/member_rows show the true
number; forming/steady have no exemption (steady ≤4/30d exact, DC
displacement still applies there); structure asks wait while an
attribution card is pending, deferred or visible, resuming after
decision or the bounded 10-day expiry from first deferral /
`attribution_since` first-ask stamp (preserved across ensure
retries; stale pile decided elsewhere never reserves). (2) Hedge
window recent-overdue (≤7d) through due-tomorrow in deadline-local
time (`commitment_local_due_date`, never the UTC date of `due_at`);
still-held rows keep counting after pile rejection (count-only,
"still held" wording when no counted row is undecided); sensitive,
conditional (modality/flags/blockers), negated, cancellation,
unresolved-date, suppressed, and weak-*interpretation* rows
excluded; weak gate reads interpretation confidence only (column
confidence is weak-by-design attribution confidence). (3) Held push
append-only: held-due alone never creates a push or spends
proactive cap (`held_due_no_digest`, signal still reported for the
brief); it appends count-only to a named digest (today's pending
digest title/body/items/fire-time preserved, or a digest created
for named entries in the same sweep); caps, attention-off wall,
quiet/night clamp unchanged; held titles never appear.

## Semantic conflicts found and fixed

One stale pin, no code defect: integration-18's
`test_bw_cold_cap_defers_second_pile_largest_first` expected the
second pile to defer `structure_daily_cap`; under DD it defers
`attribution_outstanding_cap` (max-1-outstanding is now the binding
wall, largest-first/invisible/ledger-1 intent preserved). Updated
in `814a531` (DD had updated int19/20/DC/DB/CZ2 pins but not
int18; caught by the targeted run, 168 passed + this 1 failure
pre-fix).

## Cross-walls pinned (all passing, `814a531`)

New `server/tests/test_integration21_megaloop.py` (7 tests):

- **Caps honesty, cap+1 stamped.** Inside cold caps: attribution
  charge stamped, `attribution_cold_exempt` absent from ledger and
  payload (no exemption claimed when none was needed). Cap spent
  by decided+digests: pile surfaces exempt, cards/member_rows
  4 = cap 3 + 1, stamp in ledger + payload; after decision a
  second pile surfaces exempt again — both exempt charges stamped
  and counted (cards/member_rows 5), exactly one outstanding at a
  time, and the exempt charges consume real cap room (later
  commitment ask denied).
- **Steady exact.** Steady all-30 spent (pending structure + 3
  decided commitments, cards 4): attribution displaces the pending
  structure ask, net cards stay 4, member_rows 5, displaced row
  `deferred`, attribution stamped with `budget_phase=steady` and
  no cold-exempt stamp leaking into steady.
- **Held no leak.** Post-reject still-held row counts (weak column
  confidence 0.4, strong interpretation 0.9; exact signal
  `{count 1, window tomorrow, "1 held item due tomorrow -- still
  held"}`); weak-interpretation, cancellation, unresolved-date,
  negated-flag, conditional-blocker, and sensitive rows all
  uncounted; areas-scoped grant (full + wake brief) gets no
  `held_due`, no "held item" text, no held titles. Append walls:
  attention-off re-sweep does not mutate the pending digest;
  delivered digest is never resurrected by held-due alone
  (`held_due_no_digest`, still exactly one digest, body intact);
  no held title in digest title/body/payload.
- **Structure resume.** Visible pending card reserves structure
  at day 8 (`attribution_reserve`), ensure retry at day 5 does not
  refresh `attribution_since`, structure resumes day 11 with the
  card still undecided; a visible card whose pile was decided on
  another door (explicit owner correction) never reserves.

## Verification (borrowed `experiment` venv; uv absent in VM)

- Targeted DD+DC+DB+DA+BW+AT+CM+CV+CZ2+AR+BY+AD +
  amendments/brief_quality/brief_completeness/escalation_guard/
  inbox_trust/wake_brief + integration17/18/19/20/21:
  **169 passed** (168 + int18 pin updated to DD semantics, re-run
  green with int21's 7).
- Full backend: **1887 passed, 29 skipped, 18 xfailed,
  2 warnings** — green, exact (1876 + DD 4 + cross-wall 7).
  Run split after a single-process run was SIGTERM-killed at
  ~677s with no output: halves 959/9/0 + 927/20/18xfail +
  `tests/integration/test_full_pipeline.py` 1 passed
  (1934 collected = 1887+29+18).
- Web: untouched (zero web/iOS files in DD + cross-wall diffs),
  not re-run; last web count stands at 21 files / 115 passed
  (integration-17).
- Ruff on touched Python files: clean.
- No exit drill / proving / PG chain re-run: no migration, no
  export/forget surface in the diff; integration-17 results stand
  (exit ok, proving 18/18, PG head 061).

## Residuals

- **No sim re-run** (per task/D6): brief-due recovery depends on
  the actor deciding the now day-0/1 attribution card and/or
  overflow credit counting the widened hedge; push precision
  depends on held counts only riding named digests; c20 brief
  0.643/0.909 and p1 precision 0.727 must not be quoted as
  recovered until a re-smoke on the frozen candidate. Watch
  ask-load (exempt cards in cards/member_rows vs cold cap — panel
  judges whether max-1-outstanding is bound enough), structure
  ratification after early decision, and attribution timing.
- Cold ask load can read cap+1 outstanding and, across sequential
  decided piles, more than 3 cards/7d total (pinned above at 5) —
  each is a decided unblocking question, charged and stamped,
  never hidden.
- Forming-phase piles can still wait on caps (displacement +
  reserve + hedge cover); exemption is cold-only by design.
- Post-reject hedge counts work the owner said is not theirs,
  count-only, until it decays (≤7d overdue) — manager-chosen
  protection against a wrong reject; wording no longer re-asks.
- Integration-20 residuals stand (Swift/APNs uncompiled, CM timer
  liveness sim-owed, CQ live poller, CX bootstrap trust, CP
  18 BS xfails, cheap/live model unmeasured). Gate still 0/20;
  no sim or reviewer run here.
