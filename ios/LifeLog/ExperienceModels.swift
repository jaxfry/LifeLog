import Foundation

/// Open-ended metadata stays at the wire boundary; screens use typed records.
indirect enum WireValue: Codable, Sendable, Equatable {
    case string(String), number(Double), bool(Bool), object([String: WireValue]), array([WireValue]), null
    init(from decoder: Decoder) throws {
        let value = try decoder.singleValueContainer()
        if value.decodeNil() { self = .null }
        else if let x = try? value.decode(Bool.self) { self = .bool(x) }
        else if let x = try? value.decode(Double.self) { self = .number(x) }
        else if let x = try? value.decode(String.self) { self = .string(x) }
        else if let x = try? value.decode([String: WireValue].self) { self = .object(x) }
        else { self = .array(try value.decode([WireValue].self)) }
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let x): try c.encode(x)
        case .number(let x): try c.encode(x)
        case .bool(let x): try c.encode(x)
        case .object(let x): try c.encode(x)
        case .array(let x): try c.encode(x)
        case .null: try c.encodeNil()
        }
    }
    var string: String? { if case .string(let x) = self { x } else { nil } }
    var bool: Bool? { if case .bool(let x) = self { x } else { nil } }
    var number: Double? { if case .number(let x) = self { x } else { nil } }
    var array: [WireValue] { if case .array(let x) = self { x } else { [] } }
    subscript(_ key: String) -> WireValue { if case .object(let x) = self { x[key] ?? .null } else { .null } }
}

enum LifeLogDates {
    static func parse(_ value: String) -> Date? {
        let hasZone = value.hasSuffix("Z") || value.range(of: #"[+-]\d{2}:\d{2}$"#, options: .regularExpression) != nil
        let normalized = value.count == 10 ? value + "T00:00:00Z" : value + (hasZone ? "" : "Z")
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.date(from: normalized) ?? ISO8601DateFormatter().date(from: normalized)
    }
    static var decoder: JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .custom { decoder in
            let container = try decoder.singleValueContainer()
            let text = try container.decode(String.self)
            guard let date = parse(text) else {
                throw DecodingError.dataCorruptedError(in: container, debugDescription: "Invalid LifeLog timestamp")
            }
            return date
        }
        return decoder
    }
    static func localDay(_ day: Date) -> String {
        let formatter = DateFormatter(); formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX"); formatter.dateFormat = "yyyy-MM-dd"
        return formatter.string(from: day)
    }
    static func dateOnly(_ value: String, timezone: String?) -> Date? {
        let formatter = DateFormatter(); formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX"); formatter.dateFormat = "yyyy-MM-dd"
        formatter.timeZone = timezone.flatMap(TimeZone.init(identifier:)) ?? .current
        return formatter.date(from: value)
    }
}

enum MemoryStage: String, Sendable {
    case local, uploading, uploaded, processing, interpreted, review, incomplete, failed, excluded
    var title: String {
        switch self {
        case .local: "Saved on iPhone"
        case .uploading: "Uploading"
        case .uploaded: "Uploaded"
        case .processing: "Processing"
        case .interpreted: "Insights available"
        case .review: "Needs your review"
        case .incomplete: "Some processing incomplete"
        case .failed: "Needs attention"
        case .excluded: "Excluded"
        }
    }
    var symbol: String {
        switch self {
        case .local: "iphone"
        case .uploading: "arrow.up.circle"
        case .uploaded: "checkmark.icloud"
        case .processing: "sparkles"
        case .interpreted: "sparkles"
        case .review: "questionmark.circle"
        case .incomplete, .failed: "exclamationmark.circle"
        case .excluded: "eye.slash"
        }
    }
    static func local(_ state: QueueState) -> MemoryStage {
        switch state {
        case .serverVerified, .ready: .uploaded
        case .uploading: .uploading
        case .processing: .processing
        case .failed, .retrying: .failed
        case .excluded: .excluded
        default: .local
        }
    }
}

