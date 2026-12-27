import SwiftUI
#if canImport(UIKit)
import UIKit
#endif

private enum LifeLogStyle {
    static let accent = Color.teal
    static var canvas: Color {
        #if canImport(UIKit)
        Color(uiColor: .systemGroupedBackground)
        #else
        Color(nsColor: .windowBackgroundColor)
        #endif
    }
}

extension View {
    func memoryPaper() -> some View {
        padding(18).frame(maxWidth: .infinity, alignment: .leading)
            .background(.background, in: RoundedRectangle(cornerRadius: 22))
    }
    func lifeLogPage(_ title: String) -> some View {
        #if os(iOS)
        navigationTitle(title).navigationBarTitleDisplayMode(.inline)
        #else
        navigationTitle(title)
        #endif
    }
}

struct StageLabel: View {
    let stage: MemoryStage
    var body: some View {
        Label(stage.title, systemImage: stage.symbol)
            .font(.caption.weight(.medium))
            .foregroundStyle(stage == .failed || stage == .incomplete || stage == .review ? Color.orange : .secondary)
    }
}

struct ExperienceEmptyState: View {
    let title: String
    let message: String
    var symbol = "leaf"
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Image(systemName: symbol).font(.title2).foregroundStyle(.teal).accessibilityHidden(true)
            Text(title).font(.headline)
            Text(message).font(.subheadline).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }.memoryPaper()
    }
}

struct ExperienceError: View {
    let message: String
    var retry: (() -> Void)? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(message, systemImage: "exclamationmark.circle").font(.subheadline).foregroundStyle(.orange)
            if let retry { Button("Try again", action: retry).font(.subheadline.bold()) }
        }.memoryPaper().accessibilityElement(children: .contain)
    }
}

struct RootView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @Environment(\.scenePhase) private var phase
    var body: some View {
        TabView(selection: $model.selectedTab) {
            TodayView().tag(AppTab.today).tabItem { Label("Today", systemImage: "sun.max") }
            MemoriesView().tag(AppTab.memories).tabItem { Label("Memories", systemImage: "rectangle.stack") }
            CaptureView().tag(AppTab.capture).tabItem { Label("Capture", systemImage: "plus.circle.fill") }
            AssistantView().tag(AppTab.assistant).tabItem { Label("Ask", systemImage: "sparkles") }
        }
        .id(life.scopeIdentity)
        .tint(LifeLogStyle.accent)
        // Large type is a front-door requirement (R18), not a setting:
        // never cap Dynamic Type below the user's OS choice, including
        // accessibility sizes. Cards stack instead of truncating.
        .onOpenURL { model.openDeepLink($0) }
        .onReceive(NotificationCenter.default.publisher(for: .lifeLogDeepLink)) {
            if let url = $0.object as? URL { model.openDeepLink(url) }
        }
        .sheet(item: $model.linkedCommitment) { item in
            NavigationStack {
                CommitmentDetailView(commitment: item)
                    .toolbar { Button("Done") { model.linkedCommitment = nil } }
            }
        }
        .sheet(isPresented: $model.showingSettings) { SettingsView() }
        .sheet(item: $model.pendingPairing) { invite in
            PairingView(invite: invite).presentationDragIndicator(.visible)
        }
        .alert("Pairing", isPresented: Binding(
            get: { model.pairingError != nil && model.pendingPairing == nil },
            set: { if !$0 { model.pairingError = nil } })) {
                Button("OK") { model.pairingError = nil }
            } message: { Text(model.pairingError ?? "") }
        .sheet(isPresented: $model.showingSchool) { SchoolMobileView().presentationDragIndicator(.visible) }
        .sheet(isPresented: $model.showingQueue) { QueueView() }
        .sheet(isPresented: $model.showingPrivacy) { PrivacyView() }
        .sheet(item: $model.exportedCapture) { export in
            NavigationStack {
                VStack(spacing: 20) {
                    Image(systemName: "archivebox").font(.largeTitle).foregroundStyle(.teal)
                    Text("Your capture, together").font(.title2.bold())
                    Text("Original files and the evidence LifeLog has preserved.").foregroundStyle(.secondary)
                    ShareLink("Share export", item: export.url).buttonStyle(.borderedProminent)
                }.padding().toolbar { Button("Done") { model.exportedCapture = nil } }
            }
        }
        .alert("LifeLog needs attention", isPresented: Binding(
            get: { model.lastCaptureError != nil }, set: { if !$0 { model.lastCaptureError = nil } })) {
                Button("OK") { model.lastCaptureError = nil }
            } message: { Text(model.lastCaptureError ?? "Please try again.") }
        .onChange(of: life.lastRefreshed) { _, _ in
            Task { await model.deliverPendingNotifications() }
        }
        .task(id: life.connectionID) {
            if !life.signedIn { await model.deliverPendingNotifications() }
            await life.refresh()
            await model.refreshSnapshot()
            await model.syncEngine.syncNow()
        }
        .onChange(of: phase) { _, value in
            if value == .active { Task { await life.refresh(); await model.refreshSnapshot() } }
        }
    }
}

struct ConnectionStatus: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    var body: some View {
        Button { model.showingQueue = true } label: {
            HStack(spacing: 7) {
                Image(systemName: model.syncEngine.lastError != nil ? "exclamationmark.icloud" : "checkmark.shield")
                Text(label).font(.caption.weight(.medium))
                Image(systemName: "chevron.right").font(.caption)
            }.foregroundStyle(model.syncEngine.lastError != nil ? Color.orange : .secondary)
        }.buttonStyle(.plain).accessibilityLabel("Capture storage and upload status: \(label)")
    }
    private var label: String {
        if !life.localAccessAllowed { return "Sign in to your capture account" }
        if model.syncEngine.lastError != nil { return "Upload needs attention · originals stay on iPhone" }
        if !life.captureConnected { return "Saved on iPhone · connect when you're ready" }
        if !model.syncEngine.isOnline { return "Offline · captures stay on iPhone" }
        if model.snapshot.pendingCount > 0 { return "\(model.snapshot.pendingCount) waiting to upload" }
        return "Uploads up to date"
    }
}

/// Right / Wrong / Not now, in the user's words, large enough to tap
/// standing in a hallway. Stacks vertically at accessibility type sizes
/// instead of squeezing or truncating. Extra choices only where the
/// lane needs them: a roster row pick IS the Right tap, attribution
/// adds "Not sure". Accessibility labels carry the consequence.
struct RatificationButtons: View {
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    let proposal: RatificationProposal
    let disabled: Bool
    let answer: (String, [String: RatificationValue]) -> Void

