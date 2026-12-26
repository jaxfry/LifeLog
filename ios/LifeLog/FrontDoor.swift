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
