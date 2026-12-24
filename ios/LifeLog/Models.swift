import Foundation

enum SignalKind: String, Codable, CaseIterable, Sendable {
    case location
    case visit
    case motion
    case steps
    case health
    case calendar
    case reminder
    case connectivity
    case battery
    case power
    case audio
    case note
    case photo
    // Decode historical records only; automatic photo-library collection was removed.
    case photoLibrary = "photo_library"
    case contact
    case bluetooth
    case file
}

enum QueueState: String, Codable, Sendable {
    case locallyCommitted
    case redacted
    case queued
    case uploading
    case serverVerified
    case processing
    case ready
    case retrying
    case excluded
    case failed
}

struct ExportedCapture: Identifiable {
    let id = UUID()
    let url: URL
    var title: String = "Your capture, together"
    var subtitle: String = "Original files and the evidence LifeLog has preserved."
}

struct BufferedSignal: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let kind: SignalKind
    let occurredAt: Date
    var endedAt: Date?
    var payload: [String: String]
    var state: QueueState
    var attempts: Int
    var nextAttemptAt: Date?
    var lastError: String?
    var redactionAudit: [String]

    init(
        id: UUID = UUID(),
        kind: SignalKind,
        occurredAt: Date = .now,
        endedAt: Date? = nil,
        payload: [String: String],
        state: QueueState = .locallyCommitted,
        attempts: Int = 0,
        nextAttemptAt: Date? = nil,
        lastError: String? = nil,
        redactionAudit: [String] = []
    ) {
        self.id = id
        self.kind = kind
        self.occurredAt = occurredAt
        self.endedAt = endedAt
        self.payload = payload
        self.state = state
        self.attempts = attempts
        self.nextAttemptAt = nextAttemptAt
        self.lastError = lastError
        self.redactionAudit = redactionAudit
    }
}

struct SignalObservation: Sendable {
    let kind: SignalKind
    let occurredAt: Date
    let endedAt: Date?
    let payload: [String: String]
    let origin: String?

    init(
        kind: SignalKind,
        occurredAt: Date = .now,
        endedAt: Date? = nil,
        payload: [String: String],
        origin: String? = nil
    ) {
        self.kind = kind
        self.occurredAt = occurredAt
        self.endedAt = endedAt
        self.payload = payload
        self.origin = origin
    }
}

struct BufferedArtifact: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let captureID: UUID
    let kind: SignalKind
    let createdAt: Date
    var captureTimezone: String? = nil
    let localFilename: String
    let originalFilename: String
    let mimeType: String
    let byteCount: Int64
    let sha256: String
    var intent: String?
    var context: [String: String]
    var state: QueueState
    var serverCaptureID: UUID?
    var serverUploadID: UUID?
    var uploadedBytes: Int64
    var attempts: Int
    var nextAttemptAt: Date?
    var lastError: String?
    var redactionAudit: [String]
}

struct ActiveClassCapture: Codable, Sendable, Equatable {
    let bundleID: UUID
    let courseSectionID: UUID
    let classMeetingID: UUID?
    let courseName: String
    let startedAt: Date

    var elapsed: TimeInterval { Date().timeIntervalSince(startedAt) }
}

struct SchoolCourse: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let displayName: String
    let code: String?
    let room: String?
    let color: String?

    enum CodingKeys: String, CodingKey {
        case id, code, room, color
        case displayName = "display_name"
    }
}

struct SchoolTerm: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let name: String
    let timezone: String
    let startsOn: String
    let endsOn: String

    enum CodingKeys: String, CodingKey {
        case id, name, timezone
        case startsOn = "starts_on"
        case endsOn = "ends_on"
    }
}

struct SchoolCommitment: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let title: String
    let description: String?
    let status: String
    let dueAt: Date?

    enum CodingKeys: String, CodingKey {
        case id, title, description, status
        case dueAt = "due_at"
    }
}

struct SchoolWork: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let kind: String
    let estimateMinMinutes: Int?
    let estimateMaxMinutes: Int?

    enum CodingKeys: String, CodingKey {
        case id, kind
        case estimateMinMinutes = "estimate_min_minutes"
        case estimateMaxMinutes = "estimate_max_minutes"
    }
}

struct SchoolWorkItem: Codable, Sendable, Hashable, Identifiable {
    let academicWork: SchoolWork
    let commitment: SchoolCommitment
    let course: SchoolCourse
    let isOverdue: Bool

    var id: UUID { academicWork.id }

    enum CodingKeys: String, CodingKey {
        case commitment, course
        case academicWork = "academic_work"
        case isOverdue = "is_overdue"
    }
}

