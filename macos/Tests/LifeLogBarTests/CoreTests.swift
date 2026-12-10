import Testing
import Foundation
import CryptoKit
@testable import LifeLogBar

@Test func rejectsUnsafeServers() throws {
    for value in ["http://example.com", "https://user:secret@example.com", "file:///tmp", "https://example.com?token=x"] {
        #expect(throws: (any Error).self) { try LifeLogAPI.validatedURL(value) }
    }
    #expect(try LifeLogAPI.validatedURL("http://localhost:8000").host == "localhost")
}

@Test func encryptedQueueSurvivesRestartAndCheckpoint() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let key = SymmetricKey(size: .bits256)
    let vault = try Vault(root: root, key: key)
    var item = CaptureItem(kind: "note", title: "private", text: "sensitive test text")
    try await vault.save(item)
    let disk = try Data(contentsOf: root.appendingPathComponent("\(item.id).record"))
    #expect(!String(decoding: disk, as: UTF8.self).contains(item.text))
    item.captureID = "server-capture"; item.uploadID = "server-upload"
    try await vault.save(item)
    let restored = try Vault(root: root, key: key)
    let records = try await restored.items()
    #expect(records.count == 1)
    #expect(records.first?.uploadID == "server-upload")
    try await restored.remove(item)
    #expect(try await restored.items().isEmpty)
}

@Test func corruptQueueIsNotSilentlyDiscarded() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let vault = try Vault(root: root, key: SymmetricKey(size: .bits256))
    try Data("corrupt".utf8).write(to: root.appendingPathComponent("broken.record"))
    await #expect(throws: (any Error).self) { try await vault.items() }
}

@Test func folderCollectionWaitsForStabilityAndSurvivesRestart() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let watched = root.appendingPathComponent("inbox")
    try FileManager.default.createDirectory(at: watched, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let vault = try Vault(root: root.appendingPathComponent("vault"), key: SymmetricKey(size: .bits256))
    let file = watched.appendingPathComponent("note.md")
    try Data("A useful document".utf8).write(to: file)
    let reader = FolderReader()
    let since = [watched.path: Date.distantPast]
    #expect(try await reader.scan(paths: [watched.path], since: since, vault: vault) == 0)
    #expect(try await reader.scan(paths: [watched.path], since: since, vault: vault) == 1)
    #expect(try await reader.scan(paths: [watched.path], since: since, vault: vault) == 0)
    let restored = FolderReader()
    #expect(try await restored.scan(paths: [watched.path], since: since, vault: vault) == 0)
    #expect(try await restored.scan(paths: [watched.path], since: since, vault: vault) == 0)
    #expect(try await vault.items().count == 1)
}

@Test func stableFileIdentityPreservesUploadCheckpoint() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let vault = try Vault(root: root.appendingPathComponent("vault"), key: SymmetricKey(size: .bits256))
    let file = root.appendingPathComponent("note.txt")
    try Data("Test content".utf8).write(to: file)
    let id = UUID()
    var first = try await vault.importFile(file, stableID: id)
    first.uploadID = "upload-in-progress"
    try await vault.save(first)
    let retry = try await vault.importFile(file, stableID: id)
    #expect(retry.uploadID == first.uploadID)
    #expect(try await vault.items().count == 1)
    #expect(try await vault.bytes(retry) == Data("Test content".utf8))
}

@Test func lostCompletionAcknowledgementDoesNotUploadTwice() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let vault = try Vault(root: root.appendingPathComponent("vault"), key: SymmetricKey(size: .bits256))
    let file = root.appendingPathComponent("file.txt")
    try Data("Original bytes".utf8).write(to: file)
    var item = try await vault.importFile(file)
    item.captureID = "capture-1"; item.uploadID = "upload-1"
    try await vault.save(item)
    let hash = item.hash!
    var api = LifeLogAPI(base: URL(string: "http://localhost")!, key: "test")
    api.transport = { request in
        #expect(request.httpMethod == "GET")
        #expect(request.value(forHTTPHeaderField: "X-API-Key") == "test")
        let body: [String: Any] = request.url!.path.hasSuffix("upload-1")
            ? ["status": "complete", "receivedBytes": 14]
            : ["artifacts": [["content_hash": hash]]]
        return (try JSONSerialization.data(withJSONObject: body), HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
    }
    try await api.send(item, vault: vault)
    #expect(try await vault.items().isEmpty)
}

@Test func unexpectedSuccessPageRetainsNote() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let vault = try Vault(root: root, key: SymmetricKey(size: .bits256))
    let item = CaptureItem(kind: "note", title: "Keep this", text: "My original note")
    try await vault.save(item)
    var api = LifeLogAPI(base: URL(string: "http://localhost")!, key: "test")
    api.transport = { request in
        (Data("<html>Sign in</html>".utf8), HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
    }
    let tested = api
    await #expect(throws: (any Error).self) { try await tested.send(item, vault: vault) }
    #expect(try await vault.items().first?.text == item.text)
}

