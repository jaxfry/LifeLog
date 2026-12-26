# Real-device proving run

The point: prove, on your actual phone and your actual server, that you
can photograph a board, put the phone away, and stop remembering —
LifeLog remembers, reminds, and can show its work. ~20 minutes, most of
it waiting with the phone in your pocket. Synthetic board content only;
use a fake assignment due tomorrow so a failure costs nothing.

Pass = every **Pass:** line holds. Any failure is a finding: note the
step, keep the capture (don't delete evidence), and check
`GET /api/v1/health/processing` before retrying.

## 0. Deploy the tip

```sh
cd <lifelog checkout>            # the branch/commit you intend to live on
git log --oneline -1             # record this; the run proves this commit
uv run --no-project python scripts/pilot.py restart
uv run --no-project python scripts/pilot.py status
```

Open http://127.0.0.1:18080 and log in (`.pilot/LOGIN.txt`). API base
for the curl checks below: `http://127.0.0.1:8000/api/v1` (use your
LAN/Tailscale address instead when checking from the phone's network).

Get an owner token for API checks (or reuse the web session and skip
curl where the UI shows the same thing):

```sh
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/v1/token \
  -d 'username=<you>&password=<password>' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -s http://127.0.0.1:8000/api/v1/health/processing -H "Authorization: Bearer $TOKEN"
```

**Pass:** `vision_configured: true` (and `llm_configured: true`). If
vision is false, stop: set `VISION_MODEL` + provider key in
`.pilot/config.env`, restart, recheck. A photo taken now would fail
loudly in the Inbox — correct behavior, wrong proving run.

## 1. Photograph the board, put the phone away

Write on paper/a board, in board shorthand, e.g.:

```
Physics problem set 7 due Fri Jan 8
Chemistry lab report due tomorrow
```

(Use real upcoming dates: one abbreviated weekday date, one relative.)
Photograph it with the iOS app (or web upload), confirm the capture
saved, then **put the phone away for 5 minutes**. No checking.

**Pass:** you did nothing else. The original is stored even if reading
fails — that's the deal.

## 2. Accept from the Inbox, check the reading first

Open the Inbox (web or iOS). Each obligation should show title, verbatim
quote, parsed date, and flags before you accept.

```sh
curl -s "http://127.0.0.1:8000/api/v1/inbox?status=pending" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool | head -80
```

**Pass:**
- "Fri Jan 8" resolved to the correct upcoming Jan 8 (not Dec 25, not
  dateless); due phrase shown verbatim.
- No `capture_processing_failure` item. (If there is one: the panel says
  nothing is tracked yet and offers retry / type-it-in / dismiss — that
  is loud failure working, but the run fails here; fix config and redo
  from step 1.)
- Accept both (bulk-accept if offered as clear obligations; otherwise
  accept individually). If a date is wrong, correct it in the Inbox
  date field at accept — don't accept-then-fix elsewhere.

## 3. Verify the reminder is actually on the phone

Open each commitment (web Work detail, or):

```sh
curl -s http://127.0.0.1:8000/api/v1/workload -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
curl -s http://127.0.0.1:8000/api/v1/notifications/ledger -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

Then open the iOS app once so it syncs, wait a minute, re-check.

**Pass:** each item's `reminder_state` moves
`awaiting_phone_sync → synced_to_phone` after the app opens, and the
ledger shows the sync event. `awaiting_phone_sync` that never moves =
the reminder will not fire; that state being visible is the feature,
but the run fails until sync works. Dashboard shows the pending count
(0 / "Inbox clear" after accepts) and no missed-reminder banner.

## 4. Brief + source: stop remembering, then audit

Issue a read grant (Connected Apps in web, or API), then fetch the
compact brief the way Solace/a clock would:

```sh
GRANT=$(curl -s -X POST http://127.0.0.1:8000/api/v1/clients/grants \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"proving-run","capabilities":["read"],"scope_all_areas":true}')
echo "$GRANT"   # note grant.id and token (shown once)
curl -s "http://127.0.0.1:8000/api/v1/clients/brief?mode=compact&max_chars=500" \
  -H "Authorization: Bearer <grant token>" | python3 -m json.tool
```

**Pass:**
- Both obligations appear in `open_commitments` with due dates and a
  `ref`; total ≤ 500 chars.
- `pending_inbox_count` is present and correct.
- Following a `ref` / the Inbox "Read original" link reaches the board
  photo — every spoken line is traceable to evidence.

## 5. Moved deadline (2 minutes, worth it)

Photograph a second note: `Physics problem set 7 moved to Mon Jan 11`
(use the real weekday). Open the Inbox.

**Pass:** the preview says the deadline moved (old → new) and accepting
updates the existing commitment — afterwards there is still exactly one
Physics item, with the new date and a superseded old reminder in the
ledger. A duplicate = fail.

## 6. Revoke the grant

```sh
curl -s -X DELETE http://127.0.0.1:8000/api/v1/clients/grants/<grant id> \
  -H "Authorization: Bearer $TOKEN" -w '%{http_code}\n'
curl -s "http://127.0.0.1:8000/api/v1/clients/brief?mode=compact" \
  -H "Authorization: Bearer <grant token>" -w '%{http_code}\n'
```

**Pass:** delete returns 204; the brief fetch now returns 401.
Revocation is immediate, not eventual.

## 7. Optional: loud failure on purpose

Cover the lens / photograph a blank wall and upload it.

**Pass:** within a few minutes an Inbox item appears — "Couldn't read
this photo" — with retry / type-it-in / dismiss, and the dashboard
pending count reflects it. Dismiss it; it should not nag again for the
same failure. Silence here = fail: silent limbo is the one unforgivable
bug.

## Record the result

Note commit, date, phone/iOS version, and pass/fail per step. Known
limits that are *not* failures of this run: no APNs (phone must sync),
iOS build unverified in CI (migrations 041/042 were verified on real
Postgres 2026-12-25) —
see [EXPERIENCE_2026-12-24.md](EXPERIENCE_2026-12-24.md#known-limits-2026-12-24).
