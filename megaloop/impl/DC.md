# DC — earlier attribution + held brief hedge (smoke c19)

Local/synthetic only, nothing pushed. Base `mega-impl-dc` @9c7dee6
(integration-19). Inputs: `megaloop/sim/RESULTS-smoke-c19.md` +
DB/DA/BW reports. No sim re-run (D6); manager re-smokes.

## Why the reserve waited until day 9/10 (diagnosis)

DB's reserve was reactive and narrow: it only activated after an
attribution card had already deferred, and it only blocked *future*
structure-class asks. By then the cold all-cap (3/7d) was already
spent — one structure ask (the first pile / inferred structure) plus
two commitment digests, which the reserve never blocks and whose
partition share (all − reserve = 2) exactly fills the cap alongside
that first structure ask. Nothing reclaimed a spent slot, and
`ensure_attribution_review_cards` only retries on triggers (capture
quarantine, anylife propose, escalation sweep on Inbox
open/sync/push-scheduler/card creation). So surfacing waited for the
rolling 7d window to expire (~day 8) plus the next trigger (day
9/10), missing brief dues on days 4–8. Structure ratified 0 because
the reserve then held the structure slot for the whole wait.

## Fix

1. **Attribution surfaces when the pile forms (displacement).**
   `amendments._displace_pending_structure_ask`: when an
   `attribution_correction` charge is budget-denied, it withdraws the
   most recent pending, undecided structure-class ask (inferred
   structure / merge / scope / dormant) and retries (≤3). Never a
   commitment digest, never a named-S1 card, never another
   attribution card. The displaced card returns to `ask_deferred`
   (`attribution_displaced`, invisible) and re-surfaces on a later
   proposal run when budget allows, charged then (`inbox.
   upsert_review_item` clears the displacement deferral once a new
   outstanding charge exists). Its ledger row is retained, verdict
   `deferred`, snapshot `attribution_displaced` — charges stay
   measured (`ask_load_summary.member_rows` counts it) while net
   visible cards stay inside the exact BW caps: displaced rows
   consume no cap, so steady arithmetic (≤3 digest + 1 reserved
   structure = ≤4/30d) is unchanged. Ordering too:
   `inference.surface_proposals` ensures attribution cards before
   charging any inferred-structure ask in the run, so structure
   inference never spends the slot first in the same batch.
   Residual: if the cap is spent by *decided* asks + digests with
   nothing pending to displace, the card still waits for the window
   (caps are exact) — but the held-due hedge below covers the brief
   meanwhile, and the reserve keeps new structure out of the slot.
2. **Hedged held-due signal, count + window only.**
   `shared_device.held_due_signal`: still-held obligations due
   recent-overdue (≤7d, AD decay) through tomorrow count once per
   CZ1 identity; sensitive / conditional / negated /
   cancellation-announced / unresolved-date rows and suppressed
   topics are excluded entirely (not even counted). Signal is
   exactly `{count, window, message}` — "2 held items due tomorrow
   -- decide attribution" — no titles, no guessed labels.
   Brief (whole-life only; a scoped grant must not learn held work
   exists outside its areas, even as a number): full brief
   `held_due` + highlight, compact wake brief `held_due`, and the
   count credited in `overflow.unaccepted_due` in both shapes
   (scorer overflow-credit compatible per c19).
   Push: rides the existing escalation digest under the same
   proactive caps, attention-off wall, and quiet/night clamp;
   appends to a named digest or stands alone count-only when no
   named entries exist. Payload carries `held_due`.
3. **Reserve starvation bound.** `ATTRIBUTION_RESERVE_MAX_DAYS = 10`:
   the reserve lifts on decision (unchanged — decided/dismissed
   piles never reserve) or 10 days after the card's deferral,
   whichever first; inferred-structure asks then resume even if the
   pile is undecided (attribution still surfaces via displacement /
   window roll). Measured in test: denied day 3, allowed day 11.

## Tests

New `server/tests/test_megaloop_dc_attribution_early.py` (4, red
first: attribution deferred `ask_outstanding_cap` in the spent-cap
shape): displacement day-one (structure card deferred/displaced,
digests untouched, net cards 3 = cold all-cap, member_rows 4,
displaced row verdict deferred); reserve expiry (denied
`attribution_reserve` day 3, structure allowed day 11); brief hedge
full+compact (count 2 tomorrow, twin deduped, sensitive excluded,
overflow credit ≥2, no held title/label anywhere in the brief JSON);
push count-only (night sweep clamps to morning, title/body/payload
count-only, no held titles).
Updated CZ2 guard test to DC semantics: held row still never names,
only the count-only hedge pushes, weak/unresolved rows contribute
nothing to the count.

After fix: DC 4 passed. Neighbours (experiment venv):
DB+DA+BW+CZ1+CZ2+AT+CM+CV+integration19 57 passed (1 CZ2 failure
before its semantics update, then green); amendments+brief_quality+
brief_completeness+escalation_guard+inbox_trust+wake_brief 62
passed. Ruff clean on touched files except 1 pre-existing SIM201 in
`inference.py:4711` (untouched lines). Full suite not run.

## Residuals / not claimed

- No sim re-run: brief due recovery depends on the actor deciding
  the now-early card and/or the overflow-credit counting the hedge;
  manager re-smoke must confirm timing (day 0/1 surfacing), ask-load
  (displaced rows in member_rows vs cards), and structure
  ratification under the bounded reserve.
- Displacement withdraws a card the user may have glimpsed in the
  Inbox list before deciding; it is the most recent pending ask and
  returns later, but reviewers may count the glimpse as ask load —
  member_rows keeps that visible for the panel to judge.
- Held-due push can repeat daily while held items stay due
  (≤7d overdue decay, proactive caps bound it), same cadence as the
  named provisional digest.
