import Foundation

private struct BatchIngestBody: Encodable {
    let extensionID = "com.lifelog.ios"
    let payload: SignalBatchPayload
    let clientTimestamp: Date
    let clientTimezone: String

    enum CodingKeys: String, CodingKey {
        case extensionID = "extension_id"
        case payload
        case clientTimestamp = "client_timestamp"
        case clientTimezone = "client_timezone"
    }
}

private struct SignalBatchPayload: Encodable {
    let format = "lifelog.ios.signal-batch.v1"
    let events: [SignalPayload]
}

private struct QuickInputBody: Encodable {
    let text: String
    let capturedAt: Date
    let timezone: String
    let idempotencyKey: String

    enum CodingKeys: String, CodingKey {
        case text, timezone
        case capturedAt = "captured_at"
        case idempotencyKey = "idempotency_key"
    }
}

private struct SignalPayload: Encodable {
    let id: String
    let type: String
    let startTime: Date
    let endTime: Date?
    let data: [String: String]

    enum CodingKeys: String, CodingKey {
        case id, type, data
        case startTime = "start_time"
        case endTime = "end_time"
    }
}

private struct CaptureDraftBody: Encodable {
    let kind: String
    let capturedAt: Date
    let timezone: String
    let intent: String?
    let contextHints: [String: String]
    let privacy: [String: String]
    let idempotencyKey: String

    enum CodingKeys: String, CodingKey {
        case kind, timezone, intent, privacy
        case capturedAt = "captured_at"
        case contextHints = "context_hints"
        case idempotencyKey = "idempotency_key"
    }
}

private struct CaptureDetailResponse: Decodable {
    struct CaptureValue: Decodable { let id: UUID }
    struct ArtifactValue: Decodable {
        let contentHash: String
        enum CodingKeys: String, CodingKey { case contentHash = "content_hash" }
    }
    let capture: CaptureValue
    let artifacts: [ArtifactValue]?
}

private struct UploadSessionBody: Encodable {
    let filename: String
    let mimeType: String
    let totalBytes: Int64
    let role: String
    let sequence: Int?
    let occurredAt: Date
    let offsetMilliseconds: Int?
    let metadata: [String: String]

    enum CodingKeys: String, CodingKey {
        case filename
        case mimeType = "mime_type"
        case totalBytes = "total_bytes"
        case role, sequence, metadata
        case occurredAt = "occurred_at"
        case offsetMilliseconds = "offset_ms"
    }
}

private struct UploadSessionResponse: Decodable {
    let id: UUID
    let receivedBytes: Int64
    let status: String
    let contentHash: String?

    enum CodingKeys: String, CodingKey {
        case id
        case receivedBytes = "received_bytes"
        case status
        case contentHash = "content_hash"
    }
}

struct LifeLogAPI: Sendable {
    let configuration: ClientConfiguration

