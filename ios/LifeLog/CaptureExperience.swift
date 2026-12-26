#if os(iOS)
import ImageIO
import PhotosUI
import SwiftUI
import UniformTypeIdentifiers
import UIKit
import VisionKit

struct CaptureView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var life: LifeLogExperience
    @State private var camera = false
    @State private var noteEditor = false
    @State private var scanner = false
    @State private var files = false
    @State private var selectedPhotos: [PhotosPickerItem] = []
    @State private var working = false
    @State private var notice: String?
    @State private var lastImport: UUID?
    @State private var failedFile: URL?
    @State private var failedKind: SignalKind = .photo
    @State private var failedMime = "image/jpeg"
    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Keep the moment.").font(.largeTitle.bold())
                            .fixedSize(horizontal: false, vertical: true)
                        Text("Photograph it or say it. That's the whole job — LifeLog reads it, files it, and reminds you.")
                            .font(.body).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        ConnectionStatus()
                    }
                    if model.audio.isRecording { recordingPanel }
                    // The hallway flow: two big doors, zero fields. Everything
                    // else is demoted below; nobody picks a category first.
                    VStack(spacing: 12) {
                        Button { camera = true } label: {
                            Label("Photograph it", systemImage: "camera.fill")
                                .font(.title3.bold())
                                .frame(maxWidth: .infinity).padding(.vertical, 14)
                        }
                        .buttonStyle(.borderedProminent).controlSize(.large)
                        .disabled(!UIImagePickerController.isSourceTypeAvailable(.camera) || working)
                        Button { Task { await model.startRecording() } } label: {
                            Label(model.audio.isRecording ? "Recording…" : "Say it",
                                  systemImage: "waveform")
                                .font(.title3.bold())
                                .frame(maxWidth: .infinity).padding(.vertical, 14)
                        }
                        .buttonStyle(.bordered).controlSize(.large)
                        .disabled(model.audio.isRecording || working)
                    }
                    Text("Other ways to keep something")
                        .font(.headline).foregroundStyle(.secondary)
                    LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 14) {
                        tile("Note", subtitle: "Write what's on your mind", symbol: "text.alignleft") { noteEditor = true }
                        tile("File", subtitle: "Bring something with you", symbol: "doc.badge.plus") { files = true }.disabled(working)
                    }
                    HStack(spacing: 18) {
                        PhotosPicker(selection: $selectedPhotos, maxSelectionCount: 10, matching: .images, preferredItemEncoding: .compatible) {
                            Label("Choose photos", systemImage: "photo.on.rectangle")
                        }.disabled(working)
                        Spacer(minLength: 0)
                        Button { scanner = true } label: { Label("Scan", systemImage: "doc.viewfinder") }
                            .disabled(!VNDocumentCameraViewController.isSupported || working)
                    }.font(.subheadline.weight(.medium))
                    if let error = model.audio.lastError { ExperienceError(message: error) }
                    if working { ProgressView("Preserving your capture…").frame(maxWidth: .infinity) }
                    if let notice {
                        Label(notice, systemImage: failedFile == nil ? "checkmark.shield" : "exclamationmark.circle")
                            .font(.subheadline).foregroundStyle(failedFile == nil ? Color.teal : .orange)
                            .accessibilityElement(children: .combine)
                    }
                    if let lastImport, let artifact = model.snapshot.artifacts.first(where: { $0.id == lastImport }) {
                        ImportReceipt(artifact: artifact).id(artifact.id)
                    }
                    if let failedFile {
                        Button("Retry saving this capture") { Task { await preserve(failedFile, kind: failedKind, mime: failedMime) } }
                            .buttonStyle(.borderedProminent).disabled(working)
                    }
                    VStack(alignment: .leading, spacing: 8) {
                        Label("Saved first. Understood progressively.", systemImage: "lock.shield").font(.subheadline.bold())
                        Text("Your capture is encrypted on this iPhone before upload. LifeLog can then extract text, link evidence and suggest what matters. No folders or categories required.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.memoryPaper()
                    Button("Browse saved captures") { model.selectedTab = .memories }.frame(maxWidth: .infinity)
                }.padding(20)
            }.background(Color(uiColor: .systemGroupedBackground)).lifeLogPage("Capture")
                .toolbar { Button { model.showingSettings = true } label: { Image(systemName: "gearshape") }.accessibilityLabel("Settings") }
                .sheet(isPresented: $camera) {
                    PhotoCamera { data in Task { await stage(data, extension: "jpg", mime: "image/jpeg") } }
                        .ignoresSafeArea()
                }
                .sheet(isPresented: $noteEditor) { NoteComposer() }
                .sheet(isPresented: $scanner) {
                    DocumentScanner { urls in Task { for url in urls { await preserve(url, kind: .photo, mime: "image/jpeg") } } }
                }
                .fileImporter(isPresented: $files, allowedContentTypes: [.item], allowsMultipleSelection: true) { result in
                    switch result {
                    case .success(let urls): Task {
                        for url in urls {
                            await preserve(url, kind: .file, mime: UTType(filenameExtension: url.pathExtension)?.preferredMIMEType ?? "application/octet-stream")
                        }
                    }
                    case .failure(let error): notice = "The file couldn't be opened: \(error.localizedDescription)"
                    }
                }
                .onChange(of: selectedPhotos) { _, values in
                    guard !values.isEmpty else { return }
                    Task {
                        working = true
                        for value in values {
                            do {
                                guard let data = try await value.loadTransferable(type: Data.self),
                                      let source = CGImageSourceCreateWithData(data as CFData, nil),
                                      let identifier = CGImageSourceGetType(source), let type = UTType(identifier as String) else {
                                    throw APIError.message("That photo couldn't be read. Please select it again.")
                                }
                                await stage(data, extension: type.preferredFilenameExtension ?? "jpg", mime: type.preferredMIMEType ?? "image/jpeg")
                            } catch { notice = error.localizedDescription }
                        }
                        selectedPhotos = []; working = false
                    }
                }
        }
    }
    private func tile(_ title: String, subtitle: String, symbol: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 12) {
                Image(systemName: symbol).font(.title2).foregroundStyle(.teal).accessibilityHidden(true)
                Text(title).font(.title3.bold())
                Text(subtitle).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }.frame(maxWidth: .infinity, minHeight: 120, alignment: .leading).memoryPaper()
        }.buttonStyle(.plain).accessibilityLabel("\(title). \(subtitle)")
    }
    private var recordingPanel: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Image(systemName: "record.circle.fill").foregroundStyle(.red)
                Text(model.audio.duration.formattedDuration).font(.title.bold()).monospacedDigit()
                Spacer()
                Text("Recording").font(.subheadline).foregroundStyle(.secondary)
            }
            if let active = model.activeClassCapture { Label(active.courseName, systemImage: "graduationcap").font(.subheadline) }
            Text("Recording continues while locked. Add notes or photos here to keep related evidence together.")
                .font(.caption).foregroundStyle(.secondary)
            HStack {
                Button { model.audio.addBookmark() } label: { Label("Bookmark", systemImage: "bookmark") }
                    .buttonStyle(.bordered).disabled(working)
                Spacer()
                Button("Finish recording") { Task {
                    working = true
                    if model.activeClassCapture != nil { await model.finishClassCapture() }
                    else { await model.audio.stop(); await model.refreshSnapshot() }
                    working = false
                    if model.audio.lastError == nil { notice = "Recording saved on this iPhone."; Task { await model.syncEngine.syncNow() } }
                } }.buttonStyle(.borderedProminent).tint(.red).disabled(working)
            }
        }.memoryPaper()
    }
    private func stage(_ data: Data, extension suffix: String, mime: String) async {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("capture-\(UUID()).\(suffix)")
        do { try data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication]) }
        catch { notice = "This capture couldn't be written safely. Please try again."; return }
        await preserve(url, kind: .photo, mime: mime, temporary: true)
    }
    private func preserve(_ url: URL, kind: SignalKind, mime: String, temporary: Bool = false) async {
        working = true
        let saved = await model.preserveImportedFile(url, kind: kind, mimeType: mime)
        working = false
        if let saved {
            lastImport = saved
            notice = nil
            failedFile = nil
            if temporary { try? FileManager.default.removeItem(at: url) }
        } else {
            notice = "Not saved yet. Retry before leaving this screen."
            failedFile = url; failedKind = kind; failedMime = mime
        }
    }
}

