import SwiftUI
import AppKit
import ServiceManagement
import ApplicationServices

@main
struct LifeLogBarApp: App {
    @NSApplicationDelegateAdaptor(AppLifecycle.self) private var lifecycle
    @StateObject private var model = AppModel()
    var body: some Scene {
        MenuBarExtra("LifeLog", systemImage: model.preferences.paused ? "leaf" : "leaf.fill") {
            BarPanel(model: model)
        }.menuBarExtraStyle(.window)
    }
}

@MainActor
final class AppLifecycle: NSObject, NSApplicationDelegate {
    static weak var model: AppModel?
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let model = Self.model else { return .terminateNow }
        Task { await model.shutdown(); sender.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }
}

struct BarPanel: View {
    @ObservedObject var model: AppModel
    @StateObject private var panel = PanelState()
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 10) {
                Image(systemName: "leaf.fill").font(.title2).foregroundStyle(.teal)
                VStack(alignment: .leading, spacing: 2) {
                    Text("LifeLog").font(.headline)
                    Text(model.preferences.paused ? "Automatic collection paused" : "A little context. A better memory.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Button { model.togglePause() } label: {
                    Image(systemName: model.preferences.paused ? "play.fill" : "pause.fill")
                }.buttonStyle(.borderless).help(model.preferences.paused ? "Resume automatic collectors" : "Pause automatic collectors")
            }
            Picker("View", selection: $panel.page) {
                Text("Capture").tag("capture")
                Text("Sources").tag("sources")
                Text("Connection").tag("connection")
            }.pickerStyle(.segmented).labelsHidden()
            if panel.page == "capture" { capture }
            else if panel.page == "sources" { sources }
            else { connection }
            if let problem = model.problem {
                Label(problem, systemImage: "exclamationmark.circle").font(.caption)
                    .foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
            }
            Divider()
            HStack {
                Circle().fill(model.syncing ? .orange : .teal).frame(width: 6, height: 6)
                Text(model.syncing ? "Syncing…" : model.pending.isEmpty ? model.message : "\(model.pending.count) saved locally")
                    .font(.caption).lineLimit(1)
                Spacer()
                Menu {
                    Button("Sync now") { Task { await model.retry() } }.disabled(model.syncing)
                    Button("Open LifeLog") { model.openWeb() }.disabled(!model.connected)
                    Toggle("Launch at login", isOn: Binding(get: { SMAppService.mainApp.status == .enabled }, set: { model.loginItem($0) }))
                    Divider()
                    Button("Quit LifeLog") { NSApplication.shared.terminate(nil) }.keyboardShortcut("q")
                } label: { Image(systemName: "ellipsis.circle") }.menuStyle(.borderlessButton).frame(width: 24)
            }
        }
        .padding(20).frame(width: 380)
        .onAppear { panel.server = model.preferences.server }
    }
    private var capture: some View {
        VStack(alignment: .leading, spacing: 12) {
            ZStack(alignment: .topLeading) {
                if model.draft.isEmpty { Text("An idea, a detail, something to remember…").foregroundStyle(.tertiary).padding(9).allowsHitTesting(false) }
                TextEditor(text: $model.draft).font(.body).scrollContentBackground(.hidden)
                    .padding(4).frame(height: 100).accessibilityLabel("Quick note")
                    .onChange(of: model.draft) { _, _ in model.persistDraft() }
            }.background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 10))
            HStack {
                Button { model.chooseFiles(photos: true) } label: { Label("Photo", systemImage: "photo") }
                Button { model.chooseFiles() } label: { Label("File", systemImage: "paperclip") }
                Spacer()
                Button(panel.saving ? "Saving…" : "Save note") {
                    panel.saving = true
                    Task { await model.saveNote(); panel.saving = false }
                }.buttonStyle(.borderedProminent).tint(.teal).keyboardShortcut(.return, modifiers: .command)
                    .disabled(panel.saving || model.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            Text("Drop photos or files here · Originals are saved before syncing")
                .font(.caption).foregroundStyle(.secondary).frame(maxWidth: .infinity).padding(.vertical, 12)
                .background(panel.dropTarget ? Color.teal.opacity(0.1) : Color.clear, in: RoundedRectangle(cornerRadius: 8))
                .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(.secondary.opacity(0.25), style: StrokeStyle(dash: [4])))
                .dropDestination(for: URL.self) { urls, _ in
                    Task { await model.importFiles(urls.filter(\.isFileURL)) }; return true
                } isTargeted: { panel.dropTarget = $0 }
            if !model.pending.isEmpty {
                DisclosureGroup("On this Mac · \(model.pending.count) pending") {
                    ScrollView {
                        VStack(spacing: 8) {
                            ForEach(model.pending.reversed()) { item in
                                HStack {
                                    Image(systemName: item.kind == "context" ? "text.viewfinder" : item.kind == "note" ? "note.text" : "doc")
                                    Text(item.title).lineLimit(1).font(.caption)
                                    Spacer()
                                    if item.captureID == nil {
                                        Button { Task { await model.discard(item) } } label: { Image(systemName: "xmark.circle") }
                                            .buttonStyle(.borderless).disabled(model.syncing).help("Discard local capture")
                                    }
                                }
                            }
                        }
                    }.frame(maxHeight: 130)
                }.font(.caption)
            }
            Button("Open your memory", systemImage: "arrow.up.right") { model.openWeb("memory") }
                .buttonStyle(.plain).foregroundStyle(.teal).disabled(!model.connected)
        }
    }
    private var sources: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Label("Computer activity", systemImage: "desktopcomputer").font(.headline)
                Toggle("Track apps, windows, and active / away time", isOn: $model.preferences.tracking)
                    .onChange(of: model.preferences.tracking) { _, _ in model.savePreferences() }
                Text(model.activityStatus).font(.caption).foregroundStyle(.teal)
                Picker("Away after", selection: $model.preferences.idleThreshold) {
                    Text("30 seconds").tag(30.0)
                    Text("1 minute").tag(60.0)
                    Text("3 minutes").tag(180.0)
                    Text("5 minutes").tag(300.0)
                }.onChange(of: model.preferences.idleThreshold) { _, _ in model.savePreferences() }
                Toggle("Remember document and page context", isOn: $model.preferences.context)
                    .onChange(of: model.preferences.context) { _, _ in model.savePreferences() }
                Text("Apps and window changes are tracked automatically. Document context refreshes as you work; unchanged text is not uploaded again.")
                    .font(.caption).foregroundStyle(.secondary)
                if !AXIsProcessTrusted() {
                    Button("Enable window and document access…") { model.enableAccessibility() }
                }
                Toggle("Use OCR when app text is unavailable", isOn: $model.preferences.visualFallback)
                    .onChange(of: model.preferences.visualFallback) { _, enabled in
                        if enabled { model.enableVisualFallback() } else { model.savePreferences() }
                    }
                Text("Optional Screen Recording access lets on-device OCR read the current window. Images are discarded. OCR waits during Low Power Mode.")
                    .font(.caption2).foregroundStyle(.secondary)
                DisclosureGroup("Excluded apps") {
                    ForEach(model.preferences.excludedApps, id: \.self) { id in
                        HStack {
                            Text(id).font(.caption).lineLimit(1)
                            Spacer()
                            Button("Remove") { model.preferences.excludedApps.removeAll { $0 == id }; model.savePreferences() }
                        }
                    }
                    Button("Exclude an app…") { model.excludeApp() }
                }.font(.caption)
                Divider()
                Label("Browser context", systemImage: "globe").font(.headline)
                Text(model.browserStatus).font(.caption).foregroundStyle(.teal)
                Text("Native Accessibility captures available browser context. Add the companion for reliable URLs, visible page text, navigation, and media state in Chromium and Firefox browsers.")
                    .font(.caption).foregroundStyle(.secondary)
                Button("Show browser companion files") {
                    let resources = Bundle.main.resourceURL?.appendingPathComponent("BrowserCompanion")
                    if let resources { NSWorkspace.shared.activateFileViewerSelecting([resources]) }
                }
                Text("Chromium: open chrome://extensions → Developer mode → Load unpacked. Choose the Chromium folder. Click its icon to paste the pairing code.")
                    .font(.caption2).foregroundStyle(.secondary)
                Button("Copy browser pairing code") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(model.browserToken, forType: .string)
                    model.message = "Paste the code in the browser companion"
                }
                Divider()
                Label("Folders worth remembering", systemImage: "folder").font(.headline)
                Text("New or changed PDFs, text notes, and photos. Direct children only, up to 25 MB per file. Checked about once a minute; held during Low Power Mode.")
                    .font(.caption).foregroundStyle(.secondary)
                ForEach(model.preferences.folders, id: \.self) { path in
                    HStack {
                        Text(URL(fileURLWithPath: path).lastPathComponent).font(.caption).help(path)
                        Spacer()
                        Button("Remove") { model.preferences.folders.removeAll { $0 == path }; model.savePreferences() }.buttonStyle(.borderless)
                    }
                }
                Button("Choose folder…", systemImage: "plus") { model.addFolder() }
                Text("Removing a source stops future collection. Existing captures stay in LifeLog; manage them there.")
                    .font(.caption2).foregroundStyle(.secondary)
            }
        }.frame(maxHeight: 440)
    }
    private var connection: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Connect to your LifeLog").font(.headline)
            Text("Use the server address and a device API key from your LifeLog settings. The key stays in macOS Keychain.")
                .font(.caption).foregroundStyle(.secondary)
            TextField("https://lifelog.example.com", text: $panel.server).textFieldStyle(.roundedBorder)
            SecureField("Device API key", text: $panel.key).textFieldStyle(.roundedBorder)
            Button("Save connection") { Task { await model.connect(server: panel.server, deviceKey: panel.key); panel.key = "" } }
                .buttonStyle(.borderedProminent).tint(.teal)
            Text("Notes and files work offline. Captures waiting to sync are encrypted on this Mac. Pausing affects automatic collection; saved items continue syncing.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

@MainActor
private final class PanelState: ObservableObject {
    @Published var page = "capture"
    @Published var server = ""
    @Published var key = ""
    @Published var saving = false
    @Published var dropTarget = false
}
