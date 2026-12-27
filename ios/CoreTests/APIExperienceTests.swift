import CryptoKit
import Foundation
import Testing
@testable import LifeLogCore

private final class RequestStub: URLProtocol {
    static let lock = NSLock()
    static var handlers: [String: (URLRequest) throws -> (Int, Data)] = [:]
    static func install(host: String, handler: @escaping (URLRequest) throws -> (Int, Data)) {
        lock.lock(); defer { lock.unlock() }; handlers[host] = handler
    }
    override class func canInit(with request: URLRequest) -> Bool { request.url?.host?.hasSuffix(".lifelog.test") == true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        do {
            Self.lock.lock(); let handler = Self.handlers[request.url?.host ?? ""]; Self.lock.unlock()
            let (status, data) = try require(handler)(request)
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }
    override func stopLoading() {}
}

struct APIExperienceTests {
    private func makeClient(_ handler: @escaping (URLRequest) throws -> (Int, Data)) -> (ClientConfiguration, URLSession) {
        let host = UUID().uuidString.lowercased() + ".lifelog.test"
        RequestStub.install(host: host, handler: handler)
        var configuration = ClientConfiguration()
        configuration.serverURL = "https://" + host
        configuration.bearerToken = "synthetic-account-token"
        configuration.deviceAPIKey = "synthetic-device-key"
        let settings = URLSessionConfiguration.ephemeral
        settings.protocolClasses = [RequestStub.self]
        return (configuration, URLSession(configuration: settings))
    }

    @Test func test_reconcileOnlyFutureAlertsAfterSuccessfulSync() {
        let now = Date(timeIntervalSince1970: 1000)
        let alert = ScheduledAlert(id: "camera", scope: "me", scheduledAt: 1100,
                                   title: "Return camera", body: "", link: nil)
        expect(!alert.shouldRemove(scope: "me", retained: nil, now: now))
        expect(!alert.shouldRemove(scope: "me", retained: ["camera"], now: now))
        expect(alert.shouldRemove(scope: "me", retained: [], now: now))
        expect(alert.shouldRemove(scope: nil, retained: nil, now: now))
        expect(alert.shouldRemove(scope: "someone else", retained: nil, now: now))
        expect(!alert.shouldRemove(scope: "me", retained: [], now: now.addingTimeInterval(101)))
    }

