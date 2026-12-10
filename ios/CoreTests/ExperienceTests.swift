import CryptoKit
import Foundation
import Testing
@testable import LifeLogCore

struct ExperienceTests {
    @Test func test_acceptsActualServerTimestampVariants() throws {
        for timestamp in ["2026-10-25T12:14:30", "2026-10-25T12:14:30.123456", "2026-10-25T12:14:30Z", "2026-10-25T05:14:30-07:00"] {
            let date = try require(LifeLogDates.parse(timestamp))
            expect(abs(date.timeIntervalSince1970 - 1_792_930_470) < 1)
        }
    }

    @Test func test_endpointQueryAndBasePathRemainSeparate() throws {
        let url = try LifeLogEndpoints.url(base: "https://example.com/lifelog/", path: "/api/v1/inbox?status=pending",
                                          query: [.init(name: "q", value: "Sid & coding + satellites"), .init(name: "timezone", value: "America/Vancouver")])
        expect(url.path == "/lifelog/api/v1/inbox")
        let items = try require(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems)
        expect(items.first(where: { $0.name == "status" })?.value == "pending")
        expect(items.first(where: { $0.name == "q" })?.value == "Sid & coding + satellites")
        expect(items.first(where: { $0.name == "timezone" })?.value == "America/Vancouver")
        do { _ = try LifeLogEndpoints.url(base: "file:///tmp", path: "/api/v1/me"); fail("Invalid URL accepted") }
        catch APIError.invalidServerURL { }
    }

    @Test func test_uploadedDoesNotMeanInterpreted() throws {
        let json = #"{"id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087","kind":"photo","captured_at":"2026-10-25T10:00:00","created_at":"2026-10-25T11:00:00.123456","status":"ready","classification":{},"privacy":{},"processing":{"understanding":"not_requested"}}"#
        let capture = try LifeLogDates.decoder.decode(SavedCapture.self, from: Data(json.utf8))
        expect(capture.stage == .uploaded)
        let interpreted = json.replacingOccurrences(of: "not_requested", with: "completed")
        expect(try LifeLogDates.decoder.decode(SavedCapture.self, from: Data(interpreted.utf8)).stage == .interpreted)
        let excluded = interpreted.replacingOccurrences(of: #""privacy":{}"#, with: #""privacy":{"excluded":true}"#)
        expect(try LifeLogDates.decoder.decode(SavedCapture.self, from: Data(excluded.utf8)).stage == .excluded)
    }

    @Test func test_localCapturesMergeWithoutHidingUnuploadedEvidence() throws {
        let id = UUID()
        let note = BufferedSignal(kind: .note, occurredAt: .now, payload: ["text": "Build a satellite tracker?"], state: .queued)
        let json = """
        {"id":"\(id)","kind":"note","captured_at":"2026-10-25T10:00:00","created_at":"2026-10-25T11:00:00","status":"preserved","text_content":"Build a satellite tracker?","classification":{},"privacy":{},"idempotency_key":"ios-note:\(note.id.uuidString)"}
        """
        let remote = try LifeLogDates.decoder.decode(SavedCapture.self, from: Data(json.utf8))
        let second = BufferedSignal(kind: .note, payload: ["text": "Email Sid"], state: .retrying)
        let cards = MemoryCard.merged(captures: [remote], snapshot: VaultSnapshot(signals: [note, second], artifacts: []))
        expect(cards.count == 2)
        expect(cards.contains { $0.title == "Email Sid" && $0.stage == .failed })
        expect(cards.filter { $0.title.contains("satellite") }.count == 1)
    }

    @Test func test_nullTimelineMetadataAndUnknownFieldsDecode() throws {
        let json = #"{"id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087","activity":"Programming","notes":null,"confidence":null,"tags":null,"start_time":"2026-10-25T10:00:00","end_time":null,"new_field":{"future":true}}"#
        let entry = try LifeLogDates.decoder.decode(InterpretedMoment.self, from: Data(json.utf8))
        expect(entry.notes == nil && entry.confidence == nil && entry.tags == nil && entry.endTime == nil)
    }

    @Test func test_dateOnlyDeadlineDoesNotInventMidnightPrecision() throws {
        let json = #"{"id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087","title":"Finish worksheet","status":"planned","due_at":null,"due_date":"2026-10-29","deadline_timezone":"America/Vancouver","is_overdue":false,"blockers":[],"source_capture_ids":[],"fulfillment_action":"submit","fulfillment_pending":true}"#
        let item = try LifeLogDates.decoder.decode(LifeCommitment.self, from: Data(json.utf8))
        expect(item.dueAt == nil)
        expect(item.dueDate == "2026-10-29")
        expect(item.fulfillmentPending)
        expect(!item.deadline.contains(":"))
    }

    @Test func test_draftIsEncryptedAndSurvivesRestartWithoutBecomingAnUpload() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(size: .bits256)
        let vault = LocalVault(rootURL: root, encryptionKey: key)
        try await vault.saveNoteDraft("Private unfinished thought")
        let journal = try Data(contentsOf: root.appendingPathComponent("queue.journal"))
        expect(journal.range(of: Data("Private unfinished thought".utf8)) == nil)
        let reopened = LocalVault(rootURL: root, encryptionKey: key)
        expect(await reopened.savedNoteDraft() == "Private unfinished thought")
        expect(await reopened.pendingSignals().isEmpty)
        try await reopened.saveNoteDraft("")
        let again = LocalVault(rootURL: root, encryptionKey: key)
        expect(await again.savedNoteDraft() == "")
    }

