import Foundation

struct LifeLogAPI: Sendable {
    let base: URL
    let key: String
    var transport: (@Sendable (URLRequest) async throws -> (Data, URLResponse))? = nil
    static func validatedURL(_ text: String) throws -> URL {
        guard let url = URL(string: text.trimmingCharacters(in: .whitespacesAndNewlines)),
              let host = url.host, url.user == nil, url.password == nil,
              url.query == nil, url.fragment == nil,
              url.scheme == "https" || (url.scheme == "http" && ["localhost", "127.0.0.1", "::1"].contains(host)) else {
            throw BarError.message("Use an HTTPS server address (HTTP is allowed for localhost).")
        }
        return url
    }
    func send(_ original: CaptureItem, vault: Vault) async throws {
        var item = original
        let timestamp = ISO8601DateFormatter().string(from: item.date)
        let common: [String: Any] = ["captured_at": timestamp, "timezone": TimeZone.current.identifier,
            "idempotency_key": item.id.uuidString]
        if item.kind == "note" {
            var body = common; body["text"] = item.text
            let result = try await request("input", body: body)
            guard let capture = result["capture"] as? [String: Any], capture["id"] is String else {
                throw BarError.message("Invalid note acknowledgement; local note retained.")
            }
        } else if ["context", "browser", "activity"].contains(item.kind) {
            let payload: [String: Any] = ["id": item.id.uuidString, "type": item.kind == "activity" ? "activity_interval" : item.kind == "browser" ? "browser_context" : "desktop_context",
                "start_time": timestamp, "end_time": item.endedAt.map { ISO8601DateFormatter().string(from: $0) } ?? timestamp, "data": item.metadata.merging(["text": item.text]) { _, new in new }]
            let result = try await request("ingest", body: ["extension_id": "com.lifelog.macos", "payload": payload,
                "client_timestamp": timestamp, "client_timezone": TimeZone.current.identifier])
            guard result["id"] is String, ["created", "duplicate"].contains(result["status"] as? String ?? "") else {
                throw BarError.message("Invalid context acknowledgement; local snapshot retained.")
            }
        } else {
            if item.captureID == nil {
                var body = common; body["kind"] = item.kind; body["context_hints"] = item.metadata
                let response = try await request("captures/drafts", body: body)
                guard let capture = response["capture"] as? [String: Any], let id = capture["id"] as? String else { throw BarError.message("Invalid capture response.") }
                item.captureID = id; try await vault.save(item)
            }
            let path = "captures/\(item.captureID!)"
            let bytes = try await vault.bytes(item)
            if item.uploadID == nil {
                let response = try await request("\(path)/uploads", body: ["filename": item.title,
                    "mime_type": item.mime, "total_bytes": bytes.count, "role": "original", "metadata": item.metadata])
                guard let id = response["id"] as? String else { throw BarError.message("Invalid upload response.") }
                item.uploadID = id; try await vault.save(item)
            }
            let upload = "\(path)/uploads/\(item.uploadID!)"
            let state = try await request(upload, method: "GET")
            if ["expired", "failed", "cancelled"].contains(state["status"] as? String ?? "") {
                item.uploadID = nil
                try await vault.save(item)
                throw BarError.message("Upload session ended. A fresh upload will start on retry.")
            }
            if state["status"] as? String == "complete" {
                let detail = try await request(path, method: "GET")
                let artifacts = detail["artifacts"] as? [[String: Any]] ?? []
                guard artifacts.contains(where: { $0["content_hash"] as? String == item.hash }) else {
                    throw BarError.message("Server file verification failed; local original retained.")
                }
                try await vault.remove(item)
                return
            }
            guard var offset = (state["receivedBytes"] ?? state["received_bytes"]) as? Int,
                  offset >= 0, offset <= bytes.count else { throw BarError.message("Invalid upload offset.") }
            while offset < bytes.count {
                try Task.checkCancellation()
                let end = min(offset + 1024 * 1024, bytes.count)
                _ = try await request(upload, method: "PUT", bytes: bytes.subdata(in: offset..<end), offset: offset)
                offset = end
            }
            let completed = try await request("\(upload)/complete", body: [:])
            let artifacts = completed["artifacts"] as? [[String: Any]] ?? []
            guard artifacts.contains(where: { $0["content_hash"] as? String == item.hash }) else {
                throw BarError.message("Server file verification failed; local original retained.")
            }
        }
        try await vault.remove(item)
    }
    // Never follow a redirect carrying the device credential to another origin.
    private func request(_ path: String, method: String = "POST", body: [String: Any]? = nil,
                         bytes: Data? = nil, offset: Int? = nil) async throws -> [String: Any] {
        var request = URLRequest(url: base.appendingPathComponent("api/v1/\(path)"))
        request.httpMethod = method; request.timeoutInterval = 30
        request.setValue(key, forHTTPHeaderField: "X-API-Key")
        request.setValue(bytes == nil ? "application/json" : "application/octet-stream", forHTTPHeaderField: "Content-Type")
        request.httpBody = try bytes ?? body.map { try JSONSerialization.data(withJSONObject: $0, options: [.sortedKeys]) }
        if let offset { request.setValue(String(offset), forHTTPHeaderField: "Upload-Offset") }
        let session = URLSession(configuration: .ephemeral, delegate: NoRedirect(), delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        let data: Data
        let response: URLResponse
        if let transport { (data, response) = try await transport(request) }
        else { (data, response) = try await session.data(for: request) }
        guard let response = response as? HTTPURLResponse else { throw BarError.message("No server response.") }
        guard (200..<300).contains(response.statusCode) else {
            if [401, 403].contains(response.statusCode) { throw BarError.message("Device key rejected. Check Connection.") }
            throw BarError.message("Server returned \(response.statusCode). Your capture is saved locally.")
        }
        guard let result = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw BarError.message("Server returned an unexpected response; local capture retained.")
        }
        return result
    }
}
private final class NoRedirect: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void) { completionHandler(nil) }
}
