# LifeLog for Mac: architecture and collector research

Research date: 2026-10-24. Status: proposed product and technical direction; no client replacement implemented.

Revised after a second product/API audit. The detailed [automatic context and evidence contract](MACOS_CONTEXT_CAPTURE.md) defines the content-acquisition workflow, API limitations, source coverage and acceptance scenarios. Automatic content memory is part of the core product once enabled; app-duration tracking alone is insufficient.

## Recommendation

Build a native **Swift app with SwiftUI for the interface and AppKit/Application Services for desktop integration**. Use Swift 6 language mode with concurrency checking, a transactional SQLite outbox, Keychain credentials, native networking, and compiled first-party collectors. Distribute a Developer ID signed, hardened, notarized app directly. Start with one resident user-session app; add narrowly scoped companion executables only where the browser or an established isolation need requires them.

The product should be the Mac entry point to LifeLog: automatic desktop activity and content memory, effortless intentional capture, the shared timeline and assistant, and clear control over what leaves the device. Once enabled, useful document/page/conversation context is captured during ordinary use through supported Accessibility, browser/document acquisition and selected visual fallback. A menu bar panel provides immediate access; a proper native window supplies Today, Ask, Inbox, capture history, Sources, and Settings.

Replace ActivityWatch completely in the new Mac client. Do not retain an ActivityWatch runtime, importer, or compatibility mode in the new application. Remove the extensible desktop-client architecture: collectors are built-in, reviewed Swift code shipped with app releases, with settings to enable them. Preserve LifeLog's existing Python server and shared memory architecture. The existing server's adapter infrastructure is a separate concern from the retired desktop plugin runtime.

User scope clarification: one integrated Mac app owns collection. Browser extensions and editor bridges, where required for reliable source access, are fixed first-party integration components rather than downloadable LifeLog client plugins. They must be packaged and managed as part of the product; do not imply browser-native APIs can all be accessed inside one process.

