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

    // CI parity (cycle 16): one card shape for every proposal kind.
    // Written, not run — no Swift toolchain on the build VM.
    @Test func test_ratificationProposalsDecodeAllKinds() throws {
        let json = """
        {"school_state":"proposed","proposals":[
         {"kind":"school_activation","proposal_id":"school",
          "sentence":"It looks like school is part of your life. Right?",
          "evidence":["Saved school-looking things on 3 different days."],
          "details":[],"right_means":"School turns on.",
          "wrong_means":"School stays off.","extra_choices":[],
          "confidence_words":null,
          "silence_means":"Nothing changes if you ignore this."},
         {"kind":"attribution","proposal_id":"cap-1",
          "sentence":"This looks like it came from Robin, not from you. Right?",
          "evidence":["Kept out of your brief until you say."],
          "details":["\u201cDentist moved to Friday\u201d"],
          "right_means":"Mark it as Robin's.","wrong_means":"Mark it as mine.",
          "extra_choices":[{"id":"not_sure","label":"Not sure","value":{},
                            "means":"Keep it out of my brief until I know."}],
          "confidence_words":null,
          "silence_means":"Nothing changes if you ignore this."},
         {"kind":"roster","proposal_id":"roster-1",
          "sentence":"This looks like a work roster.",
          "evidence":[],"details":["Robin Ashford: 4 shift(s)"],
          "right_means":"Pick your row above.",
          "wrong_means":"No shifts are added.",
          "extra_choices":[{"id":"right","label":"I'm Robin Ashford",
                            "value":{"row_label":"Robin Ashford"},
                            "means":"Apply 4 shift(s) from Robin Ashford's row."}],
          "confidence_words":null,
          "silence_means":"Nothing changes if you ignore this."},
         {"kind":"timetable","proposal_id":"tt-1",
          "sentence":"Physics usually meets Mondays at 9:00. Right?",
          "evidence":["Seen 4 times."],"details":[],
          "right_means":"That weekly class time is added.",
          "wrong_means":"No class time is added.","extra_choices":[],
          "confidence_words":null,
          "silence_means":"Nothing changes if you ignore this."},
         {"kind":"structure","proposal_id":"st-1",
          "sentence":"Physics — a course in your life. Right?",
          "evidence":["Seen on 4 days."],"details":[],
          "right_means":"LifeLog treats this as real.",
          "wrong_means":"LifeLog drops it.","extra_choices":[],
          "confidence_words":"looks like",
          "silence_means":"Nothing changes if you ignore this."}]}
        """
        let page = try LifeLogDates.decoder.decode(
            RatificationProposals.self, from: Data(json.utf8))
        assertEqual(page.proposals.map(\.kind),
                    ["school_activation", "attribution", "roster",
                     "timetable", "structure"])
        assertEqual(page.schoolState, "proposed")
        // Roster row pick IS the Right tap; no generic Right beside it.
        let roster = page.proposals[2]
        assertEqual(roster.rightChoices.map(\.label), ["I'm Robin Ashford"])
        expect(roster.otherChoices.isEmpty)
        // Attribution adds Not sure beside Right/Wrong/Not now.
        assertEqual(page.proposals[1].otherChoices.map(\.id), ["not_sure"])
        expect(page.proposals[1].rightChoices.isEmpty)
    }

    @Test func test_ratificationDecisionEncodesServerVocabulary() throws {
        let json = """
        {"kind":"roster","proposal_id":"roster-1","sentence":"Roster?",
         "evidence":[],"details":[],"right_means":"","wrong_means":"",
         "extra_choices":[{"id":"right","label":"I'm Robin Ashford",
                           "value":{"row_label":"Robin Ashford"}}],
         "silence_means":"Nothing changes if you ignore this."}
        """
        let proposal = try LifeLogDates.decoder.decode(
            RatificationProposal.self, from: Data(json.utf8))
        let choice = try require(proposal.rightChoices.first)
        let body = try JSONEncoder().encode(RatificationDecision(
            proposal: proposal, decision: choice.id, value: choice.value))
        let object = try require(
            JSONSerialization.jsonObject(with: body) as? [String: Any])
        assertEqual(object["kind"] as? String, "roster")
        assertEqual(object["proposal_id"] as? String, "roster-1")
        assertEqual(object["decision"] as? String, "right")
        assertEqual((object["value"] as? [String: Any])?["row_label"] as? String,
                    "Robin Ashford")
    }

    @Test func test_welcomeDraftStateDerivation() {
        // CJ parity: retained first, honest waiting, saved only on
        // server confirmation, failure never drops the draft.
        assertEqual(WelcomeDraftState.derive(
            hasWaiting: false, hasSaved: false, hasFailed: false), .none)
        assertEqual(WelcomeDraftState.derive(
            hasWaiting: true, hasSaved: false, hasFailed: false), .waiting)
        assertEqual(WelcomeDraftState.derive(
            hasWaiting: true, hasSaved: false, hasFailed: true), .failed)
        assertEqual(WelcomeDraftState.derive(
            hasWaiting: false, hasSaved: true, hasFailed: false), .saved)
    }
}