struct SchoolClassMeeting: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let courseSectionID: UUID
    let scheduledStartAt: Date
    let scheduledEndAt: Date?
    let status: String

    enum CodingKeys: String, CodingKey {
        case id, status
        case courseSectionID = "course_section_id"
        case scheduledStartAt = "scheduled_start_at"
        case scheduledEndAt = "scheduled_end_at"
    }
}

struct SchoolToday: Codable, Sendable {
    let generatedAt: Date
    let nextMeeting: SchoolClassMeeting?
    let upcomingMeetings: [SchoolClassMeeting]
    let openWork: [SchoolWorkItem]
    let overdueCount: Int

    enum CodingKeys: String, CodingKey {
        case generatedAt = "generated_at"
        case nextMeeting = "next_meeting"
        case upcomingMeetings = "upcoming_meetings"
        case openWork = "open_work"
        case overdueCount = "overdue_count"
    }
}

struct SchoolEvidenceSpan: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let text: String
    let pageNumber: Int?
    let startSeconds: Double?
    let endSeconds: Double?
    let speakerLabel: String?

    enum CodingKeys: String, CodingKey {
        case id, text
        case pageNumber = "page_number"
        case startSeconds = "start_seconds"
        case endSeconds = "end_seconds"
        case speakerLabel = "speaker_label"
    }
}

struct SchoolProgressEntry: Identifiable, Codable, Sendable {
    let id: UUID
    let amount: Double
    let unit: String
    let note: String?
    let origin: String?
    let confirmationState: String

    enum CodingKeys: String, CodingKey {
        case id, amount, unit, note, origin
        case confirmationState = "confirmation_state"
    }
}

struct SchoolBreakdownItem: Identifiable, Codable, Sendable {
    let id: UUID
    let title: String
    let estimatedMinutes: Int
    let status: String

    enum CodingKeys: String, CodingKey {
        case id, title, status
        case estimatedMinutes = "estimated_minutes"
    }
}

struct SchoolPlanBlock: Identifiable, Codable, Sendable {
    let id: UUID
    let startAt: Date
    let endAt: Date
    let status: String
    let rationale: String?

    enum CodingKeys: String, CodingKey {
        case id, status, rationale
        case startAt = "start_at"
        case endAt = "end_at"
    }
}

struct SchoolSubmissionState: Identifiable, Codable, Sendable {
    let id: UUID
    let state: String
    let observedAt: Date

    enum CodingKeys: String, CodingKey {
        case id, state
        case observedAt = "observed_at"
    }
}

struct SchoolWorkDetail: Codable, Sendable {
    let academicWork: SchoolWork
    let commitment: SchoolCommitment
    let course: SchoolCourse
    let submissionHistory: [SchoolSubmissionState]
    let progress: [SchoolProgressEntry]
    let breakdown: [SchoolBreakdownItem]
    let planBlocks: [SchoolPlanBlock]
    let evidenceSpan: SchoolEvidenceSpan?

    enum CodingKeys: String, CodingKey {
        case commitment, course, progress, breakdown
        case academicWork = "academic_work"
        case submissionHistory = "submission_history"
        case planBlocks = "plan_blocks"
        case evidenceSpan = "evidence_span"
    }
}

struct SchoolCaptureStatus: Codable, Sendable {
    let id: UUID
    let status: String
}

struct SchoolAttachmentStatus: Identifiable, Codable, Sendable {
    let id: UUID
    let filename: String
    let mimeType: String
    let processingStatus: String
    let processingError: String?

    enum CodingKeys: String, CodingKey {
        case id, filename
        case mimeType = "mime_type"
        case processingStatus = "processing_status"
        case processingError = "processing_error"
    }
}

struct SchoolEvidenceChunk: Identifiable, Codable, Sendable {
    let id: UUID
    let content: String
    let contentType: String

    enum CodingKeys: String, CodingKey {
        case id, content
        case contentType = "content_type"
    }
}

struct SchoolClassChunk: Codable, Sendable, Identifiable {
    let chunk: SchoolEvidenceChunk
    let evidenceSpan: SchoolEvidenceSpan?
    var id: UUID { chunk.id }

    enum CodingKeys: String, CodingKey {
        case chunk
        case evidenceSpan = "evidence_span"
    }
}

struct SchoolClassArtifactLink: Codable, Sendable {
    let role: String
    let offsetMilliseconds: Int?

    enum CodingKeys: String, CodingKey {
        case role
        case offsetMilliseconds = "offset_ms"
    }
}

struct SchoolClassArtifact: Codable, Sendable, Identifiable {
    let link: SchoolClassArtifactLink
    let attachment: SchoolAttachmentStatus
    let chunks: [SchoolClassChunk]
    var id: UUID { attachment.id }
}

