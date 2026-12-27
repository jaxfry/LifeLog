import Foundation

// Front-door parity models (megaloop lane P): school inferred+ratified
// (AU API), the life-map proposal card, and pairing consumption.
// Foundation-only so CoreTests can pin the wire shapes without a simulator.
// Plain words only: no percentages, no taxonomy the user must author.

/// `GET /school/activation` (AU). School is off by default per owner and
/// only ever *proposed* from evidence; the user ratifies or rejects in
/// one tap. A pre-AU server answers 404, which the API layer maps to
/// `nil` ("unknown") — never to a setup gate.
struct SchoolActivation: Decodable, Sendable, Equatable {
    /// off | proposed | active | paused | rejected
    let state: String
    let reason: String?
    let structureID: UUID?
    let evidenceCaptures: Int?
    let distinctDays: Int?

    enum CodingKeys: String, CodingKey {
        case state, reason, evidence
        case structureID = "structure_id"
    }

    private enum EvidenceKeys: String, CodingKey {
        case evidenceCaptures = "evidence_captures"
        case distinctDays = "distinct_days"
    }

    init(state: String, reason: String? = nil, structureID: UUID? = nil,
         evidenceCaptures: Int? = nil, distinctDays: Int? = nil) {
        self.state = state
        self.reason = reason
        self.structureID = structureID
        self.evidenceCaptures = evidenceCaptures
        self.distinctDays = distinctDays
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        state = try values.decode(String.self, forKey: .state)
        reason = try values.decodeIfPresent(String.self, forKey: .reason)
        structureID = try values.decodeIfPresent(UUID.self, forKey: .structureID)
        if let evidence = try? values.nestedContainer(keyedBy: EvidenceKeys.self, forKey: .evidence) {
            evidenceCaptures = try evidence.decodeIfPresent(Int.self, forKey: .evidenceCaptures)
            distinctDays = try evidence.decodeIfPresent(Int.self, forKey: .distinctDays)
        } else {
            evidenceCaptures = nil
            distinctDays = nil
        }
    }

    var isActive: Bool { state == "active" }
    var isProposed: Bool { state == "proposed" }

    /// One plain sentence for the proposal card; evidence in words.
    var proposalSentence: String {
        if let evidenceCaptures, evidenceCaptures > 0 {
            let days = distinctDays.map { " on \($0) different days" } ?? ""
            return "You've saved \(evidenceCaptures) school-looking things\(days). "
                + "Want LifeLog to keep track of school for you?"
        }
        return "It looks like school is part of your life. "
            + "Want LifeLog to keep track of it for you?"
    }
}

/// One life-map ratification ask (`GET /lifemap` proposals). At most one
/// is shown on Today; silence ("Not now") is a valid answer.
struct LifeMapProposal: Decodable, Identifiable, Sendable, Equatable {
    let structureID: UUID
    let sentence: String
    let confidenceWords: String?
    let evidenceSummary: String?

    var id: UUID { structureID }

    enum CodingKeys: String, CodingKey {
        case sentence
        case structureID = "structure_id"
        case confidenceWords = "confidence_words"
        case evidenceSummary = "evidence_summary"
    }
}

struct LifeMap: Decodable, Sendable {
    let proposals: [LifeMapProposal]
    let coverageSentence: String?

    enum CodingKeys: String, CodingKey { case proposals, coverage }
    private enum CoverageKeys: String, CodingKey { case sentence }

    init(proposals: [LifeMapProposal], coverageSentence: String? = nil) {
        self.proposals = proposals
        self.coverageSentence = coverageSentence
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        proposals = try values.decodeIfPresent([LifeMapProposal].self, forKey: .proposals) ?? []
        if let coverage = try? values.nestedContainer(keyedBy: CoverageKeys.self, forKey: .coverage) {
            coverageSentence = try coverage.decodeIfPresent(String.self, forKey: .sentence)
        } else {
            coverageSentence = nil
        }
    }
}

/// The three answers every proposal card offers, in the user's words.
/// Raw values are the server decision vocabulary (web parity).
enum ProposalAnswer: String, Sendable {
    case right = "ratify"
    case wrong = "reject"
    case notNow = "defer"
}

/// A scanned/pasted `lifelog://pair?…` invite. Parsing is strict about
/// where the code will be sent: https origins only (http for localhost
/// development), matching the server's own origin pinning.
struct PairingInvite: Equatable, Sendable, Identifiable {
    var id: UUID { sessionID }
    let origin: String
    let sessionID: UUID
    let code: String
    let expiresAt: Date?

    enum InviteError: LocalizedError, Equatable {
        case notAPairingCode
        case missingSession
        case unsafeOrigin
        case expired

