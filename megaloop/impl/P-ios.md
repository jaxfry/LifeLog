# Cycle 3+ Impl P — iOS parity (relaunched)

Status: **implemented, committed locally, NOT compiled** (no Swift/Xcode
toolchain in this VM — `swift`/`xcodebuild` absent). Compile status is
**unverified**, never claimed passing. Jaxon go-ahead 2026-12-26 11:55
Vancouver ("yes all blockers can go onwards I don't care"), naming iOS
worktree work. Local only, nothing pushed, synthetic only.

## Base choice

`mega/impl-p` sat at integration-2 `76d0f0c` with **no unique commits**
and was a strict ancestor of integration-10 `694216d`, so it
fast-forwarded cleanly to `694216d` (59 commits, no rebase conflicts,
no cherry-picks). AU (`49a881d`, school activation API) and AX
(`3ae59d2`, web front door) are unmerged single commits on that tip:
iOS codes to AU's API contract and AX's burns as parity target, but
their server/web commits were **not** cherry-picked into this lane
(integration merges them; iOS degrades honestly pre-AU, see below).

## What changed (REAUDIT-c11 iOS items 4, 5, 12, 21, 29 + R01/R05/R09/R18)

- **School gate deleted (item 4/19 front door).** `SchoolSetupForm`,
  capacity stepper, quiet-hours free text, readiness grid, and the
  `setupSchool`/`saveSchoolPlanningProfile`/`schoolReadiness` API calls
  are gone. School is AU-shaped: default off, proposed from evidence
  (`GET /school/activation`), ratified/rejected in one tap
  (Right/Wrong/Not now) on Today and in the School sheet; pre-AU 404 =
  "unknown", legacy school data still shows (never stranded), no error
  surface. Settings shows a School row only when school is proposed or
  actually part of the life. Manual course/class-time entry survives
  only behind "Fix something yourself".
- **Course requirement deleted.** Add-work needs a title only; class is
  an optional picker defaulting to "LifeLog will sort it out"
  (server already files under an inferred/general course), due date
  opt-in, estimate-minutes field and focus-minutes menu deleted
  ("Start on this"). Breakdown items no longer send minutes.
- **Hero capture + receipt hallway flow (item 5).** Today and Capture
  lead with two big doors — Photograph it / Say it, zero fields; tile
  menu demoted to "Other ways". Receipt reads "Got it — saved. You can
  put your phone away." with plain stage + review path.
- **Life-map proposal card (item 7 parity).** One ask max on Today:
  school proposal wins, else the life-map proposal
  (`GET /lifemap` → `POST /inference/structures/{id}/decision`),
  Right/Wrong/Not now = ratify/reject/defer, evidence in words, failed
  or empty load renders nothing.
- **Pairing consumption (items 1/27).** `lifelog://pair` deep link,
  QR scan (VisionKit) or paste in Connect, strict invite parsing
  (https origin pinned, http only localhost, expiry checked), claim →
  SAS digits in large type → poll redeem (7 s, rate-limit aware) →
  device key stored, uploads start. Consent comparison is never
  skipped. **Server fix included:** the QR payload omitted
  `session_id`, which claim/redeem address by — a scanning phone could
  never consume it; payload now carries `session=` (back-compatible).
  Honest limit: pairing mints a device key, not an account session, so
  shared memory still asks for one sign-in — said plainly in the UI.
  Manual device-key entry demoted behind a disclosure.
- **Search-as-you-type (item 29).** Memories searches as you type,
  300 ms debounce (AX parity), stale searches cancelled; "Search runs
  when you press Search" and the submit handler are deleted.
- **Collector/privacy homework demoted (items 10/21).** Sources is one
  plain decision ("Let this iPhone help LifeLog remember") enabling a
  default bundle (calendar, reminders, movement, phone state) with OS
  permission asks; location/health/contacts stay opt-in behind
  "Choose each kind yourself" with plain names. Privacy leads with
  "You're already covered" + forget-last-15-minutes; toggles, ignored
  sources, regex patterns, and retention are disclosures, bundle-ID
  jargon gone. Email redaction now defaults on for new installs.
- **Large type (R18).** No fixed point sizes on front-door surfaces
  (36 pt school title → `.largeTitle`), caption2 → caption, forced
  dark school sheet removed (system materials, light/dark honest),
  44 pt tap targets, ratification buttons stack vertically at
  accessibility Dynamic Type sizes, Dynamic Type never capped.

New core file `ios/LifeLog/FrontDoor.swift` (Foundation-only models +
pairing parser + live-search gate, wired into `Package.swift` core
target; Xcode synchronized group picks it up automatically).

## Tests / verification

- Server: `tests/test_onboarding_k.py` **7 passed** (borrowed venv from
  mega-impl-ah; worktree has none), including new assertion that the QR
  payload carries `session=` + pinned origin.
- iOS: new `ios/CoreTests/FrontDoorTests.swift` (7 tests: AU activation
  wire shape + plain-words sentence, off-is-not-a-gate, life-map
  proposal + answer vocabulary, pairing parse, unsafe/expired/legacy
  rejection + localhost exception, live-search gate, privacy defaults).
  **Not run** — no Swift toolchain in VM.
- Static checks done instead: brace/paren balance all Swift files,
  reference sweep (no `setupSchool`/capacity/quiet/readiness/estimate
  callers remain), diff review. This is not a compile.

## Honest gaps

- **Uncompiled.** First Xcode build may surface SwiftUI type errors;
  riskiest spots: `DataScannerViewController` delegate, `#if os(iOS)`
  modifier chains (pattern already used in this codebase), Group
  modifier propagation in `RatificationButtons`.
- AU not yet integrated: against a pre-AU server the school proposal
  card simply never appears (404 → nil); ratify/reject need AU merged.
- Pairing ≠ sign-in (device key only, by server design); guest-local
  capture, passkey claim, spoken answers, and APNs remain unbuilt —
  R05/R18 minute-0/modality objections shrink, not close.
- Timetable inference proposals (AU API) have no iOS card yet; the
  demoted manual form is the correction path until then.
- No real-device, OCR, Keychain, or live-server verification.