struct ImportReceipt: View {
    let artifact: BufferedArtifact
    @EnvironmentObject private var life: LifeLogExperience
    @EnvironmentObject private var model: AppModel
    @Environment(\.scenePhase) private var phase
    @State private var capture: SavedCapture?
    @State private var error: String?
    @State private var reviewing = false
    @State private var attempt = 0
    private var stage: MemoryStage { capture?.stage ?? .local(artifact.state) }
    private var verifiedID: UUID? {
        guard phase == .active, [.ready, .serverVerified].contains(artifact.state) else { return nil }
        return artifact.serverCaptureID
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("Got it — saved.", systemImage: "checkmark.circle.fill")
                .font(.title3.bold()).foregroundStyle(.teal)
            Text("You can put your phone away. LifeLog will read this and remind you if something is due.")
                .font(.body).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            StageLabel(stage: stage)
            if stage == .local || stage == .uploading {
                Text("Your original is safe on this iPhone. Upload continues when connected.").font(.body)
            }
            if let error { Text(error).font(.body).foregroundStyle(.orange) }
            if stage == .review {
                if life.signedIn {
                    Button("Review suggestions") { reviewing = true }.buttonStyle(.borderedProminent)
                } else { Text("Sign in to review suggestions.").font(.body) }
            }
            NavigationLink("See the original") {
                SavedMemoryView(item: MemoryCard(id: artifact.id.uuidString, title: capture?.title ?? artifact.originalFilename,
                    text: capture?.textContent, kind: artifact.kind.rawValue, date: artifact.createdAt,
                    stage: stage, serverID: artifact.serverCaptureID, artifact: artifact))
            }
            Button("Refresh status") {
                Task { await model.syncEngine.syncNow(); await model.refreshSnapshot(); attempt += 1 }
            }.font(.body)
        }.memoryPaper()
        .sheet(isPresented: $reviewing, onDismiss: { attempt += 1 }) { InboxView(captureID: artifact.serverCaptureID) }
        .task(id: "\(verifiedID?.uuidString ?? "")-\(attempt)") {
            guard let id = verifiedID else { return }
            for seconds in [0, 2, 4, 8, 16, 30] {
                do {
                    try await Task.sleep(for: .seconds(seconds))
                    let detail = try await life.api.savedCapture(id)
                    try Task.checkCancellation()
                    capture = detail.capture
                    error = nil
                    if ![.uploaded, .processing].contains(stage) {
                        await life.refresh()
                        return
                    }
                } catch {
                    if !Task.isCancelled { self.error = "Uploaded. Couldn’t check processing yet." }
                    return
                }
            }
        }
    }
}