struct SavedCapture: Decodable, Identifiable, Sendable {
    let id: UUID
    let kind: String
    let capturedAt: Date
    let createdAt: Date
    let status: String
    let textContent: String?
    let idempotencyKey: String?
    let classification: WireValue
    let privacy: WireValue
    var processing: WireValue?
    enum CodingKeys: String, CodingKey {
        case id, kind, status, classification, privacy, processing
        case capturedAt = "captured_at", createdAt = "created_at", textContent = "text_content"
        case idempotencyKey = "idempotency_key"
    }
    var title: String {
        let label = classification["label"].string
        if let textContent, !textContent.isEmpty { return String(textContent.prefix(90)) }
        return label ?? ["audio": "Audio recording", "photo": "Photo", "scan": "Document scan", "file": "File", "video": "Video"][kind] ?? "Saved memory"
    }
    var stage: MemoryStage {
        if privacy["excluded"].bool == true || privacy["process"].bool == false || status == "cancelled" { return .excluded }
        if status == "failed" { return .failed }
        if status == "awaiting_review" || processing?["actions"].string == "needs_review" { return .review }
        if status == "partially_ready" || ["incomplete", "completed_partially", "unavailable"].contains(processing?["understanding"].string ?? "") { return .incomplete }
        if processing?["understanding"].string == "completed" { return .interpreted }
        if processing?["understanding"].string == "failed" { return .failed }
        if status == "processing" || processing?["understanding"].string == "running" { return .processing }
        return .uploaded
    }
}

struct CaptureFile: Decodable, Identifiable, Sendable {
    let id: UUID
    let filename: String
    let mimeType: String
    let processingStatus: String
    let processingError: String?
    enum CodingKeys: String, CodingKey {
        case id, filename
        case mimeType = "mime_type", processingStatus = "processing_status", processingError = "processing_error"
    }
}
struct SavedCaptureDetail: Decodable, Sendable {
    var capture: SavedCapture
    let artifacts: [CaptureFile]
    let processing: WireValue
}
struct ExtractedPassage: Decodable, Identifiable, Sendable {
    let id: UUID
    let content: String
    let contentType: String
    enum CodingKeys: String, CodingKey { case id, content; case contentType = "content_type" }
}

extension WireValue {
    var originalCard: MemoryCard? {
        guard let kind = self["source_type"].string, ["capture", "evidence_span"].contains(kind),
              let id = self[kind == "capture" ? "source_id" : "capture_id"].string.flatMap(UUID.init(uuidString:)),
              let date = self["occurred_at"].string.flatMap(LifeLogDates.parse) else { return nil }
        return MemoryCard(id: "server:\(id)", title: self["title"].string ?? "Original", text: nil,
                          kind: kind == "capture" ? "note" : "file", date: date, stage: .uploaded,
                          serverID: id, artifact: nil)
    }
}

