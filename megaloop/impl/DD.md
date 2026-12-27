# DD — attribution-first + hedge window (smoke c20)

Local/synthetic only, nothing pushed. Base `mega-impl-dd` @e0fe96f
(integration-20). Inputs: `megaloop/sim/RESULTS-smoke-c20.md` +
DC/DB/BW reports. No sim re-run (D6); manager re-smokes.

c20: brief due 0.643/0.909 FAIL, push S1 1.0 but p1 precision 0.727
(3 standalone held-due pushes), attribution day 8/9 — displacement
never fired because the cold all-cap was spent by *decided* asks +
commitment digests, nothing pending to displace; structure ratified 0.

## Semantics chosen

Reserve-first cannot reclaim a spent slot (decided small pile +
2 digests = cold all-cap 3 before the big pile asks), so DD takes
the exemption branch, bounded and honestly counted:

1. **Attribution-first, cold only.** `budget_denial_reason`: an
   attribution card in the cold phase is exempt from the cold caps,
   bounded to **max 1 outstanding attribution card** (a second pile
   defers `attribution_outstanding_cap`, invisibly, until the first
   is decided). Its charge is recorded and counted exactly —
   ledger snapshot stamps `attribution` and, only when normal caps
   would have denied it, `attribution_cold_exempt` (mirrored in the
   card payload `ask_ledger`); it consumes cap room for every later
   ask. Net visible cards are bounded at cold cap + 1 outstanding,
   `ask_load_summary` cards/member_rows show the true number.
   Forming/steady have **no exemption**: attribution counts inside
   the caps there (steady ≤4/30d exact, pinned). DC displacement
   still applies in forming/steady.
   Structure asks wait while an attribution card is pending —
   deferred *or visible* (DB reserve extended) — and resume after
   decision or the bounded 10-day expiry, whichever first. Expiry
   clock is first deferral or the new `attribution_since` stamp
   (first ask, preserved across ensure retries), so a card that
   surfaces at once cannot starve structure indefinitely; a stale
   pile decided elsewhere never reserves (unchanged predicate).
2. **Hedge window.** `held_due_signal` window is recent-overdue
   (≤7d) through **due-tomorrow in deadline-local time**
   (`commitment_local_due_date`, never the UTC date of `due_at` —
   a Jan 7 23:59 Vancouver deadline read as Jan 8 and fell outside
   the window). Still-held rows **keep counting after their pile
   is rejected** (count-only, no titles; wording becomes
   "still held" when no counted row is undecided, instead of
   asking for a decision already made). Sensitive, conditional
   (modality/flags/blockers), negated, cancellation, unresolved-
   date, suppressed, and weak-*interpretation* rows are excluded
   entirely. Weak gate now reads interpretation confidence only:
   a held row's column confidence is its weak-by-design
   attribution confidence, and undecided attribution is what the
   hedge exists for.
3. **Held push append-only.** `sweep_inbox_escalations`: held-due
   alone never creates a push and never spends proactive cap
   (`suppressed_reason=held_due_no_digest`, signal still reported
   for the brief); it appends count-only to a named digest —
   today's pending digest (title/body/items/fire-time preserved,
   quiet/night clamp from creation stands) or a digest created
   for named entries in the same sweep. Caps, attention-off wall,
   and quiet/night clamp unchanged; held titles never appear.

## Tests

New `server/tests/test_megaloop_dd_attribution_first.py` (4, red
first: 3 failed in the c20 shape): decided+digests spent cap →
attribution surfaces day 0, cards 4 = cap 3 + 1 exempt,
member_rows 4, exempt stamp present, second pile defers
`attribution_outstanding_cap`, structure denied
`attribution_reserve` while pending, resumes after decisions;
steady spent all-30 → attribution defers, cards/member_rows 4;
hedge due-tomorrow deadline-local (due_at-only row), sensitive +
conditional (flags/modality) excluded, post-reject still-held
counts in brief + overflow, no held title/label in brief JSON;
held-only push never standalone day or night, appends to named
digest, re-sweep updates same digest, no held titles.

Updated to DD semantics (intent preserved): DC displacement +
displaced-invisibility pins moved to forming phase (cold now
exempts instead of displacing), DC reserve-expiry and
integration-20 reserve-expiry now pin visible-card reserve +
`attribution_since` not refreshed by retries, displacement
rollback pin moved to forming all-7 shape, DB/integration-19
re-ask tests now surface day-0/5 with structure waiting on the
pending decision, DC/CZ2 standalone held-push pins now assert
append-only (`held_due_no_digest` / named-digest append,
night clamp intact).

After fix (experiment venv): DD+DC+DB+DA+BW+AT+CM+CV+CZ1+CZ2+
integration19+integration20 **70 passed**;
amendments+brief_quality+brief_completeness+escalation_guard+
inbox_trust+wake_brief+AR+BY+AD **97 passed**. Ruff clean on
touched files. Full suite not run.

## Residuals / not claimed

- No sim re-run: brief-due recovery depends on the actor deciding
  the now day-0/1 attribution card and/or overflow credit counting
  the hedge; push precision depends on held counts only riding
  named digests. Manager re-smoke must confirm attribution timing,
  ask-load (exempt cards in cards/member_rows vs cap), structure
  ratification after early decision, and p1 precision.
- Cold ask load can read cap+1 outstanding and, across sequential
  decided piles, more than 3 cards/7d total — each is a decided
  unblocking question, charged and stamped, never hidden; panel
  judges whether max-1-outstanding is bound enough.
- Forming-phase piles can still wait on caps (displacement +
  reserve + hedge cover); exemption is cold-only by design.
- Post-reject hedge counts work the owner said is not theirs,
  count-only, until it decays (≤7d overdue) — manager-chosen
  protection against a wrong reject; wording no longer re-asks.
