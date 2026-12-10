import Foundation
import CryptoKit
import Security

struct CaptureItem: Codable, Identifiable, Sendable {
    var id = UUID()
    var date = Date()
    var endedAt: Date?
    var kind: String
    var title: String
    var text: String = ""
    var metadata: [String: String] = [:]
    var blob: String?
    var mime = "application/octet-stream"
    var hash: String?
    var captureID: String?
    var uploadID: String?
    var attempts = 0
    var nextAttempt = Date.distantPast
    var error: String?
}

struct Preferences: Codable {
    var server = ""
    var paused = false
    var tracking = true
    var context = true
    var visualFallback = false
    var idleThreshold: Double = 60
    var excludedApps: [String] = []
    var folders: [String] = []
    var folderSince: [String: Date] = [:]
    init() {}
    enum CodingKeys: String, CodingKey { case server, paused, tracking, context, visualFallback, idleThreshold, excludedApps, folders, folderSince }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        server = try c.decodeIfPresent(String.self, forKey: .server) ?? ""
        paused = try c.decodeIfPresent(Bool.self, forKey: .paused) ?? false
        tracking = try c.decodeIfPresent(Bool.self, forKey: .tracking) ?? true
        context = try c.decodeIfPresent(Bool.self, forKey: .context) ?? true
        visualFallback = try c.decodeIfPresent(Bool.self, forKey: .visualFallback) ?? false
        idleThreshold = try c.decodeIfPresent(Double.self, forKey: .idleThreshold) ?? 60
        excludedApps = try c.decodeIfPresent([String].self, forKey: .excludedApps) ?? []
        folders = try c.decodeIfPresent([String].self, forKey: .folders) ?? []
        folderSince = try c.decodeIfPresent([String: Date].self, forKey: .folderSince) ?? [:]
    }
}

enum BarError: LocalizedError {
    case message(String)
    var errorDescription: String? { if case .message(let text) = self { return text }; return nil }
}

enum Secrets {
    static func read(_ account: String) throws -> Data? {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "com.lifelog.mac", kSecAttrAccount as String: account,
            kSecReturnData as String: true]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw BarError.message("Keychain is unavailable (\(status)).") }
        return result as? Data
    }
    static func write(_ data: Data, account: String) throws {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "com.lifelog.mac", kSecAttrAccount as String: account]
        let status = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecItemNotFound {
            var insert = query
            insert[kSecValueData as String] = data
            insert[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            guard SecItemAdd(insert as CFDictionary, nil) == errSecSuccess else {
                throw BarError.message("Could not save to Keychain.")
            }
        } else if status != errSecSuccess { throw BarError.message("Could not update Keychain.") }
    }
}