struct MemoryCard: Identifiable, Sendable {
    let id: String
    let title: String
    let text: String?
    let kind: String
    let date: Date
    let stage: MemoryStage
    let serverID: UUID?
    let artifact: BufferedArtifact?
    var symbol: String { ["audio": "waveform", "note": "text.alignleft", "photo": "photo", "scan": "doc.viewfinder", "video": "video"][kind] ?? "doc" }
    static func merged(captures: [SavedCapture], snapshot: VaultSnapshot) -> [MemoryCard] {
        let remoteIDs = Set(captures.map(\.id))
        let keys = Set(captures.compactMap(\.idempotencyKey))
        var cards = captures.map { MemoryCard(id: "server:\($0.id)", title: $0.title, text: $0.textContent, kind: $0.kind,
                                             date: $0.capturedAt, stage: $0.stage, serverID: $0.id, artifact: nil) }
        let groups = Dictionary(grouping: snapshot.artifacts, by: \.captureID)
        for (captureID, values) in groups {
            guard !remoteIDs.contains(captureID), !keys.contains(captureID.uuidString) else { continue }
            if values.contains(where: { $0.serverCaptureID.map(remoteIDs.contains) ?? false }) { continue }
            guard let item = values.min(by: { $0.createdAt < $1.createdAt }) else { continue }
            let state: MemoryStage = values.contains(where: { [.retrying, .failed].contains($0.state) }) ? .failed
                : values.contains(where: { $0.state == .uploading }) ? .uploading
                : values.allSatisfy({ [.serverVerified, .ready].contains($0.state) }) ? .uploaded
                : values.allSatisfy({ $0.state == .excluded }) ? .excluded : .local
            cards.append(MemoryCard(id: "local:\(captureID)", title: item.kind == .audio ? "Audio recording" : item.originalFilename,
                                    text: values.count > 1 ? "\(values.count) parts · original files preserved" : nil,
                                    kind: item.kind.rawValue, date: item.createdAt, stage: state,
                                    serverID: item.serverCaptureID, artifact: item))
        }
        for note in snapshot.signals where note.kind == .note && !keys.contains("ios-note:\(note.id.uuidString)") {
            cards.append(MemoryCard(id: "note:\(note.id)", title: String((note.payload["text"] ?? "Note").prefix(90)),
                                    text: note.payload["text"], kind: "note", date: note.occurredAt,
                                    stage: .local(note.state), serverID: nil, artifact: nil))
        }
        return cards.sorted { $0.date == $1.date ? $0.id < $1.id : $0.date > $1.date }
    }
}

struct LifeAreaLens: Decodable, Identifiable, Sendable {
    let id: UUID
    let slug: String
    let name: String
    let description: String?
    let isActive: Bool
    enum CodingKeys: String, CodingKey { case id, slug, name, description; case isActive = "is_active" }
}

struct QuestionMatches: Decodable, Sendable {
    let items: [QuestionMatch]
    let openQuestion: String?
    let previous: QuestionMatch?
    let moreQuestionsCount: Int?
    enum CodingKeys: String, CodingKey {
        case items, previous
        case openQuestion = "open_question"
        case moreQuestionsCount = "more_questions_count"
    }
}

enum MatchChoice: String, Encodable, Sendable { case keep, dismiss, undo }

struct QuestionMatch: Decodable, Identifiable, Sendable {
    let token: String
    var id: String { token }
    let questionID: UUID
    let question: String
    let askedAt: Date
    let kind: String
    let sourceID: UUID
    let captureID: UUID?
    let occurredAt: Date
    let quote: String
    let page: Int?
    let seconds: Double?
    let choice: String?
    enum CodingKeys: String, CodingKey {
        case token, question, kind, quote, page, seconds, choice
        case questionID = "question_id", askedAt = "asked_at", sourceID = "source_id"
        case captureID = "capture_id", occurredAt = "occurred_at"
    }
}

struct RecentSubjects: Decodable, Sendable {
    let items: [SubjectUpdate]
}

struct SubjectUpdate: Decodable, Sendable, Identifiable {
    struct Earlier: Decodable, Sendable {
        let statement: String
        let quote: String?
        let observedAt: Date
        enum CodingKeys: String, CodingKey {
            case statement, quote
            case observedAt = "observed_at"
        }
    }
    let id: UUID
    let title: String
    let context: String?
    let statement: String
    let quote: String?
    let observedAt: Date
    let status: String
    let previous: Earlier?
    enum CodingKeys: String, CodingKey {
        case title, context, statement, quote, status, previous
        case id = "claim_id", observedAt = "observed_at"
    }
}

struct CalendarTodayItem: Decodable, Identifiable, Sendable {
    let id: UUID
    let title: String
    let startAt: Date
    let endAt: Date?
    let allDay: Bool
    let location: String?
    enum CodingKeys: String, CodingKey {
        case id, title, location
        case startAt = "start_at", endAt = "end_at", allDay = "all_day"
    }
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(UUID.self, forKey: .id)
        title = try container.decode(String.self, forKey: .title)
        startAt = try container.decode(Date.self, forKey: .startAt)
        endAt = try container.decodeIfPresent(Date.self, forKey: .endAt)
        allDay = try container.decodeIfPresent(Bool.self, forKey: .allDay) ?? false
        location = try container.decodeIfPresent(String.self, forKey: .location)
    }
}