    @Test func test_reminderSettingsAndFutureHandoff() async throws {
        let (configuration, session) = makeClient { request in
            assertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer synthetic-account-token")
            switch (request.httpMethod, request.url?.path) {
            case ("GET", "/api/v1/notifications/schedule"):
                return (200, Data(#"[{"id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087","kind":"commitment_due","title":"Return camera","scheduled_for":"2027-01-02T03:00:00","status":"delivered"}]"#.utf8))
            case ("GET", "/api/v1/commitments/reminder-default"):
                return (200, Data(#"{"preset":"instructions"}"#.utf8))
            case ("PUT", "/api/v1/commitments/reminder-default"), ("PATCH", "/api/v1/commitments/21C2A35E-8E97-41BD-9B8B-9E9CB35B4087/reminder"):
                return (200, Data("{}".utf8))
            default: return (404, Data())
            }
        }
        defer { session.invalidateAndCancel() }
        let api = LifeLogAPI(configuration: configuration, session: session)
        let settings = try await api.reminderSettings()
        assertEqual(settings.preset.rawValue, "instructions")
        try await api.saveReminderSettings(.previousEvening)
        let queue = try await api.deviceSchedule().notifications
        let first = try require(queue.first)
        assertEqual(first.status, "delivered")
        try await api.setReminder(first.id, preset: nil, timezone: "America/Vancouver")
        let change = ReminderChange(preset: .previousEvening, timezone: "America/Vancouver")
        assertEqual(change.reminder_lead_days, 1)
        assertEqual(change.reminder_local_hour, 19)
        let clear = ReminderChange(preset: nil, timezone: "UTC")
        expect(clear.clear && clear.reminder_lead_days == nil)
    }

    @Test func test_captureUsesAccountAndDeviceAuthWithoutLosingTimestampPrecision() async throws {
        let (configuration, session) = makeClient { request in
            assertEqual(request.url?.path, "/api/v1/captures")
            assertEqual(URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?.first?.name, "limit")
            assertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer synthetic-account-token")
            assertEqual(request.value(forHTTPHeaderField: "X-API-Key"), "synthetic-device-key")
            return (200, Data(#"[{"id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087","kind":"audio","captured_at":"2026-10-20T17:45:00.123456","created_at":"2026-10-21T10:00:00","status":"processing","privacy":{},"classification":{}}]"#.utf8))
        }
        defer { session.invalidateAndCancel() }
        let values = try await LifeLogAPI(configuration: configuration, session: session).savedCaptures()
        assertEqual(values.count, 1)
        assertEqual(values[0].stage, .processing)
    }

    @Test func test_photoReceiptOpensOnlyItsOwnDecisionsAndCanRetry() async throws {
        let id = UUID()
        let (configuration, session) = makeClient { request in
            switch (request.httpMethod, request.url?.path) {
            case ("GET", "/api/v1/captures/\(id)"):
                return (200, Data("""
                {"capture":{"id":"\(id)","kind":"photo","captured_at":"2026-10-20T17:45:00","created_at":"2026-10-20T17:45:00",
                "status":"processing","privacy":{},"classification":{}},"artifacts":[],
                "processing":{"actions":"needs_review","understanding":"completed"}}
                """.utf8))
            case ("GET", "/api/v1/inbox"):
                assertEqual(request.url?.query, "status=pending&capture_id=\(id)")
                return (200, Data("[]".utf8))
            case ("POST", "/api/v1/captures/\(id)/retry"):
                return (200, Data("{}".utf8))
            default: return (404, Data())
            }
        }
        defer { session.invalidateAndCancel() }
        let api = LifeLogAPI(configuration: configuration, session: session)
        let detail = try await api.savedCapture(id)
        assertEqual(detail.capture.stage, .review)
        let citation = WireValue.object(["source_type": .string("evidence_span"), "source_id": .string(UUID().uuidString),
                                         "capture_id": .string(id.uuidString), "occurred_at": .string("2026-10-20T17:45:00")])
        assertEqual(citation.originalCard?.serverID, id)
        _ = try await api.pendingReviews(captureID: id)
        try await api.retryProcessing(id)
    }

    @Test func test_questionLinksPairOriginalsAndSendOnlyTheDecision() async throws {
        let question = UUID(), answer = UUID()
        let (configuration, session) = makeClient { request in
            assertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer synthetic-account-token")
            if request.httpMethod == "GET" {
                assertEqual(request.url?.path, "/api/v1/experience/question-links")
                assertEqual(request.url?.query, "capture_id=\(answer)")
                return (200, Data("""
                {"items":[{"token":"proof","kind":"note","question_id":"\(question)","source_id":"\(answer)",
                "capture_id":"\(answer)","question":"Where is the spare key?","quote":"Spare key in the tin.",
                "asked_at":"2026-04-02T12:00:00","occurred_at":"2026-10-01T14:10:00.000123"}]}
                """.utf8))
            }
            assertEqual(request.httpMethod, "POST")
            assertEqual(request.url?.path, "/api/v1/experience/question-links/\(question)")
            let body = try JSONDecoder().decode([String: String].self, from: try bodyData(request))
            assertEqual(body, ["kind": "note", "source_id": answer.uuidString, "token": "proof", "choice": "keep"])
            return (200, Data("{}".utf8))
        }
        defer { session.invalidateAndCancel() }
        let client = LifeLogAPI(configuration: configuration, session: session)
        let page = try await client.questionMatches(capture: answer)
        let link = try require(page.items.first)
        assertEqual(link.captureID, answer)
        assertEqual(link.questionID, question)
        try await client.decideMatch(link, choice: .keep)
    }

    @Test func test_resumeAndCorrectUsingSharedEvidence() async throws {
        let id = UUID()
        let (configuration, session) = makeClient { request in
            if request.url?.path == "/api/v1/experience/threads" {
                assertEqual(request.url?.query, "highlights=true")
                return (200, Data("""
                    {"items":[{"claim_id":"\(id)","title":"Balcony","statement":"Half done","quote":"Halfway.",
                    "observed_at":"2026-10-23T14:30:00","status":"supported",
                    "previous":{"statement":"Sketch planned","observed_at":"2026-04-04T16:00:00"}}]}
                    """.utf8))
            }
            assertEqual(request.httpMethod, "POST")
            assertEqual(request.url?.path, "/api/v1/commitments/\(id)/keep-memory")
            return (200, Data("{}".utf8))
        }
        defer { session.invalidateAndCancel() }
        let client = LifeLogAPI(configuration: configuration, session: session)
        let subjects = try await client.recentSubjects()
        assertEqual(subjects.first?.id, id)
        assertEqual(subjects.first?.previous?.statement, "Sketch planned")
        try await client.keepMemory(id)
    }

    @Test func test_dateChangeDisplaysBothCalendarDates() throws {
        let captureID = UUID()
        let data = Data("""
            {"id":"\(UUID())","kind":"proposed_action","title":"Renew passport",
             "consequential":true,"priority":"normal","status":"pending","choices":[],
             "capture_id":"\(captureID)",
             "payload":{"existing_commitment_id":"\(UUID())","previous_due_date":"2026-10-12","due_date":"2026-10-16"}}
            """.utf8)
        let item = try LifeLogDates.decoder.decode(SchoolReviewItem.self, from: data)
        assertEqual(item.decisionContext, "Current · 2026-10-12\nProposed · 2026-10-16")
        assertEqual(item.sourceCaptureID, captureID)
    }

    @Test func test_askSendsStableRetryIdentityAndExplicitMemoryPrivacy() async throws {
        let conversation = UUID(); let area = UUID()
        let anchor = UUID()
        let (configuration, session) = makeClient { request in
            assertEqual(request.url?.path, "/api/v1/ai/chat")
            let body = try require(try JSONSerialization.jsonObject(with: bodyData(request)) as? [String: Any])
            assertEqual(body["request_id"] as? String, "retry-keeps-this-id")
            assertEqual(body["conversation_id"] as? String, conversation.uuidString)
            assertEqual(body["life_area_id"] as? String, area.uuidString)
            assertEqual(body["anchor_id"] as? String, anchor.uuidString)
            assertEqual(body["memory_mode"] as? String, "private")
            assertNil(body["history"])
            return (200, Data("{\"response\":\"The deadline is still unknown [S1].\",\"citations\":[{\"id\":\"S1\",\"content\":\"Friday or Monday?\"}],\"proposed_actions\":[{\"review_item_id\":\"\(UUID())\",\"title\":\"Remind me the day before\",\"action_type\":\"set_reminder\",\"status\":\"pending\"}],\"conversation_id\":\"\(conversation)\"}".utf8))
        }
        defer { session.invalidateAndCancel() }
        let client = LifeLogAPI(configuration: configuration, session: session)
        for _ in 0..<2 {
            let reply = try await client.ask("When is it due?", conversation: conversation, area: area, requestID: "retry-keeps-this-id", memoryMode: "private", anchorID: anchor)
            assertEqual(reply.conversationID, conversation)
            assertEqual(reply.citations[0]["id"].string, "S1")
            assertEqual(reply.proposedActions?.first?.actionType, "set_reminder")
        }
    }

    @Test func test_personalContextRoundTripsWithoutExposingJargon() async throws {
        let entryID = UUID()
        let (configuration, session) = makeClient { request in
            if request.httpMethod == "POST" {
                assertEqual(request.url?.path, "/api/v1/assistant/context")
                return (201, Data("""
                    {"id":"\(entryID)","kind":"background","key":"my_classes","content":"Chemistry and AP Physics","area_id":null,"visibility":"global"}
                    """.utf8))
            }
            if request.httpMethod == "GET" {
                assertEqual(request.url?.path, "/api/v1/assistant/context")
                return (200, Data("""
                    [{"id":"\(entryID)","kind":"background","key":"my_classes","content":"Chemistry and AP Physics","area_id":null,"visibility":"global"}]
                    """.utf8))
            }
            assertEqual(request.httpMethod, "DELETE")
            assertEqual(request.url?.path, "/api/v1/assistant/context/\(entryID)")
            return (204, Data())
        }
        defer { session.invalidateAndCancel() }
        let client = LifeLogAPI(configuration: configuration, session: session)
        let saved = try await client.savePersonalContext(kind: "background", key: "my_classes", content: "Chemistry and AP Physics")
        assertEqual(saved.displayTitle, "My Classes")
        let listed = try await client.personalContext()
        assertEqual(listed.count, 1)
        try await client.removePersonalContext(entryID)
    }

    @Test func test_proposedActionReviewContextAndBriefVisibilityToggle() async throws {
        let captureID = UUID()
        let reviewID = UUID()
        let (configuration, session) = makeClient { request in
            if request.url?.path == "/api/v1/inbox" {
                return (200, Data("""
                    [{
                      "id": "\(reviewID)",
                      "kind": "proposed_action",
                      "title": "Remind me the day before Rae's recorder is due",
                      "summary": "Nothing changes until you confirm it.",
                      "consequential": false,
                      "priority": "normal",
                      "status": "pending",
                      "choices": [{"id": "accept", "label": "Confirm"}, {"id": "reject", "label": "Decline"}],
                      "payload": {
                        "action": {
                          "type": "set_reminder",
                          "commitment_title": "Return Rae's recorder",
                          "reminder_phrase": "the day before"
                        }
                      }
                    }]
                    """.utf8))
            }
            assertEqual(request.httpMethod, "PATCH")
            assertEqual(request.url?.path, "/api/v1/captures/\(captureID)/brief-visibility")
            let body = try JSONSerialization.jsonObject(with: try bodyData(request)) as? [String: Any]
            assertEqual(body?["suppress_from_brief"] as? Bool, true)
            return (200, Data(#"{"capture":{}}"#.utf8))
        }
        defer { session.invalidateAndCancel() }
        let client = LifeLogAPI(configuration: configuration, session: session)
        let reviews = try await client.pendingReviews()
        assertEqual(reviews.count, 1)
        let context = try require(reviews.first?.decisionContext)
        expect(context.contains("Return Rae's recorder"))
        expect(context.contains("the day before"))
        try await client.setCaptureBriefVisibility(captureID, suppress: true)
    }

    @Test func test_signInDoesNotCorruptPlusOrAmpersandInPassword() async throws {
        let (configuration, session) = makeClient { request in
            assertEqual(request.url?.path, "/api/v1/token")
            let body = String(data: try bodyData(request), encoding: .utf8)!
            expect(body.contains("password=a%2Bb%26c"))
            return (200, Data(#"{"access_token":"access","refresh_token":"refresh"}"#.utf8))
        }
        defer { session.invalidateAndCancel() }
        let tokens = try await LifeLogAPI(configuration: configuration, session: session).signIn(username: "person", password: "a+b&c")
        assertEqual(tokens.refreshToken, "refresh")
    }

    @Test func test_expiredSessionProducesActionableError() async throws {
        let (configuration, session) = makeClient { _ in (401, Data(#"{"detail":"expired"}"#.utf8)) }
        defer { session.invalidateAndCancel() }
        do {
            let _: LifeLogAccount = try await LifeLogAPI(configuration: configuration, session: session).account()
            fail("Expired account should fail")
        } catch APIError.unauthenticated { } catch { fail("Wrong error: \(error)") }
    }

    @Test @MainActor func test_credentialsAreKeptOutOfPreferencesAndRefreshTokenSurvivesRestart() throws {
        let suite = UUID().uuidString
        let preferences = UserDefaults(suiteName: suite)!
        defer { preferences.removePersistentDomain(forName: suite) }
        var credentials: [String: String] = [:]
        let store = ConfigurationStore(preferences: preferences, read: { credentials[$0] }, write: { credentials[$1] = $0 })
        var value = store.configuration
        value.deviceAPIKey = "device-secret"; value.bearerToken = "account-secret"; value.refreshToken = "refresh-secret"
        store.configuration = value
        let saved = try require(preferences.data(forKey: "client-configuration"))
        let text = String(data: saved, encoding: .utf8)!
        assertFalse(text.contains("device-secret") || text.contains("account-secret") || text.contains("refresh-secret"))
        let restored = ConfigurationStore(preferences: preferences, read: { credentials[$0] }, write: { credentials[$1] = $0 })
        assertEqual(restored.configuration.refreshToken, "refresh-secret")
        assertEqual(restored.configuration.bearerToken, "account-secret")
    }

    @Test @MainActor func test_refreshFailureIsVisibleAndDoesNotClaimEmptyWorkload() async throws {
        let (configuration, session) = makeClient { request in
            if request.url?.path == "/api/v1/captures" { return (200, Data("[]".utf8)) }
            return (503, Data(#"{"detail":"Server temporarily unavailable"}"#.utf8))
        }
        defer { session.invalidateAndCancel() }
        let suite = UUID().uuidString; let preferences = UserDefaults(suiteName: suite)!
        defer { preferences.removePersistentDomain(forName: suite) }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = ConfigurationStore(preferences: preferences, read: { _ in nil }, write: { _, _ in })
        store.configuration = configuration
        let life = LifeLogExperience(store: store, vault: LocalVault(rootURL: root, encryptionKey: SymmetricKey(size: .bits256)), session: session)
        await life.refresh()
        assertNotNil(life.failures["Commitments"])
        assertNotNil(life.failures["Inbox"])
        assertFalse(life.isRefreshing)
    }

    @Test @MainActor func test_workloadDecodesDueTodayCalendarTodayAndMultiQuestionCount() async throws {
        let taskToday = UUID(), taskLater = UUID(), eventID = UUID(), questionID = UUID(), answerID = UUID()
        let (configuration, session) = makeClient { request in
            switch request.url?.path {
            case "/api/v1/workload":
                return (200, Data("""
                    {
                      "items": [
                        {
                          "id": "\(taskToday)",
                          "title": "Return borrowed tripod",
                          "status": "planned",
                          "due_at": null,
                          "due_date": "2026-12-24",
                          "deadline_timezone": "America/Vancouver",
                          "is_overdue": false,
                          "is_due_today": true,
                          "blockers": [],
                          "source_capture_ids": [],
                          "fulfillment_pending": false
                        },
                        {
                          "id": "\(taskLater)",
                          "title": "Next month renewal",
                          "status": "planned",
                          "due_at": null,
                          "due_date": "2027-01-20",
                          "deadline_timezone": "America/Vancouver",
                          "is_overdue": false,
                          "is_due_today": false,
                          "blockers": [],
                          "source_capture_ids": [],
                          "fulfillment_pending": false
                        }
                      ],
                      "calendar_today": [
                        {
                          "id": "\(eventID)",
                          "title": "Dentist appointment",
                          "start_at": "2026-12-24T19:30:00Z",
                          "end_at": "2026-12-24T20:15:00Z",
                          "all_day": false,
                          "location": "Main St Dental"
                        }
                      ],
                      "overdue_count": 0,
                      "due_today_count": 1,
                      "total_items": 2,
                      "next_action": null,
                      "truncated": false
                    }
                    """.utf8))
            case "/api/v1/experience/question-links":
                return (200, Data("""
                    {
                      "items": [
                        {
                          "token": "proof",
                          "kind": "note",
                          "question_id": "\(questionID)",
                          "source_id": "\(answerID)",
                          "capture_id": "\(answerID)",
                          "question": "Where is the spare key?",
                          "quote": "Spare key in the tin.",
                          "asked_at": "2026-12-20T12:00:00Z",
                          "occurred_at": "2026-12-23T12:00:00Z"
                        }
                      ],
                      "more_questions_count": 2
                    }
                    """.utf8))
            case "/api/v1/captures", "/api/v1/inbox", "/api/v1/life-areas":
                return (200, Data("[]".utf8))
            case "/api/v1/experience/threads":
                return (200, Data(#"{"items":[]}"#.utf8))
            default:
                if request.url?.path.hasPrefix("/api/v1/processing") == true {
                    return (200, Data(#"{"usage":{"known_or_estimated_cad":0,"cost_complete":true,"requests":0},"coverage":{}}"#.utf8))
                }
                return (404, Data())
            }
        }
        defer { session.invalidateAndCancel() }
        let client = LifeLogAPI(configuration: configuration, session: session)
        let overview = try await client.workOverview()
        assertEqual(overview.items.count, 2)
        expect(overview.items[0].dueToday)
        assertFalse(overview.items[1].dueToday)
        assertEqual(overview.dueTodayCount, 1)
        assertEqual(overview.totalItems, 2)
        let cal = try require(overview.calendarToday?.first)
        assertEqual(cal.id, eventID)
        assertEqual(cal.title, "Dentist appointment")
        assertEqual(cal.location, "Main St Dental")
        assertFalse(cal.allDay)

        let matches = try await client.questionMatches()
        assertEqual(matches.moreQuestionsCount, 2)

        // Verify LifeLogExperience.refresh() stores calendarToday cleanly
        let suite = UUID().uuidString; let preferences = UserDefaults(suiteName: suite)!
        defer { preferences.removePersistentDomain(forName: suite) }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = ConfigurationStore(preferences: preferences, read: { _ in nil }, write: { _, _ in })
        store.configuration = configuration
        let life = LifeLogExperience(store: store, vault: LocalVault(rootURL: root, encryptionKey: SymmetricKey(size: .bits256)), session: session)
        await life.refresh()
        assertEqual(life.calendarToday.count, 1)
        assertEqual(life.calendarToday[0].title, "Dentist appointment")
    }
}


private func bodyData(_ request: URLRequest) throws -> Data {
    if let data = request.httpBody { return data }
    let stream = try require(request.httpBodyStream)
    stream.open(); defer { stream.close() }
    var result = Data(); var bytes = [UInt8](repeating: 0, count: 4096)
    while true {
        let count = stream.read(&bytes, maxLength: bytes.count)
        if count < 0 { throw stream.streamError ?? MissingTestValue() }
        if count == 0 { return result }
        result.append(contentsOf: bytes.prefix(count))
    }
}