struct SchoolReadinessCapability: Identifiable, Codable, Sendable {
    let key: String
    let label: String
    let status: String
    let detail: String
    var id: String { key }
}

struct SchoolReadiness: Codable, Sendable {
    let status: String
    let capabilities: [SchoolReadinessCapability]
}

struct SchoolLearningObjective: Identifiable, Codable, Sendable {
    let id: UUID
    let description: String
}

struct SchoolClassSummary: Identifiable, Codable, Sendable {
    let id: UUID
    let summaryText: String

    enum CodingKeys: String, CodingKey {
        case id
        case summaryText = "summary_text"
    }
}

struct SchoolClassDetail: Codable, Sendable {
    let meeting: SchoolClassMeeting
    let course: SchoolCourse?
    let capture: SchoolCaptureStatus?
    let artifacts: [SchoolClassArtifact]
    let summary: SchoolClassSummary?
    let learningObjectives: [SchoolLearningObjective]

    enum CodingKeys: String, CodingKey {
        case meeting, course, capture, artifacts, summary
        case learningObjectives = "learning_objectives"
    }
}

struct SchoolFocusSession: Identifiable, Codable, Sendable {
    let id: UUID
    let commitmentID: UUID
    let startedAt: Date
    let plannedMinutes: Int?
    let status: String

    enum CodingKeys: String, CodingKey {
        case id, status
        case commitmentID = "commitment_id"
        case startedAt = "started_at"
        case plannedMinutes = "planned_minutes"
    }
}

struct LifeLogNotification: Identifiable, Codable, Sendable {
    let id: UUID
    let kind: String
    let title: String
    let body: String?
    let scheduledFor: Date
    let status: String
    let deepLink: String?

    enum CodingKeys: String, CodingKey {
        case id, kind, title, body, status
        case scheduledFor = "scheduled_for"
        case deepLink = "deep_link"
    }
}

struct SchoolReviewItem: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    let kind: String
    let title: String
    let summary: String?
    let consequential: Bool
    let priority: String
    let status: String
    let choices: [SchoolReviewChoice]
    let captureId: UUID?
    let payload: ReviewEvidence?

    enum CodingKeys: String, CodingKey {
        case id, kind, title, summary, consequential, priority, status, choices, payload
        case captureId = "capture_id"
    }

    var sourceCaptureID: UUID? {
        captureId ?? payload?.capture_id.flatMap(UUID.init(uuidString:))
    }

    var decisionContext: String? {
        guard let payload else { return nil }
        if let earlier = payload.prior_quote, let later = payload.current_quote {
            return "Earlier\n“\(earlier)”\n\nLater\n“\(later)”"
        }
        if kind == "proposed_action", let action = payload.action {
            var parts: [String] = []
            if let proposer = payload.proposed_by, !proposer.isEmpty {
                parts.append("Suggested by \(proposer)")
            }
            if let taskTitle = action.title ?? action.commitment_title {
                parts.append(taskTitle)
            }
            if let due = action.due_date ?? action.new_due_date {
                parts.append("Due · \(due)")
            } else if let dueAt = (action.due_at ?? action.new_due_at).flatMap(LifeLogDates.parse) {
                parts.append("Due · \(dueAt.formatted(date: .abbreviated, time: .shortened))")
            }
            if let phrase = action.reminder_phrase {
                parts.append("Reminder · \(phrase)")
            } else if let days = action.reminder_lead_days {
                parts.append("Reminder · \(days == 1 ? "1 day" : "\(days) days") before")
            }
            if let content = action.content {
                parts.append("“\(content)”")
            }
            if !parts.isEmpty { return parts.joined(separator: "\n") }
        }
        guard kind == "commitment_update" || kind == "commitment_revision" || payload.existing_commitment_id != nil
        else { return nil }
        let before = payload.previous_due_at.flatMap(LifeLogDates.parse)?
            .formatted(date: .abbreviated, time: .shortened) ?? payload.previous_due_date ?? "No deadline"
        let after = (payload.changes?.due_at ?? payload.new_due_at ?? payload.due_at).flatMap(LifeLogDates.parse)?
            .formatted(date: .abbreviated, time: .shortened) ?? payload.due_date ?? "No deadline"
        var lines = ["Current · \(before)", payload.changes?.status == "cancelled" ? "Proposed cancellation" : "Proposed · \(after)"]
        if let changes = payload.changes {
            if let title = payload.previous_title, title != changes.title { lines.append("Previously · \(title)") }
            if changes.description != payload.previous_description {
                lines.append("Earlier instructions\n\(payload.previous_description ?? "None")")
                lines.append("New instructions\n\(changes.description ?? "None")")
            }
        }
        return lines.joined(separator: "\n")
    }
}