**Swift is the right fit, but changing languages does not establish a battery improvement.** The principal design change is from repeated polling and subprocess orchestration to notifications, bounded fallback sampling, batched durable writes, and scheduled networking. Apple identifies timer-driven wakeups as an energy cost and recommends event notifications and economical timers. The gain must be measured against both the current LifeLog client plus ActivityWatch and ActivityWatch alone. [Apple: minimize timer usage](https://developer.apple.com/library/archive/documentation/Performance/Conceptual/power_efficiency_guidelines_osx/Timers.html)

Numbers below are proposed budgets and starting settings, not benchmark results. API limitations are distinguished from architecture recommendations. This research uses current primary documentation and inspected repository code; it includes no runtime permission, power, or collector prototype results.

## Repository findings that change the design

Inspected the working tree, including its uncommitted changes. These observations concern the current files, not an assertion about a released build.

| Finding | Evidence | Consequence |
|---|---|---|
| A native Apple client already exists | `ios/LifeLog/` includes SwiftUI, `APIClient.swift`, `PrivacyEngine.swift`, `LocalVault.swift`, `KeychainStore.swift`, and upload code | Extract tested, platform-neutral pieces into Swift packages instead of creating a second unrelated Apple stack |
| Desktop shell is a Python tray app | `lifelog_client/main.py`; one-second scheduler loop, background sync thread | Replace the shell and lifecycle, not just its collector script |
| ActivityWatch is a second local service dependency | `lifelog_client/extensions/com.lifelog.aw/collector.py` polls localhost every ten seconds | Native collection can remove a service, HTTP polling, and duplicated storage from the normal install |
| ActivityWatch cursor and queue commits are separate | Collector advances the cursor after polling, including skipped bucket failures; saves after emitting JSON to stdout | There is no atomic guarantee connecting source progress to the durable client queue; redesign ownership and acknowledgments |
| Sync behavior has correctness gaps | `core/sync_engine.py` resets backoff after `_sync_batch()` returns, including handled network failures; auth failure sets `running = False` without setting the loop's stop event | Model retries and authentication as explicit persistent states |
| Device credentials are ordinary JSON | `core/config.py` writes the API key into `~/.lifelog/config.json` | Move credentials to Keychain; isolate them by server and account |
| Collectors are downloaded executable Python | `core/extension_manager.py` downloads ZIPs and launches scripts with device credentials in the environment | Ship reviewed collectors in the signed app; server configuration should be declarative data |
| Quit/restart behavior is not coherent | Quit does not stop collector processes; collector monitor always attempts restart; launch-agent setup uses `KeepAlive` | Define window close, Quit, login start, crash recovery, and pause separately |
| Observation ingestion already exists | `server/app/api/ingest.py`; device auth; `extension_id`, payload and client timestamp/timezone; 60 requests/minute | Reuse as an initial transport with a new versioned native observation normalizer |
| Current deduplication is not a generic record acknowledgment protocol | `services/ingestion.py` hashes payloads; semantic fingerprints apply to top-level typed payloads | Freeze retry payloads and add per-record identity before relying on arbitrary rebatching |
| Intentional capture has a richer path | `api/captures.py` supports notes, drafts, upload sessions, offsets, completion, content hashes and privacy | Notes/files/audio should use Capture APIs rather than masquerading as usage observations |
| Pairing is not consumer onboarding yet | `api/devices.py` registration requires `get_current_superuser`; iOS API code also distinguishes device credentials from account bearer auth | Browser-based device authorization and account-session handling require server work |
| Existing normalization discards some derived records | `server/extensions/com.lifelog.aw/processor.py` skips raw events shorter than five seconds | Do not inherit that filter into the native format; preserve short observations and suppress visual noise separately |

These are reasons for a coordinated client/contract redesign. This document does not modify existing client, server, or iPhone behavior.

## Language and framework decision

| Candidate | Strength for LifeLog | Cost for this Mac product | Decision |
|---|---|---|---|
| Swift + SwiftUI + AppKit | Direct Apple API access; native controls and lifecycle; reuse with the existing iPhone client; compiled code | macOS-specific UI and collector implementation; careful handling of C/CF APIs and concurrency | **Use** |
| Rust collector + Swift UI | Strong systems language, useful for a genuinely shared cross-platform engine | FFI and ownership boundary; desktop APIs still need Apple-specific work; extra build/debug surface | Reconsider when a measured subsystem or funded Windows/Linux roadmap justifies it |
| Rust + Tauri | Reuse React skills and web components; system WebView rather than a bundled browser engine | WebView UI plus native collector bridge; two UI stacks; limited iPhone Swift reuse | Reasonable cross-platform alternative, weaker fit for the stated Mac-first objective |
| TypeScript + Electron | Broad desktop ecosystem; easiest reuse of existing web presentation | Chromium/Node runtime and process model are extra machinery for an always-resident collector; native integrations still required | Do not choose for this product |
| Dart + Flutter | Compiled application and shared cross-platform UI | Another language/toolkit; Mac integrations need platform code; existing Apple code reuse is weaker | Do not choose for this product |
| Python | Existing implementation and rapid iteration | Runtime/dependency packaging, native bridging and lifecycle work remain | Retain for the server and compatibility tools |
| Objective-C | Excellent legacy Cocoa interoperability | Less attractive default for a new SwiftUI product | Use only for a small bridge if required |

This ranking is an engineering judgment, not a measured energy ranking. Tauri explicitly uses a Rust core and separate WebView processes; Flutter supports native macOS builds with platform-specific configuration; Electron's own guidance stresses profiling rather than assumptions about performance. [Tauri process model](https://v2.tauri.app/concept/process-model/), [Flutter macOS guidance](https://docs.flutter.dev/platform-integration/macos/building), [Electron performance guidance](https://www.electronjs.org/docs/latest/tutorial/performance)

Use the supported stable Xcode/Swift toolchain at implementation time, pin it in CI, and enable Swift 6 concurrency checking. Actors protect mutable collector/store state, but actor isolation does not make operations atomic across `await`: queue selection, leasing, and state transitions still need transactions. Avoid hiding blocking Accessibility calls on the main actor. [Swift data race safety](https://www.swift.org/migration/documentation/swift-6-concurrency-migration-guide/dataracesafety/)

Proposed minimum: **macOS 15**, with native Apple silicon builds as the primary performance target. This is a support-scope choice, not a requirement imposed by basic app/window tracking. Audit actual target devices before locking it; support macOS 14 if needed, with newer capture APIs availability-gated. Decide Intel distribution explicitly rather than shipping Rosetta-dependent collector components accidentally.

## Product experience

### First launch

1. Move one app to Applications and open it. No terminal, Python environment, localhost service, or manual API-token copying in the normal path.
2. Enter or discover the user's LifeLog server. Display the exact destination and connection state. Allow a clearly labeled local capture trial before connecting.
3. Connect in the browser and approve this Mac. Return a short-lived, single-use authorization result; exchange it for scoped credentials stored in Keychain. Do not place a long-lived API key in a callback URL.
4. Explain automatic desktop memory with a live preview: app activity, document/page text and optional visual fallback. After setup it runs automatically; manual saving is not required for each memory. Support a reduced metadata-only mode.
5. Request Accessibility for supported content, screen permission for enabled visual fallback, and browser/source permissions where useful. Ask when the benefit is visible. Skipping a capability leaves the rest usable and shows accurate coverage.
6. Offer Start at Login as an explicit setting. Show permission/login-item health afterward instead of repeatedly prompting.
7. Demonstrate one capture and show `Saved on this Mac` after durable local persistence. Distinguish `Uploaded` from `Processed`.

`ASWebAuthenticationSession` is an appropriate native entry point for the browser authentication flow; it does not supply LifeLog's missing server authorization protocol. [Apple web authentication sessions](https://developer.apple.com/documentation/authenticationservices/aswebauthenticationsession)

### Menu bar panel

Show `Collecting`, `Paused until …`, or `Needs attention`, the current app/site when allowed, and a compact sync state. Actions: quick note, save link/file, start recording, open LifeLog, pause for a duration, pause until resumed, exclude this app/site, and Quit LifeLog. Labels and VoiceOver must distinguish collection from sync.

Pause stops new automatic acquisition immediately. Already saved items continue syncing unless the user also pauses uploads; make that consequence visible. `Keep local` is a different policy and must never silently turn into upload-later. Window close leaves collection running; **Quit stops collection**. Login start resumes only according to saved user settings. An updater/browser host must not unexpectedly revive collection after Quit.

SwiftUI's `MenuBarExtra` supports a persistent menu bar control and a panel-like window style. Its documented lifecycle for menu-bar-only apps also makes a deliberate app/window lifecycle necessary. [Apple MenuBarExtra](https://developer.apple.com/documentation/swiftui/menubarextra)

### Main window

- **Today:** shared timeline, current observed context, capture entry point, relevant next action, and capture coverage. Local unsynced records appear immediately; server identity reconciles them without duplicated rows.
- **Ask:** the same evidence-backed LifeLog assistant and conversations as the other clients. Native rendering, streamed responses where the server supports them, cancellable requests, inspectable citations. `Ask about this` freezes the last external app context before LifeLog takes focus and uses a fresh, identified snapshot rather than waiting for routine sync.
- **Inbox:** the existing user-facing review queue. Permission and network problems belong in Settings/status, not as invented memory decisions.
- **Captures:** inspect originals, upload/processing state, retry, export, privacy and deletion. Search has an explicit offline limitation rather than implying full server memory exists locally.
- **Sources and Settings:** connected sources, collection toggles, exclusions, permissions, login behavior, storage/retention, server/account, updates, and diagnostics.

Use keyboard navigation, configurable shortcuts, VoiceOver, system appearance, Reduce Motion, native text editing, and a resizable window. A global quick-capture shortcut should be registered through a suitable shortcut API; do not introduce a global keystroke monitor solely to detect that shortcut. Capture UI never requires selecting an extension, entity, or Life Area first.

### Privacy controls as everyday UX

Provide app exclusions by bundle identifier, domain exclusions, metadata-only mode, private-browser exclusion, pause, and a preview of exactly what will upload. Content mode needs useful source identity and a safe reopen URL; domain-only is a reduced mode. Strip secrets/tracking fields before persistence, while preserving allowlisted document identity fields or an opaque identity so distinct web documents are not conflated.

Private browsing needs a coordinated policy: an extension that lacks private-window access cannot identify a private window for the native title collector. In browser-extension mode, suppress native browser content until a permitted matching browser context is established. A native-only browser source needs tested private-state handling; when that cannot be established, retain at most allowed app-level activity. Apply the same decision to AX, screenshots and OCR. Never claim automatic private-window protection from title matching.

`Delete locally`, `Delete everywhere`, `Stop collecting`, and `Keep local` have different effects. A recent-time-range deletion feature must cover pending uploads and already synced server records, with durable tombstones and propagation to derived memory. Until the server supports observation-range deletion, label the available scope accurately.

## Architecture and ownership

### Fit to the LifeLog product model

| Concern | Category | Owner |
|---|---|---|
| Desktop app/window observations; manual note, file, audio and screenshot capture; local privacy and reliable sync | Capability | LifeLog base with macOS implementations |
| Historical ActivityWatch data already preserved by the server | Existing evidence | Remains in shared memory; no new Mac-side ActivityWatch collection or import |
| Browser, editor, selected folders, Calendar acquisition | Source-specific acquisition adapters feeding base contracts | Small collectors with bounded schemas |
| School/Work views, contextual suggestions, scoped assistant entry points | Life Area | Shared server model and presentation |
| Duration math, reconciliation, memory extraction, commitments and actions | Shared deterministic/intelligence services | Existing LifeLog server |

A Mac collector observes an app or document; it does not establish that a task is complete. Idle means lack of input according to a policy, not proof the user stopped reading. A calendar event is scheduled context, not proof of attendance. This preserves `PRODUCT_MODEL.md` and `INTELLIGENCE_LAYER.md`.

### Process model

Start with **one resident, non-root app in the logged-in GUI session**. SwiftUI scenes are thin views over long-lived services; closing a window does not destroy the collector coordinator. Keep collectors as compiled modules, not one process per sensor. No permanent local HTTP server is required.

Add a small signed native-messaging host when Chromium/Firefox requires it, and a Safari extension target for Safari. Those are actual platform boundaries. An XPC worker is justified later if blocked Accessibility requests or expensive media work demonstrably affect capture/UI responsiveness. A root daemon cannot substitute for the user's GUI session and TCC grants.

Direct distribution with Hardened Runtime is the recommended baseline. App Sandbox is separate from Hardened Runtime; Apple documents restrictions on assistive Accessibility use and arbitrary Apple Events in sandboxed apps. Validate the intended AX reads in a signed spike and do not promise Mac App Store parity. Extensions may have their own sandbox constraints even when the containing app is distributed directly. [Apple sandbox restrictions](https://developer.apple.com/documentation/security/protecting-user-data-with-app-sandbox), [Apple Hardened Runtime](https://developer.apple.com/documentation/security/hardened-runtime)

Use `SMAppService.mainApp` for start-at-login rather than installing hand-written legacy launch agents. If later requirements demand a separately managed agent, design its identity, permissions, lifecycle, and IPC explicitly. [Apple main-app login service](https://developer.apple.com/documentation/servicemanagement/smappservice/mainapp), [modern helper service management](https://developer.apple.com/documentation/servicemanagement/updating-helper-executables-from-earlier-versions-of-macos)

### Suggested module boundaries

```text
macos/LifeLogMac/                 SwiftUI scenes + AppKit lifecycle adapters
macos/LifeLogMac/Collectors/      Workspace, AX, presence, power, native adapters
macos/BrowserHost/               Small signed browser transport executable
macos/SafariExtension/           Safari-specific packaging and bridge
apple/LifeLogCore/               Shared wire types, policy, outbox interfaces
apple/LifeLogAPI/                Typed capture/observation/account API clients
apple/LifeLogStorage/            SQLite outbox, encrypted payload/artifact storage
browser/                        Shared WebExtension logic + browser manifests
```

These paths are proposed. Keep packages few and cohesive. Extract iOS pieces behind tests incrementally; do not transplant the current large API client, iOS background scheduling, or vault implementation wholesale.

Service flow:

```mermaid
flowchart LR
    A[macOS notifications and bounded sampling] --> B[Collector coordinator]
    E[Browser and editor adapters] --> B
    U[Intentional capture UI] --> P[Local privacy policy]
    B --> P
    P --> V[Encrypted local records and transactional outbox]
    V --> S[Sync coordinator]
    S --> O[Observation ingestion]
    S --> C[Capture and artifact uploads]
    O --> M[Shared LifeLog evidence and memory]
    C --> M
    M --> R[Native Today, Ask and Inbox]
```

Use a serialized interval reducer, durable store, and one sync coordinator. AX callbacks carry a foreground-generation token so late results cannot attach one app's title to another app. Bounded queues and backpressure protect memory; a busy editor cannot spawn an unbounded task per title change.

## Collector feature plan

Priority means recommended delivery order, not an assertion that the user already uses every feature.

### Complete proposed collection inventory

The inventory describes the intended new client, not features already implemented. All acquisition uses built-in collectors; enabled scope and permissions remain user-controlled.

| Source | Data collected | Acquisition posture |
|---|---|---|
| Foreground applications | Bundle identity, app name, focus transitions and intervals | Automatic when collection is enabled |
| Focused windows/documents | Window title and focused-window transitions; document identity only when explicitly supplied by a supported integration | Optional Accessibility-backed metadata |
| Accessibility context | Focused element role, document identity, bounded foreground text/structure and useful selected/visible ranges | Core automatic desktop memory once enabled; explicit capture remains available |
| Device presence/session | Aggregate input-idle duration, active/idle transitions, session changes, sleep/wake; lock state only at verified quality | Automatic; no keystroke contents |
| Browser activity/content | Foreground URL/title, permitted page/viewport text and locators, navigation, document/profile identity where available, permitted media-playing state | Native supported coverage; richer fixed first-party browser integration where useful |
| Power and operating conditions | Battery/charging, Low Power Mode, thermal state | Change-based operational context; only synchronize useful approved observations |
| Connectivity | Online/offline and expensive/constrained network state | Operational context; no network-traffic contents or browsing reconstruction |
| Notes and links | User-entered text, pasted/selected material the user deliberately saves, links and capture timestamps | Intentional capture |
| Files | Selected/imported file bytes, type, hashes, timestamps and allowed metadata | Intentional capture |
| Microphone recordings | User-started audio, recording timestamps, segments and interruptions | Intentional capture |
| Selected folders/open files | New/changed eligible files, allowed metadata, extracted content and revisions within granted scope | Automatic source once enabled; distinguish displayed content from full file import |
| Calendar and Reminders | Selected calendars/lists, event/task content, revisions, cancellation and completion state | Optional built-in EventKit sources; reconcile with existing sources |
| Contacts | Approved identity fields and changes | Optional built-in source; identity hints, not automatic person merges |
| Photos library | Authorized asset metadata and selected media content/revisions | Optional built-in source; reconcile Mac/iPhone identity and cloud-only storage |
| Editors/projects | Workspace/repository/document identity, focus/save activity and allowed path metadata | Optional supported first-party integration; follow-on; source text excluded by default |
| Visual context/screenshots | Selected window/region images, local OCR and locators when needed | Integrated automatic fallback once enabled; image retention/upload are separate settings |
| Meeting/system audio | Selected process/system output, optional microphone and aligned recording metadata | User-started recording; explicitly enabled automatic session rules require supported detection |
| Location | Approximate Mac location with accuracy/time when available | Optional; runtime availability checks and reconciliation with phone observations |

OCR, transcription, summaries, inferred projects, activity categories and duration totals are processing outputs, not additional data sources. Email, chat, Canvas and remote accounts can contribute both foreground observed excerpts and stronger structured records from shared server sources. Observing a window does not connect its full account history. The broader optional inventory is researched in [the context contract](MACOS_CONTEXT_CAPTURE.md); no sensor or account is activated by this proposal. Continuous clipboard/key history and unrestricted disk scanning are not required for this workflow.

### Delivery scope

| Feature | Mechanism | Permission/constraint | Recommended scope |
|---|---|---|---|
| Foreground app | `NSWorkspace` activation notifications; initial/current-state read | Verify behavior in a signed build; app identity independent of title | First usable release |
| Focused window title | Foreground-app `AXObserver`; focused-window/title notifications and narrow reads | Accessibility; app support varies | First release, optional |
| Foreground content | Bounded AX traversal/range reads; app-specific accessibility negotiation | Accessibility; source coverage and draft/visible-state distinctions | Core complete vertical slice |
| Input idle/return | Aggregate elapsed-input-time query; bounded sampler | Verify TCC behavior by OS; no key content needed | First release |
| Sleep/wake and session availability | Workspace power/session notifications; startup reconciliation | Session switching is not synonymous with screen lock | First release |
| Lock/unlock | Isolated state adapter, cross-checked against idle/session signals | Reliable public support is an explicit prototype question | Release gate for accurate lock claims |
| Browser context | Native AX baseline; WebExtension content/navigation acquisition for stronger coverage | Browser-specific support, private-state handling, host permissions | Core workflow for the primary browser; then expand |
| Quick note/link/file | Native editor, drag/drop, open panel, share/service integrations | Explicit user action | First release |
| Manual audio | AVFoundation; durable recorded chunks | Microphone | First release after core capture/sync works |
| Visual fallback/OCR | Filtered ScreenCaptureKit image/stream + bounded Vision OCR | Screen permission, content alignment, separate image policy | Integrated with core content capture when enabled |
| Selected-folder ingestion | FSEvents + bounded reconciliation; file settling and hashes | User-selected scope; TCC may apply to protected folders | Follow-on source |
| Calendar/Reminders context | EventKit changes + bounded fetch windows | Appropriate full access for reading | Optional built-in sources; avoid duplicate acquisition |
| Editor/project context | VS Code or other explicit editor adapter; workspace/document identifiers | Editor integration and path privacy | High-value follow-on source |
| Meeting recording | Microphone + Core Audio process taps or suitable ScreenCaptureKit audio | Separate permissions, clock alignment, supported session detection | Built-in capability; automatic rules need explicit enablement |
| Contacts/Photos/location | Native frameworks with source change handling | Source-specific access, cross-device identity and runtime availability | Optional sources in the complete architecture |
| Continuous video/audio and clipboard history | Broader recording than context snapshots | Different energy/storage/retention requirements | Separate product mode if justified |

### Foreground apps and windows

On activation, persist an app transition using bundle identifier, display name, collector version, and observation timestamps. Attach only to the new foreground process. Observe focused-window changes and the focused window's title changes, detach old observers, and take a short debounced sample. In content mode, traverse only relevant foreground subtrees under the coordinator's explicit budget and coverage contract.

AX notifications are not universally supported. Record that condition and use a measured fallback for only the current eligible app; starting candidate: a five-second tolerant check, disabled while paused/session-inactive. Do not poll every running app. Bound AX IPC timeouts, move synchronous reads off the UI thread onto a controlled execution context, and back off for unresponsive apps. [Apple AX notification registration](https://developer.apple.com/documentation/applicationservices/1462089-axobserveraddnotification), [AX messaging timeouts](https://developer.apple.com/documentation/applicationservices/1459345-axuielementsetmessagingtimeout)

Browser titles need the stricter extension-aware policy above. Excluded apps are filtered before title acquisition where possible; redaction happens before durable storage and debug logging. Distinct short transitions remain evidence even if the timeline UI groups them.

### Accessibility as a richer context source

Accessibility is more than a window-title mechanism. A built-in read-only collector can query supported foreground elements for role, title, document URL, selected text, text value, and visible character ranges. Actual support varies by app and element; the presence of an attribute API does not guarantee content access or visibility. A text value may contain more than the visible viewport. [Apple attribute definitions](https://developer.apple.com/documentation/applicationservices/carbon_accessibility/attributes), [visible text range](https://developer.apple.com/documentation/applicationservices/kaxvisiblecharacterrangeattribute), [attribute read failures](https://developer.apple.com/documentation/applicationservices/1462085-axuielementcopyattributevalue)

The normal enabled desktop-memory mode includes automatic bounded foreground-content capture for supported apps. Metadata-only is a reduced mode, and Save Selected Text adds intentional capture. Content acquisition must assess whether actual document/conversation regions were recovered; a menu/title alone is insufficient. Do not interpret accessible text as proof of reading, authorship, sending, or saving.

Read only approved foreground subtrees, cap nodes/characters/time, debounce notifications, deduplicate content, and preserve acquisition timestamps and app/document provenance. Apply private-browser and excluded-app policies before content acquisition; skip secure input and uncertain sensitive fields rather than relying on perfect secret detection. Do not traverse or serialize the whole desktop continuously. AX content capture has its own measurable IPC/CPU cost and does not establish a battery advantage over other methods without testing.

Accessibility also exposes action/mutation APIs; this collector does not edit content or operate UI controls. Electron's documented `AXManualAccessibility` exposure handshake is a narrowly specified compatibility exception, described in [the context contract](MACOS_CONTEXT_CAPTURE.md). Any later app-control capability needs a separate typed action boundary and user authorization. Browser/editor integrations remain useful for structured identities and private-mode handling even where AX text is available.

### Presence, idle, lock and sleep

Use `CGEventSource.secondsSinceLastEventType` to query aggregate elapsed input time. Do not record keys, mouse positions, or click streams. Begin with a five-second tolerant sampler only while applicable; measure whether a more adaptive schedule actually improves energy without missing returns. A timer-free idle detector is not a research conclusion here. [Apple elapsed-input API](https://developer.apple.com/documentation/coregraphics/cgeventsource/secondssincelasteventtype(_:eventtype:))

Store observed input state separately from inferred engagement. A three-minute idle threshold is a configurable initial policy for ActivityWatch familiarity, not a universal truth. Preserve the last-input estimate, threshold, detection time, and policy version so server duration calculations can be explicit about whether grace periods count.

Session inactivity, display sleep, system sleep, and lock are different states. `sessionDidResignActiveNotification` documents session switching; it is insufficient evidence of an exact lock event. ActivityWatch's macOS implementation currently checks `CGSSessionScreenIsLocked` in a CoreGraphics session dictionary. The function is documented, but that named lock key is not established as a supported contract by the Apple documentation reviewed here. Treat use of it as a compatibility dependency, isolate it, and expose unavailable/uncertain state if it fails. Never turn a missing key into a claim of guaranteed unlocked state. [Apple session notification](https://developer.apple.com/documentation/appkit/nsworkspace/sessiondidresignactivenotification), [Apple session dictionary](https://developer.apple.com/documentation/coregraphics/cgsessioncopycurrentdictionary()), [ActivityWatch macOS implementation](https://raw.githubusercontent.com/ActivityWatch/aw-watcher-afk/master/aw_watcher_afk/macos.py)

On sleep/session exit, close or suspend the active interval and persist locally without waiting for upload. On wake, re-read state; do not extend yesterday's foreground app across sleep. On crash/restart, preserve a coverage gap rather than inventing activity up to restart. Persist occasional open-interval checkpoints with bounded loss and uncertain tails; absence of a transition is not infinite proof of activity.

Use UTC instants for interchange, the IANA timezone for presentation, and a monotonic time source for elapsed time within an appropriate lifecycle segment. Test clock changes and sleep behavior of the chosen clock. Normalize database timestamps to the server's naive-UTC convention at the server boundary.

### Browser collection

Native AX can provide a useful supported-browser baseline; an extension is not a universal prerequisite. Where enabled, the first-party browser bridge supplies tab/document identity, URL/title, permitted page content, browser-window focus, navigation, profile identity where available, and media state. Reconcile it with native foreground state; an active tab in a background window is not foreground attention. Exact coverage and private-state detection require browser-specific tests.

`activeTab` gives temporary access after a user gesture; it does not support seamless automatic tracking on its own. Continuous URL/title metadata requires the appropriate `tabs` or host permissions. Content capture additionally uses permitted content scripts with bounded extraction and page lifecycle handling, as specified in [the context contract](MACOS_CONTEXT_CAPTURE.md). Handle the race where activation arrives before URL metadata, and never backfill a missing URL with a stale tab's value. [Chrome Tabs API](https://developer.chrome.com/docs/extensions/reference/api/tabs)

Use native messaging for Chromium/Firefox, with bounded message sizes, schema validation, allowed extension identifiers, and browser/profile session identifiers. The browser owns the host process lifecycle; keep it a transport bridge rather than a second independent collector. Browser payloads do not receive the device's server credential. Bridge to the resident app with authenticated local IPC; prove the sandbox/launch-service arrangement in the browser spike. [Chrome native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging), [Firefox native connections](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/runtime/connectNative)

Safari uses its containing app/native extension model and may need an App Group transport; it is not simply the Chromium manifest installed under another name. Verify extension signing/distribution and communication with the direct-download containing app before committing to full browser parity. [Apple Safari extension messaging](https://developer.apple.com/documentation/safariservices/messaging-between-the-app-and-javascript-in-a-safari-web-extension)

Private/incognito collection stays disabled; browsers that allow the extension to be enabled privately still need a hard exclusion in our implementation. URL policy removes credentials, tracking/secrets and disallowed internal/local paths while retaining explicitly safe document identity. Media-playing is a separate observation; it may qualify a reading/video episode but does not prove the user attended to it.

### Intentional capture and richer sources

Quick capture should save text, links and files immediately without classification. A user-triggered `Save selected text` or `Paste into note` is preferable to collecting the clipboard continuously. A screenshot or recording creates a normal Capture with artifacts and local retention policy. Microphone permission is requested at recording time; recording state must remain visible. [Apple macOS media authorization](https://developer.apple.com/documentation/bundleresources/requesting-authorization-for-media-capture-on-macos), [ScreenCaptureKit macOS sample](https://developer.apple.com/documentation/screencapturekit/capturing-screen-content-in-macos)

Selected-folder ingestion watches only chosen roots, waits for file writes to settle, excludes build/cache trees, and checkpoints after durable capture. FSEvents is a change signal, not a trustworthy per-file edit history: coalescing and dropped-event conditions require bounded rescans. Use hashes/resource identity to avoid reuploading unchanged content. Do not interpret a file change as user authorship or an actual submission. [Apple FSEvents](https://developer.apple.com/library/archive/documentation/Darwin/Conceptual/FSEvents_ProgGuide/UsingtheFSEventsFramework/UsingtheFSEventsFramework.html)

Calendar reads use EventKit and selected calendars; the authorization is full access even if LifeLog's implementation only reads. Prefer the existing canonical calendar source where available, rather than importing the same events independently from iPhone and Mac without reconciliation. [Apple EventKit access](https://developer.apple.com/documentation/eventkit/accessing-the-event-store)

Editor adapters are likely more useful for project context than repeated screenshots: workspace, repository identifier, focused document, and save events can be narrow observations. Keep source paths opt-in, do not collect source text by default, and use shared context classification on the server.

## Local persistence, sync and server contracts

### Local storage

Use SQLite with explicit schema migrations and a transactional outbox. GRDB is a reasonable Swift wrapper to evaluate and pin; avoid choosing SwiftData just to match the UI framework when the central problem is queue transactions, recovery, and record identity. Start with one writer; add read pooling only when useful. [GRDB repository](https://github.com/groue/GRDB.swift)

Suggested entities: observations, interval checkpoints, pending batches, artifacts, upload sessions, local policies, permission health, source checkpoints, and deletion tombstones. An observation and its pending delivery are committed together. Source progress never advances ahead of committed evidence.

For automatic content memory, distinguish context snapshots, immutable content versions and repeated activity occurrences as specified in [the context contract](MACOS_CONTEXT_CAPTURE.md). Link text and optional visual/audio artifacts by validated snapshot identity and acquisition bounds, not a nearest-timestamp guess. These are internal base contracts, not client extension points.

Encrypt sensitive observation payloads and artifacts with authenticated encryption and Keychain-held keys. SQLite is not encrypted merely because it is SQLite: either use a vetted encrypted database configuration or encrypt sensitive fields before binding them so the WAL never contains their plaintext. A practical initial design is GRDB/system SQLite for non-content queue metadata plus CryptoKit-encrypted payload blobs/artifacts; this still exposes some timing and queue metadata and must be described accurately. Never make a plaintext FTS index of titles/URLs by accident. Keychain failure must stop unsafe persistence and explain the problem; never silently create an unreadable throwaway vault. [Apple Keychain services](https://developer.apple.com/documentation/security/keychain-services), [Apple CryptoKit AES-GCM](https://developer.apple.com/documentation/cryptokit/aes/gcm)

Set and test SQLite durability explicitly. WAL with `synchronous=NORMAL` differs from `FULL` on power-loss durability. Measure write batching against the durability promise; do not say `Saved on this Mac` before the chosen transaction/file durability boundary. Manual captures and passive observations can have different bounded buffering policies. [SQLite synchronous behavior](https://sqlite.org/pragma.html#pragma_synchronous)

Define storage limits and retention for acknowledged records, unsynced evidence, local-only captures, and large media separately. Never silently purge unsynced captures when full. Show `Storage full — collection paused` with export/cleanup options. Deletion from SSD storage/WAL/backups is not a guaranteed secure overwrite; avoid promising physical erasure.

### Observation contract

Propose `com.lifelog.macos` with `lifelog.desktop.observation.v1`, keeping the naming and versioning separate from `activitywatch.raw.v1`. Native records are actual native observations, with an adapter into shared `app_usage`, `browsing`, and device-state semantics. Specify this contract before implementing either side.

Each record needs a stable observation ID, device identity, source/collector/schema version, stream/session ID, ordered sequence, observed UTC time, occurrence interval or transition time, timezone, quality/coverage, privacy-policy version, and narrow type-specific fields. Use optional fields only when observed; `unknown`, `excluded` and `unavailable` are distinct states. Do not send a made-up project, task, or document identity extracted from a title as a direct observation.

Prefer immutable transitions and finalized bounded intervals. If open-interval revisions are sent, define stable identity, revision ordering, supersession, and tombstones first. Use half-open intervals and deterministic intersection/union for durations: app/window and browser streams overlap and must not add into twice the actual device time. Keep simultaneous-device activity separate unless a documented cross-device attribution rule is requested.

### Transport and idempotency

Initial compatibility path: frozen payload batches through `POST /api/v1/ingest` and a server-side native normalizer. Retry the **same batch bytes/content**, not a newly composed batch with new IDs. The current endpoint hashes content itself; the desktop `X-Payload-Hash` header is not consumed by the inspected route. Do not implement competing Swift/Python JSON-hash algorithms and assume they agree.

Required hardened path: per-record identity plus per-record acknowledgment or an explicit batch contract with stable membership, duplicate acknowledgment and recovery rules. Current whole-payload hashing does not deduplicate one observation appearing in two differently formed batch arrays. Extend deterministic ingestion rather than creating another memory store. Add explicit limits on records, bytes and schema versions, and bind owner/device identity to authentication rather than trusting a JSON field.

Keep passive observation envelopes cheap: batch network requests and background interpretation separately. One sample must not trigger its own LLM request. Manual notes/files/audio use the existing Capture pipeline, idempotency keys, upload offsets and hash verification. The resumable protocol is LifeLog-specific; do not claim complete tus interoperability from an offset header.

Automatic text snapshots require source-observation provenance and structured evidence spans; do not send them through the user-authored note path. The second-pass audit identifies that path's explicit authorship assignment and the required snapshot/artifact/authority validation in [the context contract](MACOS_CONTEXT_CAPTURE.md).

`URLSession` supplies native connections; use a single sync coordinator, durable queue leases, retry jitter, `Retry-After`, server-aware reachability, and explicit handling for revocation, schema rejection and server upgrades. A satisfied `NWPathMonitor` does not establish that a self-hosted endpoint is reachable. `waitsForConnectivity` assists connection establishment but does not solve dropped connections or application-level retries. [Apple connectivity behavior](https://developer.apple.com/documentation/foundation/urlsessionconfiguration/waitsforconnectivity)

For a healthy connection, begin with 30–60-second observation upload batching; manual captures get an immediate opportunity. Backlog drains use bounded requests under the current rate limit. No timer polls the server when the queue is empty. Expensive/Low Data Mode networks defer large artifacts according to user settings. Handle VPN-only servers, reverse-proxy base paths, authentication changes, redirects without credential leakage, and intentional local-development HTTP explicitly; never globally disable TLS validation.

### Server changes needed for the intended UX

1. Browser-based device pairing with expiry, one-time exchange, owner-scoped registration and revoke/rotate controls. Avoid requiring superuser credentials in a desktop installer.
2. Capability/schema negotiation and a versioned native observation adapter. Compatibility errors should have a clear user recovery path.
3. Defined record acknowledgment/deduplication semantics, including rebatching and out-of-order revisions if used.
4. Separate account authentication for Ask/Inbox and scoped device upload credentials. Being able to upload is not authorization to read all memory.
5. Observation/capture deletion and privacy propagation, including pending/replayed data and derived evidence, before promising `Delete everywhere` for recent activity.
6. Coverage and health reporting so missing title/browser/lock observations are inspectable rather than interpreted as inactivity.

The server already has access/refresh-token endpoints in `api/auth.py`; reuse that foundation and its rotation semantics. The missing work is the native browser authorization/pairing flow and permission scope, not inventing an unrelated authentication system. Test simultaneous refresh attempts and server/account switching so one pending queue can never upload into another account.

## Battery and performance design

Subscribe to app/window/power changes; tolerate and consolidate the sampling that remains. Coalesce adjacent unchanged state without throwing away distinct evidence. Buffer small bursts and commit together, while honoring explicit save/durability guarantees. Keep rendering dormant when windows/panels are closed. Never refresh a hidden timeline once per second to animate a duration label.

Low Power Mode reduces discretionary sync and optional enrichment; thermal pressure can stop media processing. Keep basic event collection lightweight and record gaps if it cannot continue. Do not disable App Nap for the entire application or hold an idle-sleep assertion to keep the collector alive. Verify actual notification/sampling behavior while the app is backgrounded instead of promising uninterrupted precise timing. [Apple power/thermal guidance](https://developer.apple.com/documentation/xcode/responding-to-power-notifications), [Apple App Nap guidance](https://developer.apple.com/library/archive/documentation/Performance/Conceptual/power_efficiency_guidelines_osx/AppNap.html)

Keep general-purpose model loading and unnecessary repeated enrichment out of the resident baseline. Evaluate bounded local Vision OCR as part of enabled visual fallback, including its effect on coverage, image transfer and battery. Shared server services still own memory interpretation and policy. Local work needs cancellation, concurrency limits and power/thermal controls. Background maintenance can use `NSBackgroundActivityScheduler`; its scheduling is discretionary, so it cannot guarantee exact sample or upload deadlines. [Apple background activity scheduling](https://developer.apple.com/library/archive/documentation/Performance/Conceptual/power_efficiency_guidelines_osx/SchedulingBackgroundActivity.html)

Provisional acceptance budgets, to refine after the first signed prototype:

| Scenario | Initial target or invariant |
|---|---|
| Metadata collector resident, app idle and synced, UI closed | Average CPU below 0.5% of one core over a controlled 30-minute run; resident footprint below 100 MB as a starting target; content/OCR/audio modes require separate measurements |
| Wakeups | No one-second scheduler, no local HTTP polling, and no per-keystroke callback stream; attributable collector wakeups roughly within a one-per-second average budget at idle, investigated by source |
| Continuous app/browser transitions | Measured p95 activation boundary error below one second in the supported test matrix; separately report AX debounce/unsupported cases |
| Idle transition detection | Within sampler interval plus documented tolerance; occurrence-time estimate distinguished from detection time |
| Empty queue | No periodic ingest traffic |
| Offline for 24 hours | Bounded memory, recoverable on-disk backlog, no lost acknowledged local saves |
| Sleep/wake | No attributed foreground time spanning sleep; no prevent-sleep assertion |
| Manual note capture | Durable local save normally within 200 ms for a small note on reference hardware; no network dependency |
| Quit | All first-party collection stops; no collector/helper restart until an authorized launch |

The CPU/memory targets are not battery guarantees. Reference hardware, OS, compiler, measurement tools, settings and workloads must accompany any result. Include browser host/extension and induced WindowServer/server networking work when comparing designs, not just the Swift process.

Benchmark four configurations: no collector, ActivityWatch alone, existing Python LifeLog client plus ActivityWatch, and native LifeLog. Use matched workloads, brightness, network conditions, battery/power source, thermal state and release builds. Repeat trials in varied order. Test coding, browsing, reading without input, media playback, rapid switches, idle, lock, sleep, offline and backlog upload. Report distributions, total process-tree resources, wakeups, bytes/disk writes, and missing observations. Instrument with signposts and supported Instruments templates; use Power Profiler only where the tool/hardware/OS supports it. Do not turn a few minutes of battery-percentage change into an all-day battery claim. [Apple performance measurement](https://developer.apple.com/documentation/xcode/improving-your-app-s-performance/), [Apple power profiling](https://developer.apple.com/videos/play/wwdc2025/226/)

## Distribution and trust

Ship a signed, notarized app/DMG with stable bundle/signing identity so permissions survive normal upgrades where macOS permits. Collectors are part of reviewed releases. Server-side configuration can select capabilities, intervals and declarative mappings within validated limits; it cannot download executable collectors or supply shell commands.

Use Sparkle for direct-distribution updates, with HTTPS, signed update archives, protected signing keys, clear release notes, and safe persistence before restart. Pin and audit dependencies. Preserve queued data across update/migration failure and prevent downgrade into an incompatible local schema. [Sparkle update documentation](https://sparkle-project.org/documentation/)

Separate this user's self-hosted server from the software publisher's update authority. Do not let a paired server silently replace the executable update feed. Diagnostics are opt-in and redact credentials, titles, URLs, file paths and captured content by default; operational logs should contain identifiers/counts, not raw observation payloads.

Permission health is per capability: available, not requested, denied, revoked, unsupported, temporarily failing. Read the actual state when returning from Settings. A signed-build installation/update/permission matrix is essential; `swift test` cannot validate TCC, browser packaging, or sleep behavior by itself.

## Migration and implementation order

### Gate 1: signed technical spikes

Build small, disposable probes before the production UI expands:

- Workspace activation and AX observation across Safari, the user's Chromium browser, Firefox if relevant, Finder, a document editor, VS Code and a deliberately unresponsive app. Measure notification support and fallback cost.
- Aggregate idle behavior and permission requirements on the supported OS range; lock/unlock via keyboard and Touch ID; fast user switching, display sleep, lid close and ordinary sleep/wake. Resolve the lock-support decision explicitly.
- Native browser messaging through real extension packaging, foreground/private-window filtering, extension restarts and app Quit. Prove the Safari transport separately.
- Transactional encrypted outbox and replay through the existing server, with crashes at commit/send/ack boundaries and differently formed batch retries.
- Instruments baseline versus the existing combined stack. Use results to adjust the performance budgets and minimum OS choice.

Each spike produces a short result, reproducible steps and a go/no-go decision. Do not hide unsupported behavior behind a success badge.

### Gate 2: dependable native foundation

Implement app lifecycle, Keychain, local policy, encrypted outbox, native observation schema/normalizer, retry state machine, login setting and capability health. Add browser pairing/credential scope on the server. Deliver a small native UI with setup, preview, pause, storage/sync state and quick note. Unit/replay tests cover reducers and persistence; signed integration tests cover platform behavior.

### Gate 3: automatic memory vertical slice and ActivityWatch replacement

Add foreground app/window, presence, automatic AX/browser content, enabled visual fallback, exclusions and native evidence inspection. Ordinary document/browser use must produce citable evidence and a useful answer through the shared assistant without a manual Save step. Use captured fixtures and a temporary development-only ActivityWatch comparison for duration behavior if useful; ActivityWatch is not a shipped dependency or user migration requirement. Compare coverage, source identity, duration semantics and energy for each mode. Only native Mac collection becomes authoritative after cutover.

### Gate 4: complete Mac experience

Finish native Today/Ask/Inbox, `Ask about this`, citation inspection, file/link capture, audio, deletion/privacy flows, updates and accessibility. Expand supported app/browser coverage and optional folder, calendar/reminder, editor, Contacts and Photos sources. Advanced continuous recording remains separately budgeted; useful automatic desktop content memory is already a Gate 3 requirement.

### Cutover and rollback

Detect the old client without reading/uploading its history automatically. With a clear migration action, import server/device settings into the new account-scoped configuration, move the credential into Keychain, and identify unsynced SQLite queue records. Preserve their original payloads and IDs; do not convert them into new native observations and duplicate history.

Stop the old collector and unload its legacy login job at the deliberate cutover, then verify only the new collector is running. Retire ActivityWatch from the LifeLog collection workflow; the new Mac app has no ActivityWatch mode. Removing the separately installed app is a distinct migration action, not something research performs. Do not delete the old queue/config until migration and upload are verified. Migration tooling must not execute old downloaded extensions.

Rollback preserves unsynced data and re-enables the chosen old source explicitly, with a boundary timestamp to prevent overlaps. A newer local database cannot simply be opened by an older binary without a compatibility strategy.

## Decisions and uncertainties

Recommended decisions now: Swift/SwiftUI/AppKit; direct notarized distribution; one resident app with bounded helpers as needed; compiled collectors; transactional encrypted outbox; server-owned intelligence; coordinated activity and automatic content acquisition; native browser baseline plus richer first-party integration; selective visual/OCR fallback; intentional quick capture; shared Apple packages where practical.

Prototype decisions before full implementation: lock-state reliability; idle/TCC behavior; AX content coverage and Electron negotiation; native-only browser/private-state coverage; host/Safari IPC; context snapshot timing and text offset conversion; visual/OCR policy; audio alignment; minimum OS/Intel scope; energy per capture mode; per-record acknowledgments and complete privacy lineage.

User preferences to confirm during implementation planning: primary browsers/profiles, which ActivityWatch data is actually used, whether URL paths or just domains are needed, desired selected-folder/editor sources, local retention, and optional recording workflows. None prevents choosing or researching the native architecture now.

The first production milestone should prove **useful automatic context memory with citable answers, measured energy, control and recovery**. App-duration tracking alone does not meet that milestone. The full Mac app grows on the existing shared assistant and memory foundation.
