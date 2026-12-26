# Megaloop CYCLE8 impl AJ — push S1 + nurse closure + lemons

Branch `mega/impl-aj`, base `63921f0` (integration-7). Local/synthetic
only, nothing pushed. Source: `megaloop/sim/RESULTS-c3.md` gate table
+ c3 typical evidence JSON (freelancer/parent/retiree/nurse).

## Diagnosis (evidence, not gate table alone)

- **Push S1 freelancer 0.83 / parent 0.5 / retiree 0.4**: almost
  every "uncovered" S1 *had* a due-day reminder (missed-reminder
  cards prove it: freelancer tax-1, parent consent + Ella-3, retiree
  pension-1 + consent). Coverage vanished from the final schedule
  snapshot when the actor dismissed that single alert's missed
  catch-up card. Two true exceptions: parent Hartman-1 (actor
  rejected the obligation card; never tracked — user decision, no
  push is correct) and retiree cardiology-2 (title-swapped to
  "follow-up 3"; reminder existed under the swapped title). Nurse
  0.86's miss is daycare-5, announced day 28 due day 32, not yet
  tracked at day 30. So the gate is partly a scorer seam (final
  schedule ≠ ever-scheduled), but the product shape underneath is
  real: one 09:00 due-day alert is a single point of failure and
  too late to act on a tax/payroll/consent deadline.
- **Cancelled nurse obligation open**: closure detection worked and
  still lost. Two sources minted two cards at the same minute: one
  read title-swapped ("Submit invented quarterly report") and
  matched that unrelated tracked work at similarity 1.0 — actor
  accepted, cancelling the wrong thing — and the correct webinar
  card, which the actor rejected. Contradictory duplicate decisions
  for one announcement.
- **Lemons freelancer 18d**: not structure assertion, not open
  commitments (AD ancient counted-not-named works; Acme leaves open
  slots ~day 15). The Acme pack-1 *missed reminder* (scheduled
  Jan 8, catch-up card accepted Jan 9) was named in every wake
  brief through Jan 29: missed naming had no acknowledgement check,
  no age decay, and oldest-first order pinned it in slot 1 forever.
  Parent soccer 12d is the same shape.

## Changes

### Lead companion alert (`commitments.py`)

- Source-announced obligations (`auto_activated` /
  `confirmed_source`) under the standard/same-morning default get a
  day-before `commitment_lead` alert alongside the due-day main
  alert, when the lead time is still >2h out. Push coverage now
  survives one missed-card dismissal, and the owner hears about a
  deadline while there is still a day to act.
- Fire-and-forget by design: kind is outside `REMINDER_KINDS`, so
  it mints no missed catch-up card and does not inflate brief
  missed/awaiting counts or admin; the main alert keeps the
  delivery ledger. Idempotent per deadline key; moves/cancels with
  the deadline (`ensure_due_reminder` + `cancel_superseded_reminders`);
  a dismissed/delivered lead is never resurrected.
- Explicit owner timing is respected as a single alert:
  `reminder_at`, lead minutes, previous-day/learned presets, and
  `explicit_reminder_requested` ("remind me tomorrow 3pm") get no
  companion. User-entered work likewise keeps one alert.

### Closure matching + dedupe (`inbox.py`)

- Action-shaped closure: a closure candidate extracted from the
  verbatim quote (or closure-shaped title) governs matching when it
  matches tracked work; the reader's proposed title is only a
  fallback. A title-swapped read can no longer cancel unrelated
  work the quote never named.
- One pending closure card per tracked obligation: a second source
  announcing the same cancellation while the first card is pending
  returns the existing card instead of minting a contradictory
  second decision. Decided cards do not block a fresh announcement.

### Missed-reminder naming decay (`mcp_server.py`)

- Brief `missed_reminders` names only recent (≤7d) unacknowledged
  misses, most-recent-first, max 3. Acknowledged (catch-up card
  decided) or ancient misses stay in the exact `missed_count`,
  counted not named — same rule AD applied to ancient overdue.
  Applies to compact and full briefs (shared list).

## Tests

New `server/tests/test_megaloop_aj_push_closure.py` (6 tests):
lead+main pair, idempotent re-ensure, main dismissal leaves lead,
explicit previous-morning single alert, dismissed lead not
resurrected, closure retires both, lead moves with deadline,
quote-governs-over-swapped-title (nurse shape), duplicate closure
announcements → one pending card, missed naming decay
(acknowledged Acme + ancient counted, recent named, count exact).

Existing count assertions updated where the pair is the new
contract (inbox_trust ×2, email_calendar ×3, finalfix_b15,
sim_regressions_b13 — moved-deadline tests now assert one active
lead+main pair and a cancelled stale pair).

Regression batches green (experiment venv): AJ+AD closure (23);
commitments/reminder/inbox/email/escalation/brief/wake batch;
sync-scale/finalfix/sim/integration7/AB/attention/context/tools/
recall batch (128 passed + the 2 count assertions since updated,
re-run green). Ruff clean on touched files. Full suite not re-run.

## Predicted sim movement (not measured; c4 sim is the proof)

- Push S1: freelancer 0.83 → 1.0 (tax-1 lead survives dismissal);
  parent 0.5 → ~0.83 (consent/Ella-3 leads survive; Hartman-1 was
  rejected by the actor and correctly never pushes); retiree
  0.4 → ~0.8 (pension-1/consent leads survive; cardiology title
  swap still misses). Gate =1.0 still fails parent/retiree for
  reasons that are actor/reader errors, not scheduling — and the
  scorer should count ever-scheduled alerts, not the final
  schedule snapshot, or dismissal noise will keep moving this gate.
- Nurse cancelled: one card, correct target; closure then depends
  on the single actor decision (85% accept) instead of needing the
  right card accepted *and* the wrong one rejected.
- Lemons freelancer: Acme missed naming stops Jan 9 (acknowledged)
  / Jan 15 at latest (7d decay); last assertion becomes the day-11
  open slot → half-life ~0d. Parent soccer likewise capped ≤7d
  after its missed date.

## Not claimed / remainders

- Sim not rerun; PG/iOS/APNs/real OCR/LLM unverified as before.
- Lead alerts double schedule-queue rows for source obligations
  (48-row page; ordering + ack-refill already handle backlog, but
  a phone that never syncs now holds two stale alerts per deadline
  instead of one — main's missed card remains the catch-up).
- Lead bypasses proactive attention caps like the main commitment
  reminder does; it is a deadline alert, not a digest.
- Cardiology-style title swaps and actor-rejected obligations are
  not fixed here; they are reader/actor errors the brief already
  surfaces visibly.