struct WorkOverview: Decodable, Sendable {
    let items: [LifeCommitment]
    let nextAction: WireValue?
    let truncated: Bool
    let calendarToday: [CalendarTodayItem]?
    let overdueCount: Int?
    let dueTodayCount: Int?
    let totalItems: Int?
    enum CodingKeys: String, CodingKey {
        case items, truncated
        case nextAction = "next_action"
        case calendarToday = "calendar_today"
        case overdueCount = "overdue_count"
        case dueTodayCount = "due_today_count"
        case totalItems = "total_items"
    }
}
struct LifeCommitment: Decodable, Identifiable, Sendable {
    let id: UUID
    let title: String
    let status: String
    let dueAt: Date?
    let dueDate: String?
    let deadlineTimezone: String?
    let reminderAt: Date?
    let reminderDefault: String?
    let reminderDisabled: Bool?
    let isOverdue: Bool
    let isDueToday: Bool?
    let blockers: [String]
    let canKeepAsMemory: Bool?
    let sourceCaptureIDs: [UUID]
    let fulfillmentAction: String?
    let fulfillmentPending: Bool
    enum CodingKeys: String, CodingKey {
        case id, title, status, blockers
        case dueAt = "due_at", dueDate = "due_date", deadlineTimezone = "deadline_timezone"
        case isOverdue = "is_overdue", isDueToday = "is_due_today"
        case reminderAt = "reminder_at", reminderDefault = "reminder_default", reminderDisabled = "reminder_disabled"
        case canKeepAsMemory = "can_keep_as_memory"
        case sourceCaptureIDs = "source_capture_ids", fulfillmentAction = "fulfillment_action", fulfillmentPending = "fulfillment_pending"
    }
    var dueToday: Bool {
        if let isDueToday { return isDueToday }
        if isOverdue { return false }
        let today = LifeLogDates.localDay(.now)
        if let dueDate { return String(dueDate.prefix(10)) == today }
        if let dueAt {
            let zone = deadlineTimezone.flatMap(TimeZone.init(identifier:)) ?? .current
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = zone
            return calendar.isDate(dueAt, inSameDayAs: .now)
        }
        return false
    }
    var deadline: String {
        if let dueAt { return dueAt.formatted(date: .abbreviated, time: .shortened) }
        if let dueDate, let day = LifeLogDates.dateOnly(dueDate, timezone: deadlineTimezone) {
            let formatter = DateFormatter()
            formatter.timeZone = deadlineTimezone.flatMap(TimeZone.init(identifier:)) ?? .current
            formatter.dateStyle = .medium; formatter.timeStyle = .none
            return formatter.string(from: day)
        }
        return "No confirmed deadline"
    }
}
struct RecordedPage: Decodable, Sendable {
    let items: [RecordedMoment]
    let nextCursor: String?
    enum CodingKeys: String, CodingKey { case items; case nextCursor = "next_cursor" }
}
struct RecordedMoment: Decodable, Identifiable, Sendable {
    let id: UUID
    let sourceType: String
    let eventType: String
    let occurredAt: Date
    let receivedAt: Date
    let recordKind: String
    let text: String?
    let data: WireValue
    enum CodingKeys: String, CodingKey {
        case id, text, data
        case sourceType = "source_type", eventType = "event_type", occurredAt = "occurred_at"
        case receivedAt = "received_at", recordKind = "record_kind"
    }
    var title: String { data["title"].string ?? data["app"].string ?? eventType.replacingOccurrences(of: "_", with: " ").capitalized }
}
struct InterpretedMoment: Decodable, Identifiable, Sendable {
    let id: UUID
    let activity: String
    let notes: String?
    let startTime: Date
    let endTime: Date?
    let confidence: Double?
    let tags: [String]?
    enum CodingKeys: String, CodingKey {
        case id, activity, notes, confidence, tags
        case startTime = "start_time", endTime = "end_time"
    }
}
struct RecallResult: Decodable, Sendable { let hits: [RecallHit] }
struct RecallHit: Decodable, Identifiable, Sendable {
    var id: String { "\(sourceType):\(sourceID)" }
    let sourceID: String
    let sourceType: String
    let title: String?
    let content: String
    let occurredAt: Date?
    let metadata: WireValue
    enum CodingKeys: String, CodingKey {
        case title, content, metadata
        case sourceID = "source_id", sourceType = "source_type", occurredAt = "occurred_at"
    }
}
struct ProcessingDay: Decodable, Sendable {
    struct Usage: Decodable, Sendable {
        let knownOrEstimatedCAD: Double
        let costComplete: Bool
        let requests: Int
        enum CodingKeys: String, CodingKey {
            case requests; case knownOrEstimatedCAD = "known_or_estimated_cad", costComplete = "cost_complete"
        }
    }
    let usage: Usage
    let coverage: [String: Int]
}
struct SavedConversation: Decodable, Identifiable, Sendable {
    let id: UUID
    let updatedAt: Date
    let memoryMode: String
    let areaID: UUID?
    enum CodingKeys: String, CodingKey {
        case id; case updatedAt = "updated_at", memoryMode = "memory_mode", areaID = "area_id"
    }
}
struct ConversationMessage: Decodable, Identifiable, Sendable {
    let id: UUID
    let role: String
    let content: String
    let status: String
    let result: WireValue
    let retractedAt: Date?
    enum CodingKeys: String, CodingKey {
        case id, role, content, status, result; case retractedAt = "retracted_at"
    }
}
struct PersonalContextEntry: Decodable, Identifiable, Sendable {
    let id: UUID
    let kind: String
    let key: String
    let content: String
    let areaID: UUID?
    let visibility: String
    enum CodingKeys: String, CodingKey {
        case id, kind, key, content, visibility
        case areaID = "area_id"
    }
    var displayTitle: String {
        key.replacingOccurrences(of: "_", with: " ")
            .replacingOccurrences(of: "-", with: " ")
            .capitalized
    }
}

