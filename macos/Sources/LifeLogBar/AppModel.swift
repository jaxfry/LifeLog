import AppKit
import SwiftUI
@preconcurrency import ApplicationServices
import ServiceManagement

@MainActor
final class AppModel: ObservableObject {
    @Published var preferences = Preferences()
    @Published var draft = ""
    @Published var pending: [CaptureItem] = []
    @Published var message = "Ready when you are"
    @Published var problem: String?
    @Published var syncing = false
    @Published var connected = false
    @Published var lastSync: Date?
    @Published var lastApp: String = ""
    @Published var activityStatus = "Starting"
    @Published var browserStatus = "Companion not connected"
    @Published var browserToken = ""
    private var timeline = ActivityTimeline()
    private let activityObserver = ActivityObserver()
    private let bridge = BrowserBridge()
    private var browserObservation: BrowserObservation?
    private var browserPID: pid_t = 0
    private var sensorLoop: Task<Void, Never>?
    private var collecting = false
    private var lastContentRead = Date.distantPast
    private var contentDirty = true
    private var lastPID: pid_t = 0
    private var vault: Vault?
    private var key = ""
    private let contextReader = ContextReader()
    private let visualReader = VisualContextReader()
    private var lastVisualRead = Date.distantPast
    private let folders = FolderReader()
    private var loop: Task<Void, Never>?
    private var collection: Task<Void, Never>?
    private var lastContext: [String: String] = [:]
    private var sleeping = false
    private var suspendedAt: Date?
    private var observers: [NSObjectProtocol] = []

