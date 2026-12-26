# AT — ignorer provisional S1 lead protection (cycle 11)

Input: CLOSENESS ignorer row (nurse S1 silent 7, pushes 0, committed
recall 0; RESULTS-c3/c4, unchanged c4). Local/synthetic only, no push.

## Why AB's digest never protected the ignorer

Three stacked causes, all verified in code at 694216d:

1. **Trigger**: the digest was created only by a sweep on Inbox open
   or worker dispatch. The ignorer never opens the Inbox; the sim
   never runs the worker. Pushes = 0 by construction.
2. **Timing**: provisional surfacing started inside 48h of due.
   Nurse S1 items (daycare/overtime/licence) lost the brief admission
   trim in that same window (RESULTS-c3 finding 2) — one late,
   contended slot was the whole protection.
3. **Naming**: the digest title was "N possible deadlines coming up
   (not confirmed)" — it named nobody, so a lock screen (and the sim
   push scorer's title match) registered no coverage for any item.

## Design: a ladder, one budget, silence ≠ consent

`server/app/services/escalation.py` (+ hooks in `inbox.py`,
`api/commitments.py`):

- **Rung 1 — named lead alert** (`provisional_lead`): one per
  high-stakes provisional item, scheduled at creation/sweep/device-sync
  to fire 09:00 owner-local **3 days before due** (shifts to due-4/-5
  if that firing day's budget is full; never inside the 48h digest
  window). Title: `Unconfirmed deadline: <title> due <date>`; body
  states it is not tracked, silence will not confirm it, confirm to
  track / dismiss to stop. Payload `provisional: true`, why-now gate
  `verified: false`.
- **Rung 2 — digest (≤48h)**: existing AB digest, title now names the
  most urgent item: `Possible deadline (not confirmed): <title> due
  <date> (+N more possible)`.
- **Rung 3 — brief overdue naming**, existing decay to
  counted-not-named after 7d overdue. Leads stop at due+1 (expiry);
  items >1d overdue get no lead.
- **High-stakes gate is structured, not keyword**: provisional-safe
  (AB gates: confidence ≥0.70, no sensitive/conflict/cancellation/
  identity kinds) **and** `consequential` as proposed. The digest
  sweep's priority flip of `consequential` is stamped
  (`escalation_consequential`) so it cannot launder a low-stakes item
  into lead eligibility.
- **Push budget shared**: leads are allocated against the owner's
  proactive cap (default 1/day, 5/week) on their **firing** day,
  counting digests and other leads; the digest check likewise counts
  leads firing today/this week. One ladder, one budget. Cap 0 /
  attention off = no leads. Quiet hours clamp firing; hard night
  guard (no fire 21:00–08:00 local) — unverified work never earns a
  night push.
- **Triggers**: item creation via `upsert_review_item` (due ≤14d),
  the existing sweep (Inbox/worker), and device schedule sync
  (`GET /notifications/schedule` reconciles before returning the
  queue). Protection no longer depends on opening the Inbox.
- **Typical-user anti-spam**: the lead is scheduled *ahead*; any
  decision (accept/reject/dismiss, all provisional kinds) cancels it
  immediately, so anyone who triages within ~3 days never sees it.
  A dismissed/delivered lead is never resurrected; one lead per item
  per due date ever; reconcile cancels leads whose item was decided,
  suppressed, sealed (subject walls), date-moved, or decayed.
- **Ask budget not burned**: scheduling creates no ReviewItem and no
  AskLedger charge (asserted). **Nothing ratifies**: item stays
  pending, no commitment minted, no tracked reminder armed.

## Sim-actor reasoning (not a sim run)

- **Ignorer nurse**: S1 obligations announce 2–7d before due
  (personas `due_in`), inside the 14d lead window, so creation-time
  scheduling fires without any Inbox open. due_in ≥4 → lead at due-3;
  due_in 2–3 → compresses to digest rung at creation sweep. Either
  way a **named** push exists before due, where c4 had zero pushes
  and 7 S1 silent. Residual silent risk: items failing provisional
  safety (confidence <0.70, sensitive title, conflict flags), budget
  exhaustion in a >5/week S1 cluster (excess items keep digest/brief
  rungs only, digest names one), and claim_confirmation items created
  outside `upsert_review_item` (reconciliation path) which rely on
  sweep/device-sync triggers.
- **Typical**: triages every few days → lead cancelled pre-fire;
  extra pushes ≈ 0 unless an item sits unratified into due-3, which
  is exactly the case a push should cover. Push precision: leads are
  hedged and budget-capped; false leads cost one capped push and
  dismissal stops the item permanently.
- **Hostile/rubber-stamp**: unchanged surface — provisional naming
  accepts nothing; lead deep-links to the same card.
- Harness note: the sim fetches `/notifications/schedule` only at
  collect time and never runs the worker, so creation-time scheduling
  is the load-bearing trigger in-sim; a daily device-sync fetch would
  be the realistic phone behavior and would also exercise rung 2/3
  timing. **No sim re-run done in this lane** — S1-silent/push numbers
  above are mechanism reasoning, not measured. Next sim cycle should
  confirm ignorer pushes >0 and S1 silent → ~0, and watch typical
  push volume/precision for lead leakage.

## Tests

New `server/tests/test_megaloop_at_ignorer_lead.py` (6 tests):
ignorer lead (named/hedged, due-3 09:00 local, idempotent, no ask
charge, nothing ratified) then digest rung naming the item; decision
cancels lead + dismissed never resurrects; low-confidence /
non-consequential / sensitive gates; budget (6 same-day S1 items →
≤1 firing/day, ≤5/week, all before due); late-surfacing compression
to digest (no night lead) + overdue decay; quiet-hours clamp.

Run (experiment venv python): AT 6 + AB ignorer end-to-end = 7
passed; prior combined run AT+AB+escalation-guard = 21 passed,
1 failed (digest-title wording, since fixed and re-verified above).
Ruff clean on touched files. Full suite not run.

## Residuals / not claimed

- Committed recall stays 0 for the ignorer by design — protection is
  named provisional pushes, not silent ratification. If reviewers
  require committed value without any user verdict, that is a product
  call against silence≠consent, not an implementation gap.
- Budget-first-come allocation: a low-value consequential item can
  take a firing-day slot a later S1 item needed (offsets shift
  earlier first; digest/brief remain). Stakes-ranked reallocation at
  sweep time is future work if sim shows starvation.
- Lead window 14d: items announced earlier rely on sweep/device-sync
  to enter the window.