    private var baseURL: URL? {
        URL(string: configuration.serverURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")))
    }

    func send(_ signals: [BufferedSignal]) async throws {
        // Notes use the save-first path directly. They become searchable and
        // interpretable even when background normalization is unavailable.
        for note in signals where note.kind == .note {
            guard let text = note.payload["text"], !text.isEmpty else { continue }
            let body = QuickInputBody(
                text: text,
                capturedAt: note.occurredAt,
                timezone: note.payload["timezone"] ?? TimeZone.current.identifier,
                idempotencyKey: "ios-note:\(note.id.uuidString)"
            )
            do {
                _ = try await perform(request(path: "/api/v1/input", method: "POST", body: body))
            } catch APIError.erasedCapture {
                // A response-lost retry must not resurrect a server-erased note.
                continue
            }
        }
        let observations = signals.filter { $0.kind != .note }
        guard let earliest = observations.map(\.occurredAt).min() else { return }
        let events = observations.map {
            SignalPayload(
                id: $0.id.uuidString,
                type: $0.kind.rawValue,
                startTime: $0.occurredAt,
                endTime: $0.endedAt,
                data: $0.payload
            )
        }
        let body = BatchIngestBody(
            payload: SignalBatchPayload(events: events),
            clientTimestamp: earliest,
            clientTimezone: TimeZone.current.identifier
        )
        let request = try request(path: "/api/v1/ingest", method: "POST", body: body)
        _ = try await perform(request)
    }

    func createCaptureDraft(for artifact: BufferedArtifact) async throws -> UUID {
        let body = CaptureDraftBody(
            kind: serverKind(for: artifact.kind),
            capturedAt: artifact.createdAt,
            timezone: TimeZone.current.identifier,
            intent: artifact.intent,
            contextHints: artifact.context,
            privacy: [:],
            idempotencyKey: artifact.captureID.uuidString
        )
        let request = try request(path: "/api/v1/captures/drafts", method: "POST", body: body)
        let data = try await perform(request)
        return try decoder.decode(CaptureDetailResponse.self, from: data).capture.id
    }

    func createUploadSession(captureID: UUID, artifact: BufferedArtifact) async throws -> UUID {
        let body = UploadSessionBody(
            filename: artifact.originalFilename,
            mimeType: artifact.mimeType,
            totalBytes: artifact.byteCount,
            role: artifact.context["bundle_role"] ?? (artifact.kind == .audio ? "audio_segment" : "original"),
            sequence: Int(artifact.context["bundle_sequence"] ?? artifact.context["segment_index"] ?? ""),
            occurredAt: artifact.createdAt,
            offsetMilliseconds: artifact.context["offset_seconds"].flatMap(Double.init).map { Int($0 * 1_000) },
            metadata: artifact.context
        )
        let request = try request(
            path: "/api/v1/captures/\(captureID)/uploads",
            method: "POST",
            body: body
        )
        let data = try await perform(request)
        return try decoder.decode(UploadSessionResponse.self, from: data).id
    }

    func uploadState(captureID: UUID, uploadID: UUID) async throws -> UploadState {
        let request = try request(
            path: "/api/v1/captures/\(captureID)/uploads/\(uploadID)",
            method: "GET"
        )
        let data = try await perform(request)
        let response = try decoder.decode(UploadSessionResponse.self, from: data)
        return UploadState(
            receivedBytes: response.receivedBytes,
            status: response.status,
            contentHash: response.contentHash
        )
    }

    func completeUpload(captureID: UUID, uploadID: UUID, expectedHash: String) async throws {
        let request = try request(
            path: "/api/v1/captures/\(captureID)/uploads/\(uploadID)/complete",
            method: "POST"
        )
        let detail = try decoder.decode(CaptureDetailResponse.self, from: try await perform(request))
        guard detail.artifacts?.contains(where: { $0.contentHash == expectedHash }) == true else {
            throw APIError.integrityMismatch
        }
    }

    func cancelCapture(_ captureID: UUID) async throws {
        let request = try request(path: "/api/v1/captures/\(captureID)/cancel", method: "POST")
        _ = try await perform(request)
    }

    func excludeCapture(_ captureID: UUID) async throws {
        struct Body: Encodable {
            let excluded = true
            let process = false
            let keepLocal = true
            enum CodingKeys: String, CodingKey {
                case excluded, process
                case keepLocal = "keep_local"
            }
        }
        let request = try request(
            path: "/api/v1/captures/\(captureID)/privacy",
            method: "PATCH",
            body: Body()
        )
        _ = try await perform(request)
    }

    func deleteCapture(_ captureID: UUID) async throws {
        let request = try request(path: "/api/v1/captures/\(captureID)", method: "DELETE")
        _ = try await perform(request)
    }

    func exportCapture(_ captureID: UUID) async throws -> URL {
        let request = try request(path: "/api/v1/captures/\(captureID)/export", method: "GET")
        let data = try await perform(request)
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("lifelog-capture-\(captureID).zip")
        try data.write(to: url, options: .atomic)
        return url
    }

    func uploadRequest(captureID: UUID, uploadID: UUID, offset: Int64) throws -> URLRequest {
        var request = try request(
            path: "/api/v1/captures/\(captureID)/uploads/\(uploadID)",
            method: "PUT"
        )
        request.setValue(String(offset), forHTTPHeaderField: "Upload-Offset")
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        return request
    }

    func chat(message: String, history: [[String: String]]) async throws -> String {
        struct ChatBody: Encodable {
            let message: String
            let history: [[String: String]]
            let timezone: String
        }
        struct ChatResponse: Decodable { let response: String }
        guard !configuration.bearerToken.isEmpty else {
            throw APIError.message("Add an account token in Settings to use Assistant.")
        }
        var request = try request(
            path: "/api/v1/ai/chat",
            method: "POST",
            body: ChatBody(message: message, history: history, timezone: TimeZone.current.identifier)
        )
        request.setValue("Bearer \(configuration.bearerToken)", forHTTPHeaderField: "Authorization")
        return try decoder.decode(ChatResponse.self, from: try await perform(request)).response
    }

    func schoolToday() async throws -> SchoolToday {
        let request = try authenticatedRequest(path: "/api/v1/school/today", method: "GET")
        return try decoder.decode(SchoolToday.self, from: try await perform(request))
    }

    func schoolReadiness() async throws -> SchoolReadiness {
        let request = try authenticatedRequest(path: "/api/v1/school/readiness", method: "GET")
        return try decoder.decode(SchoolReadiness.self, from: try await perform(request))
    }

    func schoolTerms() async throws -> [SchoolTerm] {
        let request = try authenticatedRequest(path: "/api/v1/school/terms", method: "GET")
        return try decoder.decode([SchoolTerm].self, from: try await perform(request))
    }

    func setupSchool(
        name: String,
        startsOn: String,
        endsOn: String,
        recordingPermissionAcknowledged: Bool
    ) async throws -> SchoolTerm {
        struct TermData: Encodable {
            let recordingPermissionAcknowledged: Bool
            enum CodingKeys: String, CodingKey {
                case recordingPermissionAcknowledged = "recording_permission_acknowledged"
            }
        }
        struct Body: Encodable {
            let name: String
            let timezone: String
            let startsOn: String
            let endsOn: String
            let data: TermData
            enum CodingKeys: String, CodingKey {
                case name, timezone, data
                case startsOn = "starts_on"
                case endsOn = "ends_on"
            }
        }
        var request = try authenticatedRequest(path: "/api/v1/school/setup", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(
            Body(
                name: name,
                timezone: TimeZone.current.identifier,
                startsOn: startsOn,
                endsOn: endsOn,
                data: TermData(recordingPermissionAcknowledged: recordingPermissionAcknowledged)
            )
        )
        return try decoder.decode(SchoolTerm.self, from: try await perform(request))
    }

    func saveSchoolPlanningProfile(capacityMinutes: Int, quietStart: String, quietEnd: String) async throws {
        struct Body: Encodable {
            let timezone: String
            let dailyCapacityMinutes: [String: Int]
            let preferredBlockMinutes = [5, 15, 25]
            let bufferDays = 1
            let quietHours: [String: String]
            enum CodingKeys: String, CodingKey {
                case timezone
                case dailyCapacityMinutes = "daily_capacity_minutes"
                case preferredBlockMinutes = "preferred_block_minutes"
                case bufferDays = "buffer_days"
                case quietHours = "quiet_hours"
            }
        }
        let schoolDays = Dictionary(
            uniqueKeysWithValues: ["monday", "tuesday", "wednesday", "thursday", "friday"]
                .map { ($0, capacityMinutes) }
        )
        var request = try authenticatedRequest(path: "/api/v1/planning/profile", method: "PUT")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(
            Body(
                timezone: TimeZone.current.identifier,
                dailyCapacityMinutes: schoolDays,
                quietHours: ["start": quietStart, "end": quietEnd]
            )
        )
        _ = try await perform(request)
    }

    func downloadFile(_ id: UUID, filename: String) async throws -> URL {
        let request = try authenticatedRequest(path: "/api/v1/files/\(id)/download", method: "GET")
        let data = try await perform(request)
        let safeName = filename.replacingOccurrences(of: "/", with: "-")
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("lifelog-\(id)-\(safeName)")
        try data.write(to: url, options: .atomic)
        return url
    }

    func createSchoolCourse(termID: UUID, name: String, code: String, room: String) async throws -> SchoolCourse {
        struct Body: Encodable {
            let termID: UUID
            let displayName: String
            let code: String?
            let room: String?
            enum CodingKeys: String, CodingKey {
                case code, room
                case termID = "term_id"
                case displayName = "display_name"
            }
        }
        var request = try authenticatedRequest(path: "/api/v1/school/courses", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(
            Body(
                termID: termID,
                displayName: name,
                code: code.isEmpty ? nil : code,
                room: room.isEmpty ? nil : room
            )
        )
        return try decoder.decode(SchoolCourse.self, from: try await perform(request))
    }

    func createSchoolWork(
        courseID: UUID,
        title: String,
        kind: String,
        dueAt: Date?,
        estimateMinutes: Int?
    ) async throws -> SchoolWorkItem {
        struct Body: Encodable {
            let courseSectionID: UUID
            let title: String
            let kind: String
            let dueAt: Date?
            let estimateMinMinutes: Int?
            let estimateMaxMinutes: Int?
            enum CodingKeys: String, CodingKey {
                case title, kind
                case courseSectionID = "course_section_id"
                case dueAt = "due_at"
                case estimateMinMinutes = "estimate_min_minutes"
                case estimateMaxMinutes = "estimate_max_minutes"
            }
        }
        var request = try authenticatedRequest(path: "/api/v1/school/work", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(
            Body(
                courseSectionID: courseID,
                title: title,
                kind: kind,
                dueAt: dueAt,
                estimateMinMinutes: estimateMinutes,
                estimateMaxMinutes: estimateMinutes
            )
        )
        return try decoder.decode(SchoolWorkItem.self, from: try await perform(request))
    }

    func createMeetingPattern(
        courseID: UUID,
        weekday: Int,
        startsAt: String,
        endsAt: String,
        effectiveFrom: String,
        effectiveUntil: String
    ) async throws {
        struct Body: Encodable {
            let weekday: Int
            let startsAt: String
            let endsAt: String
            let effectiveFrom: String
            let effectiveUntil: String
            enum CodingKeys: String, CodingKey {
                case weekday
                case startsAt = "starts_at"
                case endsAt = "ends_at"
                case effectiveFrom = "effective_from"
                case effectiveUntil = "effective_until"
            }
        }
        var request = try authenticatedRequest(
            path: "/api/v1/school/courses/\(courseID)/meeting-patterns",
            method: "POST"
        )
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(
            Body(
                weekday: weekday,
                startsAt: startsAt,
                endsAt: endsAt,
                effectiveFrom: effectiveFrom,
                effectiveUntil: effectiveUntil
            )
        )
        _ = try await perform(request)
    }

    func schoolCourses() async throws -> [SchoolCourse] {
        let request = try authenticatedRequest(path: "/api/v1/school/courses", method: "GET")
        return try decoder.decode([SchoolCourse].self, from: try await perform(request))
    }

    func schoolWorkDetail(_ id: UUID) async throws -> SchoolWorkDetail {
        let request = try authenticatedRequest(path: "/api/v1/school/work/\(id)", method: "GET")
        return try decoder.decode(SchoolWorkDetail.self, from: try await perform(request))
    }

    func schoolClassDetail(_ id: UUID) async throws -> SchoolClassDetail {
        let request = try authenticatedRequest(path: "/api/v1/school/meetings/\(id)", method: "GET")
        return try decoder.decode(SchoolClassDetail.self, from: try await perform(request))
    }

    func addSchoolBreakdownItem(commitmentID: UUID, title: String, minutes: Int = 15) async throws {
        struct Body: Encodable {
            let title: String
            let estimatedMinutes: Int
            enum CodingKeys: String, CodingKey {
                case title
                case estimatedMinutes = "estimated_minutes"
            }
        }
        var request = try authenticatedRequest(
            path: "/api/v1/commitments/\(commitmentID)/breakdown",
            method: "POST"
        )
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Body(title: title, estimatedMinutes: minutes))
        _ = try await perform(request)
    }

    func pendingReviews() async throws -> [SchoolReviewItem] {
        let request = try authenticatedRequest(path: "/api/v1/inbox?status=pending", method: "GET")
        return try decoder.decode([SchoolReviewItem].self, from: try await perform(request))
    }

    func decideReview(_ id: UUID, decision: String) async throws {
        struct Body: Encodable {
            let decision: String
            let value: [String: String] = [:]
        }
        var request = try authenticatedRequest(path: "/api/v1/inbox/\(id)/decision", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Body(decision: decision))
        _ = try await perform(request)
    }

    func completeSchoolCommitment(_ id: UUID) async throws {
        struct Update: Encodable { let status = "completed" }
        var request = try authenticatedRequest(path: "/api/v1/commitments/\(id)", method: "PATCH")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Update())
        _ = try await perform(request)
    }

    func startSchoolFocus(commitmentID: UUID, plannedMinutes: Int = 25) async throws -> SchoolFocusSession {
        struct Body: Encodable {
            let commitmentID: UUID
            let plannedMinutes: Int
            enum CodingKeys: String, CodingKey {
                case commitmentID = "commitment_id"
                case plannedMinutes = "planned_minutes"
            }
        }
        var request = try authenticatedRequest(path: "/api/v1/focus/start", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Body(commitmentID: commitmentID, plannedMinutes: plannedMinutes))
        return try decoder.decode(SchoolFocusSession.self, from: try await perform(request))
    }

    func finishSchoolFocus(
        _ id: UUID,
        status: String = "completed",
        completeCommitment: Bool = false
    ) async throws -> SchoolFocusSession {
        struct Body: Encodable {
            let status: String
            let completeCommitment: Bool
            enum CodingKeys: String, CodingKey {
                case status
                case completeCommitment = "complete_commitment"
            }
        }
        var request = try authenticatedRequest(path: "/api/v1/focus/\(id)/finish", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Body(status: status, completeCommitment: completeCommitment))
        return try decoder.decode(SchoolFocusSession.self, from: try await perform(request))
    }

    func pendingNotifications() async throws -> [LifeLogNotification] {
        let request = try authenticatedRequest(path: "/api/v1/notifications", method: "GET")
        return try decoder.decode([LifeLogNotification].self, from: try await perform(request))
    }

    func acknowledgeNotification(_ id: UUID) async throws {
        let request = try authenticatedRequest(
            path: "/api/v1/notifications/\(id)/delivered",
            method: "POST"
        )
        _ = try await perform(request)
    }

    private var encoder: JSONEncoder {
        let value = JSONEncoder()
        value.dateEncodingStrategy = .iso8601
        return value
    }

    private var decoder: JSONDecoder {
        let value = JSONDecoder()
        value.dateDecodingStrategy = .iso8601
        return value
    }

    private func request(path: String, method: String) throws -> URLRequest {
        guard let url = baseURL?.appending(path: path) else { throw APIError.invalidServerURL }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 60
        request.setValue(configuration.deviceAPIKey, forHTTPHeaderField: "X-API-Key")
        return request
    }

    private func authenticatedRequest(path: String, method: String) throws -> URLRequest {
        guard !configuration.bearerToken.isEmpty else {
            throw APIError.message("Add an account token in Settings to use School.")
        }
        var value = try request(path: path, method: method)
        value.setValue("Bearer \(configuration.bearerToken)", forHTTPHeaderField: "Authorization")
        return value
    }

    private func request<T: Encodable>(path: String, method: String, body: T) throws -> URLRequest {
        var value = try request(path: path, method: method)
        value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        value.httpBody = try encoder.encode(body)
        return value
    }

    private func perform(_ request: URLRequest) async throws -> Data {
        let (data, response) = try await URLSession.shared.data(for: request)
        if let http = response as? HTTPURLResponse, http.statusCode == 410 {
            throw APIError.erasedCapture
        }
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            let message = String(data: data, encoding: .utf8) ?? "Server rejected the request."
            throw APIError.message(message)
        }
        return data
    }

    private func serverKind(for kind: SignalKind) -> String {
        switch kind {
        case .audio: "audio"
        case .photo: "photo"
        case .note: "note"
        default: "file"
        }
    }
}

enum APIError: LocalizedError {
    case invalidServerURL
    case integrityMismatch
    case erasedCapture
    case message(String)

    var errorDescription: String? {
        switch self {
        case .invalidServerURL: "The LifeLog server URL is invalid."
        case .integrityMismatch: "The server copy did not match the encrypted local original. Upload stopped safely."
        case .erasedCapture: "This capture was deleted on the server."
        case .message(let value): value
        }
    }
}

struct UploadState: Sendable {
    let receivedBytes: Int64
    let status: String
    let contentHash: String?
}