        var errorDescription: String? {
            switch self {
            case .notAPairingCode:
                return "That doesn't look like a LifeLog pairing code. "
                    + "Make a fresh one on your other device and try again."
            case .missingSession:
                return "This pairing code is from an older LifeLog and can't be used here. "
                    + "Make a fresh one on your other device."
            case .unsafeOrigin:
                return "This pairing code points at an address LifeLog won't trust. "
                    + "Nothing was paired."
            case .expired:
                return "This pairing code has expired. Make a fresh one on your other device."
            }
        }
    }

    static func parse(_ url: URL, now: Date = .now) throws -> PairingInvite {
        guard url.scheme == "lifelog", url.host == "pair",
              let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            throw InviteError.notAPairingCode
        }
        let query = Dictionary(
            (components.queryItems ?? []).compactMap { item in
                item.value.map { (item.name, $0) }
            },
            uniquingKeysWith: { first, _ in first }
        )
        guard let code = query["code"], !code.isEmpty,
              let origin = query["origin"], !origin.isEmpty else {
            throw InviteError.notAPairingCode
        }
        guard let sessionRaw = query["session"] ?? query["session_id"],
              let sessionID = UUID(uuidString: sessionRaw) else {
            throw InviteError.missingSession
        }
        guard let originURL = URL(string: origin),
              let scheme = originURL.scheme?.lowercased(),
              let host = originURL.host, !host.isEmpty,
              scheme == "https"
                || (scheme == "http" && ["localhost", "127.0.0.1", "::1"].contains(host)) else {
            throw InviteError.unsafeOrigin
        }
        let expiresAt = query["exp"].flatMap(TimeInterval.init).map {
            Date(timeIntervalSince1970: $0)
        }
        if let expiresAt, expiresAt <= now { throw InviteError.expired }
        return PairingInvite(
            origin: origin.trimmingCharacters(in: CharacterSet(charactersIn: "/")),
            sessionID: sessionID,
            code: code,
            expiresAt: expiresAt
        )
    }
}

/// `POST /pairing/sessions/{id}/claim` — the phone shows `sas` in large
/// type; the signed-in surface confirms the same digits. That comparison
/// is the consent tap, so it is never skipped or auto-approved here.
struct PairingClaim: Decodable, Sendable {
    let sas: String
    let scopeCopy: String?
    let claimToken: String
    let status: String?

    enum CodingKeys: String, CodingKey {
        case sas, status
        case scopeCopy = "scope_copy"
        case claimToken = "claim_token"
    }
}

/// `POST /pairing/sessions/{id}/redeem` — single use; mints the device
/// key this phone uploads with. It is not an account session.
struct PairingRedeemed: Decodable, Sendable {
    let deviceID: String
    let apiKey: String
    let origin: String
    let scopeCopy: String?

    enum CodingKeys: String, CodingKey {
        case origin
        case deviceID = "device_id"
        case apiKey = "api_key"
        case scopeCopy = "scope_copy"
    }
}

/// Search-as-you-type gate (web parity: 300 ms debounce). Kept pure so
/// the "never press Search" behaviour is pinned by a unit test.
enum LiveSearch {
    static let debounceMilliseconds = 300

