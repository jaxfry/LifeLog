import BackgroundTasks
import Combine
import CoreMotion
import Foundation
import UIKit
import SwiftUI
import UserNotifications

@MainActor
final class AppModel: ObservableObject {
    let configurationStore: ConfigurationStore
    let experience: LifeLogExperience
    let syncEngine: SyncEngine
    let location: LocationCollector
    let motion: MotionCollector
    let health: HealthCollector
    let schedule: ScheduleCollector
    let audio: AudioRecorder
    let contacts: ContactsCollector
    let deviceState: DeviceStateCollector

    @Published private(set) var snapshot = VaultSnapshot(signals: [], artifacts: [])
    @Published var selectedTab: AppTab = .today
    @Published var showingSettings = false
    @Published var showingSchool = false
    @Published var showingQueue = false
    @Published var showingPrivacy = false
    @Published var lastCaptureError: String?
    @Published var exportedCapture: ExportedCapture?
    @Published private(set) var activeClassCapture: ActiveClassCapture?
    @Published private(set) var schoolToday: SchoolToday?
    @Published private(set) var schoolCourses: [SchoolCourse] = []
    @Published private(set) var schoolTerms: [SchoolTerm] = []
    @Published private(set) var schoolReviews: [SchoolReviewItem] = []
    @Published private(set) var schoolActivation: SchoolActivation?
    @Published var pendingPairing: PairingInvite?
    @Published var pairingError: String?
    @Published private(set) var schoolLoading = false

    private let vault = LocalVault.shared
    private var vaultObserver: AnyCancellable?
    private var collectorObservers: Set<AnyCancellable> = []
    private var started = false
    private var updatingAlerts = false
    private var updateAlertsAgain = false
    @Published private(set) var reminderWarning: String?
    @Published var linkedCommitment: LifeCommitment?

    init() {
        let store = ConfigurationStore()
        configurationStore = store
        experience = LifeLogExperience(store: store)
        syncEngine = SyncEngine(configurationStore: store)
        location = LocationCollector(rules: { store.privacyRules })
        motion = MotionCollector(rules: { store.privacyRules })
        health = HealthCollector(rules: { store.privacyRules })
        schedule = ScheduleCollector(rules: { store.privacyRules })
        audio = AudioRecorder()
        contacts = ContactsCollector(rules: { store.privacyRules })
        deviceState = DeviceStateCollector(rules: { store.privacyRules })
        [
            location.objectWillChange, motion.objectWillChange, health.objectWillChange,
            schedule.objectWillChange, audio.objectWillChange,
            contacts.objectWillChange, deviceState.objectWillChange, store.objectWillChange,
            syncEngine.objectWillChange
        ].forEach { publisher in
            publisher.sink { [weak self] _ in self?.objectWillChange.send() }
                .store(in: &collectorObservers)
        }
    }

    func start() {
        guard !started else { return }
        started = true
        if configurationStore.configuration.automaticCollectionEnabled {
            let enabled = configurationStore.configuration.enabledCapabilities
            if enabled.contains("device") { deviceState.start() }
            if enabled.contains("location") {
                location.start(precise: configurationStore.configuration.preciseLocationMode)
            }
            if enabled.contains("motion"), CMMotionActivityManager.authorizationStatus() == .authorized {
                motion.start()
            }
            Task {
                if enabled.contains("health") { await health.resume() }
                if !enabled.isDisjoint(with: ["calendar", "reminders"]) { await schedule.resume(sources: enabled) }
                if enabled.contains("contacts") { await contacts.resume() }
            }
        }
        syncEngine.start()
        vaultObserver = NotificationCenter.default.publisher(for: .lifeLogVaultChanged)
            .debounce(for: .milliseconds(150), scheduler: RunLoop.main)
            .sink { [weak self] _ in
                Task { @MainActor in await self?.refreshSnapshot() }
            }
        Task {
            await refreshSnapshot()
            await deliverPendingNotifications()
        }
    }

    func handleScenePhase(_ phase: ScenePhase) {
        switch phase {
        case .active:
            Task {
                // Seen the app: badge clears; reconcile re-sets it only
                // for alerts already due and still outstanding.
                try? await UNUserNotificationCenter.current().setBadgeCount(0)
                await refreshSnapshot()
                await syncEngine.syncNow()
                await deliverPendingNotifications()
                if configurationStore.configuration.automaticCollectionEnabled {
                    let enabled = configurationStore.configuration.enabledCapabilities
                    if !enabled.isDisjoint(with: ["calendar", "reminders"]) { await schedule.resume(sources: enabled) }
                }
            }
        case .background:
            syncEngine.scheduleProcessingTask()
        default:
            break
        }
    }

    func startRecording() async {
        do {
            try await vault.validateAccount(configurationStore.configuration.accountScope)
            await audio.start()
        } catch { lastCaptureError = error.localizedDescription }
    }

