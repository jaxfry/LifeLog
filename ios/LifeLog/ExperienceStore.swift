import Combine
import CryptoKit
import Foundation

/// Presentation state over shared LifeLog services. Opening screens never invokes AI.
@MainActor
final class LifeLogExperience: ObservableObject {
    @Published private(set) var captures: [SavedCapture] = []
    @Published private(set) var returningSubject: SubjectUpdate?
    @Published private(set) var work: [LifeCommitment] = []
    @Published private(set) var calendarToday: [CalendarTodayItem] = []
    @Published private(set) var reviews: [SchoolReviewItem] = []
    @Published private(set) var areas: [LifeAreaLens] = []
    @Published private(set) var day: ProcessingDay?
    @Published private(set) var nextAction: WireValue?
    @Published private(set) var failures: [String: String] = [:]
    @Published private(set) var isRefreshing = false
    @Published private(set) var localAccessAllowed = true
    @Published private(set) var lastRefreshed: Date?
    @Published private(set) var questionRevision = UUID()
    func questionChoiceChanged() { questionRevision = UUID() }
    let store: ConfigurationStore
    let vault: LocalVault
    private let session: URLSession
    private var refreshAgain = false
    private var generation = UUID()
    private var accountIdentity: String?
    private var renewal: Task<AccountTokens, Error>?

    init(store: ConfigurationStore, vault: LocalVault = .shared, session: URLSession = .shared) {
        self.store = store; self.vault = vault; self.session = session
    }
    var api: LifeLogAPI { LifeLogAPI(configuration: store.configuration, session: session) }
    var signedIn: Bool { !store.configuration.bearerToken.isEmpty }
    var captureConnected: Bool { signedIn || !store.configuration.deviceAPIKey.isEmpty }
    var connectionID: String {
        let c = store.configuration
        return SHA256.hash(data: Data("\(c.serverURL)|\(c.bearerToken)|\(c.deviceAPIKey)".utf8))
            .map { String(format: "%02x", $0) }.joined()
    }
    var scopeIdentity: String { store.configuration.accountScope ?? store.configuration.serverURL + "#local" }

    var alertScope: String {
        SHA256.hash(data: Data(scopeIdentity.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    func clearRemoteState() {
        generation = UUID()
        returningSubject = nil
        captures = []; work = []; calendarToday = []; reviews = []; areas = []; day = nil; nextAction = nil
        failures = [:]; lastRefreshed = nil
    }
    func signIn(server: String, username: String, password: String) async throws {
        var configuration = store.configuration
        configuration.serverURL = server.trimmingCharacters(in: .whitespacesAndNewlines)
        configuration.bearerToken = ""; configuration.deviceAPIKey = ""
        let tokens = try await LifeLogAPI(configuration: configuration, session: session).signIn(username: username, password: password)
        configuration.bearerToken = tokens.accessToken; configuration.refreshToken = tokens.refreshToken
        let account = try await LifeLogAPI(configuration: configuration, session: session).account()
        configuration.accountID = account.id.uuidString; configuration.accountName = account.username
        guard let scope = configuration.accountScope else { throw APIError.unauthenticated }
        try await vault.bindAccount(scope)
        if scope == store.configuration.accountScope { configuration.deviceAPIKey = store.configuration.deviceAPIKey }
        clearRemoteState()
        store.configuration = configuration
    }
    func signOut() {
        renewal?.cancel(); renewal = nil
        clearRemoteState()
        var c = store.configuration
        c.bearerToken = ""; c.refreshToken = ""; c.deviceAPIKey = ""; c.accountID = ""; c.accountName = ""
        c.automaticCollectionEnabled = false
        c.enabledCapabilities = []
        store.configuration = c
    }
    func refreshSessionIfNeeded() async throws {
        guard store.configuration.sessionNeedsRenewal, !store.configuration.refreshToken.isEmpty else { return }
        if let renewal { _ = try await renewal.value; return }
        let old = store.configuration
        let task = Task { try await LifeLogAPI(configuration: old, session: session).renewSession() }
        renewal = task
        defer { renewal = nil }
        let tokens = try await task.value
        guard old.accountScope == store.configuration.accountScope,
              old.refreshToken == store.configuration.refreshToken else { return }
        var c = store.configuration
        c.bearerToken = tokens.accessToken; c.refreshToken = tokens.refreshToken
        store.configuration = c
    }
    func refresh() async {
        let identity = scopeIdentity
        if accountIdentity != identity { clearRemoteState(); accountIdentity = identity }
        localAccessAllowed = await vault.permitsAccount(store.configuration.accountScope)
        // An Inbox decision may finish after this refresh has already fetched work.
        guard !isRefreshing else { refreshAgain = true; return }
        refreshAgain = false
        isRefreshing = true
        let ticket = generation
        defer {
            isRefreshing = false
            if (refreshAgain || ticket != generation) && captureConnected { Task { await refresh() } }
        }
        guard captureConnected else { return }
        do { try await refreshSessionIfNeeded() }
        catch { failures["Account"] = error.localizedDescription; return }
        let client = api
        do {
            let values = try await client.savedCaptures()
            guard ticket == generation else { return }
            captures = values; failures["Saved captures"] = nil
        } catch { if ticket == generation { failures["Saved captures"] = error.localizedDescription } }
        guard signedIn, ticket == generation else { return }
        do {
            let value = try await client.workOverview()
            guard ticket == generation else { return }
            work = value.items; calendarToday = value.calendarToday ?? []; nextAction = value.nextAction; failures["Commitments"] = nil
        } catch { if ticket == generation { failures["Commitments"] = error.localizedDescription } }
        do {
            let values = try await client.pendingReviews()
            guard ticket == generation else { return }
            reviews = values; failures["Inbox"] = nil
        } catch { if ticket == generation { failures["Inbox"] = error.localizedDescription } }
        do {
            let values = try await client.lifeAreas()
            guard ticket == generation else { return }
            areas = values.filter(\.isActive); failures["Life Areas"] = nil
        } catch { if ticket == generation { failures["Life Areas"] = error.localizedDescription } }
        do {
            let value = try await client.dayUsage(.now)
            guard ticket == generation else { return }
            day = value; failures["Processing"] = nil
        } catch { if ticket == generation { failures["Processing"] = error.localizedDescription } }
        do {
            let subjects = try await client.recentSubjects()
            guard ticket == generation else { return }
            returningSubject = subjects.first
            failures["Recent memories"] = nil
        } catch {
            if ticket == generation {
                returningSubject = nil
                failures["Recent memories"] = error.localizedDescription
            }
        }
        if ticket == generation { lastRefreshed = .now }
    }
}