    var body: some View {
        let buttons = Group {
            ForEach(proposal.rightChoices, id: \.label) { choice in
                Button { answer("right", choice.value) } label: {
                    Label(choice.label, systemImage: "checkmark")
                        .frame(maxWidth: .infinity).padding(.vertical, 6)
                }
                .buttonStyle(.borderedProminent)
                .accessibilityLabel(choice.means.map { "\(choice.label). \($0)" } ?? choice.label)
            }
            if proposal.rightChoices.isEmpty {
                Button { answer("right", [:]) } label: {
                    Label("Right", systemImage: "checkmark")
                        .frame(maxWidth: .infinity).padding(.vertical, 6)
                }
                .buttonStyle(.borderedProminent)
                .accessibilityLabel(proposal.rightMeans.isEmpty
                    ? "Right" : "Right. \(proposal.rightMeans)")
            }
            Button { answer("wrong", [:]) } label: {
                Label("Wrong", systemImage: "xmark")
                    .frame(maxWidth: .infinity).padding(.vertical, 6)
            }
            .buttonStyle(.bordered)
            .accessibilityLabel(proposal.wrongMeans.isEmpty
                ? "Wrong" : "Wrong. \(proposal.wrongMeans)")
            ForEach(proposal.otherChoices, id: \.id) { choice in
                Button(choice.label) { answer(choice.id, choice.value) }
                    .frame(maxWidth: .infinity).padding(.vertical, 6)
                    .buttonStyle(.bordered)
                    .accessibilityLabel(choice.means.map { "\(choice.label). \($0)" } ?? choice.label)
            }
            Button("Not now") { answer("not_now", [:]) }
                .frame(maxWidth: .infinity).padding(.vertical, 6)
                .accessibilityLabel("Not now. Nothing changes; LifeLog will ask again later.")
        }
        .controlSize(.large)
        .disabled(disabled)
        if dynamicTypeSize.isAccessibilitySize || !proposal.extraChoices.isEmpty {
            VStack(spacing: 10) { buttons }
        } else {
            HStack(spacing: 10) { buttons }
        }
    }
}

/// The ONE ratification card (CI parity): school, timetable, roster,
/// attribution and structure proposals all render through this shape —
/// plain-words sentence, evidence, detail lines (shifts, snippet),
/// what Right/Wrong will do, and the silence line. Ignoring it
/// changes nothing.
struct RatificationCard: View {
    let proposal: RatificationProposal
    let saving: Bool
    let failed: Bool
    let answer: (String, [String: RatificationValue]) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("Worth a quick check"
                    + (proposal.confidenceWords.map { " · \($0)" } ?? ""),
                  systemImage: "sparkles")
                .font(.subheadline.bold()).foregroundStyle(.teal)
            Text(proposal.sentence).font(.title3.bold())
                .fixedSize(horizontal: false, vertical: true)
            ForEach(proposal.evidence, id: \.self) { line in
                Text(line).font(.body).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !proposal.details.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(proposal.details, id: \.self) { line in
                        Text(line).font(.body)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 14))
            }
            if !proposal.rightMeans.isEmpty {
                Text("Right: \(proposal.rightMeans)").font(.body)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !proposal.wrongMeans.isEmpty {
                Text("Wrong: \(proposal.wrongMeans)").font(.body)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if failed {
                Text("That answer didn't save. Nothing changed — try again.")
                    .font(.body).foregroundStyle(.orange)
            }
            RatificationButtons(proposal: proposal, disabled: saving, answer: answer)
            Text(proposal.silenceMeans).font(.footnote).foregroundStyle(.secondary)
        }
        .memoryPaper()
        .accessibilityElement(children: .contain)
    }
}

/// Loads the unified ask list quietly: an empty or failed load renders
/// nothing on Today rather than assigning homework. Today shows at
/// most one card (server priority: school first, so a student sees the
/// school ask while School is still hidden); Inbox shows them all.
struct RatificationCards: View {
    enum Scope { case today, inbox, school }
    @EnvironmentObject private var life: LifeLogExperience
    @EnvironmentObject private var model: AppModel
    let scope: Scope
    @State private var proposals: [RatificationProposal] = []
    @State private var answered: Set<String> = []
    @State private var savingID: String?
    @State private var failedID: String?
    @State private var loadFailed = false

    private var shown: [RatificationProposal] {
        let pending = proposals.filter { !answered.contains($0.id) }
        switch scope {
        case .today: return Array(pending.prefix(1))
        case .inbox: return pending
        case .school:
            // Timetable card lives with School too, one ask at a time.
            return Array(pending.filter {
                $0.kind == "school_activation" || $0.kind == "timetable"
            }.prefix(1))
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if scope == .inbox && loadFailed {
                Text("LifeLog couldn't load its questions just now. Nothing was changed.")
                    .font(.body).foregroundStyle(.orange)
            }
            ForEach(shown) { proposal in
                RatificationCard(
                    proposal: proposal,
                    saving: savingID == proposal.id,
                    failed: failedID == proposal.id
                ) { decision, value in
                    Task { await decide(proposal, decision: decision, value: value) }
                }
            }
        }
        .task(id: life.connectionID) { await load() }
    }

    private func load() async {
        guard life.signedIn else { proposals = []; return }
        do {
            proposals = try await life.api.ratificationProposals().proposals
            loadFailed = false
        } catch {
            if scope == .inbox { loadFailed = true }
        }
    }

    private func decide(
        _ proposal: RatificationProposal, decision: String,
        value: [String: RatificationValue]
    ) async {
        savingID = proposal.id
        defer { savingID = nil }
        do {
            try await life.api.decideRatification(
                proposal, decision: decision, value: value)
            answered.insert(proposal.id)
            failedID = nil
            // School/timetable answers change what School shows.
            await model.refreshSchool()
            await life.refresh()
            await load()
        } catch {
            failedID = proposal.id
        }
    }
}

/// Roster door (CI/AZ parity): paste roster text or pick a saved,
/// already-read capture. Proposing applies nothing; the card above
/// is where shifts are ratified. Unreadable rosters are said plainly.
struct RosterDoor: View {
    @EnvironmentObject private var life: LifeLogExperience
    @State private var text = ""
    @State private var captureID: UUID?
    @State private var notice: String?
    @State private var working = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Work roster").font(.headline)
            Text("Paste a roster, or pick a saved photo LifeLog has read. LifeLog will propose your shifts for you to check — nothing is added until you say Right.")
                .font(.body).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            TextEditor(text: $text)
                .frame(minHeight: 90)
                .accessibilityLabel("Paste roster text")
            if !life.captures.isEmpty {
                Picker("Or a saved capture", selection: $captureID) {
                    Text("None").tag(UUID?.none)
                    ForEach(life.captures.prefix(20)) { capture in
                        Text(capture.title).tag(Optional(capture.id))
                    }
                }
            }
            Button(working ? "Reading…" : "Read this roster") {
                Task { await propose() }
            }
            .buttonStyle(.borderedProminent).controlSize(.large)
            .disabled(working || (text.trimmingCharacters(
                in: .whitespacesAndNewlines).isEmpty && captureID == nil))
            if let notice {
                Text(notice).font(.body).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .memoryPaper()
    }