    init() {
        AppLifecycle.model = self
        if let data = UserDefaults.standard.data(forKey: "preferences"),
           let saved = try? JSONDecoder().decode(Preferences.self, from: data) { preferences = saved }
        do { vault = try Vault(); key = String(data: try Secrets.read("device-key") ?? Data(), encoding: .utf8) ?? "" }
        catch { problem = error.localizedDescription }
        connected = !key.isEmpty && !preferences.server.isEmpty
        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.willSleepNotification, NSWorkspace.screensDidSleepNotification, NSWorkspace.sessionDidResignActiveNotification] {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in await self?.suspendTracking() }
            })
        }
        for name in [NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification, NSWorkspace.sessionDidBecomeActiveNotification] {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in await self?.resumeTracking() }
            })
        }
        observers.append(center.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.contentDirty = true; await self?.sampleActivity() }
        })
        activityObserver.changed = { [weak self] in
            self?.contentDirty = true
            Task { await self?.sampleActivity() }
        }
        do {
            if let stored = try Secrets.read("browser-token") { browserToken = String(decoding: stored, as: UTF8.self) }
            else {
                browserToken = UUID().uuidString + UUID().uuidString
                try Secrets.write(Data(browserToken.utf8), account: "browser-token")
            }
            try bridge.start(token: browserToken, failed: { [weak self] error in
                self?.browserStatus = "Browser bridge unavailable"
                self?.problem = "Browser bridge: \(error)"
            }) { [weak self] observation in
                await self?.receiveBrowser(observation) ?? false
            }
        } catch { problem = "Browser bridge: \(error.localizedDescription)" }
        sensorLoop = Task { [weak self] in
            if let self, let vault = self.vault {
                do {
                    if var restored = try await vault.recoverActivity(), let last = restored.lastObservation {
                        await self.persistIntervals(restored.finish(at: last))
                    }
                } catch { self.problem = error.localizedDescription }
            }
            while !Task.isCancelled {
                await self?.sampleActivity()
                try? await Task.sleep(for: .seconds(2))
            }
        }
        loop = Task { [weak self] in
            await self?.refresh()
            if let vault = self?.vault { self?.draft = (try? await vault.loadState(String.self, name: "draft")) ?? "" }
            var tick = 0
            while !Task.isCancelled {
                if let self {
                    if !self.sleeping { await self.sync() }
                    if !self.preferences.paused && !self.sleeping && tick % 4 == 0 {
                        self.collection = Task { await self.collectFolders() }
                        await self.collection?.value
                    }
                }
                tick += 1
                try? await Task.sleep(for: .seconds(15))
            }
        }
    }

    func savePreferences() {
        do { UserDefaults.standard.set(try JSONEncoder().encode(preferences), forKey: "preferences") }
        catch { problem = error.localizedDescription }
    }
    func connect(server: String, deviceKey: String) async {
        do {
            guard !syncing else { throw BarError.message("Wait for the current sync to finish before changing the connection.") }
            let url = try LifeLogAPI.validatedURL(server)
            let newKey = deviceKey.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !newKey.isEmpty else { throw BarError.message("Enter a device API key from LifeLog Settings.") }
            let queued = try await vault?.items() ?? []
            guard !connected || queued.isEmpty || (url.absoluteString == preferences.server && newKey == key) else {
                throw BarError.message("Sync or discard pending captures before changing the connection.")
            }
            try Secrets.write(Data(newKey.utf8), account: "device-key")
            key = newKey; preferences.server = url.absoluteString; connected = true
            savePreferences(); problem = nil; message = "Connection saved"
            await sync()
        } catch { problem = error.localizedDescription }
    }
    func persistDraft() {
        let text = draft
        Task { do { try await vault?.saveState(text, name: "draft") } catch { problem = error.localizedDescription } }
    }
    func saveNote() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, let vault else { return }
        do {
            try await vault.save(CaptureItem(kind: "note", title: String(text.prefix(70)), text: text))
            draft = ""; try await vault.saveState("", name: "draft")
            message = "Note saved on this Mac"; problem = nil
            await refresh(); await sync()
        } catch { problem = error.localizedDescription }
    }
    func chooseFiles(photos: Bool = false) {
        let panel = NSOpenPanel(); panel.allowsMultipleSelection = true; panel.canChooseDirectories = false
        if photos { panel.allowedContentTypes = [.image] }
        panel.message = photos ? "Add photos to your LifeLog memory" : "Add documents, notes, or other files"
        NSApp.activate(ignoringOtherApps: true)
        guard panel.runModal() == .OK else { return }
        let urls = panel.urls
        Task { await importFiles(urls) }
    }
    func importFiles(_ urls: [URL]) async {
        guard let vault else { return }
        for url in urls {
            do { _ = try await vault.importFile(url); message = "Saved \(url.lastPathComponent)" }
            catch { problem = error.localizedDescription }
        }
        await refresh(); await sync()
    }
    func addFolder() {
        let panel = NSOpenPanel(); panel.canChooseFiles = false; panel.canChooseDirectories = true
        panel.message = "Collect new or changed PDFs, text notes, and photos in this folder. Subfolders are excluded."
        NSApp.activate(ignoringOtherApps: true)
        guard panel.runModal() == .OK, let url = panel.url else { return }
        if !preferences.folders.contains(url.path) {
            preferences.folderSince[url.path] = Date()
            preferences.folders.append(url.path); savePreferences()
        }
    }
    func enableAccessibility() {
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        if !AXIsProcessTrustedWithOptions(options) { message = "Enable LifeLog in System Settings → Accessibility" }
        contentDirty = true
    }
    func enableVisualFallback() {
        if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() }
        preferences.visualFallback = true; savePreferences(); contentDirty = true
    }
    func excludeApp() {
        let panel = NSOpenPanel(); panel.allowedContentTypes = [.application]
        panel.directoryURL = URL(fileURLWithPath: "/Applications")
        panel.message = "Exclude an app from activity and content collection"
        NSApp.activate(ignoringOtherApps: true)
        guard panel.runModal() == .OK, let url = panel.url, let bundle = Bundle(url: url)?.bundleIdentifier else { return }
        preferences.excludedApps.append(bundle); savePreferences()
    }
    static func isBrowser(_ bundle: String) -> Bool {
        ["safari", "chrome", "chromium", "firefox", "brave", "edge", "opera", "vivaldi", "arc", "orion", "zen"].contains { bundle.lowercased().contains($0) }
    }
    static func blockedApp(_ bundle: String) -> Bool {
        ["lifelog", "1password", "bitwarden", "keychain", "passwords"].contains { bundle.lowercased().contains($0) }
    }
    func togglePause() {
        preferences.paused.toggle(); collection?.cancel(); savePreferences()
        if preferences.paused { Task { await finishActivity() } }
        else { contentDirty = true }
    }
    func loginItem(_ enabled: Bool) {
        do { if enabled { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() } }
        catch { problem = error.localizedDescription }
    }
    func discard(_ item: CaptureItem) async {
        guard !syncing else { return }
        do { try await vault?.remove(item); await refresh() } catch { problem = error.localizedDescription }
    }
    func retry() async {
        guard let vault, !syncing else { return }
        do { for var item in pending { item.nextAttempt = .distantPast; try await vault.save(item) }; await sync() }
        catch { problem = error.localizedDescription }
    }
    func openWeb(_ path: String = "") {
        guard let url = try? LifeLogAPI.validatedURL(preferences.server) else { return }
        NSWorkspace.shared.open(url.appendingPathComponent(path))
    }
    private func refresh() async {
        do { pending = try await vault?.items() ?? [] } catch { problem = "Local queue needs attention: \(error.localizedDescription)" }
    }
    private func sync() async {
        guard !syncing, connected, let vault, let url = try? LifeLogAPI.validatedURL(preferences.server) else { return }
        syncing = true; defer { syncing = false }
        do {
            let items = try await vault.items()
            for item in items.filter({ $0.nextAttempt <= Date() }).prefix(8) {
                do {
                    try await LifeLogAPI(base: url, key: key).send(item, vault: vault)
                    lastSync = Date(); message = "Saved to LifeLog"; problem = nil
                } catch {
                    // Reload checkpointed upload IDs before updating retry state.
                    var updated = try await vault.items().first { $0.id == item.id } ?? item
                    updated.attempts += 1; updated.error = error.localizedDescription
                    updated.nextAttempt = Date().addingTimeInterval(min(3600, pow(2, Double(min(updated.attempts, 8))) * 15))
                    try await vault.save(updated); problem = error.localizedDescription
                    break
                }
            }
        } catch { problem = error.localizedDescription }
        await refresh()
    }
    private func collectFolders() async {
        guard let vault, !preferences.paused, !sleeping, !ProcessInfo.processInfo.isLowPowerModeEnabled else { return }
        do {
            let count = try await folders.scan(paths: preferences.folders, since: preferences.folderSince, vault: vault)
            if count > 0 { message = "Collected \(count) new files"; await refresh() }
        } catch is CancellationError { } catch { problem = error.localizedDescription }
    }
    private func suspendTracking() async {
        if suspendedAt == nil { suspendedAt = Date() }
        sleeping = true; collection?.cancel()
        await finishActivity()
        activityStatus = "Session inactive"
    }
    private func resumeTracking() async {
        if let start = suspendedAt {
            suspendedAt = nil
            await persistIntervals([ActivityInterval(start: start, end: Date(), sample: ActivitySample(app: "", bundle: "", title: "", status: "suspended"))])
        }
        sleeping = false; contentDirty = true
        await sampleActivity()
    }
    func shutdown() async {
        preferences.paused = true // in-memory shutdown gate; do not persist as a user pause
        loop?.cancel(); sensorLoop?.cancel(); collection?.cancel(); bridge.stop()
        await finishActivity()
        do { try await vault?.saveState(draft, name: "draft") } catch { problem = error.localizedDescription }
    }
    private func finishActivity() async {
        await persistIntervals(timeline.finish(at: Date()))
    }
    private func persistIntervals(_ intervals: [ActivityInterval]) async {
        guard let vault else { return }
        do {
            var records: [CaptureItem] = []
            for interval in intervals {
                let sample = interval.sample
                let metadata = ["app": sample.app, "bundle_id": sample.bundle, "title": sample.title,
                    "url": sample.url, "status": sample.status, "audible": String(sample.audible),
                    "duration": String(interval.end.timeIntervalSince(interval.start)), "source": "macos_activity"]
                var item = CaptureItem(kind: "activity", title: sample.status == "active" ? sample.app : "Away", metadata: metadata)
                item.date = interval.start; item.endedAt = interval.end
                let identity = "\(interval.start.timeIntervalSince1970)|\(interval.end.timeIntervalSince1970)|\(sample.bundle)|\(sample.title)|\(sample.url)|\(sample.status)"
                let chars = Array(Vault.digest(Data(identity.utf8)).prefix(32))
                item.id = UUID(uuidString: [String(chars[0..<8]), String(chars[8..<12]), String(chars[12..<16]), String(chars[16..<20]), String(chars[20..<32])].joined(separator: "-"))!
                records.append(item)
            }
            try await vault.commitActivity(records, timeline: timeline)
            if !intervals.isEmpty { await refresh() }
        } catch { problem = error.localizedDescription }
    }
    private func sampleActivity() async {
        guard !collecting else { return }
        guard let vault, !preferences.paused, preferences.tracking, !sleeping else {
            if timeline.sample != nil { await finishActivity() }
            return
        }
        collecting = true; defer { collecting = false }
        let now = Date()
        let idle = IdleMonitor.secondsSinceInput()
        let threshold = max(15, preferences.idleThreshold)
        if idle >= threshold {
            activityStatus = "Away · no input for \(Int(idle))s"
            var away = ActivitySample(app: "", bundle: "", title: "", status: "afk")
            if let page = browserObservation, page.audible, !page.incognito, page.excluded != true,
               now.timeIntervalSince1970 - page.observedAt / 1000 < 15,
               let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier == browserPID,
               let bundle = app.bundleIdentifier, !preferences.excludedApps.contains(bundle) {
                away = ActivitySample(app: app.localizedName ?? bundle, bundle: bundle, title: page.title, url: page.url, audible: true, status: "afk")
            }
            await persistIntervals(timeline.observe(away, at: now, idleSeconds: idle, threshold: threshold))
            return
        }
        guard let app = NSWorkspace.shared.frontmostApplication, let bundle = app.bundleIdentifier else { return }
        if bundle == "com.apple.loginwindow" {
            await finishActivity(); activityStatus = "Screen locked"; return
        }
        if Self.blockedApp(bundle) || preferences.excludedApps.contains(bundle) {
            await finishActivity(); activityStatus = "Excluded app"; return
        }
        let pid = app.processIdentifier
        activityObserver.watch(pid)
        let changedApp = pid != lastPID
        let readContent = preferences.context && (contentDirty || changedApp || now.timeIntervalSince(lastContentRead) >= 5)
        let snapshot = await contextReader.read(pid: pid, bundle: bundle, includeText: readContent)
        guard !preferences.paused, !sleeping, preferences.tracking,
              !preferences.excludedApps.contains(bundle), NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else { return }
        lastPID = pid
        let browser = Self.isBrowser(bundle)
        var bridgePage = browserObservation.flatMap { now.timeIntervalSince1970 - $0.observedAt / 1000 < 15 && browser && browserPID == pid ? $0 : nil }
        if let page = bridgePage, page.excluded != true, let windowTitle = snapshot?.title,
           !windowTitle.isEmpty, !page.title.isEmpty,
           !windowTitle.contains(page.title), !page.title.contains(windowTitle) { bridgePage = nil }
        let title = bridgePage?.title ?? snapshot?.title ?? ""
        let url = bridgePage?.url ?? snapshot?.url ?? ""
        if [title, snapshot?.title ?? ""].contains(where: { $0.localizedCaseInsensitiveContains("private browsing") || $0.localizedCaseInsensitiveContains("incognito") || $0.localizedCaseInsensitiveContains("private window") }) || bridgePage?.incognito == true || bridgePage?.excluded == true {
            await finishActivity(); activityStatus = "Private browsing excluded"; return
        }
        lastApp = app.localizedName ?? bundle
        activityStatus = "Active · \(lastApp)"
        let sample = ActivitySample(app: lastApp, bundle: bundle, title: title, url: url, audible: bridgePage?.audible ?? false, status: "active")
        await persistIntervals(timeline.observe(sample, at: now, idleSeconds: idle, threshold: threshold))
        guard readContent else { return }
        // Do not feed LifeLog's own assistant output back as independent evidence.
        if browser {
            let pageURL = URL(string: url)
            let serverURL = URL(string: preferences.server)
            if title.localizedCaseInsensitiveContains("lifelog") ||
                (pageURL?.host != nil && pageURL?.host == serverURL?.host && pageURL?.port == serverURL?.port) { return }
        }
        lastContentRead = now; contentDirty = false
        var text = bridgePage?.text ?? snapshot?.text ?? ""
        var usedOCR = false
        if text.count < 40, preferences.visualFallback, !ProcessInfo.processInfo.isLowPowerModeEnabled,
           (changedApp || now.timeIntervalSince(lastVisualRead) >= 10), CGPreflightScreenCaptureAccess() {
            lastVisualRead = now
            do {
                if let recognized = try await visualReader.read(pid: pid, title: title) { text = recognized; usedOCR = true }
            } catch { problem = "Visual context: \(error.localizedDescription)" }
        }
        guard text.count >= 40, !preferences.paused, !sleeping,
              !preferences.excludedApps.contains(bundle), NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else { return }
        let digest = Vault.digest(Data((title + url + text).utf8))
        guard lastContext[bundle] != digest else { return }
        do {
            let metadata = ["app": lastApp, "bundle_id": bundle, "window_title": title, "url": url,
                "source": usedOCR ? "screen_ocr" : bridgePage == nil ? "macos_accessibility" : "browser_dom", "authorship": "source",
                "coverage": usedOCR ? "window_ocr_pixels_not_retained" : bridgePage == nil ? snapshot?.coverage ?? "unknown" : "visible_dom_text",
                "audible": String(bridgePage?.audible ?? false), "content_hash": digest]
            var item = CaptureItem(kind: browser ? "browser" : "context", title: title.isEmpty ? lastApp : title, text: text, metadata: metadata)
            item.date = now
            try await vault.save(item)
            lastContext[bundle] = digest
            await refresh()
        } catch { problem = error.localizedDescription }
    }
    private func receiveBrowser(_ observation: BrowserObservation) async -> Bool {
        guard !preferences.paused, preferences.tracking, !sleeping else { return false }
        guard let app = NSWorkspace.shared.frontmostApplication, let bundle = app.bundleIdentifier,
              Self.isBrowser(bundle), !preferences.excludedApps.contains(bundle) else { return false }
        browserPID = app.processIdentifier
        if observation.incognito || observation.excluded == true {
            browserObservation = observation
            await finishActivity(); browserStatus = "Private window excluded"
            return true
        }
        guard let url = URL(string: observation.url), ["https", "http"].contains(url.scheme),
              url.host != nil, observation.text.count <= 24000 else { return false }
        browserObservation = observation; browserStatus = "Connected · \(observation.browser)"
        contentDirty = true
        await sampleActivity()
        return true
    }
}
