# Megaloop CYCLE8 IMPL AH — web connect / subject / reminder UI

Branch `mega/impl-ah`, base `63921f0` (INTEGRATION-7). Local/synthetic
only, nothing pushed. No migration (feedback signals ride
`PlanningProfile.data`; subject/grant/OAuth tables already existed).

Closes REAUDIT-c7 ranked #2 (source-connect UI, item 11), #3
(subject/grant UI, items 3/20), #4 (delete the reminder maze, item 9),
and the confidence-% residual on `/any-life` (item 26). The machinery
was already built; this cycle is the door, plus the three backend
seams the door exposed.

## 1. Connect UI on the OAuth backend (item 11)

- `Sources.jsx` rewritten: one **Connect** button per provider —
  Google Calendar, Gmail, Google Classroom, Spotify. Click creates
  (or reuses) the connection with empty config/secrets, asks the
  broker for the authorize URL (`POST /sources/{id}/oauth/start` with
  the API-origin GET callback as redirect URI), and sends the browser
  to the provider. Tokens land via the AA callback; the page never
  sees a password, refresh token, or cron string. The old form
  (client ID + refresh token + client secret + `*/15 * * * *` + Life
  Area multi-select) is deleted, test-pinned absent.
- Per-source status comes from `oauth/status` (Connected / Needs
  sign-in); Reconnect reuses the existing connection. Disconnect now
  revokes upstream first, then erases stored sign-in.
- Bring-your-own OAuth app survives only behind a disclosure, and is
  revealed automatically when the broker answers "no OAuth client"
  (the only viable self-hosted Gmail/Spotify mode). It asks for the
  app id (public config) and app secret (secrets endpoint) — never a
  user token.
- Backend seam: Gmail/Calendar/Spotify manifests declare
  `poll_cadence_hint`, which nothing honoured — a connection created
  without typed cron would never poll. `ExtensionManifest` now
  validates the field, source creation inherits it, and completing
  OAuth (POST or browser GET) backfills it on pre-existing
  schedule-less connections (`_ensure_schedule`).
- Google Classroom joined the broker (`google_classroom`, read-only
  courses/coursework/submissions/materials scopes) so deleting the
  paste-a-refresh-token form does not strand it; the runtime already
  refreshes broker tokens before polling, and the poller now also
  accepts `config.oauth_client_id`. Scope names are from Google's
  published Classroom scope list, **not live-verified** (synthetic
  only, as everywhere in the megaloop).
- Residual: non-OAuth collectors (Canvas token, ActivityWatch, …)
  have no web connect form anymore; existing connections still list,
  pause, sync, and disconnect, and device-fed sources are managed by
  their device. A Canvas-style token connect, if wanted, needs its
  own one-field door — not the old general form back.

## 2. Subject/grant UI, area trap killed (items 3/20, P0-1)