    private func propose() async {
        working = true
        defer { working = false }
        let pasted = text.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            notice = try await life.api.proposeRoster(
                text: pasted.isEmpty ? nil : pasted,
                captureID: pasted.isEmpty ? captureID : nil)
            text = ""
        } catch {
            notice = error.localizedDescription
        }
    }
}

/// Guest/welcome door (CJ parity): one thing, big type, kept on this
/// iPhone before any receipt, honestly not sent yet, ingested exactly
/// once after sign-in by the vault sync. Helper boundaries stated;
/// discard is explicit two-step and the only unsaved exit.
struct WelcomeCard: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @State private var camera = false
    @State private var words = ""
    @State private var writing = false
    @State private var helper = false
    @State private var working = false
    @State private var notice: String?
    @State private var confirmingDiscard = false
    @StateObject private var spoken = SpokenAskController()
    @AppStorage("welcomeReceiptDismissed") private var receiptDismissed = ""

    private var receiptID: String {
        (model.welcomeArtifacts.map { $0.id.uuidString }
            + model.welcomeNotes.map { $0.id.uuidString })
            .sorted().joined(separator: ",")
    }

    var body: some View {
        Group {
            switch model.welcomeState {
            case .none:
                if !life.captureConnected { door }
            case .waiting, .failed:
                waiting
            case .saved:
                if receiptDismissed != receiptID { saved }
            }
        }
        #if os(iOS)
        .sheet(isPresented: $camera) {
            PhotoCamera { data in Task { await stage(data) } }
                .ignoresSafeArea()
        }
        #endif
    }

    private var door: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Start with one thing").font(.largeTitle.bold())
                .fixedSize(horizontal: false, vertical: true)
            Text("Photograph a letter, a board, a roster — or write the words down. No account needed yet.")
                .font(.title3).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Toggle("Someone is helping me", isOn: $helper).font(.title3)
            if helper {
                Text("A helper only taps or types what you tell them, and only saves when you say yes. They get no account, no password and none of your memories, and nothing is sent to them. Take the phone back any time to cut them off.")
                    .font(.body).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            #if os(iOS)
            Button { camera = true } label: {
                Label("Photograph it", systemImage: "camera.fill")
                    .font(.title3.bold()).frame(maxWidth: .infinity)
                    .padding(.vertical, 10)
            }
            .buttonStyle(.borderedProminent).controlSize(.large)
            .disabled(working)
            #endif
            if writing {
                TextEditor(text: $words)
                    .frame(minHeight: 110).font(.title3)
                    .accessibilityLabel("Your words")
                Button(working ? "Keeping…" : "Keep these words") {
                    Task { await keepWords() }
                }
                .buttonStyle(.borderedProminent).controlSize(.large)
                .disabled(working || words.trimmingCharacters(
                    in: .whitespacesAndNewlines).isEmpty)
            } else {
                Button("Write the words instead") { writing = true }
                    .font(.title3.bold()).frame(maxWidth: .infinity)
                    .padding(.vertical, 10)
                    .buttonStyle(.bordered).controlSize(.large)
            }
            readAloud("Start with one thing. Photograph a letter, a board, or a roster, or write the words down. No account is needed yet. It is kept on this iPhone, not sent anywhere, until you sign in.")
            if let notice {
                Text(notice).font(.body).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .memoryPaper()
    }

    private var waiting: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("Kept on this iPhone", systemImage: "checkmark.shield")
                .font(.title2.bold()).foregroundStyle(.teal)
            Text(model.welcomeState == .failed
                ? "It could not be added yet, but it is still kept here. Nothing was dropped."
                : "Not sent yet, and not in your LifeLog yet. Sign in and it will be added once, as itself. If you stop or close the app, it will still be here. If this iPhone is lost before you sign in, it is lost with it.")
                .font(.title3).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if helper {
                Text("Sign-in is for you alone. Your helper should look away and never type or keep your password.")
                    .font(.body).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button(life.captureConnected ? "Try adding it now" : "Sign in to add it") {
                if life.captureConnected {
                    Task { await model.syncEngine.syncNow(); await model.refreshSnapshot() }
                } else {
                    model.showingSettings = true
                }
            }
            .buttonStyle(.borderedProminent).controlSize(.large)
            readAloud("Kept on this iPhone. Not sent yet. Sign in and it will be added once. It will still be here if you stop.")
            if !life.captureConnected {
                if confirmingDiscard {
                    Button("Yes, throw it away for good", role: .destructive) {
                        Task {
                            if await model.discardWelcomeDrafts() {
                                confirmingDiscard = false
                                words = ""; writing = false
                            } else {
                                notice = "This iPhone could not throw that away. It is still kept here."
                            }
                        }
                    }
                    .controlSize(.large)
                    Button("Keep it") { confirmingDiscard = false }
                        .controlSize(.large)
                } else {
                    Button("Throw it away", role: .destructive) {
                        confirmingDiscard = true
                    }
                    .controlSize(.large)
                }
            }
            if let notice {
                Text(notice).font(.body).foregroundStyle(.orange)
            }
        }
        .memoryPaper()
    }

    private var saved: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("Saved in your LifeLog", systemImage: "checkmark.circle.fill")
                .font(.title2.bold()).foregroundStyle(.teal)
            Text("You can put it out of your mind.")
                .font(.title3).foregroundStyle(.secondary)
            readAloud("Saved in your LifeLog. You can put it out of your mind.")
            Button("Done") { receiptDismissed = receiptID }
                .buttonStyle(.borderedProminent).controlSize(.large)
        }
        .memoryPaper()
    }

    private func readAloud(_ text: String) -> some View {
        Button {
            if spoken.speaking { spoken.stopSpeaking() } else { spoken.speak(text) }
        } label: {
            Label(spoken.speaking ? "Stop" : "Read this aloud",
                  systemImage: "speaker.wave.2")
                .font(.title3.bold())
        }
        .controlSize(.large)
    }

    private func keepWords() async {
        working = true
        defer { working = false }
        if await model.saveNote(words, welcome: true, helperAssisted: helper) {
            words = ""; writing = false; notice = nil
        } else {
            notice = "NOT saved yet. Your words are still on this screen — try again before leaving."
        }
    }

    private func stage(_ data: Data) async {
        working = true
        defer { working = false }
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("welcome-\(UUID()).jpg")
        do {
            try data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        } catch {
            notice = "NOT saved yet. This photo could not be kept safely — try again."
            return
        }
        defer { try? FileManager.default.removeItem(at: url) }
        if await model.preserveImportedFile(
            url, kind: .photo, mimeType: "image/jpeg",
            welcome: true, helperAssisted: helper) != nil {
            notice = nil
        } else {
            notice = "NOT saved yet. Try again before leaving."
        }
    }
}

