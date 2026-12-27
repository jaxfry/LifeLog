# LifeLog for iPhone

Native SwiftUI client for automatic, privacy-filtered, offline-first LifeLog
collection. The app targets iOS 18 and builds with Xcode 26.

## Run

1. Open `LifeLog.xcodeproj` in Xcode.
2. Select your personal development team for the LifeLog target.
3. Enable HealthKit, Push Notifications, and Background Modes (`Audio`,
   `Location updates`, `Background processing`, and `Remote
   notifications`) in Signing & Capabilities. Push needs a paid
   developer team and server APNs settings (`APNS_ENABLED` + `.p8` key,
   see server config); without them the app still works with local
   alerts only.
4. Install on your iPhone. Pair it: on a signed-in device make a pairing
   code, then in the app open **Settings → Connect LifeLog → Scan pairing
   code** and confirm the matching digits on the other device. Pairing
   lets this phone upload captures; sign in once as well to see shared
   memories, commitments and questions. Use HTTPS for a remote server.
   The phone's loopback address points to the phone itself. Local networking
   is enabled in the app's transport settings.
5. Photograph something or say it from Today or Capture — no forms first.
   The receipt means it is saved; put your phone away. Follow the
   [continuity pilots](../docs/CONTINUITY_PILOTS.md) to check upload,
   review, recall and local reminders.

School is never set up by hand: it stays off until captures show it is
part of your life, then LifeLog proposes it once (Right / Wrong / Not
now). Adding something due needs only a title; the class is optional.
Automatic collection is one plain decision in Settings (calendar,
reminders, movement, phone state); location, health and contacts stay
opt-in. A class recording is segmented and encrypted locally. Related
artifacts keep the same capture ID and their audio offsets.

## Automatic collection

Automatic photo-library sync is removed. Photos are preserved only when you
explicitly take, select, or upload them; no library scan or full-library permission
is requested. Previously queued library metadata is excluded from upload; the
server also ignores this removed signal type from older clients.

- Core Location visits and significant-change monitoring; optional precise
  background trails.
- Core Motion classification with six-hour backfill plus pedometer summaries.
- HealthKit observer queries and background delivery for steps, heart rate,
  active energy, distance, sleep, and workouts.
- EventKit calendar and reminders, refreshed on store changes.
- User-approved Contacts identity metadata and Contacts-store changes.
- Connectivity, battery, charge, low-power, and thermal transitions.
- Batched signal transport, background-safe resumable artifact upload, and
  server-side SHA-256 verification before local originals become eligible for
  retention cleanup.

Audio recording is user-initiated because iOS does not permit a hidden
always-on microphone daemon. Once initiated, the `audio` background mode and
`AVAudioSession` allow it to continue while the screen is locked or another app
is foregrounded, subject to interruptions and system policy. Long recordings
roll into five-minute finalized segments sharing one capture identity; completed
segments are encrypted immediately and unfinished files are recovered on launch.

## Privacy and durability

Queue metadata is stored as an append-only encrypted journal, and artifacts are
AES-GCM encrypted in bounded 2 MB pieces using a device-only Keychain key. Files
also use iOS Data Protection and remain available after first unlock so
background delivery can append and synchronize them. Text exclusions and
redaction run before queue admission; binary originals are encrypted but are not
silently rewritten. Retry state and stable idempotency IDs are persisted locally.

See [`../docs/IOS_CLIENT_UX.md`](../docs/IOS_CLIENT_UX.md) for the complete UX
contract and operating-system boundaries.
