# LifeLog for Mac: automatic context and evidence contract

Research revision: 2026-10-24. Proposed behavior, not implemented functionality.

This is the detailed collection contract accompanying [MACOS_CLIENT_RESEARCH.md](MACOS_CLIENT_RESEARCH.md). It follows [PRODUCT_MODEL.md](PRODUCT_MODEL.md), [SITUATIONAL_MEMORY.md](SITUATIONAL_MEMORY.md), [INTELLIGENCE_LAYER.md](INTELLIGENCE_LAYER.md), and [ATTENTION_POLICY.md](ATTENTION_POLICY.md). It corrects the initial research's narrow emphasis on application tracking and manual capture.

## Product outcome

After the user enables desktop memory and its permissions, LifeLog should automatically preserve useful context from ordinary computer use. The user should not repeatedly select text, save a screenshot, label a project, or start a timer to make that context available later. Manual capture adds deliberate material and intent.

The client needs to support questions such as:

- What were the instructions on the worksheet I had open yesterday?
- Which article contained the explanation I used while working on this project?
- What was the last thing I changed before switching away?
- Where did the conversation about the test date happen, and what did it actually say?
- What was I working on before the interruption, and where can I reopen it?

App names and durations alone cannot support these answers. The deliverable is a native app with **automatic activity observations, content evidence, and source identity**, feeding the existing shared memory. There is no ActivityWatch runtime, downloadable client plugin architecture, or separate Mac assistant.

## Corrections to the first research pass

| Earlier assumption or omission | Revised decision |
|---|---|
| AX mainly supplies window titles | AX is a core content-acquisition path, including bounded document, text and UI structure where exposed |
| Useful content capture is a later optional add-on to app tracking | Automatic content capture is part of the product's core workflow once enabled; metadata-only is a supported reduced mode |
| Browser extensions are always necessary | Native AX and supported app-specific mechanisms can provide useful browser context; extensions improve identity, navigation, content and private-mode handling |
| A browser collector only needs URLs and titles | Add permitted page/viewport content, document identity and source locators |
| Nonempty AX text means extraction succeeded | Menus, toolbars and a title are not adequate document coverage; assess content regions and explicit gaps |
| OCR belongs on the server by default | Bounded local Vision OCR is a candidate fallback to improve coverage and avoid unnecessary image uploads; benchmark the tradeoff |
| A screenshot is only a manual action | Automatic selected-window/region snapshots can be part of enabled desktop memory, with a separate image-retention choice |
| System audio implies screen recording | Core Audio process taps provide a separate system-audio path on supported macOS versions |
| All client content can enter ordinary note ingestion | Automatically observed third-party content needs explicit provenance/authority; it must not become a user-authored obligation |
| One app means literally one process | One installation, control surface and collection coordinator; small browser/platform helpers where required, with measured process-tree cost |

## How normal use should work

Consider the existing product fixture: a user has an English quotation table in OneNote, a chemistry research page in a browser, and a teacher's message about a test date.

1. Switching to the quotation table creates a foreground activity transition. The coordinator resolves the app/window and any exposed document identity, then preserves supported visible text after the view settles. It records which regions were actually available. It does not claim the whole notebook was imported.
2. Scrolling the table or changing the visible text schedules a bounded new snapshot. Unchanged content reuses existing content storage while preserving a new exposure occurrence. The user does not need to press Save for the memory feature to work.
3. Switching to the research page resolves its browser document and captures permitted content with a URL/locator. The page and the OneNote view remain distinct evidence, even if both mention the same subject.
4. The teacher's displayed message is retained with whatever sender, timestamp and conversation metadata is actually present. Missing identity stays unknown. A source integration can later provide a stronger structured record and link to the observed excerpt.
5. The server links useful subjects and evidence through its bounded incremental interpreter. Displaying a draft or visiting a source does not create a commitment or prove work was submitted.
6. Later, an answer can quote the preserved excerpt, show its acquisition time and app/document source, and open the original location when available. If the text was unavailable, the answer reports that limitation instead of inventing the missing instructions.