/// Hero capture on Today: photograph it or say it, zero fields, then a
/// receipt that lets the phone go back in the pocket.
struct HeroCaptureCard: View {
    @EnvironmentObject private var model: AppModel
    @State private var camera = false
    @State private var working = false
    @State private var lastImport: UUID?
    @State private var notice: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Keep something").font(.title3.bold())
            Text("A board, a letter, a thought. Photograph it or say it — no forms, no folders.")
                .font(.body).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            #if os(iOS)
            Button { camera = true } label: {
                Label("Photograph it", systemImage: "camera.fill")
                    .font(.headline).frame(maxWidth: .infinity).padding(.vertical, 10)
            }
            .buttonStyle(.borderedProminent).controlSize(.large)
            .disabled(working)
            #endif
            Button {
                Task {
                    await model.startRecording()
                    model.selectedTab = .capture
                }
            } label: {
                Label("Say it", systemImage: "waveform")
                    .font(.headline).frame(maxWidth: .infinity).padding(.vertical, 10)
            }
            .buttonStyle(.bordered).controlSize(.large)
            .disabled(working || model.audio.isRecording)
            if working { ProgressView("Saving…") }
            if let notice {
                Label(notice, systemImage: "exclamationmark.circle")
                    .font(.body).foregroundStyle(.orange)
            }
            #if os(iOS)
            if let lastImport,
               let artifact = model.snapshot.artifacts.first(where: { $0.id == lastImport }) {
                ImportReceipt(artifact: artifact).id(artifact.id)
            }
            #endif
        }
        .memoryPaper()
        #if os(iOS)
        .sheet(isPresented: $camera) {
            PhotoCamera { data in Task { await stage(data) } }
                .ignoresSafeArea()
        }
        #endif
    }

    private func stage(_ data: Data) async {
        working = true
        defer { working = false }
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("capture-\(UUID()).jpg")
        do {
            try data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        } catch {
            notice = "This photo couldn't be saved safely. Please try again."
            return
        }
        defer { try? FileManager.default.removeItem(at: url) }
        if let saved = await model.preserveImportedFile(url, kind: .photo, mimeType: "image/jpeg") {
            lastImport = saved
            notice = nil
            await model.refreshSnapshot()
            Task { await model.syncEngine.syncNow() }
        } else {
            notice = "Not saved yet. Open Capture and try again before leaving."
        }
    }
}

struct TodayView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @State private var inbox = false
    @State private var selectedSubject: SubjectUpdate?
    private var cards: [MemoryCard] { MemoryCard.merged(captures: life.captures, snapshot: model.snapshot) }
    private var shownWork: [LifeCommitment] {
        let urgent = life.work.filter { $0.isOverdue || $0.dueToday }
        let upcoming = life.work.filter { !$0.isOverdue && !$0.dueToday }
        if urgent.count >= 3 { return urgent }
        return urgent + Array(upcoming.prefix(3 - urgent.count))
    }
    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(Date.now.formatted(.dateTime.weekday(.wide).month(.abbreviated).day()))
                            .font(.subheadline.weight(.medium)).foregroundStyle(.secondary)
                        Text("Today").font(.largeTitle.bold()).fixedSize(horizontal: false, vertical: true)
                        ConnectionStatus()
                    }.padding(.top, 8)
                    WelcomeCard()
                    // The welcome door is the guest front door; the hero
                    // returns once connected or a first thing is kept.
                    if life.captureConnected || model.welcomeState != .none {
                        HeroCaptureCard()
                    }
                    if life.signedIn {
                        RatificationCards(scope: .today)
                    }
                    if model.audio.isRecording { ActiveRecordingCard() }
                    if let reminderWarning = model.reminderWarning {
                        Label(reminderWarning, systemImage: "bell.slash")
                            .font(.footnote)
                            .foregroundStyle(.orange)
                            .memoryPaper()
                    }
                    if !life.signedIn {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Your life, connected").font(.headline)
                            Text("Capture now. Connect your LifeLog account to see shared memories, commitments and questions.")
                                .font(.subheadline).foregroundStyle(.secondary)
                            Button("Connect LifeLog") { model.showingSettings = true }.buttonStyle(.borderedProminent)
                        }.memoryPaper()
                    }
                    if life.signedIn {
                        QuestionConnections(capture: nil).id(life.scopeIdentity)
                    }
                    if life.signedIn, let subject = life.returningSubject {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Pick up where you left off").font(.subheadline.weight(.medium)).foregroundStyle(.teal)
                            Text(subject.title).font(.title2.bold())
                            if let context = subject.context { Text(context).font(.caption).foregroundStyle(.secondary) }
                            if let earlier = subject.previous {
                                Text(earlier.observedAt.formatted(date: .abbreviated, time: .omitted)).font(.caption).foregroundStyle(.secondary)
                                Text(earlier.quote ?? earlier.statement).foregroundStyle(.secondary).lineLimit(3)
                            }
                            Text(subject.observedAt.formatted(date: .abbreviated, time: .omitted)).font(.caption).foregroundStyle(.secondary)
                            Text(subject.quote ?? subject.statement).lineLimit(5)
                            if subject.status == "conflicting" { Text("Accounts disagree").foregroundStyle(.orange) }
                            Button("Ask about this") { selectedSubject = subject }.buttonStyle(.bordered)
                        }.memoryPaper()
                    } else if let error = life.failures["Recent memories"] {
                        ExperienceError(message: error) { Task { await life.refresh() } }
                    }
                    if let title = life.nextAction?["title"].string {
                        VStack(alignment: .leading, spacing: 10) {
                            Label("A place to start", systemImage: "arrow.up.right").font(.caption.bold()).foregroundStyle(.teal)
                            Text(title).font(.title3.bold())
                            if let minutes = life.nextAction?["start_minutes"].number {
                                Text("A suggested \(Int(minutes))-minute start").font(.subheadline).foregroundStyle(.secondary)
                            }
                        }.memoryPaper()
                    }
                    if life.signedIn && !life.calendarToday.isEmpty {
                        VStack(alignment: .leading, spacing: 14) {
                            Label("On your calendar today", systemImage: "calendar")
                                .font(.headline)
                                .foregroundStyle(.teal)
                            ForEach(life.calendarToday) { event in
                                HStack(alignment: .top, spacing: 12) {
                                    Text(event.allDay ? "All day" : event.startAt.formatted(date: .omitted, time: .shortened))
                                        .font(.caption.weight(.medium))
                                        .foregroundStyle(.teal)
                                        .frame(minWidth: 68, alignment: .leading)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(event.title).font(.subheadline.weight(.medium))
                                        if let location = event.location, !location.isEmpty {
                                            Text(location).font(.caption).foregroundStyle(.secondary)
                                        }
                                    }
                                    Spacer(minLength: 0)
                                }
                            }
                        }.memoryPaper()
                    }
                    if life.signedIn {
                        HStack {
                            Text("Commitments").font(.title2.bold())
                            Spacer()
                            NavigationLink("See all") { CommitmentsView() }.font(.subheadline)
                        }
                        if let error = life.failures["Commitments"] { ExperienceError(message: error) { Task { await life.refresh() } } }
                        else if life.work.isEmpty && !life.isRefreshing {
                            ExperienceEmptyState(title: "Room to breathe", message: "No open commitments in the information LifeLog has processed. Capture something to keep it in mind.", symbol: "checkmark.circle")
                        } else {
                            VStack(alignment: .leading, spacing: 16) {
                                ForEach(shownWork) { item in
                                    NavigationLink { CommitmentDetailView(commitment: item) } label: { CommitmentRow(item: item) }
                                        .buttonStyle(.plain)
                                }
                                if life.work.count > shownWork.count {
                                    Divider()
                                    NavigationLink { CommitmentsView() } label: {
                                        HStack {
                                            Text("+ \(life.work.count - shownWork.count) more upcoming")
                                                .font(.subheadline.weight(.medium))
                                                .foregroundStyle(.teal)
                                            Spacer()
                                            Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
                                        }
                                    }.buttonStyle(.plain)
                                }
                            }.memoryPaper()
                        }
                        if !life.reviews.isEmpty {
                            Button { inbox = true } label: {
                                HStack(spacing: 12) {
                                    Image(systemName: "tray").font(.title2)
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text("\(life.reviews.count) things to clarify").font(.headline)
                                        Text("Small questions that help LifeLog get it right.").font(.caption).foregroundStyle(.secondary)
                                    }
                                    Spacer(); Image(systemName: "chevron.right")
                                }.memoryPaper()
                            }.buttonStyle(.plain)
                        }
                    }
                    HStack {
                        Text("Recently saved").font(.title2.bold()); Spacer()
                        Button("See all") { model.selectedTab = .memories }.font(.subheadline)
                    }
                    if cards.isEmpty {
                        ExperienceEmptyState(title: "Keep something that matters", message: "A photo, a thought, a voice note. It starts with one capture.", symbol: "plus.circle")
                    } else {
                        VStack(spacing: 18) {
                            ForEach(cards.prefix(4)) { item in
                                NavigationLink { SavedMemoryView(item: item) } label: { MemoryCardRow(item: item) }.buttonStyle(.plain)
                            }
                        }.memoryPaper()
                    }
                    Button { model.selectedTab = .capture } label: {
                        Label("More ways to capture", systemImage: "plus").font(.headline).frame(maxWidth: .infinity).padding(.vertical, 8)
                    }.buttonStyle(.bordered).controlSize(.large)
                    if !life.failures.isEmpty {
                        Text("Some server information couldn't refresh. Saved captures remain available on this iPhone.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }.padding(20)
            }.background(LifeLogStyle.canvas).lifeLogPage("LifeLog")
                .toolbar {
                    ToolbarItemGroup(placement: .primaryAction) {
                        Button { inbox = true } label: { Image(systemName: life.reviews.isEmpty ? "tray" : "tray.full") }
                            .accessibilityLabel("Inbox, \(life.reviews.count) pending reviews")
                        Button { model.showingSettings = true } label: { Image(systemName: "gearshape") }.accessibilityLabel("Settings")
                    }
                }
                .task(id: life.connectionID) { if life.signedIn { await model.refreshSchool() } }
                .refreshable { await life.refresh(); await model.refreshSchool(); await model.refreshSnapshot(); await model.syncEngine.syncNow() }
                .sheet(item: $selectedSubject) { subject in
                    AssistantView(anchor: subject).presentationDragIndicator(.visible)
                }
                .sheet(isPresented: $inbox) { InboxView() }
                .overlay { if life.isRefreshing && cards.isEmpty && life.work.isEmpty { ProgressView().allowsHitTesting(false) } }
        }
    }
}