- New `SubjectsPanel` on the Connected Apps surface: add a person
  (household / kept-for / client) with consent basis recorded at
  creation or later ("They said yes themselves / I am their parent or
  guardian / legally responsible / contract"), pending state that
  blocks filing and granting until permission is recorded, withdraw
  permission (seals + cuts grants), **"This has ended"**
  bereavement/end-of-contract path (seals immediately; export/erase
  stay available with no deadline), step-up-gated export ZIP and
  erase. `/any-life` walls section now links here.
- Grant form proposes a scope instead of presenting a blank form:
  **Just me** (default, read-only, expiring) / **One person I keep
  records for** / **Part of my life** (areas) / **Everyone and
  everything**. Step-up password only where blast radius warrants it
  (just-me whole-life and everyone). The "create a Life Area to share
  just one part of your life" trap text is deleted, test-pinned.
- Backend seam — the trap was in the machinery, not just copy:
  `issue_grant` refused any grant without Life Areas, so a
  person-scoped grant was impossible without inventing taxonomy.
  Subject-scoped grants (`subject_ids` or `scope_all_subjects`) now
  need no areas; `resolve_grant_areas` treats empty areas + subject
  scope as "no area lens, the wall is the scope". Scopeless grants
  are still refused, in plain words.
- Two leak fixes that enabling person grants in UI made load-bearing:
  explicit person-scoped grants are now wall-filtered **even before
  the partition holds content** (previously `wall_filter` required
  partitioned content to exist, so a fresh client grant could search
  the owner's own rows), and `lifelog://life-md` fails closed for
  grants that may not read the owner-self partition (it previously
  keyed only on area scope, which person grants now leave
  unrestricted). Both test-pinned with an empty client partition.

## 3. Reminder maze deleted (item 9)

- Settings → Attention: preset select ("Use normal timing / Follow
  matching instructions you told LifeLog / Day before at 9 AM / …")
  and the prose-DSL paragraph ("Whenever I borrow something… It can
  miss a match. Check the reminder on the task.") are deleted. The
  section now explains learned timing in one paragraph ("From your
  habits (N signals), reminders land… there is nothing to configure
  here"), or, if a fixed preset was chosen earlier, offers one button
  to hand timing back to learning (`PUT reminder-default
  {preset: "learned"}` clears the chosen preset; previously choosing
  "standard" still blocked learning forever).
- Correction lives on the reminder: WorkDetail shows **Too early /
  Too late / Never for this** as the primary controls; exact-time
  choices moved behind a disclosure. New
  `POST /commitments/{id}/reminder-feedback` moves the reminder one
  rung along the old preset ladder (3d/2d/1d morning → evening
  before → morning of → evening of → 2h → 30m; date-only deadlines
  have no hours-before rungs), records the asked-for timing as a
  weight-1.5 `feedback` signal in `PlanningProfile.data` that
  `gather_signals` now reads (sealed-subject entries skipped), and
  reschedules. **Never** clears only that reminder and records no
  signal — learning silence from one dismissal is the wrong lesson,
  same rule as snooze/completion learning.
- `/any-life` reminder-timing copy updated to match (no more
  "choosing a preset overrides this learning", EN + FR).

## 4. Confidence in words on any-life (item 26)

- `confidenceWord` short form added beside `confidenceWords` (same
  bands). `/any-life` personal-day proposal, shape proposals, and
  attribution queue, plus CaptureDetail attribution, now read
  "fairly sure / worth a check / not sure" — the last `confidence N%`
  and `N% sure` surfaces in web are gone (grep-clean outside tests).

## Tests

- Web: **55 passed** (48 baseline + 7 new: 6 in
  `ConnectSubjectReminder.test.jsx`, 1 WorkDetail feedback;
  ConnectedClients area flow updated to the proposed-scope UI).
  `npm run build` ok; eslint clean on touched files.
- Backend new: `tests/test_ah_connect_subject_reminder.py` **6
  passed** (manifest cadence inheritance, subject-only grant +
  empty-partition search/LIFE.md leak, ladder shifts, feedback
  move/teach/never, preset hand-back, Classroom broker scopes).
- Neighbouring suites: subject walls + attention + reminder
  reliability 23, sources + connectors phase1 + grant broker 39,
  MCP/agency + account export 13 — all passed. Ruff clean on touched
  Python. Full backend suite not rerun this cycle.
- Synthetic/mock only: no live OAuth provider, Postgres, or device
  verification. The Connect button's provider redirect, Classroom
  scope acceptance, and BYO-app registration remain live-check items
  for the proving run.

## Not done / residuals

- iOS parity (ranked #1) untouched, as scoped.
- Pairing and grant minting are still two stories (item 20 residual);
  voice Ask in app (#5) untouched.
- Non-OAuth source connect (Canvas token) has no web door (see §1).
- Subject assignment of existing rows (capture/commitment → person)
  is still API-only; the panel creates/partitions/consents/ends, and
  attribution correction covers captures, but bulk assignment UI is
  future work.
