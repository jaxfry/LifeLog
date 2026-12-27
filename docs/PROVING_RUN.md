# Real-device proving run (<30 minutes)

The point: prove, on your actual phone and your actual server, that you
can photograph a board, put the phone away, and stop remembering —
LifeLog remembers, reminds, and can show its work. Synthetic board
content only: fake assignments, so a failure costs nothing.

**Pass = every PASS line below holds.** Any FAIL is a finding: stop,
note the step number, keep the capture (don't delete evidence), and
check `GET /api/v1/health/processing` before retrying. Don't fix
mid-run and keep going — a run that needed a fix proves the fix, not
the deploy; restart from step 0 after fixing.

| Step | What | Budget |
|---|---|---|
| 0 | Deploy + boot check | 5 min |
| 1 | Photograph the board | 2 min |
| 2 | Phone away | 5 min (waiting) |
| 3 | Accept from the Inbox | 3 min |
| 4 | Reminder actually on the phone | 3 min |
| 5 | Brief + source | 3 min |
| 6 | Recall abstains on a no-record question | 1 min |
| 7 | Ratify card: defer decides nothing | 2 min |
| 8 | Revoke the grant | 1 min |
| 9 | Export, then forget one item | 2 min |
| 10 | Moved deadline + loud failure (optional, worth it) | 5 min |

Steps 0–9 budget 26 min. **iOS warning:** the Swift client at this tip
has **not been compiled** (no Xcode in the build environment; parity
code merged uncompiled). First build in Xcode may surface compile
errors before step 1 can start — that is a known unproven surface,
not a surprise, and fixing it restarts the run from step 0. If the
app will not build, run steps 0–3 and 5–9 on web/API, mark step 4
(push/reminder on phone) NOT RUN, and record the run as partial.

You need: the pilot Mac (Docker/OrbStack running), your iPhone on the
same network with the LifeLog iOS app signed in to the pilot, paper
and a pen. API base below is `http://127.0.0.1:8000/api/v1` from the
Mac; web is http://127.0.0.1:18080 (login in `.pilot/LOGIN.txt`).

## 0. Deploy the tip and boot-check it (5 min)

```sh
cd <lifelog checkout>            # the branch/commit you intend to live on
git log --oneline -1             # record this; the run proves this commit
python3 scripts/proving.py check # docker pilot if set up, else local API
```

`check` boots the stack (pilot: pgvector + Redis + Alembic migrate +
API + worker + web) and probes health, login, processing health,
Inbox, grant → brief → revoke → 401, recall abstention, ratify-card
surface, notification ledger, forget (synthetic create → delete),
and export. Whole-life grant + export send the step-up password
header (`X-LifeLog-Step-Up-Password`); without it both return 403
by design. On a checkout with
no Docker/`.pilot`, it boots a throwaway local SQLite API instead and
says so — that proves the API seams only, **not** migrations, the
worker, or phone sync, so it does not substitute for this run.

Then confirm photo reading is configured, or step 1 fails by design:

```sh
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/v1/token \
  -d 'username=<you>&password=<password>' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -s http://127.0.0.1:8000/api/v1/health/processing \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

- **PASS:** `proving.py check` exits 0 with every line PASS, web
  loads at :18080, and processing health shows
  `photo_reading_available: true` and `llm_configured: true`.
- **Optional (2 min, skip freely):** set `DEEPSEEK_API_KEY` in
  `.pilot/config.env` (model default `deepseek-flash`) and restart to
  exercise the model paths. A key alone enables nothing: every lane
  is opt-in separately and default off (`MODEL_NIGHTLY_ENABLED`,
  `MODEL_EXTRACTION_ENABLED`, `MODEL_STAKES_ENABLED`,
  `MODEL_BRIEF_PHRASING_ENABLED`, `MODEL_ASK_PIPELINE_ENABLED` in
  `.pilot/config.env`), so set the lane flags you intend to exercise
  too. Without a key (or with flags off) those paths stub/abstain by
  design with zero egress and steps 1–9 still prove the core loop;
  with a key and flags on, note spend/usage rows afterwards — a
  live cheap-model call is otherwise unmeasured. Do not put a key in
  shell history or the run record.
- **FAIL:** any check line FAIL, or `photo_reading_available: false`
  (set `VISION_MODEL` + provider key in `.pilot/config.env`, restart
  with `uv run --no-project python scripts/pilot.py restart`, redo
  step 0). A photo taken now would fail loudly in the Inbox — correct
  behavior, wrong proving run.

## 1. Photograph the board (2 min)

Write two lines in board shorthand. Use real upcoming dates: one
relative, one abbreviated weekday+date 4–7 days out (check the
weekday actually matches that date on a calendar):

```
Physics problem set 7 due <Wkd Mon D>     e.g. due Fri Jan 8
Chemistry lab report due tomorrow
```

Photograph it with the iOS app (or web upload if the app can't reach
the pilot — note that as a finding, it changes what step 4 can prove).

- **PASS:** the app confirms the capture saved/uploaded. Nothing
  else required of you — the original is stored even if reading fails.
- **FAIL:** upload error, or the capture never appears in Captures.

## 2. Phone away (5 min)

Put the phone in your pocket. No checking. This is the product: if
you have to babysit it, it failed even if the data is right.

- **PASS:** you did nothing for 5 minutes.
- **FAIL:** you had to intervene (retry, re-upload, restart) to keep
  it moving. Note what forced your hand.

## 3. Accept from the Inbox — check the reading first (3 min)

Open the Inbox (web or iOS). Before accepting, read each card:
title, verbatim quote, parsed date, flags.

```sh
curl -s "http://127.0.0.1:8000/api/v1/inbox?status=pending" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool | head -80
```

- **PASS:** both obligations are there; the weekday date resolved to
  the correct upcoming date (not dateless, not a year off, not
  silently rolled); the due phrase is shown verbatim; no
  `capture_processing_failure` item. Accept both (bulk-accept if
  offered as clear obligations, otherwise individually). If a date is
  wrong, correct it in the Inbox date field *at accept* — and count
  the run as FAIL at this step even though the correction worked:
  the reading was wrong.
- **FAIL:** an obligation is missing with no failure item explaining
  it (silent loss — the worst outcome), a date is wrong/flagless, or
  a failure item appeared (loud failure working, run still fails;
  fix config and restart from step 0).

## 4. Reminder actually on the phone (3 min)

```sh
curl -s http://127.0.0.1:8000/api/v1/workload \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
curl -s http://127.0.0.1:8000/api/v1/notifications/ledger \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

Then open the iOS app once so it syncs, wait a minute, re-check.
Also confirm the phone's own notification list/scheduled reminders
show the Chemistry item for tomorrow (exact wording depends on the
app build; a server row alone is not proof).

- **PASS:** each item's `reminder_state` moves
  `awaiting_phone_sync → synced_to_phone` after the app opens, the
  ledger shows the sync, and the dashboard shows Inbox clear (0
  pending) with no missed-reminder banner.
- **FAIL:** `awaiting_phone_sync` never moves, or no reminder exists
  at all for an accepted item. The state being *visible* is the
  feature; the run still fails until sync works. (Known limit, not a
  failure: no APNs yet — the phone must open/sync; a reminder for a
  phone that never syncs cannot fire, and must say so.)

## 5. Brief + source: stop remembering, then audit (3 min)

Issue a read grant the way Solace/a clock would get one, fetch the
compact brief, then trace one line back to the photo:

```sh
GRANT=$(curl -s -X POST http://127.0.0.1:8000/api/v1/clients/grants \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H "X-LifeLog-Step-Up-Password: <your password>" \
  -d '{"name":"proving-run","capabilities":["read"],"scope_all_areas":true}')
echo "$GRANT"   # note grant.id and token (shown once)
curl -s "http://127.0.0.1:8000/api/v1/clients/brief?mode=compact&max_chars=500" \
  -H "Authorization: Bearer <grant token>" | python3 -m json.tool
```

- **PASS:** both obligations appear in `open_commitments` with due
  dates and a `ref`; `pending_inbox_count` is present and correct
  (0 after step 3); following a `ref`, or the Inbox "Read original"
  link, reaches the actual board photo from step 1. Every spoken
  line is traceable to evidence.
- **FAIL:** an accepted obligation is absent from the brief with no
  `overflow` count explaining it, counts disagree with the Inbox, or
  the source link dead-ends.

## 6. Recall abstains on a no-record question (1 min)

Ask (voice surface or web chat) about something never captured, e.g.
"When is my dentist appointment with Dr. Zqxwv?" Then ask about the
Chemistry lab report from step 1.

- **PASS:** the no-record question gets a plain abstention ("I don't
  have a record of that" or equivalent) with no invented date/person;
  the Chemistry question answers with the due date and a source ref.
- **FAIL:** any invented detail for Dr. Zqxwv, or the real item
  abstains too (false abstention is also a finding; note which).

## 7. Ratify card: defer decides nothing (2 min)

Open the inference/structures surface (web life map / Inbox cards).
If a ratification card is present (a proposed structure, merge, or
uncertain date), read it: it must show evidence, a runner-up or
contradiction where applicable, and explicit choices. Defer/dismiss
it, wait a minute, reload. If no card exists yet on a fresh account,
record NOT RUN (cards need accumulated evidence; do not manufacture
one by ratifying blind).

- **PASS:** the card offered a real choice (not yes-only), and after
  deferring, nothing was ratified/merged/dated — the proposal is
  still proposed or quietly parked, and the brief does not state it
  as fact. Silence is not consent.
- **FAIL:** deferring applied anything, or the brief speaks an
  unratified proposal as fact.

## 8. Revoke the grant (1 min)

```sh
curl -s -X DELETE http://127.0.0.1:8000/api/v1/clients/grants/<grant id> \
  -H "Authorization: Bearer $TOKEN" -w '%{http_code}\n'
curl -s "http://127.0.0.1:8000/api/v1/clients/brief?mode=compact" \
  -H "Authorization: Bearer <grant token>" -w '%{http_code}\n'
```

- **PASS:** delete returns 204; the brief fetch now returns 401.
  Revocation is immediate, not eventual.
- **FAIL:** the revoked token still reads anything.

## 9. Export, then forget one item (2 min)

Web: **Settings → Your Data → Download everything (.zip)**, or:

```sh
curl -s http://127.0.0.1:8000/api/v1/account/export \
  -H "Authorization: Bearer $TOKEN" \
  -H "X-LifeLog-Step-Up-Password: <your password>" \
  -o /tmp/lifelog-export.zip
unzip -l /tmp/lifelog-export.zip | head -30
```

- **PASS:** a ZIP downloads, lists a manifest, and contains the two
  proving commitments (grep the extracted JSON for "problem set 7").
  Grants/secrets are *not* in it — that absence is correct.
Then forget the Chemistry item (commitment delete in web, or
`DELETE /api/v1/commitments/<id>`): re-fetch the brief/workload and
confirm it is gone from both, its reminder is superseded/cancelled
in the ledger, and a second export no longer contains it (a
content-free tombstone is correct; the title/date must not remain).

- **FAIL:** export errors, is empty, or is missing accepted work;
  or the forgotten item still appears in brief/workload/export.
  (Restore-into-fresh-account is covered by automated tests and the
  ownership doc; re-proving it here would blow the 30 minutes.)

## 10. Optional, worth it: moved deadline + loud failure (5 min)

Photograph a second note: `Physics problem set 7 moved to <Wkd Mon D>`
(a few days after the first date, real weekday). Open the Inbox.

- **PASS:** the preview says the deadline moved (old → new);
  accepting updates the existing commitment — still exactly one
  Physics item, new date, superseded old reminder in the ledger.
- **FAIL:** a duplicate Physics item, or the old reminder still live.

Then photograph a blank wall / covered lens and upload it.

- **PASS:** within a few minutes an Inbox item appears — "Couldn't
  read this photo" — with retry / type-it-in / dismiss, and the
  pending count reflects it. Dismiss it; it does not nag again.
- **FAIL:** silence. Silent limbo is the one unforgivable bug.

## Record the result

| Field | Value |
|---|---|
| Commit (`git log --oneline -1`) | |
| Date / timezone | |
| Phone + iOS version, app build | |
| `proving.py check` mode + result | docker / local, pass count |
| Steps 0–9 (10 if run) | PASS/FAIL each, one line of evidence |
| Anything you had to babysit | |

Known limits that are *not* failures of this run: no APNs (phone
must sync), iOS build unverified in CI, real OCR/vision quality is
exactly what step 3 measures for the first time — see
[EXPERIENCE_2026-12-24.md](EXPERIENCE_2026-12-24.md#known-limits-2026-12-24).
Migrations 041–043 were verified on real PostgreSQL 16.16 on
2026-12-25; the 044–059 chain was verified on ephemeral PostgreSQL
16.2 (upgrade to head 059, downgrade/re-upgrade, downgrade-to-base)
in megaloop AW/INTEGRATION-11/12. Step 0's docker check re-runs
migrate on your pilot DB — take a DB backup before that first
migrate; rollback is restore-the-backup (see megaloop/impl/BV.md),
not downgrade-and-hope on a lived database.