    /// Kinds switched on by the one plain "let this iPhone help" decision.
    /// Location, health and contacts stay opt-in, one by one, below it.
    static let defaultCollectorKinds: Set<String> = ["device", "calendar", "reminders", "motion"]

    func enableAutomaticCollection() async {
        guard !configurationStore.configuration.deviceAPIKey.isEmpty else { return }
        configurationStore.configuration.automaticCollectionEnabled = true
        if configurationStore.configuration.enabledCapabilities.isEmpty {
            configurationStore.configuration.enabledCapabilities = Self.defaultCollectorKinds
        }
        configurationStore.configuration.enabledCapabilities.insert("device")
        deviceState.start()
        let enabled = configurationStore.configuration.enabledCapabilities
        if enabled.contains("location") { location.start(precise: configurationStore.configuration.preciseLocationMode) }
        // First start is the OS permission ask; denied stays off quietly.
        if enabled.contains("motion"),
           CMMotionActivityManager.authorizationStatus() != .denied,
           CMMotionActivityManager.authorizationStatus() != .restricted { motion.start() }
        if enabled.contains("health") { await health.resume() }
        if !enabled.isDisjoint(with: ["calendar", "reminders"]) { await schedule.requestAndStart(sources: enabled) }
        if enabled.contains("contacts") { await contacts.resume() }
        await refreshSnapshot()
    }

    func pauseAutomaticCollection() async {
        configurationStore.configuration.automaticCollectionEnabled = false
        location.stop(); motion.stop(); schedule.stop(); contacts.stop(); deviceState.stop()
        await health.stop()
    }

    func toggleCapability(_ id: String) async {
        guard !configurationStore.configuration.deviceAPIKey.isEmpty else { return }
        guard canToggleCapability(id) else { return }
        configurationStore.configuration.automaticCollectionEnabled = true
        if isCapabilityEnabled(id) {
            switch id {
            case "location": location.stop()
            case "motion": motion.stop()
            case "health": await health.stop()
            case "calendar", "reminders":
                schedule.stop(source: id)
            case "contacts": contacts.stop()
            case "device": deviceState.stop()
            default: break
            }
            configurationStore.configuration.enabledCapabilities.remove(id)
            return
        }
        configurationStore.configuration.enabledCapabilities.insert(id)
        switch id {
        case "location": location.requestAndStart(precise: configurationStore.configuration.preciseLocationMode)
        case "motion": motion.start()
        case "health": await health.requestAndStart()
        case "calendar", "reminders":
            await schedule.requestAndStart(sources: configurationStore.configuration.enabledCapabilities)
        case "contacts": await contacts.requestAndStart()
        case "device": deviceState.start()
        default: break
        }
        await refreshSnapshot()
    }

    func isCapabilityEnabled(_ id: String) -> Bool {
        configurationStore.configuration.enabledCapabilities.contains(id)
    }

    func canToggleCapability(_ id: String) -> Bool {
        ["location", "motion", "health", "calendar", "reminders", "contacts", "device"].contains(id)
    }