struct ActiveRecordingCard: View {
    @EnvironmentObject private var model: AppModel
    var body: some View {
        Button { model.selectedTab = .capture } label: {
            HStack(spacing: 12) {
                Image(systemName: "record.circle").font(.title2).foregroundStyle(.red)
                VStack(alignment: .leading, spacing: 4) {
                    Text("Recording · \(model.audio.duration.formattedDuration)").font(.headline).monospacedDigit()
                    Text("Tap to add a note or finish").font(.caption).foregroundStyle(.secondary)
                }; Spacer(); Image(systemName: "chevron.right")
            }.memoryPaper()
        }.buttonStyle(.plain)
    }
}

struct MemoryCardRow: View {
    let item: MemoryCard
    var body: some View {
        HStack(alignment: .top, spacing: 13) {
            Image(systemName: item.symbol).font(.title3).foregroundStyle(.teal)
                .frame(width: 42, height: 42).background(.teal.opacity(0.09), in: RoundedRectangle(cornerRadius: 13))
            VStack(alignment: .leading, spacing: 6) {
                Text(item.title).font(.headline).lineLimit(2).multilineTextAlignment(.leading)
                Text(item.date.formatted(date: .abbreviated, time: .shortened)).font(.caption).foregroundStyle(.secondary)
                StageLabel(stage: item.stage)
            }
            Spacer(minLength: 0); Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
        }.contentShape(Rectangle())
    }
}

private struct KeptAnswers: View {
    @EnvironmentObject private var life: LifeLogExperience
    @State private var answers: [QuestionMatch] = []

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !answers.isEmpty {
                Text("Answers you kept").font(.headline)
                ForEach(answers) { answer in
                    NavigationLink {
                        SavedMemoryView(item: MemoryCard(id: "server:\(answer.questionID)", title: "Question",
                            text: nil, kind: "note", date: answer.askedAt, stage: .uploaded,
                            serverID: answer.questionID, artifact: nil))
                    } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(answer.question).font(.subheadline.weight(.medium))
                            Text("“\(answer.quote)”").font(.system(.body, design: .serif)).lineLimit(2)
                            if answer.kind == "calendar" {
                                Text("Scheduled · \(answer.occurredAt.formatted())").font(.caption)
                            }
                        }.memoryPaper()
                    }.buttonStyle(.plain)
                }
            }
        }.task(id: life.lastRefreshed) {
            let page = try? await life.api.questionMatches(kept: true)
            if !Task.isCancelled { answers = page?.items ?? [] }
        }
    }
}