struct NoteComposer: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var text = ""
    @State private var loaded = false
    @State private var saving = false
    @State private var draftError: String?
    @State private var draftDirty = false
    @State private var confirmDiscard = false
    @FocusState private var focused: Bool
    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 12) {
                Text("It doesn't have to be organized.").font(.subheadline).foregroundStyle(.secondary)
                TextEditor(text: $text).focused($focused).font(.body).scrollContentBackground(.hidden)
                    .accessibilityLabel("Your note").disabled(saving)
                if let draftError { Text(draftError).font(.caption).foregroundStyle(.orange) }
                else { Label("Draft encrypted on this iPhone", systemImage: "lock").font(.caption).foregroundStyle(.secondary) }
            }.padding(20).lifeLogPage("Write a note")
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Close") {
                            Task { if await saveDraft() { dismiss() } else { confirmDiscard = true } }
                        }.disabled(saving)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button(saving ? "Saving…" : "Save") { Task { await save() } }
                            .bold().disabled(!loaded || text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || saving)
                    }
                }
        }.interactiveDismissDisabled(draftDirty)
            .confirmationDialog("Close without saving this draft?", isPresented: $confirmDiscard, titleVisibility: .visible) {
                Button("Close without saving", role: .destructive) { dismiss() }
                Button("Keep writing", role: .cancel) { }
            } message: {
                Text("This draft couldn't be saved on this iPhone. Closing now will discard what you've written.")
            }
             .task {
                do {
                    try await LocalVault.shared.validateAccount(model.configurationStore.configuration.accountScope)
                    text = await LocalVault.shared.savedNoteDraft(); loaded = true; focused = true
                } catch { draftError = error.localizedDescription }
            }
            .task(id: text) {
                guard loaded else { return }
                draftDirty = true
                try? await Task.sleep(for: .milliseconds(350))
                guard !Task.isCancelled else { return }
                await saveDraft()
            }
    }
    @discardableResult
    private func saveDraft() async -> Bool {
        do {
            try await LocalVault.shared.validateAccount(model.configurationStore.configuration.accountScope)
            try await LocalVault.shared.saveNoteDraft(text); draftError = nil; draftDirty = false; return true
        } catch { draftError = "Draft couldn't be secured. Keep this screen open and try saving again."; return false }
    }
    private func save() async {
        saving = true; focused = false
        if await model.saveNote(text) {
            do { try await LocalVault.shared.saveNoteDraft(""); text = ""; draftDirty = false; dismiss() }
            catch { draftError = "The note is saved, but the old draft couldn't be cleared." }
        }
        saving = false
    }
}

struct PhotoCamera: UIViewControllerRepresentable {
    let captured: (Data) -> Void
    @Environment(\.dismiss) private var dismiss
    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }
    func makeUIViewController(context: Context) -> UIImagePickerController {
        let controller = UIImagePickerController()
        controller.sourceType = .camera
        controller.cameraCaptureMode = .photo
        controller.delegate = context.coordinator
        return controller
    }
    func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {}
    final class Coordinator: NSObject, UINavigationControllerDelegate, UIImagePickerControllerDelegate {
        let parent: PhotoCamera
        init(parent: PhotoCamera) { self.parent = parent }
        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            if let image = info[.originalImage] as? UIImage, let data = image.jpegData(compressionQuality: 0.94) { parent.captured(data) }
            parent.dismiss()
        }
        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { parent.dismiss() }
    }
}
#endif