    @discardableResult
    func saveNote(_ text: String, welcome: Bool = false, helperAssisted: Bool = false) async -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        do {
            try await vault.validateAccount(configurationStore.configuration.accountScope)
            if let activeClassCapture {
                let temporary = FileManager.default.temporaryDirectory
                    .appendingPathComponent("\(UUID().uuidString).txt")
                try Data(trimmed.utf8).write(to: temporary, options: .atomic)
                defer { try? FileManager.default.removeItem(at: temporary) }
                _ = try await vault.preserveArtifact(
                    sourceURL: temporary,
                    kind: .note,
                    mimeType: "text/plain",
                    intent: "class_capture",
                    context: [
                        "capture_bundle_id": activeClassCapture.bundleID.uuidString,
                        "course_section_id": activeClassCapture.courseSectionID.uuidString,
                        "class_meeting_id": activeClassCapture.classMeetingID?.uuidString ?? "",
                        "course_name": activeClassCapture.courseName,
                        "offset_seconds": String(activeClassCapture.elapsed),
                        "bundle_role": "class_note"
                    ],
                    captureID: activeClassCapture.bundleID
                )
            } else {
                try await vault.append(
                    kind: .note,
                    payload: ["text": trimmed, "source": welcome ? "welcome" : "ios_quick_note",
                          "welcome_draft": welcome ? "true" : "false",
                          "helper_assisted": helperAssisted ? "true" : "false",
                          "timezone": TimeZone.current.identifier],
                    origin: "lifelog-note",
                    privacyRules: configurationStore.privacyRules
                )
            }
            await refreshSnapshot()
            Task { await syncEngine.syncNow() }
            return true
        } catch {
            lastCaptureError = "The note could not be made safe locally: \(error.localizedDescription)"
            return false
        }
    }

    @discardableResult
    func preserveImportedFile(_ url: URL, kind: SignalKind, mimeType: String,
                              welcome: Bool = false, helperAssisted: Bool = false) async -> UUID? {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }
        do {
            try await vault.validateAccount(configurationStore.configuration.accountScope)
            var context: [String: String] = welcome
                ? ["welcome_draft": "true",
                   "helper_assisted": helperAssisted ? "true" : "false",
                   "input": kind == .photo ? "photo" : "file"]
                : [:]
            var captureID = UUID()
            var intent = welcome ? "welcome_draft" : "user_import"
            if let activeClassCapture {
                captureID = activeClassCapture.bundleID
                intent = "class_capture"
                context = [
                    "capture_bundle_id": activeClassCapture.bundleID.uuidString,
                    "course_section_id": activeClassCapture.courseSectionID.uuidString,
                    "class_meeting_id": activeClassCapture.classMeetingID?.uuidString ?? "",
                    "course_name": activeClassCapture.courseName,
                    "offset_seconds": String(activeClassCapture.elapsed),
                    "bundle_role": kind == .photo ? "class_photo" : "class_file"
                ]
            }
            let saved = try await vault.preserveArtifact(
                sourceURL: url,
                kind: kind,
                mimeType: mimeType,
                intent: intent,
                context: context,
                captureID: captureID
            )
            await refreshSnapshot()
            Task { await syncEngine.syncNow() }
            return saved.id
        } catch {
            lastCaptureError = "The file could not be made safe locally: \(error.localizedDescription)"
            return nil
        }
    }

    func excludeRecent() async {
        do {
            let artifacts = try await vault.excludeRecent(minutes: 15)
            await BackgroundUploadManager.shared.cancel(artifactIDs: Set(artifacts.map(\.id)))
            let api = LifeLogAPI(configuration: configurationStore.configuration)
            for captureID in Set(artifacts.compactMap(\.serverCaptureID)) {
                try? await api.cancelCapture(captureID)
            }
            await refreshSnapshot()
        } catch {
            lastCaptureError = "The recent buffer could not be updated: \(error.localizedDescription)"
        }
    }

    @discardableResult
    func excludeCaptureBundle(_ artifact: BufferedArtifact) async -> Bool {
        do {
            let changed = try await vault.excludeCaptureBundle(artifact.captureID, deleteLocal: false)
            await BackgroundUploadManager.shared.cancel(artifactIDs: Set(changed.map(\.id)))
            if let serverID = artifact.serverCaptureID {
                try await LifeLogAPI(configuration: configurationStore.configuration).excludeCapture(serverID)
            }
            await refreshSnapshot()
            return true
        } catch {
            lastCaptureError = "The capture could not be excluded: \(error.localizedDescription)"
            return false
        }
    }

    @discardableResult
    func deleteCaptureBundle(_ artifact: BufferedArtifact) async -> Bool {
        do {
            if let serverID = artifact.serverCaptureID {
                try await LifeLogAPI(configuration: configurationStore.configuration).deleteCapture(serverID)
            }
            let changed = try await vault.excludeCaptureBundle(artifact.captureID, deleteLocal: true)
            await BackgroundUploadManager.shared.cancel(artifactIDs: Set(changed.map(\.id)))
            await refreshSnapshot()
            await refreshSchool()
            return true
        } catch {
            lastCaptureError = "The capture could not be deleted everywhere: \(error.localizedDescription)"
            return false
        }
    }

    func exportCaptureBundle(_ artifact: BufferedArtifact) async {
        guard let serverID = artifact.serverCaptureID else {
            lastCaptureError = "Finish uploading this capture before exporting its server evidence."
            return
        }
        do {
            let url = try await LifeLogAPI(configuration: configurationStore.configuration)
                .exportCapture(serverID)
            exportedCapture = ExportedCapture(url: url)
        } catch {
            lastCaptureError = "The capture export could not be prepared: \(error.localizedDescription)"
        }
    }

    func addCurrentPrivatePlace(name: String) {
        guard let current = location.lastLocation else { return }
        configurationStore.privacyRules.privateGeofences.append(
            PrivateGeofence(
                id: UUID(),
                name: name.isEmpty ? "Private place" : name,
                latitude: current.coordinate.latitude,
                longitude: current.coordinate.longitude,
                radiusMeters: 100
            )
        )
    }

    func refreshSnapshot() async {
        guard await vault.permitsAccount(configurationStore.configuration.accountScope) else {
            snapshot = VaultSnapshot(signals: [], artifacts: [])
            return
        }
        snapshot = await vault.snapshot()
    }

    /// Guest/welcome drafts kept in the vault (CJ parity): tagged at
    /// capture, retained encrypted before any receipt, ingested by the
    /// normal exactly-once sync once sign-in binds the vault.
    var welcomeArtifacts: [BufferedArtifact] {
        snapshot.artifacts.filter { $0.context["welcome_draft"] == "true" }
    }
    var welcomeNotes: [BufferedSignal] {
        snapshot.signals.filter { $0.payload["welcome_draft"] == "true" }
    }
    var welcomeState: WelcomeDraftState {
        let pending: Set<QueueState> = [.locallyCommitted, .redacted, .queued,
                                        .uploading, .processing, .retrying, .failed]
        let waiting = welcomeArtifacts.contains { pending.contains($0.state) }
            || welcomeNotes.contains { pending.contains($0.state) }
        let failed = welcomeArtifacts.contains { $0.state == .failed }
            || welcomeNotes.contains { $0.state == .failed }
        let saved = welcomeArtifacts.contains { $0.state == .serverVerified }
            || welcomeNotes.contains { $0.state == .serverVerified }
        return WelcomeDraftState.derive(
            hasWaiting: waiting, hasSaved: saved, hasFailed: failed)
    }

    /// The only unsaved exit, and only before connect: two-step in UI,
    /// removes tagged bytes/words from the vault for good. Refused
    /// once anything may have reached the server.
    @discardableResult
    func discardWelcomeDrafts() async -> Bool {
        guard !experience.captureConnected,
              welcomeArtifacts.allSatisfy({ $0.serverCaptureID == nil }) else {
            return false
        }
        do {
            try await vault.discardWelcomeDrafts()
            await refreshSnapshot()
            return true
        } catch {
            lastCaptureError = "This iPhone could not throw that away. It is still kept here."
            return false
        }
    }

    func reportCaptureError(_ message: String) {
        lastCaptureError = message
    }

    /// School is inferred, never set up. Refresh is best-effort: a
    /// server without school (or before AU) simply yields no school
    /// surface, not an error the user must fix.
    func refreshSchool() async {
        guard !configurationStore.configuration.bearerToken.isEmpty else { return }
        schoolLoading = true
        defer { schoolLoading = false }
        let api = LifeLogAPI(configuration: configurationStore.configuration)
        schoolActivation = try? await api.schoolActivation() ?? nil
        schoolToday = try? await api.schoolToday()
        schoolCourses = (try? await api.schoolCourses()) ?? []
        schoolTerms = (try? await api.schoolTerms()) ?? []
        schoolReviews = (try? await api.pendingReviews()) ?? []
        await deliverPendingNotifications()
    }

    /// True when school should show as a place in this life: ratified,
    /// or legacy school data already exists (never stranded).
    var schoolIsPartOfLife: Bool {
        schoolActivation?.isActive == true
            || !schoolTerms.isEmpty || !schoolCourses.isEmpty
            || !(schoolToday?.openWork.isEmpty ?? true)
    }

    func addSchoolCourse(name: String, code: String, room: String) async -> Bool {
        do {
            _ = try await LifeLogAPI(configuration: configurationStore.configuration)
                .createSchoolCourse(
                    termID: schoolTerms.first?.id, name: name, code: code, room: room)
            await refreshSchool()
            return true
        } catch {
            lastCaptureError = "The course could not be saved: \(error.localizedDescription)"
            return false
        }
    }

    /// Title is the only requirement. No course, no estimate: LifeLog
    /// files it and inference sorts out the rest.
    func addSchoolWork(
        courseID: UUID?,
        title: String,
        kind: String = "assignment",
        dueAt: Date? = nil
    ) async -> Bool {
        do {
            _ = try await LifeLogAPI(configuration: configurationStore.configuration)
                .createSchoolWork(
                    courseID: courseID, title: title, kind: kind, dueAt: dueAt)
            await refreshSchool()
            return true
        } catch {
            lastCaptureError = "That couldn't be saved. Try again."
            return false
        }
    }

    private static func isoDay(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone.current
        formatter.dateFormat = "yyyy-MM-dd"
        return formatter.string(from: date)
    }

    func addMeetingPattern(
        courseID: UUID,
        weekday: Int,
        startsAt: String,
        endsAt: String
    ) async -> Bool {
        let today = Self.isoDay(.now)
        do {
            try await LifeLogAPI(configuration: configurationStore.configuration)
                .createMeetingPattern(
                    courseID: courseID,
                    weekday: weekday,
                    startsAt: startsAt,
                    endsAt: endsAt,
                    effectiveFrom: schoolTerms.first?.startsOn ?? today,
                    effectiveUntil: schoolTerms.first?.endsOn
                        ?? Self.isoDay(.now.addingTimeInterval(365 * 86_400))
                )
            await refreshSchool()
            return true
        } catch {
            lastCaptureError = "That class time could not be saved: \(error.localizedDescription)"
            return false
        }
    }

    func decideSchoolReview(_ item: SchoolReviewItem, decision: String) async {
        do {
            try await LifeLogAPI(configuration: configurationStore.configuration)
                .decideReview(item.id, decision: decision)
            await refreshSchool()
        } catch {
            lastCaptureError = "That review decision could not be saved: \(error.localizedDescription)"
        }
    }

    func startClassCapture(course: SchoolCourse, meeting: SchoolClassMeeting? = nil) async {
        guard !audio.isRecording else { return }
        let capture = ActiveClassCapture(
            bundleID: UUID(),
            courseSectionID: course.id,
            classMeetingID: meeting?.id,
            courseName: course.displayName,
            startedAt: .now
        )
        activeClassCapture = capture
        await audio.start(
            context: [
                "capture_bundle_id": capture.bundleID.uuidString,
                "course_section_id": course.id.uuidString,
                "class_meeting_id": meeting?.id.uuidString ?? "",
                "course_name": course.displayName,
                "intent": "class_capture",
                "bundle_role": "class_audio"
            ],
            captureID: capture.bundleID
        )
        if !audio.isRecording { activeClassCapture = nil }
    }

    func finishClassCapture() async {
        await audio.stop()
        activeClassCapture = nil
        await refreshSnapshot()
        await syncEngine.syncNow()
    }

    func completeSchoolWork(_ commitmentID: UUID) async {
        do {
            let api = LifeLogAPI(configuration: configurationStore.configuration)
            try await api.completeSchoolCommitment(commitmentID)
            await refreshSchool()
        } catch {
            lastCaptureError = "Schoolwork could not be completed: \(error.localizedDescription)"
        }
    }

    /// Replay queued snooze/dismiss actions for the current account, in
    /// tap order. Success and terminal refusals (409 closed work, 404
    /// gone, 422) dequeue — refusals surface in `reminderWarning`;
    /// transient failures (offline, 5xx, signed out) keep the action
    /// queued for the next reconcile and stop, preserving order.
    /// Returns how many actions remain queued for this account.
    @discardableResult
    func replayPendingNotificationActions() async -> Int {
        guard experience.signedIn else {
            return PendingNotificationActionQueue.pending(
                scope: experience.alertScope).count
        }
        let scope = experience.alertScope
        for action in PendingNotificationActionQueue.pending(scope: scope) {
            do {
                switch action.kind {
                case .snooze:
                    try await experience.api.snoozeNotification(
                        action.notificationID,
                        minutes: action.minutes ?? 10,
                        idempotencyKey: action.idempotencyKey
                            ?? "snooze:\(action.notificationID.uuidString):\(action.minutes ?? 10)")
                case .dismiss:
                    try await experience.api.dismissNotification(action.notificationID)
                }
                PendingNotificationActionQueue.remove(action)
            } catch APIError.httpStatus(let status, _) where [404, 409, 422].contains(status) {
                PendingNotificationActionQueue.remove(action)
                reminderWarning = action.kind == .snooze
                    ? "That reminder was already closed, so the snooze didn't apply."
                    : "That reminder was already gone, so the dismiss didn't apply."
            } catch {
                break
            }
        }
        return PendingNotificationActionQueue.pending(scope: scope).count
    }

    func deliverPendingNotifications(requestAuthorization: Bool = true) async {
        guard !updatingAlerts else { updateAlertsAgain = true; return }
        updatingAlerts = true
        defer { updatingAlerts = false }
        repeat {
            updateAlertsAgain = false
            await reconcileAlerts(requestAuthorization: requestAuthorization)
        } while updateAlertsAgain
    }

    private func reconcileAlerts(requestAuthorization: Bool = true) async {
        let center = UNUserNotificationCenter.current()
        let identity = experience.connectionID
        let requests = await center.pendingNotificationRequests()
        guard identity == experience.connectionID else { return }
        let managed = requests.compactMap { request -> ScheduledAlert? in
            let content = request.content
            let info = content.userInfo
            guard info["lifelog_notification_id"] != nil else { return nil }
            return ScheduledAlert(id: request.identifier, scope: info["lifelog_scope"] as? String,
                                  scheduledAt: info["lifelog_scheduled_at"] as? Double,
                                  title: content.title, body: content.body, link: info["deep_link"] as? String,
                                  category: content.categoryIdentifier)
        }
        let scope = experience.signedIn ? experience.alertScope : nil
        let previousAccount = managed.filter { $0.shouldRemove(scope: scope, retained: nil, now: .now) }
        center.removePendingNotificationRequests(withIdentifiers: previousAccount.map(\.id))
        guard let scope else { reminderWarning = nil; linkedCommitment = nil; return }
        // Replay queued snooze/dismiss taps before fetching the schedule,
        // so a replayed snooze row is in the schedule we are about to
        // reconcile and gets scheduled locally in the same pass.
        let unreplayedActions = await replayPendingNotificationActions()
        guard identity == experience.connectionID else { return }
        do {
            let api = experience.api
            // Only reconcile against a successful, complete device queue. Offline
            // failures must preserve the alarms that are already on this phone.
            let fetched = try await api.deviceSchedule()
            let schedule = fetched.notifications
            guard identity == experience.connectionID else { return }
            // Alerts iOS already delivered fired on this phone; report them so
            // the server ledger can tell fired from merely presumed-fired.
            for delivered in await center.deliveredNotifications() {
                guard identity == experience.connectionID else { return }
                let info = delivered.request.content.userInfo
                guard info["lifelog_scope"] as? String == scope,
                      let raw = info["lifelog_notification_id"] as? String,
                      let firedID = UUID(uuidString: raw) else { continue }
                try? await api.reportNotificationFired(firedID)
            }
            // Truncated fetch: retained set is incomplete, so prune
            // nothing (retained: nil) — unknown is not gone. Fetched
            // alerts still schedule/ack below.
            let retained: Set<String>? = fetched.truncated
                ? nil : Set(schedule.map { $0.id.uuidString })
            let stale = managed.filter { $0.shouldRemove(scope: scope, retained: retained, now: .now) }
            center.removePendingNotificationRequests(withIdentifiers: stale.map(\.id))
            // Unreplayed taps stay visible, never silently pending.
            reminderWarning = unreplayedActions > 0
                ? "A snooze or dismiss from earlier hasn't reached LifeLog yet. It will retry when you're back online."
                : nil
            if let primaryName = api.alertsSuppressedPrimaryName {
                // Secondary phone: schedule is empty by design and the
                // prune above removed duplicate local alerts. Say where
                // alerts go instead of silently never buzzing.
                reminderWarning = "Reminder alerts go to \(primaryName), your primary phone. This phone won't buzz for reminders."
            }
            // Ask even when the schedule is currently empty (foreground
            // only): waiting for the first non-empty fetch meant some
            // users were never asked until an alert was already due.
            if await center.notificationSettings().authorizationStatus == .notDetermined {
                // Background processing cannot present the authorization
                // prompt; leave alerts unacked (server keeps reporting
                // awaiting_phone_sync) until the app is opened.
                guard requestAuthorization else {
                    if !schedule.isEmpty {
                        reminderWarning = "Allow notifications for LifeLog in iPhone Settings to receive alerts."
                    }
                    return
                }
                _ = try await center.requestAuthorization(options: [.alert, .badge, .sound])
            }
            let authorization = await center.notificationSettings().authorizationStatus
            guard authorization != .denied else {
                reminderWarning = "Allow notifications for LifeLog in iPhone Settings to receive alerts."
                return
            }
            if authorization == .authorized || authorization == .provisional
                || authorization == .ephemeral {
                // APNs registration (CH2): harmless without the Push
                // capability/team — didFailToRegister just leaves local
                // alerts as the only channel, exactly as before.
                UIApplication.shared.registerForRemoteNotifications()
            }
            // Badge = alerts already due and outstanding; future alerts
            // don't badge, and foregrounding clears it (handleScenePhase).
            let dueCount = schedule.filter { $0.scheduledFor <= .now }.count
            try? await center.setBadgeCount(dueCount)
            guard !schedule.isEmpty else { return }
            for notification in schedule {
                guard identity == experience.connectionID else { return }
                let content = UNMutableNotificationContent()
                content.title = notification.title
                content.body = notification.body ?? ""
                content.sound = .default
                content.categoryIdentifier = LifeLogNotificationCategory.reminder
                content.userInfo = [
                    "lifelog_notification_id": notification.id.uuidString,
                    "lifelog_scope": scope,
                    "lifelog_scheduled_at": notification.scheduledFor.timeIntervalSince1970,
                    "deep_link": notification.deepLink ?? "lifelog://today"
                ]
                let delay = max(notification.scheduledFor.timeIntervalSinceNow, 1)
                let trigger = UNTimeIntervalNotificationTrigger(timeInterval: delay, repeats: false)
                let request = UNNotificationRequest(identifier: notification.id.uuidString,
                                                    content: content, trigger: trigger)
                do {
                    if !managed.contains(where: { $0.matches(notification, scope: scope) }) {
                        try await center.add(request)
                    }
                    guard identity == experience.connectionID else { updateAlertsAgain = true; return }
                    // Ack every alert scheduled locally, including
                    // delivered rows re-offered to this install: the
                    // server tracks acks per client (idempotently), and
                    // an unacked re-offer would late-fire again on the
                    // next reconcile.
                    try await api.acknowledgeNotification(notification.id)
                } catch {
                    reminderWarning = "Some alerts could not sync. Refresh to retry."
                }
            }
        } catch {
            reminderWarning = "Couldn’t sync reminders. Previously scheduled alerts remain on this phone."
        }
    }

    /// Store a redeemed pairing: this phone can now upload captures.
    /// Pairing mints a device key, not an account session, so shared
    /// memory still asks for sign-in — said plainly in the pairing UI.
    func applyPairing(_ redeemed: PairingRedeemed) -> Bool {
        var configuration = configurationStore.configuration
        let origin = redeemed.origin.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if !configuration.bearerToken.isEmpty,
           configuration.serverURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")) != origin {
            pairingError = "This phone is signed in to a different LifeLog. "
                + "Sign out first, then pair again."
            return false
        }
        configuration.serverURL = origin
        configuration.deviceAPIKey = redeemed.apiKey
        configurationStore.configuration = configuration
        // pendingPairing stays set until the pairing sheet dismisses
        // itself, so the "paired" confirmation can actually be read.
        pairingError = nil
        Task {
            await refreshSnapshot()
            await syncEngine.syncNow()
            await experience.refresh()
        }
        return true
    }

    func openDeepLink(_ url: URL) {
        guard url.scheme == "lifelog" else { return }
        switch url.host {
        case "pair":
            do {
                pendingPairing = try PairingInvite.parse(url)
                pairingError = nil
            } catch {
                pairingError = error.localizedDescription
            }
        case "commitments":
            selectedTab = .today
            guard let id = UUID(uuidString: url.lastPathComponent) else { return }
            Task {
                await experience.refresh()
                linkedCommitment = experience.work.first(where: { $0.id == id })
            }
        case "school":
            showingSchool = true
            Task { await refreshSchool() }
        case "capture":
            selectedTab = .capture
        case "assistant":
            selectedTab = .assistant
        default:
            selectedTab = .today
        }
    }

    var capabilities: [CapabilityStatus] {
        [
            CapabilityStatus(id: "location", name: "Location & visits", detail: "Significant changes, visits, and optional precise background trails", symbol: "location.fill", state: location.state),
            CapabilityStatus(id: "motion", name: "Motion & steps", detail: "Walking, cycling, running, driving, stationary time, and backfill", symbol: "figure.walk.motion", state: motion.state),
            CapabilityStatus(id: "health", name: "Health", detail: HealthCollector.hasHealthKitEntitlement() ? "Sleep, workouts, steps, heart rate, distance, and energy" : "Needs the HealthKit entitlement; this sideloaded build does not have it", symbol: "heart.fill", state: health.state),
            CapabilityStatus(id: "calendar", name: "Calendar", detail: "Events and planned-versus-actual context", symbol: "calendar", state: schedule.calendarState),
            CapabilityStatus(id: "reminders", name: "Reminders", detail: "Commitments, due dates, and completion changes", symbol: "checklist", state: schedule.reminderState),
            CapabilityStatus(id: "audio", name: "Background audio", detail: "Continues while locked after you explicitly begin recording", symbol: "waveform", state: .available),
            CapabilityStatus(id: "contacts", name: "Contacts", detail: "User-approved identity resolution without making Contacts source truth", symbol: "person.2.fill", state: contacts.state),
            CapabilityStatus(id: "device", name: "Device context", detail: "Battery, charging, low-power mode, thermal state, and network transitions", symbol: "iphone.gen3", state: deviceState.state),
            CapabilityStatus(id: "screen-time", name: "Screen Time", detail: "Requires Apple's Family Controls entitlement even when sideloaded", symbol: "hourglass", state: .limited)
        ]
    }
}