struct MemoriesView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @State private var mode = "Saved"
    @State private var query = ""
    @State private var hits: [RecallHit] = []
    @State private var searching = false
    @State private var searched = false
    @State private var error: String?
    @State private var day = Date.now
    @State private var area: UUID?
    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    if !query.isEmpty {
                        if life.signedIn {
                            areaPicker
                            if let error { ExperienceError(message: error) { Task { await search() } } }
                            if searching { ProgressView("Searching as you type…").frame(maxWidth: .infinity) }
                            else if searched && hits.isEmpty { ExperienceEmptyState(title: "No matches yet", message: "Try a name or a phrase from the original.", symbol: "magnifyingglass") }
                            ForEach(hits) { hit in
                                NavigationLink { RecallDetailView(hit: hit) } label: {
                                    VStack(alignment: .leading, spacing: 8) {
                                        Text(hit.title ?? "Remembered information").font(.headline)
                                        Text(hit.content).font(.subheadline).foregroundStyle(.secondary).lineLimit(4)
                                        Text(hit.sourceType.replacingOccurrences(of: "_", with: " ")).font(.caption).foregroundStyle(.teal)
                                    }.memoryPaper()
                                }.buttonStyle(.plain)
                            }
                        } else { ExperienceEmptyState(title: "Connect to search", message: "Your local captures are below. Sign in to search shared LifeLog memory.", symbol: "magnifyingglass") }
                    } else {
                        Picker("Browse memories", selection: $mode) {
                            Text("Saved").tag("Saved"); Text("Timeline").tag("Timeline")
                        }.pickerStyle(.segmented)
                        if mode == "Saved" {
                            if life.signedIn { KeptAnswers().id(life.scopeIdentity + life.questionRevision.uuidString) }
                            if let error = life.failures["Saved captures"] { ExperienceError(message: error) { Task { await life.refresh() } } }
                            Text("Photos, recordings, notes and files, together. Status tells you what is saved and what has been processed.")
                                .font(.subheadline).foregroundStyle(.secondary)
                            let cards = MemoryCard.merged(captures: life.captures, snapshot: model.snapshot)
                            if cards.isEmpty { ExperienceEmptyState(title: "Your memory starts here", message: "Use Capture to save anything you want to keep.", symbol: "rectangle.stack") }
                            ForEach(cards) { item in
                                NavigationLink { SavedMemoryView(item: item) } label: { MemoryCardRow(item: item).memoryPaper() }.buttonStyle(.plain)
                            }
                            if life.captures.count >= 100 { Text("Showing the latest 100 server captures. Search to find older information.").font(.caption).foregroundStyle(.secondary) }
                        } else {
                            DatePicker("Day", selection: $day, displayedComponents: .date)
                            areaPicker
                            DayTimelineView(day: day, area: area)
                        }
                    }
                }.padding(20)
            }.background(LifeLogStyle.canvas).lifeLogPage("Memories")
                .searchable(text: $query, prompt: "People, projects, moments…")
                // Search as you type (web parity): debounced, stale
                // searches cancelled by the task identity. No button,
                // no pressing Search.
                .task(id: query + "|" + (area?.uuidString ?? "all")) {
                    guard LiveSearch.shouldSearch(query), life.signedIn else {
                        searched = false; hits = []; error = nil; searching = false
                        return
                    }
                    try? await Task.sleep(for: .milliseconds(LiveSearch.debounceMilliseconds))
                    guard !Task.isCancelled else { return }
                    await search()
                }
                .toolbar { Button { model.showingSettings = true } label: { Image(systemName: "gearshape") }.accessibilityLabel("Settings") }
                .refreshable { await life.refresh(); await model.refreshSnapshot() }
        }
    }
    private var areaPicker: some View {
        Picker("Looking in", selection: $area) {
            Text("Whole life").tag(UUID?.none)
            ForEach(life.areas) { item in Text(item.name).tag(Optional(item.id)) }
        }
    }
    private func search() async {
        let text = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, life.signedIn else { return }
        let requestedArea = area; let scope = life.scopeIdentity
        searching = true; error = nil
        defer { searching = false }
        do {
            let value = try await life.api.recall(text, area: requestedArea)
            guard !Task.isCancelled,
                  query.trimmingCharacters(in: .whitespacesAndNewlines) == text,
                  area == requestedArea, scope == life.scopeIdentity else { return }
            hits = value.hits; searched = true
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }
}

struct DayTimelineView: View {
    @EnvironmentObject private var life: LifeLogExperience
    let day: Date
    let area: UUID?
    @State private var mode = "Recorded"
    @State private var recorded: [RecordedMoment] = []
    @State private var interpreted: [InterpretedMoment] = []
    @State private var cursor: String?
    @State private var moreInterpretations = false
    @State private var loading = false
    @State private var error: String?
    @State private var generation = UUID()
    private var identity: String { LifeLogDates.localDay(day) + (area?.uuidString ?? "all") + mode + life.scopeIdentity }
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Picker("Timeline source", selection: $mode) {
                Text("Recorded").tag("Recorded"); Text("Interpreted").tag("Interpreted")
            }.pickerStyle(.segmented)
            Text(mode == "Recorded" ? "Timestamped evidence remains visible even when AI is unavailable. Plans are labelled separately."
                 : "Evidence-backed interpretations can be provisional, overlap, and change as new evidence arrives.")
                .font(.caption).foregroundStyle(.secondary)
            if !life.signedIn { ExperienceEmptyState(title: "Connect to browse your history", message: "Local captures are available in Saved.", symbol: "clock") }
            if let error { ExperienceError(message: error) { Task { await load(reset: true) } } }
            ForEach(recorded) { item in
                VStack(alignment: .leading, spacing: 8) {
                    HStack { Text(item.recordKind == "planned" ? "PLANNED" : "RECORDED").font(.caption.bold()).foregroundStyle(.teal)
                        Spacer(); Text(item.occurredAt.formatted(date: .omitted, time: .shortened)).font(.caption).foregroundStyle(.secondary) }
                    Text(item.title).font(.headline)
                    if let text = item.text { Text(text).font(.subheadline).lineLimit(5) }
                    Text("Received \(item.receivedAt.formatted(date: .abbreviated, time: .shortened))").font(.caption).foregroundStyle(.secondary)
                    if item.sourceType == "capture" {
                        NavigationLink("Inspect capture") { SavedMemoryView(item: MemoryCard(id: "server:\(item.id)", title: item.title,
                            text: item.text, kind: item.eventType, date: item.occurredAt, stage: .uploaded,
                            serverID: item.id, artifact: nil)) }
                    }
                }.memoryPaper()
            }
            ForEach(interpreted) { item in
                VStack(alignment: .leading, spacing: 8) {
                    Label("Provisional interpretation", systemImage: "sparkles").font(.caption).foregroundStyle(.teal)
                    Text(item.activity).font(.headline)
                    Text("\(item.startTime.formatted(date: .omitted, time: .shortened)) – \((item.endTime ?? item.startTime).formatted(date: .omitted, time: .shortened))")
                        .font(.caption).foregroundStyle(.secondary)
                    if let notes = item.notes, !notes.isEmpty { Text(notes).font(.subheadline) }
                }.memoryPaper()
            }
            if loading { ProgressView().frame(maxWidth: .infinity) }
            else if error == nil && life.signedIn && recorded.isEmpty && interpreted.isEmpty {
                ExperienceEmptyState(title: "Nothing recorded for this day", message: "Try another date, Life Area or timeline view.", symbol: "clock")
            }
            if cursor != nil || moreInterpretations { Button("Load more") { Task { await load(reset: false) } }.disabled(loading) }
        }.task(id: identity) { await load(reset: true) }
    }
    private func load(reset: Bool) async {
        guard life.signedIn else { return }
        if reset { generation = UUID(); recorded = []; interpreted = []; cursor = nil; moreInterpretations = false }
        let token = generation; let requested = identity
        loading = true; error = nil
        defer { if token == generation { loading = false } }
        do {
            if mode == "Recorded" {
                let value = try await life.api.recordedDay(day, cursor: reset ? nil : cursor, area: area)
                guard token == generation, requested == identity else { return }
                let known = Set(recorded.map(\.id)); recorded += value.items.filter { !known.contains($0.id) }; cursor = value.nextCursor
            } else {
                let value = try await life.api.interpretedDay(day, area: area, offset: reset ? 0 : interpreted.count)
                guard token == generation, requested == identity else { return }
                interpreted += value; moreInterpretations = value.count == 50
            }
        } catch { if token == generation { self.error = error.localizedDescription } }
    }
}