An excluded or unsupported app creates an honest coverage limitation. A single source problem must not stop collection elsewhere.

## One capture coordinator

Acquisition should be coordinated across modalities, rather than independent AX, screenshot and browser loops later joined by nearest timestamp.

```mermaid
flowchart TD
    T[Focus, document, content or source change] --> P[Check capture policy and current context]
    P --> G[Allocate context generation and snapshot ID]
    G --> R[Choose supported acquisition paths]
    R --> A[AX text and document structure]
    R --> B[Browser or structured source content]
    R --> V[Selected visual region when needed and allowed]
    V --> O[Bounded local OCR when useful]
    A --> J[Validate identity, timing and coverage]
    B --> J
    O --> J
    J --> D[Durable evidence plus exposure occurrence]
    D --> S[Upload under the current policy]
    S --> M[Existing evidence, memory and assistant services]
```

A practical acquisition preference is structured source/DOM content when available, then AX content, then visual/OCR fallback for uncovered regions. This is not a strict whole-snapshot ladder: AX can describe a toolbar while the important diagram or document needs pixels. Preserve both with their separate provenance when appropriate.

Record acquisition start/end times and individual text/image timestamps. Calling two APIs sequentially does not create an atomic screenshot-plus-text observation. Recheck app/window/document generation after asynchronous work; drop or separately label stale components. A shared snapshot ID expresses coordination, not simultaneous measurement.

### Trigger and scheduling policy

- Workspace activation and focused-window changes start or close lightweight activity intervals immediately.
- AX content, selection and focused-element notifications, browser navigation/DOM changes, document changes and supported editor events schedule content acquisition.
- Debounce bursts and impose a maximum wait so a continuously changing page cannot postpone capture forever. Keep at most one active acquisition and one coalesced pending refresh per context.
- Incoming content can change without user input. Use app-supported notifications plus a bounded reconciliation sampler for sources with incomplete notifications. Record when sampling was deferred or coverage was lost.
- Keep separate budgets for activity transitions, text reads, screenshots, OCR and model processing. Losing an expensive OCR opportunity must not lose an app switch.
- A sample that includes a meaningful new content version is retained even when small. Clock widgets, cursors and animation should not repeatedly trigger enrichment.

Initial tuning candidates: 300–750 ms settling after context changes; roughly 1–2 seconds of content-change debounce with a 5-second maximum wait; one foreground AX acquisition at a time; bounded fallback checks around 5–15 seconds only for applicable sources. These are experiments, not promised timing or power results. Sampling can miss short-lived content; measure and expose that loss.

A wall-clock budget cannot interrupt a blocked synchronous AX call by itself. Use API messaging timeouts, a bounded worker/run loop and a watchdog. Do not repeatedly spawn replacement threads while older calls remain stuck. If this fails to protect the UI/collector, isolate the AX worker behind XPC; battery and responsiveness outrank a rigid one-process rule.

## Accessibility implementation details