struct StagedActionProposal: Decodable, Identifiable, Sendable {
    var id: UUID { reviewItemID }
    let reviewItemID: UUID
    let title: String
    let actionType: String?
    let status: String
    var action: WireValue? = nil
    enum CodingKeys: String, CodingKey {
        case title, status, action
        case reviewItemID = "review_item_id"
        case actionType = "action_type"
    }
    var kindLabel: String {
        switch actionType {
        case "set_reminder": "Reminder"
        case "create_commitment": "New task"
        case "reschedule_commitment": "Reschedule"
        case "save_user_context": "Save to About Me"
        case "cancel_commitment": "Cancel task"
        default: "Suggested action"
        }
    }
    var detailSummary: String? {
        guard let action else { return nil }
        var parts: [String] = []
        if let due = action["due_date"].string ?? action["new_due_date"].string {
            parts.append("Due \(due)")
        } else if let dueAt = (action["due_at"].string ?? action["new_due_at"].string).flatMap(LifeLogDates.parse) {
            parts.append("Due \(dueAt.formatted(date: .abbreviated, time: .shortened))")
        }
        if let phrase = action["reminder_phrase"].string {
            parts.append("Reminder: \(phrase)")
        } else if let days = action["reminder_lead_days"].number {
            let count = Int(days)
            parts.append("Reminder: \(count == 1 ? "1 day" : "\(count) days") before")
        }
        if let content = action["content"].string {
            parts.append("“\(content)”")
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}

struct AssistantReply: Decodable, Sendable {
    let response: String
    let citations: [WireValue]
    let proposedActions: [StagedActionProposal]?
    let conversationID: UUID?
    enum CodingKeys: String, CodingKey {
        case response, citations
        case proposedActions = "proposed_actions"
        case conversationID = "conversation_id"
    }
}
/// Spoken Ask reply (POST /api/v1/voice/ask): one speakable line quoting
/// saved evidence, or the canonical abstention spoken verbatim.
struct VoiceAskReply: Decodable, Sendable {
    struct Citation: Decodable, Sendable {
        let sourceType: String
        let title: String?
        let quote: String?
        enum CodingKeys: String, CodingKey {
            case title, quote
            case sourceType = "source_type"
        }
    }
    let spokenText: String
    let displayText: String
    let abstained: Bool
    let confidence: String
    let citations: [Citation]
    enum CodingKeys: String, CodingKey {
        case abstained, confidence, citations
        case spokenText = "spoken_text"
        case displayText = "display_text"
    }
}
struct AccountTokens: Decodable, Sendable {
    let accessToken: String
    let refreshToken: String
    enum CodingKeys: String, CodingKey { case accessToken = "access_token", refreshToken = "refresh_token" }
}
struct LifeLogAccount: Decodable, Sendable { let id: UUID; let username: String }


extension ClientConfiguration {
    var accountSubject: String? {
        if !accountID.isEmpty { return accountID }
        return jwtPayload?["sub"] as? String
    }
    var accountScope: String? {
        guard let subject = accountSubject else { return nil }
        return serverURL.trimmingCharacters(in: CharacterSet(charactersIn: "/ \n")) + "#" + subject.lowercased()
    }
    var sessionNeedsRenewal: Bool {
        guard let expiry = jwtPayload?["exp"] as? Double else { return false }
        return expiry < Date().timeIntervalSince1970 + 90
    }
    private var jwtPayload: [String: Any]? {
        let parts = bearerToken.split(separator: ".")
        guard parts.count == 3 else { return nil }
        var value = String(parts[1]).replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        value += String(repeating: "=", count: (4 - value.count % 4) % 4)
        guard let data = Data(base64Encoded: value) else { return nil }
        return try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }
}


/// The server acknowledges handoff before the OS fires the alert. An immediate
/// alarm must survive a second refresh in the interval between those two events.
struct ScheduledAlert {
    let id: String
    let scope: String?
    let scheduledAt: TimeInterval?
    let title: String
    let body: String
    let link: String?
    var category: String? = nil

    func matches(_ item: LifeLogNotification, scope current: String) -> Bool {
        // Category included so alerts scheduled before snooze actions
        // existed are replaced with category-bearing copies.
        scope == current && id == item.id.uuidString && scheduledAt == item.scheduledFor.timeIntervalSince1970
            && title == item.title && body == (item.body ?? "") && link == (item.deepLink ?? "lifelog://today")
            && category == LifeLogNotificationCategory.reminder
    }

    func shouldRemove(scope current: String?, retained: Set<String>?, now: Date) -> Bool {
        guard let current, scope == nil || current == scope else { return true }
        guard let retained, !retained.contains(id) else { return false }
        return scheduledAt.map { $0 > now.timeIntervalSince1970 } ?? true
    }
}

enum DeadlinePreset: String, Codable, CaseIterable, Identifiable {
    case standard
    case instructions
    case previousMorning = "previous_morning"
    case previousEvening = "previous_evening"
    case sameMorning = "same_morning"

    var id: String { rawValue }
    var label: String {
        switch self {
        case .standard: "Use normal timing"
        case .instructions: "Follow About Me"
        case .previousMorning: "Day before at 9 AM"
        case .previousEvening: "Evening before at 7 PM"
        case .sameMorning: "Due day at 9 AM"
        }
    }
}

struct ReminderSettings: Codable {
    let preset: DeadlinePreset
    var timezone: String?
}

struct ReminderChange: Encodable {
    let clear: Bool
    let reminder_lead_days: Int?
    let reminder_local_hour: Int?
    let deadline_timezone: String

    init(preset: DeadlinePreset?, timezone: String) {
        clear = preset == nil
        deadline_timezone = timezone
        switch preset {
        case .previousMorning: reminder_lead_days = 1; reminder_local_hour = 9
        case .previousEvening: reminder_lead_days = 1; reminder_local_hour = 19
        case .sameMorning: reminder_lead_days = 0; reminder_local_hour = 9
        default: reminder_lead_days = nil; reminder_local_hour = nil
        }
    }
}
