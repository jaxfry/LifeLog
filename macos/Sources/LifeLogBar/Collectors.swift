import AppKit
import ApplicationServices

struct DesktopSnapshot: Sendable {
    let pid: pid_t
    let bundle: String
    let title: String
    let url: String
    let text: String
    let coverage: String
}

actor ContextReader {
    private var accessibilityRequested = Set<pid_t>()
    func read(pid: pid_t, bundle: String, includeText: Bool = true) -> DesktopSnapshot? {
        guard AXIsProcessTrusted() else { return nil }
        let app = AXUIElementCreateApplication(pid)
        if accessibilityRequested.insert(pid).inserted {
            // Electron's documented accessibility handshake. Unsupported native
            // apps simply reject this attribute; no UI actions are performed.
            AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        }
        func value(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
            AXUIElementSetMessagingTimeout(element, 0.1)
            var result: CFTypeRef?
            guard AXUIElementCopyAttributeValue(element, key as CFString, &result) == .success else { return nil }
            return result
        }
        guard let raw = value(app, kAXFocusedWindowAttribute), CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
        let window = unsafeDowncast(raw, to: AXUIElement.self)
        let title = value(window, kAXTitleAttribute) as? String ?? ""
        let document = value(window, kAXDocumentAttribute) as? String ?? ""
        var url = document
        var pending = [window], lines: [String] = [], seen = Set<String>(), count = 0
        let deadline = Date().addingTimeInterval(0.6)
        var characters = 0
        while includeText, let node = pending.popLast(), count < 300, characters < 24000, Date() < deadline {
            count += 1
            let role = value(node, kAXRoleAttribute) as? String ?? ""
            let subrole = value(node, kAXSubroleAttribute) as? String ?? ""
            if subrole == "AXSecureTextField" || ["AXTextField", "AXComboBox", "AXToolbar", "AXMenuBar", "AXMenu", "AXButton"].contains(role) { continue }
            if role == "AXWebArea", let pageURL = value(node, "AXURL") {
                if let string = pageURL as? String { url = string }
                else if let address = pageURL as? URL { url = address.absoluteString }
            }
            if role == "AXStaticText" || role == "AXTextArea" {
                var settable = DarwinBoolean(false)
                AXUIElementIsAttributeSettable(node, kAXValueAttribute as CFString, &settable)
                // Document text areas may include unsaved work. Preserve that as
                // observed source context, never as a submitted/saved user note.
                if let text = value(node, kAXValueAttribute) as? String {
                    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmed.isEmpty, seen.insert(trimmed).inserted {
                        let piece = String(trimmed.prefix(24000 - characters))
                        lines.append(piece); characters += piece.count
                    }
                }
            }
            if let children = value(node, kAXChildrenAttribute) as? [AXUIElement] {
                pending.append(contentsOf: children.prefix(300 - count).reversed())
            }
        }
        guard let current = value(app, kAXFocusedWindowAttribute), CFEqual(current, window),
              (value(window, kAXTitleAttribute) as? String ?? "") == title else { return nil }
        return DesktopSnapshot(pid: pid, bundle: bundle, title: title, url: url,
            text: lines.joined(separator: "\n"), coverage: pending.isEmpty ? "exposed_document_text_may_include_drafts" : "partial_accessibility_tree_may_include_drafts")
    }
}

@MainActor
final class ActivityObserver {
    private var observer: AXObserver?
    private var pid: pid_t = 0
    var changed: (() -> Void)?
    func watch(_ newPID: pid_t) {
        guard newPID != pid || observer == nil else { return }
        if let observer { CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .commonModes) }
        observer = nil; pid = newPID
        guard AXIsProcessTrusted() else { return }
        var created: AXObserver?
        let result = AXObserverCreate(newPID, { _, _, _, refcon in
            guard let refcon else { return }
            MainActor.assumeIsolated {
                Unmanaged<ActivityObserver>.fromOpaque(refcon).takeUnretainedValue().changed?()
            }
        }, &created)
        guard result == .success, let created else { return }
        let app = AXUIElementCreateApplication(newPID)
        let context = Unmanaged.passUnretained(self).toOpaque()
        for notification in [kAXFocusedWindowChangedNotification, kAXFocusedUIElementChangedNotification, kAXTitleChangedNotification] {
            AXObserverAddNotification(created, app, notification as CFString, context)
        }
        observer = created
        CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(created), .commonModes)
    }
}

actor FolderReader {
    private var stable: [String: String] = [:]
    private var committed: [String: String] = [:]
    private var verifiedSignatures: [String: String] = [:]
    private var restored = false
    func scan(paths: [String], since: [String: Date], vault: Vault) async throws -> Int {
        if !restored {
            committed = try await vault.loadState([String: String].self, name: "folder-checkpoints") ?? [:]
            restored = true
        }
        var added = 0
        var hashed = 0
        for path in paths {
            let directory = URL(fileURLWithPath: path)
            let files = try FileManager.default.contentsOfDirectory(at: directory,
                includingPropertiesForKeys: [.contentModificationDateKey, .fileSizeKey, .isRegularFileKey, .isSymbolicLinkKey], options: [.skipsHiddenFiles])
            for file in files.prefix(500) {
                try Task.checkCancellation()
                guard ["pdf", "txt", "md", "png", "jpg", "jpeg", "heic"].contains(file.pathExtension.lowercased()) else { continue }
                let values = try file.resourceValues(forKeys: [.contentModificationDateKey, .fileSizeKey, .isRegularFileKey, .isSymbolicLinkKey])
                guard values.isRegularFile == true, values.isSymbolicLink != true,
                      let modified = values.contentModificationDate, modified >= (since[path] ?? Date()),
                      let size = values.fileSize, size > 0, size <= 25 * 1024 * 1024 else { continue }
                let signature = "\(modified.timeIntervalSince1970):\(size)"
                let previous = stable[file.path]; stable[file.path] = signature
                guard previous == signature else { continue } // two stable scans; don't ingest partial writes
                guard verifiedSignatures[file.path] != signature else { continue }
                if hashed >= 10 { return added }
                hashed += 1
                let hash = Vault.digest(try Data(contentsOf: file))
                if committed[file.path] == hash { verifiedSignatures[file.path] = signature; continue }
                try Task.checkCancellation()
                // Stable version identity survives a crash between queue commit and checkpoint.
                let identity = Vault.digest(Data((file.path + "|" + hash).utf8))
                let chars = Array(identity.prefix(32))
                let id = UUID(uuidString: [String(chars[0..<8]), String(chars[8..<12]), String(chars[12..<16]), String(chars[16..<20]), String(chars[20..<32])].joined(separator: "-"))!
                let item = try await vault.importFile(file, metadata: ["source": "watched_folder", "filename": file.lastPathComponent], stableID: id, expectedHash: hash)
                committed[file.path] = item.hash
                try await vault.saveState(committed, name: "folder-checkpoints")
                verifiedSignatures[file.path] = signature
                added += 1
                if added >= 10 { return added }
            }
        }
        return added
    }
}