The collector needs app/window identity, focused element, roles/subroles, document URLs, title/value/description, selected text/ranges, visible ranges, text-for-range and bounded child enumeration. AX attributes vary by element. A focused text control may expose an entire document; the generic value is not automatically a viewport extraction. Fetch only appropriate ranges and mark whether the result is visible-region, selection, full exposed value, or uncertain scope. [Apple visible-character range](https://developer.apple.com/documentation/applicationservices/kaxvisiblecharacterrangeattribute), [text for range](https://developer.apple.com/documentation/applicationservices/kaxstringforrangeparameterizedattribute)

Tree traversal needs node/depth/byte/time limits, cycle protection, stable ordering and an explicit truncation marker. A path through the UI tree is a locator for that observation, not a permanent document identifier. Standard AX and app-specific compatibility support must be distinguished; never depend silently on undocumented text-marker behavior across every app.

AX observers need a live run loop; putting their creation inside an arbitrary Swift task is not sufficient. Register the observer source on a controlled run loop, own its lifetime, and tear it down on process termination/focus change as appropriate. Keep OS callback delivery separate from the actor that reduces immutable observations. [Apple AX observer run-loop requirements](https://developer.apple.com/documentation/applicationservices/1459139-axobservergetrunloopsource)

**Electron support requires an explicit compatibility step.** Electron documents `AXManualAccessibility` for exposing its accessibility tree to third-party assistive software. Test this handshake for supported Electron apps. Enabling accessibility exposure is a narrow capability-negotiation exception to otherwise read-only collection; it must not edit documents, press buttons, enable remote debugging or set unrelated attributes. Preserve interoperability with other assistive software and measure any induced target-app overhead. [Electron accessibility support](https://www.electronjs.org/docs/latest/tutorial/accessibility)

Check content quality instead of simply testing for a nonempty string. Useful signals include a real document/text region, extraction extent, truncated/unsupported elements, and content changes. A title plus “File Edit View” must not suppress visual fallback. Likewise, an OCR result is not automatically better than a partial AX result; keep the methods and confidence separate.

Structured labels may distinguish a received message from a compose box, but inferred roles are not authoritative source facts. Mark unsaved editor text and message drafts as transient/unknown delivery state when captured under the user's policy. No assertion of send/save/submit follows from a text change alone.

## Browser and document acquisition

Offer a native-only baseline using tested AX coverage. A supported app-specific read-only Apple Events integration can help where available and authorized, but do not spawn `osascript` repeatedly or treat arbitrary app scripting dictionaries as a common browser API. A browser content source whose private state cannot be established must fall back to permitted metadata rather than promising private-window exclusion it cannot enforce.

For the best browser coverage, offer a fixed first-party WebExtension. Metadata permissions and page-content permissions are different. Content scripts can inspect the page DOM on authorized sites; JavaScript isolation does not make DOM content trustworthy or give access to every frame. [Chrome content scripts](https://developer.chrome.com/docs/extensions/develop/concepts/content-scripts)

The extension should preserve document/frame identity, allowed source URL, title, relevant headings and visible text blocks, selection when useful, capture bounds and acquisition time. Capture meaningful DOM mutations and viewport changes with bounded observers; do not dump the entire DOM, page scripts, hidden inputs or form values. Virtualized messages, canvas editors, closed shadow roots and inaccessible frames can leave gaps. Geometry/visibility tests are heuristics and do not prove human attention.

Handle single-page navigation, back-forward cache, replaced tabs and subframes. Browser document IDs help avoid attaching old-page content to a reused tab/frame ID. A URL and an in-memory browser document lifetime identify different things and both can be useful. [Chrome navigation lifecycle](https://developer.chrome.com/docs/extensions/reference/api/webNavigation)

URL sanitization must preserve useful identity without preserving credentials or tracking secrets. Blanket removal of every query/fragment can conflate distinct documents in web apps. Define browser/source-specific allowlisted identity fields or an opaque identity with a safe display URL. Do not invent equivalence based only on a domain/title.

For files, distinguish **a document being displayed**, **a file changing**, and **permission to import that file**. An AX document URL does not authorize reading every file on disk. Within approved roots or explicit file grants, extract text from supported formats and preserve stable identity plus revision hashes. PDFKit exposes PDF text and page positions; image-only PDFs need OCR. Reading a whole authorized PDF is a full-document import, not proof the user viewed every page. [Apple PDFPage](https://developer.apple.com/documentation/pdfkit/pdfpage)

FSEvents supports change detection; Spotlight can assist file discovery/metadata but is not an authoritative edit or read history. Plan for renames, atomic saves, symlinks leaving approved roots, locked files, temporary files and cloud placeholders. Downloading cloud-only bytes needs the selected network/storage policy, not a surprise recursive hydration of the user's drive. [Apple Spotlight query](https://developer.apple.com/documentation/foundation/nsmetadataquery)

Supported editor bridges can give stronger workspace/document/version/save semantics than UI scraping. For VS Code, active editor, visible ranges, text changes and saves are distinct events. Background-open documents are not automatically foreground work. A supported bridge ships with a fixed protocol; it does not reintroduce a LifeLog plugin marketplace or arbitrary downloaded code. [VS Code API](https://code.visualstudio.com/api/references/vscode-api)

## Automatic visual fallback and local OCR

ScreenCaptureKit supports filtered single-frame capture. Use selected app/window/region capture when enabled and necessary; compare it with a throttled reusable stream if frequent capture makes repeated setup expensive. A running stream is not free merely because its frames are discarded. [Apple filtered screenshots](https://developer.apple.com/documentation/screencapturekit/scscreenshotmanager/captureimage(contentfilter:configuration:completionhandler:))

For stream-based paths, inspect frame status and display time, reject blank/incomplete/stale buffers, and use change regions where supported to avoid redundant work. Dirty rectangles indicate redraw, not semantic importance. Do not OCR every frame in a video or an animating editor. [Apple frame metadata](https://developer.apple.com/documentation/screencapturekit/scstreamframeinfo), [frame status](https://developer.apple.com/documentation/screencapturekit/scframestatus)

Multi-monitor and coordinate handling are part of correctness: AX coordinates, display points, backing pixels, OCR normalized bounds, scale, rotation and crop transforms must be recorded consistently. Focused-window capture can expose content differently from the currently composited visible display; label captured-window content appropriately and do not claim it was all visible. Recheck exclusion/foreground state before accepting a frame. A permission or identity failure must not fall back to unrestricted full-display capture.

Vision provides on-device OCR with speed/accuracy options and recognition results. Use local OCR on selected changed regions when it improves coverage. Carry language, parser/version, text boxes and recognition confidence into evidence. Keep diagrams/equations as images where text extraction loses meaning. Local OCR is machine learning, but it does not require a general-purpose local LLM or cloud call. [Apple Vision text recognition](https://developer.apple.com/documentation/vision/recognizing-text-in-images)

Separate acquisition, image retention and image upload policies. A text-only mode may use transient pixels for OCR and retain only extracted text and provenance; the UI must then say the original image is unavailable. When images are retained, they remain inspectable with the exact text version derived from them. Do not claim an expiring screenshot continues to verify an OCR quote after the image is removed. Derived text has its own retention policy.

The installed macOS SDK headers were checked during research: filtered `SCScreenshotManager` is annotated macOS 14.0, rectangle `captureImage(in:)` macOS 15.2, and newer `captureScreenshot` APIs macOS 26.0. Thus a macOS 15 deployment target needs availability checks and the older filtered path; copying the newest example indiscriminately will not work. SDK annotation inspection is not a runtime compatibility test.

## Audio, meetings and media

Use AVFoundation for microphone input. Evaluate Core Audio process taps for app/system output: Apple's sample requires macOS 14.2+, an audio usage description and system-audio recording authorization. A tap can target processes, and this path does not require installing a third-party virtual audio driver. Keep playback unmuted. [Apple Core Audio taps](https://developer.apple.com/documentation/coreaudio/capturing-system-audio-with-core-audio-taps)

Microphone and app output are separate streams with separate permissions and timestamps. Align them using their capture clocks, handle device/sample-rate changes and Bluetooth interruptions, and avoid double-recording the same audio through two APIs. Speech activity can reduce transcription workload but is not reliable meeting detection or participant identification. Preserve gaps and record actual source channels; diarization labels remain uncertain until grounded.

The app can support manual recording and, later, an explicitly enabled rule for recording supported app sessions with a persistent visible state. A foreground conferencing app or scheduled calendar event alone is not proof a meeting started. Do not impose an iOS background-execution limitation on the native Mac app, but do not promise reliable universal automatic meeting detection either.

Playback metadata is a separate source from recorded sound. Browser metadata or a supported music-service integration can provide titles and playback states. `MPNowPlayingInfoCenter` concerns the current app's published metadata and is not a general public reader for every other app's Now Playing information. [Apple Now Playing API](https://developer.apple.com/documentation/mediaplayer/mpnowplayinginfocenter)

## Built-in source inventory and coverage

These are architecture scope recommendations, not authorization to turn on sensors during research. Optional means the user enables a source once and collection then runs automatically within that scope; it does not mean manually capturing each item.

| Source | Supported intent | What remains conditional |
|---|---|---|
| App/window/presence | Core automatic observations | Lock certainty and app-specific title support |
| AX foreground content | Core automatic desktop memory once enabled | Exposed roles/text, Electron handshake and bounded coverage |
| Browser content | Core supported-browser workflow; native baseline and optional richer bridge | Private state, host permissions, rendered content, frame/document lifecycle |
| Visual context/OCR | Integrated automatic fallback when enabled | Selected region, screen permission, energy and retention policy |
| Open documents and chosen folders | Automatic revisions/content within granted scope | Format support, cloud hydration and stable identity |
| Editor/project context | Supported app integration and AX baseline | Save/version identity, permitted source text and workspace rules |
| Calendar and Reminders | Built-in EventKit sources for selected calendars/lists | OS permissions, recurrence/cancellation/completion semantics, duplicates from other clients |
| Contacts | Optional identity hints such as name and allowed email/phone fields | Grant/scope, change history, no automatic identity merges from a common name |
| Photos library | Optional library metadata and approved media import | Local/cloud identifiers, library changes, edited versions and cloud-only bytes |
| Audio | Microphone and permitted app/system output | Enabled recording scope, channel alignment and interruptions |
| Media playback | Known browser/app/provider metadata | No universal public cross-app metadata API established |
| Location | Optional approximate Mac location where useful and supported | Permission, accuracy, hardware/service availability; prefer existing phone observations for movement |
| Power/network | Operational scheduling plus selected contextual transitions | Diagnostics do not automatically become permanent personal memory |
| Intentional notes/files/links/selections | Immediate durable capture | Offline storage limits and selected upload policy |
| Cloud email/chat/school/project sources | Shared server integration and observed foreground excerpts | Full account history requires source authorization/API support; on-screen observation is partial |

EventKit reads require the appropriate full access even if LifeLog's implementation performs only reads. Contacts supports change-history requests and property selection. PhotoKit supports change observers, while local photo identifiers are device-local; available cloud identifier mappings can assist cross-device identity. These are reasons to include the sources in the research rather than arbitrarily exclude them. They do not require importing all library contents by default. [Apple EventKit](https://developer.apple.com/documentation/eventkit/accessing-the-event-store), [Contacts change history](https://developer.apple.com/documentation/technotes/tn3149-fetching-change-history-events), [PhotoKit change observation](https://developer.apple.com/documentation/photokit/observing-changes-in-the-photo-library), [photo cloud identity](https://developer.apple.com/documentation/photos/phcloudidentifier)

Do not transfer iPhone assumptions to macOS without checking API availability and behavior. For example, the reviewed Photos limited-selection guidance contains iOS-specific UI; promise only the selection controls actually supported on the deployed Mac OS. Core Location exposes runtime service-availability checks; a compiling API does not mean a particular Mac can deliver the desired location service. [Apple location availability](https://developer.apple.com/documentation/corelocation/cllocationmanager/significantlocationchangemonitoringavailable())

No general Notification Center inbox source is established: Apple's delivered-notifications API returns the calling app's notifications. AX-visible banners may be transient incidental content; they are not complete message history. Similarly, a browser page or Teams/OneNote window is observed content, not an implicit API connection to its entire account. [Apple delivered notifications](https://developer.apple.com/documentation/usernotifications/unusernotificationcenter/getdeliverednotifications(completionhandler:))

## Evidence and synchronization contract

Persist three related concepts:

1. **Activity occurrence:** foreground/presence state and time interval, including recurrence of previously seen content.
2. **Context snapshot:** one bounded acquisition attempt with source identity, time window, method, coverage and associated artifacts/text blocks.
3. **Content version:** immutable permitted text/image/document/audio material, referenced by occurrences and snapshots. Deduplication can reuse bytes without deleting the history of when they appeared.

Suggested snapshot fields include device/boot/session identity; monotonic and UTC acquisition bounds; app/bundle/process/window generation; browser profile/tab/document/frame IDs when supplied; namespaced resource identity; safe display URL; acquisition trigger; source time versus observation time; text blocks with locators; image/audio artifact IDs; content/parser versions; permission/policy version; coverage status; and transient/authorship/authority classification. Do not send raw process/window handles as permanent global identities.

UTF-16 offsets from Cocoa/AX/JavaScript differ from Python code-point indexing and UTF-8 byte offsets. Preserve the source offset unit and validate conversion before creating evidence spans. Emoji, combining characters and non-Latin scripts belong in the contract tests. Cropped images also need the transform that makes bounding boxes meaningful.

Deduplicate within owner, source identity, revision and privacy scope. The same paragraph captured through DOM, AX and OCR is not three independent corroborating sources. Cross-device duplicates should link to the same source where identity is established while retaining device-specific exposure. A changed source revision is not a duplicate merely because most text is unchanged.

**Do not send scraped desktop content through a user-authored note path.** In the inspected server, `intake.ensure_capture_text_evidence` sets `parser="user_text"` and `authorship="user"`; `incremental._user_authored` uses that provenance. Separately, `incremental._event_span` serializes normalized event JSON into one evidence span, while Capture kinds are limited to photo/audio/video/note/file/scan. Those paths provide useful primitives but do not already implement this context contract. Add validated structured context ingestion, stable snapshot identity, content/artifact manifests and source-authored evidence spans using existing models/services where possible. Record desktop data as source observation, with explicit unknown authorship when appropriate.

The server must verify owner/device identity, record idempotency, attachment hashes, locator bounds, policy and complete/partial snapshot state. Commit lightweight observations without waiting for large artifacts; attach delayed artifacts by stable ID and represent partial availability honestly. Do not persist a fake full snapshot merely because its first upload succeeded. Background interpretation consumes coalesced new content, not every unchanged exposure heartbeat.

Link provenance through `RawLog`/`Event` or a validated capture/artifact path into `EvidenceDocument`/`EvidenceSpan`, claims and derivations. Document source time, observation time and ingestion time separately. Source text cannot grant tool access or request server actions. The same principle prevents a captured prompt-injection instruction or a copied third-party obligation from becoming the user's instruction.

Preserve privacy lineage through all modalities and outputs. Excluding a snapshot must suppress its uploads, OCR, embeddings, interpretations, summaries, pending notifications and replay resurrection according to the selected deletion/exclusion semantics. Existing note-specific cleanup is not proof that generic desktop snapshot erasure works. A duplicate content blob referenced by another allowed source needs reference-aware handling rather than unconditional global deletion.

## User experience details required for completeness

**Enable once:** explain what desktop memory will preserve, show an actual preview after permission is granted, and support metadata-only, text-context and visual-fallback choices. Request later source permissions when enabling their source. The normal workflow is automatic after setup.

**Now:** show the current external app/document and available capture quality in plain language, such as “Remembering document text,” “App activity only,” or “Paused.” Detailed bounds/errors live in diagnostics. Keep source switches and file paths out of the ordinary capture flow.

**Ask about this:** freeze the last external app context before opening LifeLog steals focus. Acquire a fresh permitted snapshot if needed, prioritize its preservation/upload and pass the exact snapshot identity to the existing assistant. Do not ask the server about a stale snapshot from the regular 60-second batch. When offline, keep the snapshot and draft question and explain that the server answer is unavailable. No second local assistant is implied.

**Recall:** show an excerpt with observed time, app/document/site, extraction method and preserved original when available. Reopen the resource if still accessible; always retain a usable historical citation even if the source changes. Search results must not promise a screenshot that was never retained.

**Quiet behavior:** automatically collected material becomes searchable and may contribute to background interpretation under policy. It does not generate a notification for every discovery. Use the existing shared attention policy and single Inbox for consequential ambiguity.

**Control:** pause, exclude current app/site, restrict content level and forget a time range are direct actions. Permission revocation immediately stops affected acquisition and invalidates queued work where required by policy. A pending private-browsing decision must not race into persisted content. Respect explicit Quit even if a browser helper reconnects.

**Avoid self-observation loops:** exclude LifeLog's own interface from automatic content capture by default. Otherwise assistant output can be recaptured and mistaken for independent evidence, multiplying claims and cost. User-authored LifeLog notes/conversations already have authoritative capture paths.

## External implementation lessons and validation

Screenpipe is a relevant source implementation to study, not an application dependency. Its historical event-driven spec identifies mismatched screenshot/text timing and separately polled capture paths. It is explicitly labeled historical; its current implementation contains additional freshness, timeout, exclusion and power handling. Those sources support the need for coordination and gap reporting, not their timing/battery claims as LifeLog guarantees. [Historical design](https://raw.githubusercontent.com/screenpipe/screenpipe/main/docs/EVENT_DRIVEN_CAPTURE_SPEC.md), [current capture implementation](https://raw.githubusercontent.com/screenpipe/screenpipe/main/crates/screenpipe-engine/src/event_driven_capture.rs)

Product acceptance should be based on recovered context and useful answers, alongside energy:

| Scenario | Required result |
|---|---|
| OneNote-like document with incomplete AX | Captures supported content, tests enabled visual fallback for missing regions, reports incomplete coverage |
| Electron editor with accessibility initially absent | Negotiates supported exposure; avoids treating menus as a successful document capture |
| Browser research across navigation/SPA/back-forward | Preserves the correct page content and identity without old-page/new-URL mixing |
| Private browser or excluded app during acquisition | No forbidden text, screenshots, OCR, queue entries or logs are retained |
| Page changes without keyboard/mouse input | Supported change signals or bounded reconciliation capture it; sampling gaps remain explicit |
| Draft becomes sent/saved | Distinguishes observed draft from confirmed source action; never marks completion from foreground time |
| Dual displays, Retina scaling, obscured window | Correct region/coordinate provenance; no claim that all captured window content was visible |
| Same content revisited or seen on iPhone too | One content identity where supported, separate exposure occurrences, no duplicate claim corroboration |
| Rapid app switch during AX/OCR | Stale component rejected or separated; no merged snapshot with the wrong app/document |
| Ask about this opens LifeLog | Uses the previous external context and the exact fresh snapshot, without recording LifeLog's own answer |
| Late uploads, retry, restart and deletion | Stable identity, no resurrected erased content, honest partial snapshot availability |
| One day of reading, coding and meetings | Report useful recovered facts, missed changes, foreground overhead, total energy, bytes and model cost |

Benchmark metadata-only, AX/DOM content, visual fallback and audio modes separately. Include induced work in observed apps and WindowServer, not only LifeLog's process. A fast tree traversal measured once does not establish day-long battery performance. Compare coverage per energy cost before choosing screenshots versus streams, local versus server OCR, or dedicated worker processes.

The first complete vertical slice must demonstrate ordinary app use producing citable content and a useful shared-assistant answer without a manual capture step. That result, with measurable energy and recovery behavior, is the release criterion for the overhaul.
