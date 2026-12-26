import Foundation
import Testing
@testable import LifeLogCore

/// Lane P front-door parity: school inferred+ratified (AU wire shape),
/// life-map proposal card, pairing consumption, search-as-you-type.
/// Synthetic payloads only, shaped like the server's.
struct FrontDoorTests {
    @Test func test_schoolActivationProposedDecodesAUWireShape() throws {
        let json = """
        {"state":"proposed","reason":"evidence_threshold_met",
         "structure_id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087",
         "existence_confidence":0.81,"label_confidence":0.7,
         "evidence":{"legacy":{"terms":0,"courses":0,"work":0},
                     "evidence_captures":4,"distinct_days":3,
                     "course_matches":0,"education_structures":0,
                     "capture_ids":[]}}
        """
        let activation = try LifeLogDates.decoder.decode(
            SchoolActivation.self, from: Data(json.utf8))
        expect(activation.isProposed)
        expect(!activation.isActive)
        assertEqual(activation.evidenceCaptures, 4)
        assertEqual(activation.distinctDays, 3)
        // Plain words, evidence named, no percentage anywhere.
        expect(activation.proposalSentence.contains("4 school-looking things"))
        expect(activation.proposalSentence.contains("3 different days"))
        expect(!activation.proposalSentence.contains("%"))
    }

    @Test func test_schoolActivationOffIsNotAGate() throws {
        let json = #"{"state":"off","reason":"not_ratified","evidence":{"legacy":{"terms":0,"courses":0,"work":0}}}"#
        let activation = try LifeLogDates.decoder.decode(
            SchoolActivation.self, from: Data(json.utf8))
        expect(!activation.isActive && !activation.isProposed)
        expect(activation.structureID == nil)
    }

    @Test func test_lifeMapProposalDecodesAndAnswersMapToServerWords() throws {
        let json = """
        {"title":"Your life","draft":true,"thin":false,"claims":[],
         "proposals":[{"structure_id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087",
           "sentence":"Physics — a course in your life.","kind":"course",
           "label":"Physics","state":"proposed","confidence_words":"looks like",
           "evidence_summary":"Seen on 4 days.","descriptive":false,
           "evidence_day_count":4,"source_kinds":["capture"],"ratified":false,
           "choices":["ratify","wrong_kind","rename","not_real","defer"]}],
         "coverage":{"capture_count":9,"sources":[],"sentence":"I can see: 9 captures."}}
        """
        let map = try LifeLogDates.decoder.decode(LifeMap.self, from: Data(json.utf8))
        assertEqual(map.proposals.count, 1)
        assertEqual(map.proposals[0].confidenceWords, "looks like")
        assertEqual(map.coverageSentence, "I can see: 9 captures.")
        // Right / Wrong / Not now are the only three answers offered.
        assertEqual(ProposalAnswer.right.rawValue, "ratify")
        assertEqual(ProposalAnswer.wrong.rawValue, "reject")
        assertEqual(ProposalAnswer.notNow.rawValue, "defer")
    }

    @Test func test_pairingInviteParsesServerPayload() throws {
        let session = UUID()
        let exp = Int(Date.now.timeIntervalSince1970) + 300
        let url = try require(URL(string:
            "lifelog://pair?v=1&origin=https%3A%2F%2Flifelog.example.com"
            + "&session=\(session.uuidString)&code=synthetic-code&exp=\(exp)"))
        let invite = try PairingInvite.parse(url)
        assertEqual(invite.origin, "https://lifelog.example.com")
        assertEqual(invite.sessionID, session)
        assertEqual(invite.code, "synthetic-code")
    }

    @Test func test_pairingInviteRejectsUnsafeExpiredAndLegacyPayloads() throws {
        let session = UUID().uuidString
        let future = Int(Date.now.timeIntervalSince1970) + 300
        // Plain http to a remote host: the code must never be sent there.
        let unsafe = try require(URL(string:
            "lifelog://pair?v=1&origin=http%3A%2F%2Fevil.example.com"
            + "&session=\(session)&code=x&exp=\(future)"))
        do { _ = try PairingInvite.parse(unsafe); fail("unsafe origin accepted") }
        catch PairingInvite.InviteError.unsafeOrigin { }
        // Expired.
        let expired = try require(URL(string:
            "lifelog://pair?v=1&origin=https%3A%2F%2Flifelog.example.com"
            + "&session=\(session)&code=x&exp=1000"))
        do { _ = try PairingInvite.parse(expired); fail("expired invite accepted") }
        catch PairingInvite.InviteError.expired { }
        // Pre-lane-P payload without a session id cannot be consumed.
        let legacy = try require(URL(string:
            "lifelog://pair?v=1&origin=https%3A%2F%2Flifelog.example.com"
            + "&code=x&exp=\(future)"))
        do { _ = try PairingInvite.parse(legacy); fail("legacy payload accepted") }
        catch PairingInvite.InviteError.missingSession { }
        // Localhost http is the one development exception, like the server.
        let local = try require(URL(string:
            "lifelog://pair?v=1&origin=http%3A%2F%2Flocalhost%3A8000"
            + "&session=\(session)&code=x&exp=\(future)"))
        assertEqual(try PairingInvite.parse(local).origin, "http://localhost:8000")
    }

    @Test func test_liveSearchGate() {
        expect(!LiveSearch.shouldSearch(""))
        expect(!LiveSearch.shouldSearch("   "))
        expect(LiveSearch.shouldSearch("physics"))
        // Web parity debounce (AX): 300 ms.
        assertEqual(LiveSearch.debounceMilliseconds, 300)
    }

    @Test func test_privacyDefaultsHideEmailForNewInstalls() {
        let rules = PrivacyRules()
        expect(rules.redactSecrets)
        expect(rules.redactFinancialNumbers)
        expect(rules.redactEmailAddresses)
        expect(rules.customPatterns.isEmpty)
    }
}