    static func shouldSearch(_ query: String) -> Bool {
        !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

/// One ratification card (CI parity): every existing proposal — school
/// activation, timetable, roster row/shifts, shared-device attribution,
/// life-map/model structures — arrives in this one shape from
/// `GET /ratification/proposals`, already in Today priority order
/// (school > roster > timetable > attribution > structure; CV c16). Listing
/// applies nothing; silence never ratifies; "Not now" snoozes
/// server-side. Owner JWT only: cards carry snippets and roster rows,
/// so they never ride a scoped grant or device key.
struct RatificationProposal: Decodable, Identifiable, Sendable, Equatable {
    struct Choice: Decodable, Sendable, Equatable {
        /// Decision id: "right" for a roster row pick (picking your row
        /// IS the Right tap), "not_sure" for attribution.
        let id: String
        let label: String
        let means: String?
        let value: [String: RatificationValue]

        enum CodingKeys: String, CodingKey { case id, label, means, value }

        init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            id = try values.decode(String.self, forKey: .id)
            label = try values.decode(String.self, forKey: .label)
            means = try values.decodeIfPresent(String.self, forKey: .means)
            value = try values.decodeIfPresent(
                [String: RatificationValue].self, forKey: .value) ?? [:]
        }
    }

    /// school_activation | timetable | roster | attribution | structure
    let kind: String
    let proposalID: String
    let sentence: String
    let evidence: [String]
    let details: [String]
    let rightMeans: String
    let wrongMeans: String
    let silenceMeans: String
    let confidenceWords: String?
    let extraChoices: [Choice]

    var id: String { kind + ":" + proposalID }
    /// Roster row picks replace the generic Right tap; the generic
    /// Right is only offered when no choice already is one.
    var rightChoices: [Choice] { extraChoices.filter { $0.id == "right" } }
    var otherChoices: [Choice] { extraChoices.filter { $0.id != "right" } }

    enum CodingKeys: String, CodingKey {
        case kind, sentence, evidence, details
        case proposalID = "proposal_id"
        case rightMeans = "right_means"
        case wrongMeans = "wrong_means"
        case silenceMeans = "silence_means"
        case confidenceWords = "confidence_words"
        case extraChoices = "extra_choices"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        kind = try values.decode(String.self, forKey: .kind)
        proposalID = try values.decode(String.self, forKey: .proposalID)
        sentence = try values.decode(String.self, forKey: .sentence)
        evidence = try values.decodeIfPresent([String].self, forKey: .evidence) ?? []
        details = try values.decodeIfPresent([String].self, forKey: .details) ?? []
        rightMeans = try values.decodeIfPresent(String.self, forKey: .rightMeans) ?? ""
        wrongMeans = try values.decodeIfPresent(String.self, forKey: .wrongMeans) ?? ""
        silenceMeans = try values.decodeIfPresent(String.self, forKey: .silenceMeans)
            ?? "Nothing changes if you ignore this."
        confidenceWords = try values.decodeIfPresent(String.self, forKey: .confidenceWords)
        extraChoices = try values.decodeIfPresent([Choice].self, forKey: .extraChoices) ?? []
    }
}

/// JSON value carried back verbatim in a decision (e.g. a roster
/// `row_label`). The server recomputes guesses; the client only echoes
/// the choice it was offered, never invents one.
enum RatificationValue: Codable, Sendable, Equatable {
    case string(String)
    case bool(Bool)
    case number(Double)
    case object([String: RatificationValue])
    case array([RatificationValue])
    case null

    init(from decoder: Decoder) throws {
        let value = try decoder.singleValueContainer()
        if value.decodeNil() { self = .null }
        else if let string = try? value.decode(String.self) { self = .string(string) }
        else if let bool = try? value.decode(Bool.self) { self = .bool(bool) }
        else if let number = try? value.decode(Double.self) { self = .number(number) }
        else if let object = try? value.decode([String: RatificationValue].self) {
            self = .object(object)
        } else {
            self = .array(try value.decode([RatificationValue].self))
        }
    }

    func encode(to encoder: Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .string(let string): try value.encode(string)
        case .bool(let bool): try value.encode(bool)
        case .number(let number): try value.encode(number)
        case .object(let object): try value.encode(object)
        case .array(let array): try value.encode(array)
        case .null: try value.encodeNil()
        }
    }
}

struct RatificationProposals: Decodable, Sendable {
    let proposals: [RatificationProposal]
    let schoolState: String?

    enum CodingKeys: String, CodingKey {
        case proposals
        case schoolState = "school_state"
    }
}

/// `POST /ratification/proposals/decision` body. Decision vocabulary is
/// the server's: right | wrong | not_now | not_sure.
struct RatificationDecision: Encodable, Sendable {
    let kind: String
    let proposalID: String
    let decision: String
    let value: [String: RatificationValue]

    enum CodingKeys: String, CodingKey {
        case kind, decision, value
        case proposalID = "proposal_id"
    }

    init(proposal: RatificationProposal, decision: String,
         value: [String: RatificationValue] = [:]) {
        kind = proposal.kind
        proposalID = proposal.proposalID
        self.decision = decision
        self.value = value
    }
}

/// Guest/welcome draft state (CJ parity over the encrypted vault):
/// the first thing is retained on this iPhone before any receipt,
/// ingested exactly once after sign-in by the normal sync path
/// (stable capture/note ids are the idempotency keys), and only then
/// shown as saved. Pure derivation so CoreTests can pin it.
enum WelcomeDraftState: Equatable, Sendable {
    /// Nothing kept yet: offer the one-thing door.
    case none
    /// Kept on this iPhone, not sent yet (pre-sign-in or uploading).
    case waiting
    /// Server confirmed; receipt until dismissed.
    case saved
    /// Send failed; still kept, retry offered, never dropped quietly.
    case failed

    static func derive(
        hasWaiting: Bool, hasSaved: Bool, hasFailed: Bool
    ) -> WelcomeDraftState {
        if hasFailed && hasWaiting { return .failed }
        if hasWaiting { return .waiting }
        if hasSaved { return .saved }
        return .none
    }
}
