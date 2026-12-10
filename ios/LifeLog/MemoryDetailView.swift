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
    private var stage: MemoryStage { detail?.capture.stage ?? item.stage }
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Image(systemName: item.symbol).font(.largeTitle).foregroundStyle(.teal).accessibilityHidden(true)
                Text(detail?.capture.title ?? item.title).font(.largeTitle.bold())
                Text(item.date.formatted(date: .long, time: .shortened)).font(.subheadline).foregroundStyle(.secondary)
                StageLabel(stage: stage)
                if let content = detail?.capture.textContent ?? item.text { Text(content).textSelection(.enabled) }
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
                    Button("Refresh processing") { Task { await load() } }.disabled(loading)
                    Menu("Privacy & original files", systemImage: "hand.raised") {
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
    private func load() async {
        guard let id = item.serverID else { return }
        loading = true; error = nil
        defer { loading = false }
        do {
            detail = try await life.api.savedCapture(id)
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
