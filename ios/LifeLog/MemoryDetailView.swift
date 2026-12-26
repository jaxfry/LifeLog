import AVKit
import QuickLook
import SwiftUI

struct SavedMemoryView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    let item: MemoryCard
    @State private var exportItem: ExportedCapture?
    @State private var detail: SavedCaptureDetail?
    @State private var passages: [ExtractedPassage] = []
    @State private var loading = false
    @State private var error: String?
    @State private var temporaryFiles: [URL] = []
    @State private var preview: URL?
    @State private var player: AVPlayer?
    @State private var operation: String?
    @State private var confirm = false
    @State private var busy = false
    @State private var confirmRetry = false
    @State private var reviewing = false
    @State private var retryNotice: String?
    private var stage: MemoryStage { detail?.capture.stage ?? item.stage }
    private var mutedFromBrief: Bool { detail?.capture.privacy["suppress_from_brief"].bool == true }
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Image(systemName: item.symbol).font(.largeTitle).foregroundStyle(.teal).accessibilityHidden(true)
                Text(detail?.capture.title ?? item.title).font(.largeTitle.bold())
                Text(item.date.formatted(date: .long, time: .shortened)).font(.subheadline).foregroundStyle(.secondary)
                StageLabel(stage: stage)
                if stage == .review && life.signedIn && item.serverID != nil {
                    Button("Review suggestions") { reviewing = true }.buttonStyle(.borderedProminent)
                }
                if mutedFromBrief {
                    Label("Hidden from summaries & apps (still searchable)", systemImage: "bell.slash")
                        .font(.caption).foregroundStyle(.orange)
                }
                if let content = detail?.capture.textContent ?? item.text { Text(content).textSelection(.enabled) }
                if life.signedIn, let id = item.serverID, detail != nil {
                    QuestionConnections(capture: id).id(life.scopeIdentity + id.uuidString + (detail?.processing["understanding"].string ?? ""))
                }
                if let processing = detail?.processing {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("What's happened so far").font(.headline)
                        status("Original preserved", value: processing["preservation"].string)
                        status("Text searchable", value: processing["indexing"].string)
                        status("Interpretation", value: processing["understanding"].string)
                        status("Commitments", value: processing["actions"].string)
                        Text("An interpretation can be incomplete or uncertain. Your original stays separate from what LifeLog infers.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.memoryPaper()
                } else if item.serverID == nil {
                    ExperienceEmptyState(title: "Preserved on this iPhone", message: "Server processing appears here after upload. Local preservation doesn't mean LifeLog has interpreted it yet.", symbol: "iphone")
                }
                if let artifact = item.artifact {
                    Button("Open local original", systemImage: "doc") { Task { await openLocal(artifact) } }.disabled(busy)
                }
                ForEach(detail?.artifacts ?? []) { file in
                    VStack(alignment: .leading, spacing: 8) {
                        Text(file.filename).font(.headline)
                        if let processingError = file.processingError, !processingError.isEmpty {
                            Text("Content processing needs attention. The uploaded original is still available.").font(.caption).foregroundStyle(.orange)
                        }
                        Button("Open original", systemImage: file.mimeType.hasPrefix("audio/") ? "play.circle" : "doc") {
                            Task { await open(file) }
                        }.disabled(busy || !life.signedIn)
                    }.memoryPaper()
                }
                if let player { VideoPlayer(player: player).frame(minHeight: 130).clipShape(RoundedRectangle(cornerRadius: 16)) }
                if !passages.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        Text("Extracted evidence").font(.title2.bold())
                        ForEach(passages) { passage in
                            VStack(alignment: .leading, spacing: 6) {
                                Text(passage.contentType == "transcript" ? "Transcript" : "Extracted text").font(.caption).foregroundStyle(.secondary)
                                Text(passage.content).textSelection(.enabled)
                            }
                        }
                    }.memoryPaper()
                }
                if loading || busy { ProgressView().frame(maxWidth: .infinity) }
                if let error { ExperienceError(message: error) { Task { await load() } } }
                if item.serverID != nil {
                    if let status = detail?.processing["understanding"].string, ["failed", "incomplete"].contains(status) {
                        if detail?.processing["understanding_reason"].string == "provider_billing" {
                            Text("The model provider declined the request. Check billing before retrying.")
                                .font(.footnote).foregroundStyle(.orange)
                        }
                        Button("Retry processing") { confirmRetry = true }.disabled(busy || loading)
                    }
                    if let retryNotice { Text(retryNotice).font(.footnote).foregroundStyle(.secondary) }
                    Button("Refresh processing") { Task { await load() } }.disabled(loading)
                    Menu("Privacy & original files", systemImage: "hand.raised") {
                        Button(mutedFromBrief ? "Show in summaries & apps" : "Hide from summaries & apps") {
                            Task { await toggleBriefVisibility() }
                        }
                        Button("Export capture") { Task { await export() } }
                        Button("Exclude from processing", role: .destructive) { operation = "exclude"; confirm = true }
                        Button("Delete capture", role: .destructive) { operation = "delete"; confirm = true }
                    }.disabled(busy)
                } else if let artifact = item.artifact {
                    Button("Exclude this local capture", role: .destructive) {
                        Task { await model.excludeCaptureBundle(artifact) }
                    }
                }
            }.padding(20)
        }.sheet(item: $exportItem) { CaptureExportSheet(item: $0) }
            .lifeLogPage("Saved memory").background(Color.secondary.opacity(0.06))
            .sheet(isPresented: $reviewing, onDismiss: { Task { await load() } }) { InboxView(captureID: item.serverID) }
            .confirmationDialog("Try processing the saved original again?", isPresented: $confirmRetry, titleVisibility: .visible) {
                Button("Retry processing") { Task { await retry() } }
            } message: { Text("This can use your model credits. Your original stays saved.") }
            .quickLookPreview($preview)
            .task(id: item.serverID) { await load() }
            .onDisappear { player?.pause(); for url in temporaryFiles { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) } }
            .confirmationDialog(operation == "delete" ? "Delete this capture?" : "Exclude this capture?", isPresented: $confirm, titleVisibility: .visible) {
                Button(operation == "delete" ? "Delete capture" : "Exclude from processing", role: .destructive) { Task { await changePrivacy() } }
            } message: {
                Text(operation == "delete" ? "Removes the capture and its derived information. This cannot be undone."
                     : "Stops processing and withdraws derived information from recall. The original is preserved according to your retention settings.")
            }
    }
    private func status(_ title: String, value: String?) -> some View {
        HStack {
            Text(title).font(.subheadline); Spacer()
            Text((value ?? "not reported").replacingOccurrences(of: "_", with: " ").capitalized)
                .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.trailing)
        }
    }
    private func retry() async {
        guard let id = item.serverID else { return }
        busy = true
        defer { busy = false }
        do {
            try await life.api.retryProcessing(id)
            retryNotice = "Retry requested. Refresh to check progress."
            await load()
        } catch { self.error = error.localizedDescription }
    }
    private func load() async {
        guard let id = item.serverID else { return }
        loading = true; error = nil
        defer { loading = false }
        do {
            detail = try await life.api.savedCapture(id)
            if [.interpreted, .review].contains(stage) { retryNotice = nil }
            if life.signedIn {
                var extracted: [ExtractedPassage] = []
                for file in detail?.artifacts ?? [] { extracted += try await life.api.filePassages(file.id) }
                passages = extracted
            }
        } catch { self.error = error.localizedDescription }
    }
    private func openLocal(_ artifact: BufferedArtifact) async {
        busy = true; defer { busy = false }
        do { show(try await LocalVault.shared.previewOriginal(artifact), audio: artifact.mimeType.hasPrefix("audio/")) }
        catch { self.error = "The local original couldn't be opened. If it was uploaded, try its server copy." }
    }
    private func open(_ file: CaptureFile) async {
        busy = true; defer { busy = false }
        do { show(try await life.api.fileDownload(file.id, filename: file.filename), audio: file.mimeType.hasPrefix("audio/")) }
        catch { self.error = error.localizedDescription }
    }
    private func show(_ url: URL, audio: Bool) {
        temporaryFiles.append(url)
        if audio { player?.pause(); player = AVPlayer(url: url); player?.play() }
        else { preview = url }
    }
    private func export() async {
        guard let id = item.serverID else { return }
        busy = true; defer { busy = false }
        do { exportItem = ExportedCapture(url: try await life.api.exportCapture(id)) }
        catch { self.error = error.localizedDescription }
    }
    private func toggleBriefVisibility() async {
        guard let id = item.serverID else { return }
        busy = true; defer { busy = false }
        do {
            try await life.api.setCaptureBriefVisibility(id, suppress: !mutedFromBrief)
            await load()
        } catch { self.error = error.localizedDescription }
    }
    private func changePrivacy() async {
        guard let id = item.serverID else { return }
        busy = true; defer { busy = false }
        do {
            let local = item.artifact ?? model.snapshot.artifacts.first(where: { $0.serverCaptureID == id || $0.captureID == id })
            if let artifact = local {
                let success = operation == "delete" ? await model.deleteCaptureBundle(artifact) : await model.excludeCaptureBundle(artifact)
                guard success else { error = model.lastCaptureError; return }
            } else if operation == "delete" { try await life.api.deleteCapture(id) }
            else { try await life.api.excludeCapture(id) }
            await life.refresh()
            if operation == "delete" { detail = nil; error = "This capture has been deleted." }
            else { await load() }
        } catch { self.error = error.localizedDescription }
    }
}