struct RecallDetailView: View {
    let hit: RecallHit
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Label(hit.sourceType.replacingOccurrences(of: "_", with: " ").capitalized, systemImage: "text.magnifyingglass").font(.caption).foregroundStyle(.teal)
                Text(hit.title ?? "Memory").font(.title.bold())
                Text(hit.content).textSelection(.enabled)
                if let modality = hit.metadata["modality"].string {
                    Text("Basis: \(modality)").font(.subheadline).foregroundStyle(.secondary)
                }
                if let date = hit.occurredAt { Text(date.formatted(date: .long, time: .shortened)).font(.caption).foregroundStyle(.secondary) }
                if let id = UUID(uuidString: hit.sourceID), hit.sourceType == "capture" {
                    NavigationLink("Open original capture") { SavedMemoryView(item: MemoryCard(id: hit.id, title: hit.title ?? "Capture", text: nil,
                        kind: "file", date: hit.occurredAt ?? .now, stage: .uploaded, serverID: id, artifact: nil)) }
                }
                Text("Retrieved memory can include a report, an inference or an unresolved question. Its wording and source matter.")
                    .font(.caption).foregroundStyle(.secondary)
            }.padding(20)
        }.lifeLogPage("Memory")
    }
}

struct CommitmentRow: View {
    let item: LifeCommitment
    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: item.fulfillmentPending ? "paperplane" : "circle").foregroundStyle(.teal).padding(.top, 3)
            VStack(alignment: .leading, spacing: 6) {
                Text(item.title).font(.headline).multilineTextAlignment(.leading)
                Text(item.fulfillmentPending ? "Work finished · delivery still pending" : item.deadline)
                    .font(.caption).foregroundStyle(item.isOverdue ? Color.orange : .secondary)
            }
            Spacer(minLength: 0); Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
        }.contentShape(Rectangle())
    }
}

struct CommitmentsView: View {
    @EnvironmentObject private var life: LifeLogExperience
    var body: some View {
        List {
            Section {
                Text("The things you've committed to, across your life. Finished work and submitted work are tracked separately.")
                    .font(.subheadline).foregroundStyle(.secondary)
            }
            ForEach(life.work) { item in
                NavigationLink { CommitmentDetailView(commitment: item) } label: { CommitmentRow(item: item) }
            }
            if life.work.isEmpty { Text(life.failures["Commitments"] ?? "No open commitments in processed information.").foregroundStyle(.secondary) }
        }.lifeLogPage("Commitments").refreshable { await life.refresh() }
    }
}

struct CommitmentDetailView: View {
    @EnvironmentObject private var life: LifeLogExperience
    @Environment(\.dismiss) private var dismiss
    let commitment: LifeCommitment
    @State private var outcome: String?
    @State private var confirmation = false
    @State private var saving = false
    @State private var error: String?
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Text(commitment.title).font(.largeTitle.bold())
                Label(commitment.deadline, systemImage: "calendar").foregroundStyle(.secondary)
                if commitment.dueAt != nil || commitment.dueDate != nil {
                    DeadlineReminderView(original: commitment)
                }
                if commitment.fulfillmentPending {
                    Text("The work is finished. Sending, submitting or delivering it is still a separate step.").memoryPaper()
                }
                if !commitment.blockers.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Still to clarify").font(.headline)
                        ForEach(commitment.blockers, id: \.self) { Text($0).font(.subheadline).foregroundStyle(.secondary) }
                    }.memoryPaper()
                }
                VStack(alignment: .leading, spacing: 12) {
                    Text("Where this came from").font(.headline)
                    if commitment.sourceCaptureIDs.isEmpty {
                        Text("An original capture link isn't available for this item.").foregroundStyle(.secondary)
                    }
                    ForEach(commitment.sourceCaptureIDs, id: \.self) { id in
                        NavigationLink("Inspect source capture") { SavedMemoryView(item: MemoryCard(id: "server:\(id)", title: "Source capture",
                            text: nil, kind: "file", date: .now, stage: .uploaded, serverID: id, artifact: nil)) }
                    }
                }.memoryPaper()
                if let error { ExperienceError(message: error) }
                Button(commitment.fulfillmentPending ? "Confirm the outcome…" : "I've finished the work…") {
                    outcome = "finished"; confirmation = true
                }.buttonStyle(.borderedProminent).disabled(saving || commitment.fulfillmentPending)
                if let action = commitment.fulfillmentAction {
                    Button(action == "submit" ? "I've submitted it…" : action == "send" ? "I've sent it…" : action == "pay" ? "I've paid it…" : "I've delivered it…") {
                        outcome = action == "submit" ? "submitted" : action == "pay" ? "paid" : "delivered"
                        confirmation = true
                    }.buttonStyle(.bordered).disabled(saving)
                }
                if commitment.canKeepAsMemory == true {
                    Button("Keep as memory only") {
                        outcome = "memory"
                        confirmation = true
                    }.disabled(saving)
                }
                if saving { ProgressView("Saving your update…") }
            }.padding(20)
        }.background(LifeLogStyle.canvas).lifeLogPage("Commitment")
            .confirmationDialog("Update this commitment?", isPresented: $confirmation, titleVisibility: .visible) {
                if outcome == "memory" {
                    Button("Remove task and pending reminders") { Task { await save() } }
                } else {
                    Button(outcome == "finished" ? "Mark work finished" : "Confirm \(outcome ?? "outcome")") { Task { await save() } }
                }
            } message: {
                Text(outcome == "memory" ? "Your original stays in LifeLog." : "This records your confirmation. LifeLog won't send or submit anything for you.")
            }
    }
    private func save() async {
        guard let outcome else { return }
        saving = true; error = nil
        defer { saving = false }
        do {
            if outcome == "memory" { try await life.api.keepMemory(commitment.id) }
            else { try await life.api.recordOutcome(commitment.id, state: outcome) }
            await life.refresh()
            dismiss()
        }
        catch { self.error = error.localizedDescription }
    }
}

