import CryptoKit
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
    let session: URLSession

    init(configuration: ClientConfiguration, session: URLSession = .shared) {
        self.configuration = configuration
        self.session = session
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
            timezone: artifact.captureTimezone ?? TimeZone.current.identifier,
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

    func setCaptureBriefVisibility(_ captureID: UUID, suppress: Bool) async throws {
        struct Body: Encodable {
            let suppressFromBrief: Bool
            enum CodingKeys: String, CodingKey { case suppressFromBrief = "suppress_from_brief" }
        }
        let request = try request(
            path: "/api/v1/captures/\(captureID)/brief-visibility",
            method: "PATCH",
            body: Body(suppressFromBrief: suppress)
        )
        _ = try await perform(request)
    }

    func deleteCapture(_ captureID: UUID) async throws {
        let request = try request(path: "/api/v1/captures/\(captureID)", method: "DELETE")
        _ = try await perform(request)
    }

    private func downloadProtectedArchive(_ request: URLRequest, filename: String) async throws -> URL {
        let (temporary, response) = try await session.download(for: request)
        guard let http = response as? HTTPURLResponse else { throw APIError.message("Export is unavailable.") }
        if http.statusCode == 401 { throw APIError.unauthenticated }
        guard (200..<300).contains(http.statusCode) else {
            throw APIError.message("The export couldn't be downloaded. Please try again.")
        }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("lifelog-export-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let url = folder.appendingPathComponent(filename)
        do {
            try FileManager.default.moveItem(at: temporary, to: url)
            try FileManager.default.setAttributes(
                [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication],
                ofItemAtPath: url.path
            )
            return url
        } catch {
            try? FileManager.default.removeItem(at: folder)
            throw error
        }
    }

    func exportCapture(_ captureID: UUID) async throws -> URL {
        let request = try request(path: "/api/v1/captures/\(captureID)/export", method: "GET")
        return try await downloadProtectedArchive(request, filename: "lifelog-capture-\(captureID).zip")
    }

    func exportAccount() async throws -> URL {
        let request = try authenticatedRequest(path: "/api/v1/account/export", method: "GET")
        let day = LifeLogDates.localDay(.now)
        return try await downloadProtectedArchive(request, filename: "lifelog-export-\(day).zip")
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

    func schoolTerms() async throws -> [SchoolTerm] {
        let request = try authenticatedRequest(path: "/api/v1/school/terms", method: "GET")
        return try decoder.decode([SchoolTerm].self, from: try await perform(request))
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

    func createSchoolCourse(termID: UUID?, name: String, code: String, room: String) async throws -> SchoolCourse {
        struct Body: Encodable {
            let termID: UUID?
            let displayName: String
            let code: String?
            let room: String?
            let timezone: String
            enum CodingKeys: String, CodingKey {
                case code, room, timezone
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
                room: room.isEmpty ? nil : room,
                timezone: TimeZone.current.identifier
            )
        )
        return try decoder.decode(SchoolCourse.self, from: try await perform(request))
    }

    func createSchoolWork(
        courseID: UUID?,
        courseName: String? = nil,
        title: String,
        kind: String = "assignment",
        dueAt: Date? = nil
    ) async throws -> SchoolWorkItem {
        struct Body: Encodable {
            let courseSectionID: UUID?
            let courseName: String?
            let title: String
            let kind: String
            let dueAt: Date?
            let timezone: String
            enum CodingKeys: String, CodingKey {
                case title, kind, timezone
                case courseSectionID = "course_section_id"
                case courseName = "course_name"
                case dueAt = "due_at"
            }
        }
        var request = try authenticatedRequest(path: "/api/v1/school/work", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(
            Body(
                courseSectionID: courseID,
                courseName: courseName,
                title: title,
                kind: kind,
                dueAt: dueAt,
                timezone: TimeZone.current.identifier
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

    func addSchoolBreakdownItem(commitmentID: UUID, title: String) async throws {
        struct Body: Encodable { let title: String }
        var request = try authenticatedRequest(
            path: "/api/v1/commitments/\(commitmentID)/breakdown",
            method: "POST"
        )
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Body(title: title))
        _ = try await perform(request)
    }

    func pendingReviews(captureID: UUID? = nil) async throws -> [SchoolReviewItem] {
        var query = [URLQueryItem(name: "status", value: "pending")]
        if let captureID { query.append(URLQueryItem(name: "capture_id", value: captureID.uuidString)) }
        return try await read("/api/v1/inbox", query: query)
    }

    func retryProcessing(_ id: UUID) async throws {
        let value = try request(path: "/api/v1/captures/\(id)/retry", method: "POST")
        _ = try await perform(value)
    }

    func personalContext() async throws -> [PersonalContextEntry] {
        let request = try authenticatedRequest(path: "/api/v1/assistant/context", method: "GET")
        return try decoder.decode([PersonalContextEntry].self, from: try await perform(request))
    }

    func savePersonalContext(
        kind: String,
        key: String,
        content: String,
        areaID: UUID? = nil,
        visibility: String = "global"
    ) async throws -> PersonalContextEntry {
        struct Body: Encodable {
            let kind: String
            let key: String
            let content: String
            let areaID: UUID?
            let visibility: String
            enum CodingKeys: String, CodingKey {
                case kind, key, content, visibility
                case areaID = "area_id"
            }
        }
        var request = try authenticatedRequest(path: "/api/v1/assistant/context", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(
            Body(kind: kind, key: key, content: content, areaID: areaID, visibility: visibility)
        )
        return try decoder.decode(PersonalContextEntry.self, from: try await perform(request))
    }

    func removePersonalContext(_ id: UUID) async throws {
        let request = try authenticatedRequest(path: "/api/v1/assistant/context/\(id)", method: "DELETE")
        _ = try await perform(request)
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

    func startSchoolFocus(commitmentID: UUID, plannedMinutes: Int? = nil) async throws -> SchoolFocusSession {
        struct Body: Encodable {
            let commitmentID: UUID
            let plannedMinutes: Int?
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

    func reminderSettings() async throws -> ReminderSettings {
        try await read("/api/v1/commitments/reminder-default")
    }

    func saveReminderSettings(_ preset: DeadlinePreset) async throws {
        var request = try authenticatedRequest(path: "/api/v1/commitments/reminder-default", method: "PUT")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(ReminderSettings(preset: preset, timezone: TimeZone.current.identifier))
        _ = try await perform(request)
    }

    func setReminder(_ id: UUID, preset: DeadlinePreset?, timezone: String) async throws {
        var request = try authenticatedRequest(path: "/api/v1/commitments/\(id)/reminder", method: "PATCH")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(ReminderChange(preset: preset, timezone: timezone))
        _ = try await perform(request)
    }

    /// Stable per-install identity so the server can say which phone last
    /// synced the reminder schedule (and whether it ever acked an alert).
    static var notificationClientID: String {
        let key = "lifelog.notification_client_id"
        if let existing = UserDefaults.standard.string(forKey: key) { return existing }
        let created = "ios-" + UUID().uuidString
        UserDefaults.standard.set(created, forKey: key)
        return created
    }

    /// Device key issued when this install registered as a notification
    /// device. Acks are device-bound: the server credits phone sync only
    /// for a registered device, never for a self-declared client_kind.
    static var notificationDeviceKey: String? {
        // Keyed by install id: a reinstall mints a new client id and must
        // not present the previous install's device key.
        KeychainStore.string(for: "notification-device-key-\(notificationClientID)")
    }

    private struct NotificationClientRegistration: Decodable {
        struct PrimaryAlertDevice: Decodable {
            let clientID: String
            let name: String?
            enum CodingKeys: String, CodingKey {
                case name
                case clientID = "client_id"
            }
        }
        let clientID: String
        let registered: Bool
        let created: Bool
        let apiKey: String?
        // Primary-device routing: false = this phone is secondary and
        // receives no schedule alerts until it opts in / claims primary.
        let alertsEnabled: Bool?
        let primaryAlertDevice: PrimaryAlertDevice?

        enum CodingKeys: String, CodingKey {
            case registered, created
            case clientID = "client_id"
            case apiKey = "api_key"
            case alertsEnabled = "alerts_enabled"
            case primaryAlertDevice = "primary_alert_device"
        }
    }

    /// Same scope hash alerts are scheduled under (ExperienceStore).
    var alertScope: String {
        let identity = configuration.accountScope
            ?? configuration.serverURL + "#local"
        return SHA256.hash(data: Data(identity.utf8))
            .map { String(format: "%02x", $0) }.joined()
    }

    /// Secondary-phone warning is scoped per account/server: a warning
    /// from a previous sign-in must never leak into the next account.
    static func alertsSuppressedKey(scope: String) -> String {
        "lifelog.alerts_suppressed_primary_name.\(scope)"
    }

    /// Name of the primary alert phone when this install is suppressed
    /// as a secondary, so the UI can say where alerts actually go.
    var alertsSuppressedPrimaryName: String? {
        UserDefaults.standard.string(
            forKey: Self.alertsSuppressedKey(scope: alertScope))
    }

    // APNs token for this install (CH2). Token in Keychain, never
    // logged; environment/bundle are not secret. Forwarded to the
    // server on notification-client registration when present. No
    // token (no entitlement/team/device) = local alerts only, as before.
    static func storePushToken(_ hex: String, environment: String, bundleID: String) {
        try? KeychainStore.set(hex, for: "apns-device-token")
        UserDefaults.standard.set(environment, forKey: "lifelog.apns_environment")
        UserDefaults.standard.set(bundleID, forKey: "lifelog.apns_bundle_id")
    }

    static var pushToken: String? { KeychainStore.string(for: "apns-device-token") }
    static var pushEnvironment: String? {
        UserDefaults.standard.string(forKey: "lifelog.apns_environment")
    }
    static var pushBundleID: String? {
        UserDefaults.standard.string(forKey: "lifelog.apns_bundle_id")
    }

    /// Register this install as a notification device (idempotent) and
    /// store the issued device key. Called before schedule/ack traffic;
    /// failure leaves acks at the weaker registered-id tier, never blocks
    /// scheduling alerts locally.
    func ensureNotificationDeviceRegistered() async {
        // Always register (idempotent): primary election and this
        // install's alert eligibility can change server-side, and the
        // response is how a suppressed secondary learns where alerts go.
        do {
            var request = try authenticatedRequest(
                path: "/api/v1/notifications/clients/register", method: "POST")
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue(nil, forHTTPHeaderField: "X-API-Key")
            struct Body: Encodable {
                let clientID: String
                let clientKind: String
                let name: String
                let pushToken: String?
                let pushEnvironment: String?
                let pushBundleID: String?
                enum CodingKeys: String, CodingKey {
                    case name
                    case clientID = "client_id"
                    case clientKind = "client_kind"
                    case pushToken = "push_token"
                    case pushEnvironment = "push_environment"
                    case pushBundleID = "push_bundle_id"
                }
            }
            request.httpBody = try encoder.encode(Body(
                clientID: Self.notificationClientID, clientKind: "phone",
                name: "iPhone", pushToken: Self.pushToken,
                pushEnvironment: Self.pushEnvironment,
                pushBundleID: Self.pushBundleID))
            let result = try decoder.decode(
                NotificationClientRegistration.self, from: try await perform(request))
            if let apiKey = result.apiKey {
                try? KeychainStore.set(
                    apiKey, for: "notification-device-key-\(Self.notificationClientID)")
            }
            // Legacy unscoped key: drop it so it can never leak across
            // accounts; only the scoped key below is read.
            UserDefaults.standard.removeObject(
                forKey: "lifelog.alerts_suppressed_primary_name")
            if result.alertsEnabled == false {
                UserDefaults.standard.set(
                    result.primaryAlertDevice?.name ?? "your primary phone",
                    forKey: Self.alertsSuppressedKey(scope: alertScope))
            } else {
                UserDefaults.standard.removeObject(
                    forKey: Self.alertsSuppressedKey(scope: alertScope))
            }
        } catch {
            // Offline or older server: reconcile proceeds; the server
            // records provenance honestly either way.
        }
    }

    /// Notification endpoints present the notification device key (or
    /// none) — never the collector device key, which would bind acks to
    /// the wrong registered device.
    private func notificationRequest(path: String, method: String) throws -> URLRequest {
        var request = try authenticatedRequest(path: path, method: method)
        request.setValue(Self.notificationDeviceKey, forHTTPHeaderField: "X-API-Key")
        return request
    }

    /// One schedule fetch. `truncated` means the retained set is NOT
    /// complete (server X-Truncated, or the paging cap was hit with a
    /// full last page): callers must not prune local alerts against it.
    struct DeviceSchedule: Sendable {
        let notifications: [LifeLogNotification]
        let truncated: Bool
    }

    func deviceSchedule() async throws -> DeviceSchedule {
        await ensureNotificationDeviceRegistered()
        // The schedule is paged (48/page, unacked future first); walk every
        // page so a backlog can never hide later alerts, and so the
        // retained set used to prune stale local requests is complete.
        // Past-due alerts another phone acked but never fired are
        // re-offered to this install (per-client ack tracking server-side).
        let pageSize = 48
        var all: [LifeLogNotification] = []
        var offset = 0
        var truncated = false
        while offset < pageSize * 100 {
            let request = try notificationRequest(
                path: "/api/v1/notifications/schedule?client_id=\(Self.notificationClientID)"
                    + "&client_kind=phone&limit=\(pageSize)&offset=\(offset)",
                method: "GET")
            let (data, headers) = try await performWithHeaders(request)
            let page: [LifeLogNotification] = try decoder.decode(
                [LifeLogNotification].self, from: data)
            all += page
            if headers["x-truncated"]?.lowercased() == "true" {
                // More pages exist beyond this one; keep paging, but if
                // we stop for any reason the set stays marked incomplete.
                truncated = true
            }
            if page.count < pageSize {
                truncated = false
                break
            }
            offset += page.count
            if offset >= pageSize * 100 {
                // Cap hit on a full page: there may be more we never saw.
                truncated = true
            }
        }
        return DeviceSchedule(notifications: all, truncated: truncated)
    }

    func pendingNotifications() async throws -> [LifeLogNotification] {
        let request = try authenticatedRequest(path: "/api/v1/notifications", method: "GET")
        return try decoder.decode([LifeLogNotification].self, from: try await perform(request))
    }

    /// Sent only after the alert is actually scheduled with iOS: this ack is
    /// what lets the server distinguish "on the phone" from "merely scheduled
    /// server-side". (The legacy /delivered name meant the same thing.)
    func acknowledgeNotification(_ id: UUID) async throws {
        var request = try notificationRequest(
            path: "/api/v1/notifications/\(id)/synced",
            method: "POST"
        )
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(["client_id": Self.notificationClientID, "client_kind": "phone"])
        _ = try await perform(request)
    }

    /// Report that a local alert actually fired, closing its delivery ledger.
    func reportNotificationFired(_ id: UUID) async throws {
        var request = try notificationRequest(
            path: "/api/v1/notifications/\(id)/fired",
            method: "POST"
        )
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(["client_id": Self.notificationClientID, "client_kind": "phone"])
        _ = try await perform(request)
    }

    /// Snooze a fired alert: the server creates a new reminder row that
    /// fires again after `minutes`; the next reconcile schedules it
    /// locally and acks it like any other alert.
    func snoozeNotification(_ id: UUID, minutes: Int, idempotencyKey: String) async throws {
        struct Body: Encodable {
            let minutes: Int
            let clientID: String
            let clientKind: String
            let idempotencyKey: String

            enum CodingKeys: String, CodingKey {
                case minutes
                case clientID = "client_id"
                case clientKind = "client_kind"
                case idempotencyKey = "idempotency_key"
            }
        }
        var request = try notificationRequest(
            path: "/api/v1/notifications/\(id)/snooze", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Body(
            minutes: minutes, clientID: Self.notificationClientID,
            clientKind: "phone", idempotencyKey: idempotencyKey))
        _ = try await perform(request)
    }

    func dismissNotification(_ id: UUID) async throws {
        let request = try notificationRequest(
            path: "/api/v1/notifications/\(id)/dismiss", method: "POST")
        _ = try await perform(request)
    }

    private var encoder: JSONEncoder {
        let value = JSONEncoder()
        value.dateEncodingStrategy = .iso8601
        return value
    }

    private var decoder: JSONDecoder { LifeLogDates.decoder }

    private func request(path: String, method: String) throws -> URLRequest {
        let url = try LifeLogEndpoints.url(base: configuration.serverURL, path: path)
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 60
        if !configuration.deviceAPIKey.isEmpty {
            request.setValue(configuration.deviceAPIKey, forHTTPHeaderField: "X-API-Key")
        }
        if !configuration.bearerToken.isEmpty {
            request.setValue("Bearer \(configuration.bearerToken)", forHTTPHeaderField: "Authorization")
        }
        return request
    }

    private func authenticatedRequest(path: String, method: String) throws -> URLRequest {
        guard !configuration.bearerToken.isEmpty else {
            throw APIError.message("Sign in to your LifeLog account to continue.")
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
        try await performWithHeaders(request).data
    }

    private func performWithHeaders(
        _ request: URLRequest
    ) async throws -> (data: Data, headers: [String: String]) {
        let (data, response) = try await session.data(for: request)
        if let http = response as? HTTPURLResponse, http.statusCode == 410 {
            throw APIError.erasedCapture
        }
        guard let http = response as? HTTPURLResponse else { throw APIError.message("LifeLog did not return a response.") }
        if http.statusCode == 401 { throw APIError.unauthenticated }
        guard (200..<300).contains(http.statusCode) else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            // Status preserved: the pending-action replay must tell a
            // terminal refusal (409/404/422) from a transient failure.
            throw APIError.httpStatus(
                http.statusCode,
                detail ?? "LifeLog couldn't complete this request (\(http.statusCode)). Try again.")
        }
        var headers: [String: String] = [:]
        for (key, value) in http.allHeaderFields {
            headers[String(describing: key).lowercased()] = String(describing: value)
        }
        return (data, headers)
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
    case unauthenticated
    case integrityMismatch
    case erasedCapture
    case message(String)
    case httpStatus(Int, String)

    var errorDescription: String? {
        switch self {
        case .unauthenticated: "Your session has expired. Sign in again; your captures remain saved on this iPhone."
        case .invalidServerURL: "The LifeLog server URL is invalid."
        case .integrityMismatch: "The server copy did not match the encrypted local original. Upload stopped safely."
        case .erasedCapture: "This capture was deleted on the server."
        case .message(let value): value
        case .httpStatus(_, let value): value
        }
    }
}

struct UploadState: Sendable {
    let receivedBytes: Int64
    let status: String
    let contentHash: String?
}

/// Construct paths and query items separately; '?' must never become part of a path.
enum LifeLogEndpoints {
    static func url(base: String, path: String, query: [URLQueryItem] = []) throws -> URL {
        guard var components = URLComponents(string: base.trimmingCharacters(in: .whitespacesAndNewlines)),
              ["http", "https"].contains(components.scheme?.lowercased() ?? ""),
              components.host?.isEmpty == false, components.user == nil, components.password == nil,
              let relative = URLComponents(string: path), relative.host == nil else { throw APIError.invalidServerURL }
        components.path = components.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            .split(separator: "/").map(String.init).reduce("") { $0 + "/" + $1 }
            + "/" + relative.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        components.queryItems = (relative.queryItems ?? []) + query
        if components.queryItems?.isEmpty == true { components.queryItems = nil }
        components.fragment = nil
        guard let result = components.url else { throw APIError.invalidServerURL }
        return result
    }
}

extension LifeLogAPI {
    func read<T: Decodable>(_ path: String, query: [URLQueryItem] = [], account: Bool = true) async throws -> T {
        let url = try LifeLogEndpoints.url(base: configuration.serverURL, path: path, query: query)
        var value = try account ? authenticatedRequest(path: path, method: "GET") : request(path: path, method: "GET")
        value.url = url
        return try decoder.decode(T.self, from: try await perform(value))
    }

    func signIn(username: String, password: String) async throws -> AccountTokens {
        var value = try request(path: "/api/v1/token", method: "POST")
        value.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        var form = URLComponents()
        form.queryItems = [URLQueryItem(name: "username", value: username), URLQueryItem(name: "password", value: password)]
        // '+' in form encoding means a space, including inside passwords.
        value.httpBody = form.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B").data(using: .utf8)
        return try decoder.decode(AccountTokens.self, from: try await perform(value))
    }

    func renewSession() async throws -> AccountTokens {
        struct Body: Encodable { let refresh_token: String }
        return try decoder.decode(AccountTokens.self, from: try await perform(
            request(path: "/api/v1/token/refresh", method: "POST", body: Body(refresh_token: configuration.refreshToken))))
    }

    /// Spoken Ask: transcript in, cited speakable line (or abstention) out.
    func voiceAsk(_ question: String, areaID: UUID? = nil) async throws -> VoiceAskReply {
        struct Body: Encodable {
            let question: String
            let lifeAreaID: UUID?
            enum CodingKeys: String, CodingKey {
                case question
                case lifeAreaID = "life_area_id"
            }
        }
        var value = try authenticatedRequest(path: "/api/v1/voice/ask", method: "POST")
        value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        value.httpBody = try encoder.encode(Body(question: question, lifeAreaID: areaID))
        return try decoder.decode(VoiceAskReply.self, from: try await perform(value))
    }

    func account() async throws -> LifeLogAccount { try await read("/api/v1/me") }
    func savedCaptures() async throws -> [SavedCapture] {
        try await read("/api/v1/captures", query: [.init(name: "limit", value: "100")], account: false)
    }
    func savedCapture(_ id: UUID) async throws -> SavedCaptureDetail {
        var detail: SavedCaptureDetail = try await read("/api/v1/captures/\(id)", account: false)
        detail.capture.processing = detail.processing
        return detail
    }
    func questionMatches(capture: UUID? = nil, kept: Bool = false) async throws -> QuestionMatches {
        var query = capture.map { [URLQueryItem(name: "capture_id", value: $0.uuidString)] } ?? []
        if kept { query.append(URLQueryItem(name: "kept", value: "true")) }
        return try await read("/api/v1/experience/question-links", query: query)
    }

    func decideMatch(_ match: QuestionMatch, choice: MatchChoice) async throws {
        struct Body: Encodable {
            let kind: String
            let source_id: UUID
            let token: String
            let choice: MatchChoice
        }
        var value = try authenticatedRequest(path: "/api/v1/experience/question-links/\(match.questionID)", method: "POST")
        value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        value.httpBody = try encoder.encode(Body(kind: match.kind, source_id: match.sourceID, token: match.token, choice: choice))
        _ = try await perform(value)
    }

    func recentSubjects() async throws -> [SubjectUpdate] {
        let page: RecentSubjects = try await read("/api/v1/experience/threads", query: [.init(name: "highlights", value: "true")])
        return page.items
    }
    func keepMemory(_ id: UUID) async throws {
        _ = try await perform(authenticatedRequest(path: "/api/v1/commitments/\(id)/keep-memory", method: "POST"))
    }
    func workOverview() async throws -> WorkOverview { try await read("/api/v1/workload") }
    func lifeAreas() async throws -> [LifeAreaLens] { try await read("/api/v1/life-areas") }
    func dayUsage(_ day: Date) async throws -> ProcessingDay {
        try await read("/api/v1/intelligence/day", query: [.init(name: "day", value: LifeLogDates.localDay(day)),
                                                      .init(name: "timezone", value: TimeZone.current.identifier)])
    }
    func recordedDay(_ day: Date, cursor: String? = nil, area: UUID? = nil) async throws -> RecordedPage {
        let start = Calendar.current.startOfDay(for: day)
        let end = Calendar.current.date(byAdding: .day, value: 1, to: start)!
        let formatter = ISO8601DateFormatter()
        var query = [URLQueryItem(name: "start_at", value: formatter.string(from: start)),
                     URLQueryItem(name: "end_at", value: formatter.string(from: end)), .init(name: "limit", value: "100")]
        if let cursor { query.append(.init(name: "cursor", value: cursor)) }
        if let area { query.append(.init(name: "area_id", value: area.uuidString)) }
        return try await read("/api/v1/history", query: query)
    }
    func interpretedDay(_ day: Date, area: UUID? = nil, offset: Int = 0) async throws -> [InterpretedMoment] {
        var query = [URLQueryItem(name: "logical_date", value: LifeLogDates.localDay(day)),
                     .init(name: "limit", value: "50"), .init(name: "offset", value: String(offset))]
        if let area { query.append(.init(name: "area_id", value: area.uuidString)) }
        return try await read("/api/v1/timeline", query: query)
    }
    func recall(_ query: String, area: UUID? = nil) async throws -> RecallResult {
        var items = [URLQueryItem(name: "q", value: query), .init(name: "limit", value: "30"),
                     .init(name: "include_graph", value: "false")]
        if let area { items.append(.init(name: "life_area_id", value: area.uuidString)) }
        return try await read("/api/v1/search", query: items)
    }
    func conversations() async throws -> [SavedConversation] { try await read("/api/v1/assistant/conversations") }
    func conversation(_ id: UUID) async throws -> [ConversationMessage] {
        try await read("/api/v1/assistant/conversations/\(id)")
    }
    func ask(_ message: String, conversation: UUID?, area: UUID?, requestID: String, memoryMode: String, anchorID: UUID? = nil) async throws -> AssistantReply {
        struct Body: Encodable {
            let message: String
            let conversation_id: UUID?
            let life_area_id: UUID?
            let request_id: String
            let memory_mode: String
            let anchor_id: UUID?
            let timezone: String
        }
        var value = try authenticatedRequest(path: "/api/v1/ai/chat", method: "POST")
        value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        value.timeoutInterval = 120
        value.httpBody = try encoder.encode(Body(message: message, conversation_id: conversation, life_area_id: area,
                                               request_id: requestID, memory_mode: memoryMode, anchor_id: anchorID, timezone: TimeZone.current.identifier))
        return try decoder.decode(AssistantReply.self, from: try await perform(value))
    }
    func filePassages(_ id: UUID) async throws -> [ExtractedPassage] { try await read("/api/v1/files/\(id)/content") }
    func fileDownload(_ id: UUID, filename: String) async throws -> URL {
        let value = try authenticatedRequest(path: "/api/v1/files/\(id)/download", method: "GET")
        let (temporary, response) = try await session.download(for: value)
        guard let http = response as? HTTPURLResponse else { throw APIError.message("Original file is unavailable.") }
        if http.statusCode == 401 { throw APIError.unauthenticated }
        guard (200..<300).contains(http.statusCode) else { throw APIError.message("The original couldn't be downloaded. Try again.") }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let name = URL(fileURLWithPath: filename).lastPathComponent
        let url = folder.appendingPathComponent(["", ".", ".."].contains(name) ? "original" : name)
        do {
            try FileManager.default.moveItem(at: temporary, to: url)
            try FileManager.default.setAttributes([.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication], ofItemAtPath: url.path)
            return url
        } catch { try? FileManager.default.removeItem(at: folder); throw error }
    }
    func recordOutcome(_ id: UUID, state: String) async throws {
        struct Body: Encodable { let state: String }
        var value = try authenticatedRequest(path: "/api/v1/commitments/\(id)/outcome", method: "POST")
        value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        value.httpBody = try encoder.encode(Body(state: state))
        _ = try await perform(value)
    }
}


extension LifeLogAPI {
    func createLifeArea(_ name: String) async throws {
        struct Body: Encodable { let name: String }
        var value = try authenticatedRequest(path: "/api/v1/life-areas", method: "POST")
        value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        value.httpBody = try encoder.encode(Body(name: name))
        _ = try await perform(value)
    }
    func validateDeviceKey() async throws {
        let _: WireValue = try await read("/api/v1/client/identity")
    }
}

extension LifeLogAPI {
    // MARK: Front door (lane P): school activation, life map, pairing.

    /// AU activation state. `nil` means the server predates AU (404) or
    /// school is composed off — either way the phone shows no gate and
    /// infers "active" from any legacy school data it already has.
    func schoolActivation() async throws -> SchoolActivation? {
        do {
            let request = try authenticatedRequest(
                path: "/api/v1/school/activation", method: "GET")
            return try decoder.decode(
                SchoolActivation.self, from: try await perform(request))
        } catch APIError.httpStatus(404, _) {
            return nil
        }
    }

    func decideSchoolActivation(ratify: Bool) async throws -> SchoolActivation {
        let request = try authenticatedRequest(
            path: "/api/v1/school/activation/\(ratify ? "ratify" : "reject")",
            method: "POST")
        return try decoder.decode(
            SchoolActivation.self, from: try await perform(request))
    }

    func lifeMap() async throws -> LifeMap {
        try await read("/api/v1/lifemap")
    }

    func decideStructure(_ id: UUID, answer: ProposalAnswer) async throws {
        struct Body: Encodable {
            let decision: String
            let value: [String: String] = [:]
        }
        var request = try authenticatedRequest(
            path: "/api/v1/inference/structures/\(id)/decision", method: "POST")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(Body(decision: answer.rawValue))
        _ = try await perform(request)
    }

    /// Pairing claim/redeem are unauthenticated by necessity: this phone
    /// has no credential yet. Requests go only to the invite's pinned
    /// origin and carry no existing token or device key.
    private func pairingAPI(for invite: PairingInvite) -> LifeLogAPI {
        var configuration = self.configuration
        configuration.serverURL = invite.origin
        configuration.bearerToken = ""
        configuration.refreshToken = ""
        configuration.deviceAPIKey = ""
        return LifeLogAPI(configuration: configuration, session: session)
    }

    func claimPairing(_ invite: PairingInvite, deviceName: String) async throws -> PairingClaim {
        struct Body: Encodable {
            let code: String
            let deviceName: String
            enum CodingKeys: String, CodingKey {
                case code
                case deviceName = "device_name"
            }
        }
        let api = pairingAPI(for: invite)
        let request = try api.request(
            path: "/api/v1/pairing/sessions/\(invite.sessionID)/claim",
            method: "POST",
            body: Body(code: invite.code, deviceName: deviceName))
        return try decoder.decode(PairingClaim.self, from: try await api.perform(request))
    }

    /// Redeem answers 409 until the signed-in surface approves the SAS;
    /// callers poll gently (the endpoint is rate-limited) until success
    /// or a terminal error.
    func redeemPairing(_ invite: PairingInvite, claimToken: String) async throws -> PairingRedeemed {
        struct Body: Encodable {
            let claimToken: String
            enum CodingKeys: String, CodingKey { case claimToken = "claim_token" }
        }
        let api = pairingAPI(for: invite)
        let request = try api.request(
            path: "/api/v1/pairing/sessions/\(invite.sessionID)/redeem",
            method: "POST",
            body: Body(claimToken: claimToken))
        return try decoder.decode(PairingRedeemed.self, from: try await api.perform(request))
    }
}