enum AppTab: Hashable { case today, memories, capture, assistant }

extension Notification.Name {
    static let lifeLogDeepLink = Notification.Name("LifeLogDeepLink")
}

// Identifiers live in PendingNotificationActions.swift (Foundation-only,
// core target); registration needs UserNotifications, so it stays here.
extension LifeLogNotificationCategory {
    static func register() {
        let category = UNNotificationCategory(
            identifier: reminder,
            actions: [
                UNNotificationAction(identifier: snooze10, title: "Snooze 10 min", options: []),
                UNNotificationAction(identifier: snooze60, title: "Snooze 1 hour", options: []),
                UNNotificationAction(identifier: dismiss, title: "Dismiss", options: [.destructive]),
            ],
            intentIdentifiers: [],
            options: [.customDismissAction]
        )
        UNUserNotificationCenter.current().setNotificationCategories([category])
    }
}

/// Lock-backed store for background URL-session completion handlers
/// (Swift 6: a bare static dictionary is not concurrency-safe).
final class BackgroundCompletionHandlers: @unchecked Sendable {
    static let shared = BackgroundCompletionHandlers()
    private let lock = NSLock()
    private var handlers: [String: () -> Void] = [:]
    func set(_ handler: @escaping () -> Void, for identifier: String) {
        lock.lock(); defer { lock.unlock() }
        handlers[identifier] = handler
    }
    func take(_ identifier: String) -> (() -> Void)? {
        lock.lock(); defer { lock.unlock() }
        return handlers.removeValue(forKey: identifier)
    }
}

