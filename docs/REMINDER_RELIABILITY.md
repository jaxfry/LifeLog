# Reminder reliability: sync visibility, delivery ledger, missed catch-up

## The trust gap this closes

Accepting an obligation schedules a reminder server-side, but delivery is an
iOS **local** notification. The alert only exists on the phone if the app
fetches `GET /notifications/schedule` and schedules it locally. Before this
change the server believed "pending/scheduled" and the user believed
"reminded", and nothing anywhere said the phone had never synced. A reminder
accepted on the web with the phone never reopened silently never fired.

There is still **no APNs/web push** — that needs Apple certificates and a real
device, and nothing here pretends otherwise. What changes is that the gap is
now visible and a missed reminder surfaces instead of disappearing.

## State machine (per reminder)

```
scheduled ──ack──▶ synced_to_phone ──time passes──▶ presumed_fired ──fired report──▶ fired
    │                                                        ▲
    └──time passes + 15m grace, never acked──▶ missed ───────┘ (late sync still fires it)
    └──superseded / cleared / commitment closed──▶ cancelled
    └──user dismisses / acknowledges missed──▶ dismissed
```

- `awaiting_phone_sync` — scheduled server-side, no phone has acked it.
  Message: *"Reminder set, but your phone hasn't synced since it was created —
  open LifeLog on your phone so the alert is scheduled there."*
- `synced_to_phone` — a client acked after scheduling it locally.
- `missed` — its time passed (plus a 15-minute grace for a late sync, which
  would still fire it) and it was never acked: it definitely did not fire.
- `presumed_fired` — it was on the phone when its time came; no fired report
  yet. Deliberately distinct from `missed` so synced reminders don't
  false-alarm.
- `fired` — a client reported the local alert actually fired.
- `cancelled` / `dismissed` — terminal, still in the ledger.

A schedule **fetch is not a sync**: permission may be denied after fetching.
Fetches and acks are recorded separately per client; only an ack moves a
reminder to `synced_to_phone`.

## API

- `GET /commitments/{id}/reminder` — current state, message, `synced_at`,
  `synced_client_id`, `fired_at`, `catch_up`, `overdue`, per-client
  last fetch/ack, and the commitment's full ledger.
- `GET /notifications/ledger?commitment_id=&state=&limit=` — every reminder
  including cancelled/dismissed (nothing disappears), plus `missed` and
  `awaiting_phone_sync` subsets and per-client sync state
  (`last_phone_sync_at` = last ack, `last_schedule_fetch_at` = last fetch).
- `GET /notifications/schedule?client_id=…` — records the fetch for that
  client; does not mark anything synced.
- `POST /notifications/{id}/synced {client_id}` — ack: client scheduled the
  alert locally. `POST /notifications/{id}/delivered` is the legacy iOS name
  for the same ack (it never meant "seen") and still works with no body.
- `POST /notifications/{id}/fired {client_id, fired_at?}` — client reports
  the alert fired. Idempotent.
- Workload items carry `reminder_state`, `reminder_message`,
  `reminder_synced_at`, `reminder_catch_up`; capture-understanding work items
  carry `reminder_state`/`reminder_message`; web WorkDetail and the capture
  view show the message (amber for awaiting-sync/missed).
- The context brief carries `missed_reminders` (area-scoped and
  suppression-filtered like commitments, headline-first, survives budget
  trimming; compact wake shape carries them first plus `missed_count`)
  and `reminder_sync`
  (`last_phone_sync_at`, `awaiting_phone_sync_count`, `missed_count`).
- `GET /inbox` sweeps missed reminders into one high-priority
  `missed_reminder` item each ("Missed reminder: X was due to remind you at …
  but your phone never synced it"). Acknowledging it dismisses the stale
  reminder so a later sync doesn't buzz it hours late; decided items never
  resurrect, and the sweep is idempotent per reminder.

## Late accept, backlog, overdue

- Accepting after the reminder time but before the deadline creates an
  **immediate catch-up** reminder (`catch_up: true`, original time kept in the
  ledger), deferred to the end of quiet hours when the deadline allows.
- Accepting a deadline that already passed (flagged `past` in the Inbox while
  pending) now creates an immediate overdue catch-up and surfaces as overdue
  in workload — previously it created no reminder at all. Unaccepted
  auto-activated past items still get no reminder: catch-up requires the user
  to have taken responsibility (accept / manual entry / explicit request).
- Re-ensuring an already-pending reminder never pushes its time forward, so a
  missed reminder stays missed instead of re-entering the grace window.
- Teacher moves the date: the old reminder is cancelled (ledger event
  `cancelled/superseded`, keeping its synced history), a new one is created
  `awaiting_phone_sync`, and the ledger shows both. Duplicate accepts /
  re-syncs don't double-remind (existing idempotency key). If a synced
  reminder's time or title changes in place, it returns to
  `awaiting_phone_sync` until the phone acks the new copy.

## Storage (no migration)

The ledger lives in `notifications.payload["delivery"]` (events capped at 50)
and per-client sync state in `PlanningProfile.data["notification_sync"]`
(capped at 8 clients). Owner scoping and forget/delete propagation come from
the notification row itself. Legacy rows without a ledger get one synthesized
from their columns at read time (`delivered` + `delivered_at` = the old sync
ack). Tradeoff: ledger queries load reminder rows and derive state in Python
rather than SQL — fine at personal scale, and it avoids a migration-number
collision with parallel work; a dedicated table is the obvious follow-up if
reminder volume ever matters.

## iOS

The app sends a stable per-install `client_id`, acks via `/synced` only after
scheduling locally, and reports fired alerts (foreground presentation, tap,
and already-delivered alerts found during reconcile). iOS changes are
contract-reviewed only — not compiled or device-tested in this environment.

## Explicit leftovers

- **APNs push** (and web push): not built; needs Apple certs/device. Until
  then a phone that never opens the app cannot be woken — but now the brief,
  Inbox, workload, and ledger all say so instead of implying otherwise.
- No background-sync guarantee is claimed: iOS may or may not run the app
  before a reminder time; sync state shows the last actual ack.
- macOS/web clients don't ack reminders; only iOS reports sync/fired today.
