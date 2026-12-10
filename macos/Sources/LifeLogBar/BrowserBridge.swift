import Foundation
import Network

struct BrowserObservation: Codable, Sendable {
    var url: String
    var title: String
    var text: String
    var browser: String
    var observedAt: Double
    var incognito: Bool
    var excluded: Bool?
    var audible: Bool
    var wordCount: Int
}

/// Only the loopback interface is bound. A random pairing token is mandatory;
/// ordinary websites cannot submit observations or read status using CORS.
@MainActor
final class BrowserBridge {
    private var listener: NWListener?
    private let queue = DispatchQueue(label: "com.lifelog.browser-bridge")
    func start(token: String, port: UInt16 = 47831,
               failed: @escaping @MainActor @Sendable (String) -> Void = { _ in },
               receive: @escaping @MainActor @Sendable (BrowserObservation) async -> Bool) throws {
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: port)!)
        let listener = try NWListener(using: parameters)
        listener.stateUpdateHandler = { state in
            if case .failed(let error) = state { Task { @MainActor in failed(error.localizedDescription) } }
        }
        listener.newConnectionHandler = { connection in
            let handler = BridgeConnection(connection: connection, token: token, receive: receive)
            handler.start()
        }
        listener.start(queue: queue)
        self.listener = listener
    }
    func stop() { listener?.cancel(); listener = nil }
}

private final class BridgeConnection: @unchecked Sendable {
    let connection: NWConnection
    let token: String
    let receive: @MainActor @Sendable (BrowserObservation) async -> Bool
    private var buffer = Data()
    private let queue = DispatchQueue(label: "com.lifelog.browser-request")
    init(connection: NWConnection, token: String, receive: @escaping @MainActor @Sendable (BrowserObservation) async -> Bool) {
        self.connection = connection; self.token = token; self.receive = receive
    }
    func start() {
        connection.start(queue: queue)
        queue.asyncAfter(deadline: .now() + 5) { [weak self] in self?.connection.cancel() }
        read()
    }
    private func read() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [self] bytes, _, complete, error in
            if let bytes { buffer.append(bytes) }
            guard buffer.count <= 100_000, error == nil else { connection.cancel(); return }
            guard let boundary = buffer.range(of: Data("\r\n\r\n".utf8)) else {
                if !complete { read() } else { connection.cancel() }; return
            }
            let header = String(decoding: buffer[..<boundary.lowerBound], as: UTF8.self)
            let lines = header.components(separatedBy: "\r\n")
            var headers: [String: String] = [:]
            for line in lines.dropFirst() {
                let parts = line.split(separator: ":", maxSplits: 1)
                if parts.count == 2 { headers[String(parts[0]).lowercased()] = parts[1].trimmingCharacters(in: .whitespaces) }
            }
            let origin = headers["origin"] ?? ""
            guard origin.isEmpty || origin.hasPrefix("chrome-extension://") || origin.hasPrefix("moz-extension://") else {
                respond(403, origin: ""); return
            }
            if lines.first == "OPTIONS /browser HTTP/1.1" { respond(204, origin: origin); return }
            guard lines.first == "POST /browser HTTP/1.1", headers["authorization"] == "Bearer \(token)",
                  let length = Int(headers["content-length"] ?? ""), length > 0, length <= 90000 else {
                respond(403, origin: origin); return
            }
            let available = buffer.count - boundary.upperBound
            guard available >= length else { if !complete { read() } else { connection.cancel() }; return }
            let body = buffer.subdata(in: boundary.upperBound..<(boundary.upperBound + length))
            guard let observation = try? JSONDecoder().decode(BrowserObservation.self, from: body),
                  abs(Date().timeIntervalSince1970 - observation.observedAt / 1000) < 30 else {
                respond(400, origin: origin); return
            }
            Task {
                let accepted = await receive(observation)
                self.respond(accepted ? 200 : 409, origin: origin)
            }
        }
    }
    private func respond(_ status: Int, origin: String) {
        let cors = origin.isEmpty ? "" : "Access-Control-Allow-Origin: \(origin)\r\nVary: Origin\r\n"
        let response = "HTTP/1.1 \(status) Response\r\n\(cors)Access-Control-Allow-Methods: POST, OPTIONS\r\nAccess-Control-Allow-Headers: Authorization, Content-Type\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        connection.send(content: Data(response.utf8), completion: .contentProcessed { [self] _ in connection.cancel() })
    }
}