// All disk operations are serialized off the UI actor. One encrypted file per record
// bounds queue updates; atomic replacement keeps the last committed version intact.
actor Vault {
    let root: URL
    let key: SymmetricKey
    init(root: URL? = nil, key: SymmetricKey? = nil) throws {
        self.root = try root ?? FileManager.default.url(for: .applicationSupportDirectory,
            in: .userDomainMask, appropriateFor: nil, create: true).appendingPathComponent("LifeLogMac")
        if let key { self.key = key }
        else if let bytes = try Secrets.read("vault-key") { self.key = SymmetricKey(data: bytes) }
        else {
            let created = SymmetricKey(size: .bits256)
            try Secrets.write(created.withUnsafeBytes { Data($0) }, account: "vault-key")
            self.key = created
        }
        try FileManager.default.createDirectory(at: self.root, withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700])
    }
    func save(_ item: CaptureItem) throws {
        try seal(JSONEncoder().encode(item), to: root.appendingPathComponent("\(item.id).record"))
    }
    private struct ActivityCommit: Codable {
        var timeline: ActivityTimeline
        var items: [CaptureItem]
    }
    func commitActivity(_ items: [CaptureItem], timeline: ActivityTimeline) throws {
        // Write-ahead envelope makes interval records and the live cursor recoverable
        // together. A crash replays the same stable record IDs before advancing.
        try saveState(ActivityCommit(timeline: timeline, items: items), name: "activity-state-v2")
        guard !items.isEmpty else { return }
        for item in items { try save(item) }
        try saveState(ActivityCommit(timeline: timeline, items: []), name: "activity-state-v2")
    }
    func recoverActivity() throws -> ActivityTimeline? {
        guard let saved = try loadState(ActivityCommit.self, name: "activity-state-v2") else { return nil }
        for item in saved.items { try save(item) }
        try saveState(ActivityCommit(timeline: saved.timeline, items: []), name: "activity-state-v2")
        return saved.timeline
    }
    func items() throws -> [CaptureItem] {
        try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "record" }
            .map { try JSONDecoder().decode(CaptureItem.self, from: open($0)) }
            .sorted { $0.date < $1.date }
    }
    func importFile(_ url: URL, metadata: [String: String] = [:], stableID: UUID? = nil, expectedHash: String? = nil) throws -> CaptureItem {
        let values = try url.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey, .isSymbolicLinkKey])
        guard values.isRegularFile == true, values.isSymbolicLink != true,
              let size = values.fileSize, size > 0, size <= 25 * 1024 * 1024 else {
            throw BarError.message("Choose a regular file between 1 byte and 25 MB.")
        }
        let data = try Data(contentsOf: url)
        guard data.count <= 25 * 1024 * 1024 else { throw BarError.message("File grew beyond 25 MB.") }
        let digest = Self.digest(data)
        if let expectedHash, digest != expectedHash {
            throw BarError.message("File changed during capture. It will be checked again.")
        }
        let ext = url.pathExtension.lowercased()
        let types = ["jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "heic": "image/heic",
            "pdf": "application/pdf", "txt": "text/plain", "md": "text/markdown", "json": "application/json"]
        var item = CaptureItem(kind: ["jpg", "jpeg", "png", "heic"].contains(ext) ? "photo" : "file",
            title: url.lastPathComponent, metadata: metadata)
        if let stableID {
            item.id = stableID
            let existing = root.appendingPathComponent("\(stableID).record")
            if FileManager.default.fileExists(atPath: existing.path) {
                return try JSONDecoder().decode(CaptureItem.self, from: open(existing))
            }
        }
        item.mime = types[ext] ?? "application/octet-stream"
        item.hash = digest
        item.blob = "\(item.id).blob"
        try seal(data, to: root.appendingPathComponent(item.blob!))
        do { try save(item) }
        catch { try? FileManager.default.removeItem(at: root.appendingPathComponent(item.blob!)); throw error }
        return item
    }
    func bytes(_ item: CaptureItem) throws -> Data {
        guard let blob = item.blob else { throw BarError.message("Missing local file.") }
        return try open(root.appendingPathComponent(blob))
    }
    func remove(_ item: CaptureItem) throws {
        try FileManager.default.removeItem(at: root.appendingPathComponent("\(item.id).record"))
        if let blob = item.blob { try? FileManager.default.removeItem(at: root.appendingPathComponent(blob)) }
    }
    func loadState<T: Decodable>(_ type: T.Type, name: String) throws -> T? {
        let url = root.appendingPathComponent(name)
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return try JSONDecoder().decode(type, from: open(url))
    }
    func saveState<T: Encodable>(_ value: T, name: String) throws { try seal(JSONEncoder().encode(value), to: root.appendingPathComponent(name)) }
    private func seal(_ data: Data, to url: URL) throws {
        let encrypted = try AES.GCM.seal(data, using: key).combined!
        try encrypted.write(to: url, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
    private func open(_ url: URL) throws -> Data { try AES.GCM.open(AES.GCM.SealedBox(combined: Data(contentsOf: url)), using: key) }
    static func digest(_ data: Data) -> String { SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined() }
}
