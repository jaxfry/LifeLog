import CryptoKit
import Foundation
import Testing
@testable import LifeLog

struct LocalVaultTests {
    @Test func removedPhotoLibraryQueueDoesNotUploadAndManualPhotosStillWork() async throws {
        struct LegacyIndex: Encodable {
            var photoAssetIDs: Set<String>
            var signals: [BufferedSignal]
            var artifacts: [BufferedArtifact] = []
        }
        let root = temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let key = SymmetricKey(size: .bits256)
        let queued = BufferedSignal(kind: .photoLibrary, payload: ["local_identifier": "old-queued"], state: .queued)
        let uploaded = BufferedSignal(kind: .photoLibrary, payload: ["local_identifier": "old-uploaded"], state: .serverVerified)
        let manual = BufferedSignal(kind: .photo, payload: ["title": "Selected photo"], state: .queued)
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        let legacy = LegacyIndex(photoAssetIDs: ["old-queued", "old-uploaded"], signals: [queued, uploaded, manual])
        let encrypted = try AES.GCM.seal(encoder.encode(legacy), using: key)
        try #require(encrypted.combined).write(to: root.appendingPathComponent("queue.index"))

        let vault = LocalVault(rootURL: root, encryptionKey: key)
        #expect(await vault.pendingSignals().map(\.id) == [manual.id])
        try await vault.append(kind: .photoLibrary, payload: ["local_identifier": "new"], privacyRules: PrivacyRules())
        try await vault.append(kind: .photo, payload: ["title": "Manual capture"], privacyRules: PrivacyRules())
        let snapshot = await vault.snapshot()
        #expect(snapshot.signals.count == 4)
        #expect(snapshot.signals.first(where: { $0.id == queued.id })?.state == .excluded)
        #expect(snapshot.signals.first(where: { $0.id == uploaded.id })?.state == .serverVerified)
        #expect(snapshot.pendingCount == 2)
        #expect(await vault.pendingSignals().allSatisfy { $0.kind == .photo })
        let reopened = LocalVault(rootURL: root, encryptionKey: key)
        #expect(await reopened.pendingSignals().count == 2)
        #expect(await reopened.snapshot().signals.count == 4)
    }