@Test func afkTransitionsUseInputTimeInsteadOfPollTime() {
    let start = Date(timeIntervalSince1970: 1000)
    var timeline = ActivityTimeline()
    let active = ActivitySample(app: "Editor", bundle: "editor", title: "Notes", status: "active")
    let away = ActivitySample(app: "", bundle: "", title: "", status: "afk")
    #expect(timeline.observe(active, at: start, idleSeconds: 0, threshold: 60).isEmpty)
    for second in stride(from: 2, through: 58, by: 2) {
        _ = timeline.observe(active, at: start.addingTimeInterval(Double(second)), idleSeconds: Double(second), threshold: 60)
    }
    let stopped = timeline.observe(away, at: start.addingTimeInterval(62), idleSeconds: 62, threshold: 60)
    #expect(stopped.count == 1)
    #expect(stopped.first?.end == start.addingTimeInterval(60))
    let resumed = timeline.observe(active, at: start.addingTimeInterval(64), idleSeconds: 0.5, threshold: 60)
    #expect(resumed.first?.start == start.addingTimeInterval(60))
    #expect(resumed.first?.end == start.addingTimeInterval(63.5))
    #expect(resumed.first?.sample.status == "afk")
}

@Test func shortAppVisitsArePreservedAndGapsAreNotInvented() {
    let now = Date(timeIntervalSince1970: 1000)
    var timeline = ActivityTimeline()
    let first = ActivitySample(app: "Editor", bundle: "editor", title: "A", status: "active")
    let second = ActivitySample(app: "Browser", bundle: "browser", title: "B", status: "active")
    _ = timeline.observe(first, at: now, idleSeconds: 0, threshold: 60)
    let visit = timeline.observe(second, at: now.addingTimeInterval(1), idleSeconds: 0, threshold: 60)
    #expect(visit.first?.end.timeIntervalSince(visit.first!.start) == 1)
    _ = timeline.observe(second, at: now.addingTimeInterval(3), idleSeconds: 0, threshold: 60)
    let gap = timeline.observe(second, at: now.addingTimeInterval(100), idleSeconds: 0, threshold: 60)
    #expect(gap.first?.end == now.addingTimeInterval(3))
    #expect(timeline.start == now.addingTimeInterval(100))
}

@Test @MainActor func browserBridgeRequiresTokenAndRejectsWebOrigins() async throws {
    let bridge = BrowserBridge()
    try bridge.start(token: "fixture-only-token", port: 47832) { observation in observation.url == "https://example.com/" }
    defer { bridge.stop() }
    let observation = BrowserObservation(url: "https://example.com/", title: "Example", text: "Fixture page content", browser: "Test", observedAt: Date().timeIntervalSince1970 * 1000, incognito: false, audible: false, wordCount: 3)
    func post(key: String, origin: String) async throws -> Int {
        var request = URLRequest(url: URL(string: "http://127.0.0.1:47832/browser")!)
        request.httpMethod = "POST"
        request.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        request.setValue(origin, forHTTPHeaderField: "Origin")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(observation)
        let (_, response) = try await URLSession.shared.data(for: request)
        return (response as! HTTPURLResponse).statusCode
    }
    // NWListener starts asynchronously; retry only connection-startup failures.
    var initial: Int?
    for _ in 0..<10 {
        do { initial = try await post(key: "wrong", origin: "chrome-extension://fixture"); break }
        catch { try await Task.sleep(for: .milliseconds(50)) }
    }
    #expect(initial == 403)
    #expect(try await post(key: "fixture-only-token", origin: "https://untrusted.example") == 403)
    #expect(try await post(key: "fixture-only-token", origin: "chrome-extension://fixture") == 200)
}

@Test func activityJournalRestoresCursorAndIntervalsTogether() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let key = SymmetricKey(size: .bits256)
    let vault = try Vault(root: root, key: key)
    var timeline = ActivityTimeline()
    let now = Date()
    _ = timeline.observe(ActivitySample(app: "Editor", bundle: "editor", title: "Work", status: "active"), at: now, idleSeconds: 0, threshold: 60)
    let record = CaptureItem(kind: "activity", title: "Earlier interval")
    try await vault.commitActivity([record], timeline: timeline)
    let reopened = try Vault(root: root, key: key)
    let restored = try await reopened.recoverActivity()
    #expect(restored?.start == now)
    #expect(try await reopened.items().map(\.id) == [record.id])
    _ = try await reopened.recoverActivity()
    #expect(try await reopened.items().count == 1)
}

@Test func idleMonitorUsesMacOSAnyInputSelector() {
    // Regression: CGEventType.null measures null events, not user inactivity.
    #expect(IdleMonitor.anyInput.rawValue == UInt32.max)
    let seconds = IdleMonitor.secondsSinceInput()
    #expect(seconds.isFinite && seconds >= 0)
}