final class LifeLogAppDelegate: NSObject, UIApplicationDelegate, @preconcurrency UNUserNotificationCenterDelegate {

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        LifeLogNotificationCategory.register()
        BGTaskScheduler.shared.register(forTaskWithIdentifier: "com.lifelog.ios.processing", using: nil) { task in
            // BGTask is not Sendable; box it explicitly for the hop.
            let boxed = UncheckedSendableBox(task)
            Task { @MainActor in
                guard let processing = boxed.value as? BGProcessingTask,
                      let model = LifeLogApp.sharedModel else {
                    boxed.value.setTaskCompleted(success: false)
                    return
                }
                model.syncEngine.handleBackgroundProcessing(processing) {
                    await model.deliverPendingNotifications(requestAuthorization: false)
                }
            }
        }
        return true
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound, .list])
        reportFired(notification)
    }

    private func reportFired(_ notification: UNNotification) {
        guard let raw = notification.request.content.userInfo["lifelog_notification_id"] as? String,
              let id = UUID(uuidString: raw) else { return }
        Task { @MainActor in
            guard let model = LifeLogApp.sharedModel, model.experience.signedIn else { return }
            try? await model.experience.api.reportNotificationFired(id)
        }
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        defer { completionHandler() }
        reportFired(response.notification)
        let rawID = response.notification.request.content.userInfo["lifelog_notification_id"] as? String
        switch response.actionIdentifier {
        case LifeLogNotificationCategory.snooze10, LifeLogNotificationCategory.snooze60:
            guard let rawID, let id = UUID(uuidString: rawID) else { return }
            let minutes = response.actionIdentifier == LifeLogNotificationCategory.snooze10 ? 10 : 60
            // Stable idempotency key: alert row + action + its scheduled
            // time (from userInfo), NOT the delivery timestamp — two
            // taps straddling a second boundary used to mint different
            // keys and duplicate snooze rows. The server also dedupes
            // within a 2-minute window regardless of key.
            let info = response.notification.request.content.userInfo
            let scheduledAt = (info["lifelog_scheduled_at"] as? Double).map { Int($0) }
            let key = scheduledAt.map { "snooze:\(id.uuidString):\(minutes):\($0)" }
                ?? "snooze:\(id.uuidString):\(minutes)"
            // Queue first, network second: an offline tap must replay on
            // the next reconcile, never silently vanish. Scope comes
            // from the alert itself so a signed-out tap still queues
            // against the account that scheduled it.
            let action = PendingNotificationAction(
                kind: .snooze, notificationID: id, minutes: minutes,
                idempotencyKey: key,
                scope: info["lifelog_scope"] as? String ?? "",
                queuedAt: .now)
            PendingNotificationActionQueue.enqueue(action)
            Task { @MainActor in
                guard let model = LifeLogApp.sharedModel else { return }
                await model.replayPendingNotificationActions()
                // Reconcile so the snooze alert is scheduled locally now,
                // not whenever the app next opens.
                await model.deliverPendingNotifications(requestAuthorization: false)
            }
            return
        case LifeLogNotificationCategory.dismiss, UNNotificationDismissActionIdentifier:
            guard let rawID, let id = UUID(uuidString: rawID) else { return }
            let info = response.notification.request.content.userInfo
            let action = PendingNotificationAction(
                kind: .dismiss, notificationID: id, minutes: nil,
                idempotencyKey: nil,
                scope: info["lifelog_scope"] as? String ?? "",
                queuedAt: .now)
            PendingNotificationActionQueue.enqueue(action)
            Task { @MainActor in
                guard let model = LifeLogApp.sharedModel else { return }
                await model.replayPendingNotificationActions()
                // Reconcile so the dismissed alert's local copy goes now,
                // not whenever the app next opens (snooze already did).
                await model.deliverPendingNotifications(requestAuthorization: false)
            }
            return
        default:
            break
        }
        guard let value = response.notification.request.content.userInfo["deep_link"] as? String,
              let url = URL(string: value) else { return }
        Task { @MainActor in
            NotificationCenter.default.post(name: .lifeLogDeepLink, object: url)
        }
    }

    // APNs (CH2): token forward + silent-push reconcile. Delivery itself
    // needs a paid team, entitlement provisioning and a real device —
    // none of that is claimed by this code existing.
    func application(
        _ application: UIApplication,
        didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
    ) {
        let hex = deviceToken.map { String(format: "%02x", $0) }.joined()
        #if DEBUG
        let environment = "sandbox"
        #else
        let environment = "production"
        #endif
        LifeLogAPI.storePushToken(
            hex, environment: environment,
            bundleID: Bundle.main.bundleIdentifier ?? "com.lifelog.ios")
        Task { @MainActor in
            // Forward the fresh token to the server promptly.
            await LifeLogApp.sharedModel?.experience.api
                .ensureNotificationDeviceRegistered()
        }
    }

    func application(
        _ application: UIApplication,
        didFailToRegisterForRemoteNotificationsWithError error: Error
    ) {
        // No push capability/team/device: local alerts remain the
        // channel. Nothing user-facing to fix in-app.
    }

    func application(
        _ application: UIApplication,
        didReceiveRemoteNotification userInfo: [AnyHashable: Any],
        fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void
    ) {
        Task { @MainActor in
            guard let model = LifeLogApp.sharedModel else {
                completionHandler(.noData)
                return
            }
            await model.deliverPendingNotifications(requestAuthorization: false)
            completionHandler(.newData)
        }
    }

    func application(
        _ application: UIApplication,
        handleEventsForBackgroundURLSession identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        _ = BackgroundUploadManager.shared
        BackgroundCompletionHandlers.shared.set(completionHandler, for: identifier)
    }
}