    @Test func removedPhotoSettingCannotEnableOtherCollectorsDuringUpgrade() throws {
        let onlyPhotos = try JSONDecoder().decode(ClientConfiguration.self,
            from: Data(#"{"automaticCollectionEnabled":true,"enabledCapabilities":["photos"]}"#.utf8))
        #expect(onlyPhotos.enabledCapabilities.isEmpty)
        #expect(!onlyPhotos.automaticCollectionEnabled)
        let withLocation = try JSONDecoder().decode(ClientConfiguration.self,
            from: Data(#"{"automaticCollectionEnabled":true,"enabledCapabilities":["photos","location"]}"#.utf8))
        #expect(withLocation.enabledCapabilities == ["location"])
        #expect(withLocation.automaticCollectionEnabled)
    }

    @Test func voiceAndClassRecordingAuthorityRemainDistinct() {
        #expect(AudioRecorder.captureIntent(context: [:]) == "voice_note")
        #expect(AudioRecorder.captureIntent(context: ["intent": "class_capture"]) == "class_capture")
    }

    @Test func journalSurvivesRelaunchWithoutRewritingSnapshot() async throws {
        let root = temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let timestamp = Date(timeIntervalSince1970: 1_700_000_000)
        let key = SymmetricKey(size: .bits256)
        let vault = LocalVault(rootURL: root, encryptionKey: key)

        try await vault.append(
            kind: .note,
            occurredAt: timestamp,
            payload: ["text": "durable"],
            privacyRules: PrivacyRules()
        )

        let reopened = LocalVault(rootURL: root, encryptionKey: key)
        let snapshot = await reopened.snapshot()
        #expect(snapshot.signals.count == 1)
        #expect(snapshot.signals.first?.payload["text"] == "durable")
    }

    @Test func incompleteJournalTailIsRepairedBeforeNewCaptures() async throws {
        let root = temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(size: .bits256)
        let first = LocalVault(rootURL: root, encryptionKey: key)
        try await first.append(kind: .note, payload: ["text": "first"], privacyRules: PrivacyRules())
        let journal = root.appendingPathComponent("queue.journal")
        let handle = try FileHandle(forWritingTo: journal)
        try handle.seekToEnd()
        try handle.write(contentsOf: Data([0, 0, 1]))
        try handle.close()

        let repaired = LocalVault(rootURL: root, encryptionKey: key)
        try await repaired.append(kind: .note, payload: ["text": "second"], privacyRules: PrivacyRules())
        let reopened = LocalVault(rootURL: root, encryptionKey: key)

        #expect(await reopened.snapshot().signals.count == 2)
    }

    @Test func largeArtifactsEncryptAndDecryptInBoundedChunks() async throws {
        let root = temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let source = root.deletingLastPathComponent().appendingPathComponent("source-\(UUID().uuidString).bin")
        defer { try? FileManager.default.removeItem(at: source) }
        let clear = Data(repeating: 0xA5, count: 5 * 1_024 * 1_024 + 17)
        try clear.write(to: source)
        let vault = LocalVault(rootURL: root, encryptionKey: SymmetricKey(size: .bits256))

        let artifact = try await vault.preserveArtifact(
            sourceURL: source,
            kind: .file,
            mimeType: "application/octet-stream"
        )
        var restored = Data()
        var offset: Int64 = 0
        while offset < artifact.byteCount {
            let chunk = try await vault.decryptedUploadChunk(
                for: artifact,
                offset: offset,
                maximum: 2 * 1_024 * 1_024
            )
            let bytes = try Data(contentsOf: chunk)
            restored.append(bytes)
            offset += Int64(bytes.count)
            try? FileManager.default.removeItem(at: chunk)
        }

        #expect(restored == clear)
        #expect(artifact.byteCount == Int64(clear.count))
    }

    @Test func stableExternalRecordsAreNotDuplicated() async throws {
        let root = temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = LocalVault(rootURL: root, encryptionKey: SymmetricKey(size: .bits256))
        let payload = ["external_id": "contact-1", "name": "Taylor"]

        try await vault.append(kind: .contact, occurredAt: .now, payload: payload, privacyRules: PrivacyRules())
        try await vault.append(
            kind: .contact,
            occurredAt: Date().addingTimeInterval(30),
            payload: payload,
            privacyRules: PrivacyRules()
        )

        #expect(await vault.snapshot().signals.count == 1)
    }

    @Test func classBundleChildrenKeepOneIdentityAndTimelineOffsetsAcrossRelaunch() async throws {
        let root = temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let source = root.deletingLastPathComponent().appendingPathComponent("class-\(UUID().uuidString).txt")
        defer { try? FileManager.default.removeItem(at: source) }
        try Data("class evidence".utf8).write(to: source)
        let key = SymmetricKey(size: .bits256)
        let bundleID = UUID()
        let vault = LocalVault(rootURL: root, encryptionKey: key)

        _ = try await vault.preserveArtifact(
            sourceURL: source,
            kind: .audio,
            mimeType: "audio/mp4",
            intent: "class_capture",
            context: ["bundle_role": "audio_segment", "bundle_sequence": "0", "offset_seconds": "0"],
            captureID: bundleID
        )
        _ = try await vault.preserveArtifact(
            sourceURL: source,
            kind: .photo,
            mimeType: "image/jpeg",
            intent: "class_capture",
            context: ["bundle_role": "class_photo", "bundle_sequence": "1", "offset_seconds": "125"],
            captureID: bundleID
        )

        let reopened = LocalVault(rootURL: root, encryptionKey: key)
        let artifacts = await reopened.snapshot().artifacts
        #expect(artifacts.count == 2)
        #expect(artifacts.allSatisfy { $0.captureID == bundleID })
        #expect(Set(artifacts.compactMap { $0.context["offset_seconds"] }) == Set(["0", "125"]))
    }

    private func temporaryRoot() -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("LifeLogVaultTests-\(UUID().uuidString)")
    }
}