private struct DeadlineReminderView: View {
    let original: LifeCommitment
    @EnvironmentObject private var life: LifeLogExperience
    @EnvironmentObject private var model: AppModel
    @State private var saving = false
    @State private var error: String?
    private var item: LifeCommitment { life.work.first { $0.id == original.id } ?? original }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label("Reminder", systemImage: "bell").font(.headline)
                Spacer()
                Menu {
                    ForEach(DeadlinePreset.allCases.filter { $0 != .standard && $0 != .instructions }) { option in
                        Button(option.label) { Task { await save(option) } }
                    }
                    Button("Turn off", role: .destructive) { Task { await save(nil) } }
                } label: { Text(saving ? "Saving…" : "Change") }.disabled(saving)
            }
            if let date = item.reminderAt {
                Text(date.formatted(date: .abbreviated, time: .shortened))
                if item.reminderDefault != nil {
                    Text(item.reminderDefault == "instructions" ? "From About Me" : "From your deadline settings").font(.caption).foregroundStyle(.secondary)
                }
            } else {
                Text(item.reminderDisabled == true ? "Off" : "No upcoming reminder").foregroundStyle(.secondary)
            }
            if let error = error ?? model.reminderWarning ?? life.failures["Commitments"] {
                Text(error).font(.footnote).foregroundStyle(.orange)
            }
        }.memoryPaper()
    }

    private func save(_ preset: DeadlinePreset?) async {
        saving = true
        defer { saving = false }
        do {
            try await life.api.setReminder(item.id, preset: preset, timezone: item.deadlineTimezone ?? TimeZone.current.identifier)
            error = nil
            await life.refresh()
            await model.deliverPendingNotifications()
        } catch { self.error = error.localizedDescription }
    }
}

struct InboxView: View {
    var captureID: UUID? = nil
    @State private var scopedReviews: [SchoolReviewItem]?
    private var items: [SchoolReviewItem] { captureID == nil ? life.reviews : scopedReviews ?? [] }
    @EnvironmentObject private var life: LifeLogExperience
    @Environment(\.dismiss) private var dismiss
    @State private var pendingItem: SchoolReviewItem?
    @State private var choice: SchoolReviewChoice?
    @State private var confirm = false
    @State private var saving = false
    @State private var error: String?
    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text("Only the questions and proposed changes that need you. Reviewing an item changes LifeLog's saved understanding.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
                if let error = error ?? life.failures["Inbox"] { Text(error).foregroundStyle(.orange) }
                if !life.signedIn { Text("Sign in to see your Inbox.").foregroundStyle(.secondary) }
                else if captureID != nil && scopedReviews == nil && error == nil { ProgressView("Checking this capture…") }
                if life.signedIn && captureID == nil {
                    Section {
                        RatificationCards(scope: .inbox)
                        RosterDoor()
                    }
                }
                if life.signedIn && items.isEmpty && error == nil && life.failures["Inbox"] == nil && captureID == nil {
                    Section {
                        Text("No other reviews waiting. Any quick-check cards are above.")
                            .foregroundStyle(.secondary)
                    }
                }
                ForEach(items) { item in
                    Section {
                        Text(item.title).font(.headline)
                        if let summary = item.summary { Text(summary).font(.subheadline).foregroundStyle(.secondary) }
                        if let context = item.decisionContext { Text(context).font(.subheadline) }
                        if let captureID = item.sourceCaptureID {
                            NavigationLink {
                                SavedMemoryView(item: life.captures.first(where: { $0.id == captureID }).map {
                                    MemoryCard(id: "server:\($0.id)", title: $0.title, text: $0.textContent, kind: $0.kind,
                                               date: $0.capturedAt, stage: $0.stage, serverID: $0.id, artifact: nil)
                                } ?? MemoryCard(id: "server:\(captureID)", title: item.title, text: item.summary, kind: "photo",
                                                date: Date(), stage: .review, serverID: captureID, artifact: nil))
                            } label: {
                                Label("Inspect original", systemImage: "photo.on.rectangle")
                            }
                        }
                        ForEach(item.choices.isEmpty ? (item.kind == "commitment_revision" ? [
                            SchoolReviewChoice(id: "accept", label: "Use the new details"),
                            SchoolReviewChoice(id: "reject", label: "Keep current"),
                        ] : [
                            SchoolReviewChoice(id: "accept", label: "Confirm"),
                            SchoolReviewChoice(id: "reject", label: "Decline"),
                        ]) : item.choices, id: \.id) { value in
                            Button(value.label) { pendingItem = item; choice = value; confirm = true }.disabled(saving)
                        }
                    }
                }
            }.lifeLogPage(captureID == nil ? "Inbox" : "Review this capture")
                .toolbar { Button("Done") { dismiss() } }
                .task(id: captureID) { await loadCapture() }
                .refreshable { await loadCapture(); await life.refresh() }
                .confirmationDialog(choice?.label ?? "Review change", isPresented: $confirm, titleVisibility: .visible) {
                    Button(choice?.label ?? "Confirm") { Task { await decide() } }
                } message: { Text(pendingItem?.decisionContext ?? pendingItem?.summary ?? pendingItem?.title ?? "Confirm this change to saved understanding.") }
        }
    }
    private func loadCapture() async {
        guard let captureID, life.signedIn else { return }
        do {
            scopedReviews = try await life.api.pendingReviews(captureID: captureID)
            error = nil
        } catch { self.error = error.localizedDescription }
    }

    private func decide() async {
        guard let pendingItem, let choice else { return }
        saving = true; defer { saving = false }
        do {
            try await life.api.decideReview(pendingItem.id, decision: choice.id)
            scopedReviews?.removeAll { $0.id == pendingItem.id }
            error = nil
            await loadCapture()
            await life.refresh()
        }
        catch { self.error = error.localizedDescription }
    }
}


struct CaptureExportSheet: View {
    let item: ExportedCapture
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                Image(systemName: "archivebox").font(.largeTitle).foregroundStyle(.teal)
                Text(item.title).font(.title2.bold())
                Text(item.subtitle).foregroundStyle(.secondary).multilineTextAlignment(.center)
                ShareLink("Share export", item: item.url).buttonStyle(.borderedProminent)
            }.padding(24).toolbar { Button("Done") { dismiss() } }
        }
        .onDisappear {
            let folder = item.url.deletingLastPathComponent()
            if folder.lastPathComponent.hasPrefix("lifelog-export-") {
                try? FileManager.default.removeItem(at: folder)
            } else {
                try? FileManager.default.removeItem(at: item.url)
            }
        }
    }
}