struct ReviewEvidence: Codable, Hashable, Sendable {
    struct Changes: Codable, Hashable, Sendable {
        let title, description, due_at, status: String?
    }
    struct ProposedAction: Codable, Hashable, Sendable {
        let type, title, commitment_title, due_at, due_date, new_due_at, new_due_date: String?
        let reminder_phrase, kind, content: String?
        let reminder_lead_days: Int?
    }
    let prior_quote, current_quote: String?
    let previous_due_at, previous_due_date, previous_title, previous_description: String?
    let existing_commitment_id, new_due_at, due_at, due_date, capture_id, proposed_by: String?
    let changes: Changes?
    let action: ProposedAction?
}

struct SchoolReviewChoice: Codable, Sendable, Hashable {
    let id: String
    let label: String
}

struct VaultSnapshot: Sendable {
    let signals: [BufferedSignal]
    let artifacts: [BufferedArtifact]
    let totalSignalCount: Int
    let totalArtifactCount: Int
    private let totalPendingCount: Int

    init(
        signals: [BufferedSignal],
        artifacts: [BufferedArtifact],
        totalSignalCount: Int? = nil,
        totalArtifactCount: Int? = nil,
        totalPendingCount: Int? = nil
    ) {
        self.signals = signals
        self.artifacts = artifacts
        self.totalSignalCount = totalSignalCount ?? signals.count
        self.totalArtifactCount = totalArtifactCount ?? artifacts.count
        self.totalPendingCount = totalPendingCount ?? (
            signals.filter { ![.serverVerified, .ready, .excluded].contains($0.state) }.count
                + artifacts.filter { ![.serverVerified, .ready, .excluded].contains($0.state) }.count
        )
    }

    var pendingCount: Int {
        totalPendingCount
    }
}

enum CapabilityState: String, Sendable {
    case collecting = "Collecting"
    case available = "Available"
    case permissionNeeded = "Needs permission"
    case limited = "Limited by iOS"
    case unavailable = "Unavailable"
    case disabled = "Off"
}

struct CapabilityStatus: Identifiable, Sendable {
    let id: String
    let name: String
    let detail: String
    let symbol: String
    var state: CapabilityState
}

struct ClientConfiguration: Codable, Sendable {
    var serverURL: String = ""
    var deviceAPIKey: String = ""
    var bearerToken: String = ""
    var refreshToken: String = ""
    var accountID: String = ""
    var accountName: String = ""
    var uploadOnCellular = true
    var preciseLocationMode = false
    var keepOriginalDays = 7
    var automaticCollectionEnabled = false
    var enabledCapabilities: Set<String> = []

    enum CodingKeys: String, CodingKey {
        case serverURL, deviceAPIKey, bearerToken, refreshToken, accountID, accountName, uploadOnCellular, preciseLocationMode
        case keepOriginalDays, automaticCollectionEnabled, enabledCapabilities
    }

    init() {}

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        serverURL = try values.decodeIfPresent(String.self, forKey: .serverURL) ?? ""
        deviceAPIKey = try values.decodeIfPresent(String.self, forKey: .deviceAPIKey) ?? ""
        bearerToken = try values.decodeIfPresent(String.self, forKey: .bearerToken) ?? ""
        refreshToken = try values.decodeIfPresent(String.self, forKey: .refreshToken) ?? ""
        accountID = try values.decodeIfPresent(String.self, forKey: .accountID) ?? ""
        accountName = try values.decodeIfPresent(String.self, forKey: .accountName) ?? ""
        uploadOnCellular = try values.decodeIfPresent(Bool.self, forKey: .uploadOnCellular) ?? true
        preciseLocationMode = try values.decodeIfPresent(Bool.self, forKey: .preciseLocationMode) ?? false
        keepOriginalDays = try values.decodeIfPresent(Int.self, forKey: .keepOriginalDays) ?? 7
        automaticCollectionEnabled = try values.decodeIfPresent(Bool.self, forKey: .automaticCollectionEnabled) ?? false
        enabledCapabilities = try values.decodeIfPresent(Set<String>.self, forKey: .enabledCapabilities) ?? []
        if enabledCapabilities.remove("photos") != nil, enabledCapabilities.isEmpty {
            automaticCollectionEnabled = false
        }
    }
}

struct PrivacyRules: Codable, Sendable {
    var redactSecrets = true
    var redactFinancialNumbers = true
    var redactEmailAddresses = false
    var excludedOrigins: Set<String> = []
    var customPatterns: [String] = []
    var privateGeofences: [PrivateGeofence] = []
}

struct PrivateGeofence: Identifiable, Codable, Sendable, Hashable {
    let id: UUID
    var name: String
    var latitude: Double
    var longitude: Double
    var radiusMeters: Double
}
