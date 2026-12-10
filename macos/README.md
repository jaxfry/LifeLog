# LifeLog for the Mac menu bar

A native Swift 6 / SwiftUI client for macOS 15+. It replaces the Mac collector
runtime with built-in collection, an encrypted outbox, and a small menu bar panel.
No ActivityWatch service, Python client process, or downloadable client extensions.

## Collected data

| Source | What is preserved | Timing |
|---|---|---|
| App/window activity | App name, bundle ID, window/document title, available document URL, observed start/end and duration | App activation and AX focus notifications, with a 2-second fallback |
| Active/AFK | Input-idle state, configurable idle threshold, interval boundaries computed from last-input time | Every 2 seconds; default threshold 60 seconds |
| Session suspension | Observed sleep/display sleep/session inactivity and resume interval | Workspace notifications |
| App document context | Exposed static text and document text areas, app/window/document identity, source/coverage | On focus changes and a 5-second fallback; unchanged content suppressed |
| Browser context | URL, title, visible page text, tab/navigation changes, audible state | Companion reacts to navigation/DOM/scroll/focus; 2-second text coalescing, 10-second heartbeat |
| Browser media | Audible browser intervals, kept separate from input-active time | Browser events and heartbeats; also preserved while input-idle |
| Visual text fallback | OCR of a specifically selected foreground-app window, when AX text is missing | Optional; at most once per 10 seconds, or app change; deferred in Low Power Mode |
| Folder documents/photos | Original PDFs, TXT/Markdown, PNG/JPEG/HEIC files and revisions from chosen folders | Roughly every minute, after two stable scans |
| Intentional capture | Quick notes with restored drafts, selected photos/files, drag-and-drop originals | Immediately committed locally |

App tracking is global by default. There is **no app allowlist setup**. Exclusions
are optional; password managers and LifeLog itself are excluded. Accessibility
permission unlocks window and document context. Without it, app identity and idle
state still work. Text field/password subtrees are omitted; document text areas
can include unsaved writing and are labeled as observed source context, never
proof that something was saved, sent, submitted, or authored by the user.

App activity and idle checks run independently of networking. Short visits are not
discarded. Long intervals are checkpointed in minute segments. A write-ahead
activity state makes queued intervals and the current cursor recoverable together.
Restart/stall gaps remain unknown instead of being credited as activity. Graceful
Quit flushes the current interval and draft. AFK means **no input**, not proof of
absence; audible browser media is a separate observation, not a reason to invent
keyboard activity. Lock-screen identification is best effort (session/display
signals and loginwindow), not a guaranteed public macOS lock API.

## Build and connect

```sh
# Use full Xcode if standalone Command Line Tools report missing macro plugins.
DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer bash macos/scripts/build.sh
open macos/dist/LifeLog.app
```

The output is a local ad-hoc-signed build. Use `LIFELOG_SIGNING_IDENTITY` for a
stable Developer ID signature. Public distribution still needs notarization.
Move the app to Applications before using Launch at login. Updating an ad-hoc
signature may require regranting Accessibility/Screen Recording access.

In **Connection**, enter your server's root HTTPS URL and a device API key from
LifeLog Settings → Devices. Localhost HTTP is supported for development. Keys live
in Keychain. Deploy the included `server/extensions/com.lifelog.macos` normalizer
and restart the server for native activity/browser/context events. This is a
server adapter only; the client never loads plugin code. Existing capture APIs
handle notes/photos/files.

## Browser companion

Native Accessibility already collects browser window and exposed document context,
including available AX URLs. The companion supplies reliable tab identity and
structured visible DOM text for Chromium-family and Firefox browsers.

1. In Sources, click **Show browser companion files**. Both builds are bundled
   inside the app, under `Contents/Resources/BrowserCompanion`.
2. **Chrome/Brave/Edge/Chromium:** open the browser's extensions page, enable
   Developer mode, choose Load unpacked, and select the `Chromium` folder.
3. **Firefox/Zen development:** open `about:debugging#/runtime/this-firefox`, choose
   Load Temporary Add-on, and select `Firefox/manifest.json`. Persistent Firefox
   distribution requires Mozilla signing; this development load expires on restart.
4. Click the companion icon. Copy the pairing code from LifeLog Sources and paste
   it into the companion's connection page. Switch to a normal web page; Sources
   displays the connection state. Existing pages may need reloading after install.

The companion posts only to `127.0.0.1:47831` with a random pairing token. The
listener binds loopback, rejects ordinary website origins, bounds payload sizes,
and checks freshness. Page scripts do not receive the pairing token. Background
and private tabs are ignored. Excluded domains send only an exclusion signal so
native capture can suppress that focused page. Common credential query parameters
and fragments are removed from companion URLs. Editable DOM fields are omitted.
The native AX fallback cannot guarantee private-mode detection in every browser;
known private-window titles are excluded. Safari currently uses native AX/OCR,
not a packaged Safari Web Extension. Cross-origin frames, restricted browser pages,
and canvas-only content may have incomplete DOM coverage.

Content is observed text, not proof of reading or comprehension. Native document
text can include drafts. OCR records explicitly say pixels were discarded; they
do not claim to preserve an original image. LifeLog's own pages are excluded from
content acquisition when recognized, avoiding assistant-output feedback loops.

## Quiet operation

The menu bar stays small: capture, source controls, connection, pending status,
pause, and launch at login. No per-observation notifications or UI-generated AI
summaries. Pause stops automatic acquisition; pending originals continue syncing.
Source removal affects future acquisition, not uploaded history. Server processing
uses LifeLog's shared memory and evidence pipeline.

Files are capped at 25 MB, folder scanning at 500 direct entries / ten hashes per
pass; use focused folders. Folders do not recurse. This is selected photo-file
capture, not a Photos-library crawler. No microphone, Calendar/Reminders, email
account crawler, clipboard history, or raw keystroke logger is included.

Queue records and originals are AES-GCM encrypted. Uploads use resumable 1 MB
chunks, stable capture identities, retry backoff, and server hash verification.
Unchanged context is deduplicated separately from activity occurrences. Browser
runtime coverage, OCR quality, and energy use still require hands-on measurement;
a native language alone does not guarantee battery performance.

## Legacy migration

Let the old client's queue sync first. Then stop its launch agent if installed:

```sh
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lifelog.client.plist"
```

Move the old plist out of LaunchAgents before the next login. The new app does not
silently migrate/delete legacy queues or alter ActivityWatch's own startup settings.

## Verification

```sh
DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer swift test --package-path macos
node --test macos/BrowserCompanion/background.test.cjs
cd server
uv run pytest tests/test_macos_source.py -q
```

Native tests exercise AFK boundaries, short app visits, unknown gaps, encrypted
recovery, folder deduplication, upload recovery, and the real loopback bridge's
origin/token checks. Companion tests exercise focus/private-tab policy, exclusions,
URL handling, and stale navigation. Server tests verify duration/context provenance.
Actual browser installation and permission-dependent sensor behavior have not
been interactively verified here; UI automation access to LifeLog was unavailable.

Current validation: 12 native tests, 4 browser-companion tests, and the complete
server suite (551 passed, 26 skipped). The release bundle passes signature
verification; the bundled companion files match the tested source files.