    @Test func test_vaultBindingPreventsAnotherAccountFromReceivingOldCaptures() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(size: .bits256)
        let vault = LocalVault(rootURL: root, encryptionKey: key)
        try await vault.bindAccount("https://server#alice")
        expect(await vault.permitsAccount("https://server#alice"))
        expect(await !vault.permitsAccount("https://server#bob"))
        do {
            try await vault.bindAccount("https://server#bob")
            fail("A different account must not bind the vault")
        } catch { expect(error is VaultError) }
        let reopened = LocalVault(rootURL: root, encryptionKey: key)
        expect(await !reopened.permitsAccount("https://server#bob"))
    }

    @Test func test_localOriginalPreviewPreservesBytes() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let original = root.appendingPathComponent("audio.m4a")
        let bytes = Data(repeating: 42, count: 2_100_000)
        try bytes.write(to: original)
        let vault = LocalVault(rootURL: root.appendingPathComponent("vault"), encryptionKey: SymmetricKey(size: .bits256))
        let artifact = try await vault.preserveArtifact(sourceURL: original, kind: .audio, mimeType: "audio/mp4")
        let preview = try await vault.previewOriginal(artifact)
        expect(try Data(contentsOf: preview) == bytes)
        expect(await vault.snapshot().artifacts.count == 1)
    }
}


func expect(_ condition: Bool, file: StaticString = #filePath, line: UInt = #line) {
    if !condition { Issue.record(Comment(rawValue: "Expectation failed at \(file):\(line)")) }
}
struct MissingTestValue: Error {}
func require<T>(_ value: T?, file: StaticString = #filePath, line: UInt = #line) throws -> T {
    guard let value else { Issue.record(Comment(rawValue: "Missing value at \(file):\(line)")); throw MissingTestValue() }
    return value
}
func assertEqual<T: Equatable>(_ lhs: T, _ rhs: T, file: StaticString = #filePath, line: UInt = #line) { expect(lhs == rhs, file: file, line: line) }
func assertFalse(_ value: Bool, file: StaticString = #filePath, line: UInt = #line) { expect(!value, file: file, line: line) }
func assertNil<T>(_ value: T?, file: StaticString = #filePath, line: UInt = #line) { expect(value == nil, file: file, line: line) }
func assertNotNil<T>(_ value: T?, file: StaticString = #filePath, line: UInt = #line) { expect(value != nil, file: file, line: line) }
func fail(_ message: String) { Issue.record(Comment(rawValue: message)) }