/// Optional, account-only recall. Never persist a second copy of the passage on device.
struct QuestionConnections: View {
    @EnvironmentObject private var life: LifeLogExperience
    let capture: UUID?
    @State private var matches: QuestionMatches?
    @State private var undo: QuestionMatch?
    @State private var kept = false
    @State private var busy = false
    @State private var failed = false
    @State private var generation = UUID()

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let undo {
                HStack {
                    Text(kept ? "Kept with your question" : "Match hidden").font(.subheadline)
                    Spacer()
                    Button("Undo") { decide(undo, .undo) }.disabled(busy)
                }
            }
            if let items = matches?.items, let first = items.first {
                VStack(alignment: .leading, spacing: 12) {
                    let heading = first.choice == "keep" ? "Kept with your question" : items.count > 1 ? "Two possible answers" : "A possible answer"
                    Label(matches?.previous == nil ? heading : "A possible update",
                          systemImage: "link").font(.headline).foregroundStyle(.indigo)
                    original(first.questionID, label: "You asked", date: first.askedAt, kind: "note")
                    Text(first.question).font(.headline)
                    if let previous = matches?.previous {
                        VStack(alignment: .leading, spacing: 4) {
                            if let id = previous.captureID {
                                original(id, label: "You kept", date: previous.occurredAt, kind: previous.kind)
                            } else {
                                Text("Scheduled · " + previous.occurredAt.formatted()).font(.caption)
                            }
                            Text("“\(previous.quote)”").font(.subheadline).foregroundStyle(.secondary)
                        }
                    }
                    ForEach(items) { item in
                        Divider()
                        Text("“\(item.quote)”").font(.system(.body, design: .serif)).textSelection(.enabled)
                        if let id = item.captureID {
                            original(id, label: sourceLabel(item), date: item.occurredAt, kind: item.kind)
                        } else if item.kind == "calendar" || item.kind == "event" {
                            let label = item.kind == "calendar" ? "Scheduled" : "Recorded"
                            NavigationLink("\(label) · \(item.occurredAt.formatted(date: .abbreviated, time: .shortened))") {
                                DayTimelineView(day: item.occurredAt, area: nil)
                            }.font(.subheadline)
                        }
                        if item.choice == "keep" {
                            Button("Undo") { decide(item, .undo) }.disabled(busy)
                        } else {
                            ViewThatFits(in: .horizontal) {
                                HStack { choices(item).fixedSize() }
                                VStack(alignment: .leading) { choices(item) }
                            }
                        }
                    }
                    if capture == nil, let more = matches?.moreQuestionsCount, more > 0 {
                        Text("+ \(more) more \(more == 1 ? "question" : "questions") with possible answers")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .padding(.top, 4)
                    }
                }.memoryPaper()
            } else if let open = matches?.openQuestion {
                VStack(alignment: .leading, spacing: 6) {
                    Text(open).font(.headline)
                    Text("No answer linked yet. If something you save helps answer this, you’ll see the source here.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }.memoryPaper()
            }
            if failed {
                Text("Couldn’t save this choice. Check the originals and try again.")
                    .font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .task(id: life.lastRefreshed) { await load() }
        .onChange(of: life.questionRevision) { _, _ in Task { await load() } }
    }

    private func sourceLabel(_ item: QuestionMatch) -> String {
        if let page = item.page { return "Document · p. \(page)" }
        if let seconds = item.seconds { return String(format: "Recording · %d:%02d", Int(seconds) / 60, Int(seconds) % 60) }
        return item.kind == "file" ? "File" : "Note"
    }

    @ViewBuilder private func original(_ id: UUID, label: String, date: Date, kind: String) -> some View {
        let text = label + " · " + date.formatted(date: .abbreviated, time: .omitted)
        if id == capture {
            Text(text).font(.subheadline).foregroundStyle(.secondary)
        } else {
            NavigationLink(text) {
                SavedMemoryView(item: MemoryCard(id: "server:\(id)", title: "Original", text: nil,
                    kind: kind, date: date, stage: .uploaded, serverID: id, artifact: nil))
            }.font(.subheadline)
        }
    }

    @ViewBuilder private func choices(_ item: QuestionMatch) -> some View {
        Button(matches?.previous == nil ? "That’s it" : "Use this instead") { decide(item, .keep) }.buttonStyle(.borderedProminent).disabled(busy)
        Button(matches?.previous == nil ? "Not related" : "Keep previous") { decide(item, .dismiss) }.buttonStyle(.bordered).disabled(busy)
    }

    private func load() async {
        let ticket = UUID()
        generation = ticket
        let result = try? await life.api.questionMatches(capture: capture)
        guard generation == ticket, !Task.isCancelled else { return }
        matches = result
    }

    private func decide(_ item: QuestionMatch, _ choice: MatchChoice) {
        let api = life.api
        busy = true
        failed = false
        Task {
            defer { busy = false }
            do {
                try await api.decideMatch(item, choice: choice)
                kept = choice == .keep
                undo = choice == .dismiss || (kept && capture == nil) ? item : nil
                life.questionChoiceChanged()
            } catch {
                failed = true
                await load()
            }
        }
    }
}
