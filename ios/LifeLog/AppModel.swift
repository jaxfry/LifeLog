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
    @Published private(set) var schoolReadiness: SchoolReadiness?
    @Published private(set) var schoolLoading = false
    @Published private(set) var activeFocus: SchoolFocusSession?
    @Published private(set) var activeFocusItem: SchoolWorkItem?

    private let vault = LocalVault.shared
    private var vaultObserver: AnyCancellable?
    private var collectorObservers: Set<AnyCancellable> = []
    private var started = false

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

    func enableAutomaticCollection() async {
        guard !configurationStore.configuration.deviceAPIKey.isEmpty else { return }
        configurationStore.configuration.automaticCollectionEnabled = true
        configurationStore.configuration.enabledCapabilities.insert("device")
        deviceState.start()
        let enabled = configurationStore.configuration.enabledCapabilities
        if enabled.contains("location") { location.start(precise: configurationStore.configuration.preciseLocationMode) }
        if enabled.contains("motion"), CMMotionActivityManager.authorizationStatus() == .authorized { motion.start() }
        if enabled.contains("health") { await health.resume() }
        if !enabled.isDisjoint(with: ["calendar", "reminders"]) { await schedule.resume(sources: enabled) }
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
    func saveNote(_ text: String) async -> Bool {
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
                    payload: ["text": trimmed, "source": "ios_quick_note", "timezone": TimeZone.current.identifier],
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
    func preserveImportedFile(_ url: URL, kind: SignalKind, mimeType: String) async -> Bool {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }
        do {
            try await vault.validateAccount(configurationStore.configuration.accountScope)
            var context: [String: String] = [:]
            var captureID = UUID()
            var intent = "user_import"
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
            _ = try await vault.preserveArtifact(
                sourceURL: url,
                kind: kind,
                mimeType: mimeType,
                intent: intent,
                context: context,
                captureID: captureID
            )
            await refreshSnapshot()
            Task { await syncEngine.syncNow() }
            return true
        } catch {
            lastCaptureError = "The file could not be made safe locally: \(error.localizedDescription)"
            return false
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

    func reportCaptureError(_ message: String) {
        lastCaptureError = message
    }

    func refreshSchool() async {
        guard !configurationStore.configuration.bearerToken.isEmpty else { return }
        schoolLoading = true
        defer { schoolLoading = false }
        do {
            let api = LifeLogAPI(configuration: configurationStore.configuration)
            async let today = api.schoolToday()
            async let courses = api.schoolCourses()
            async let terms = api.schoolTerms()
            async let reviews = api.pendingReviews()
            async let readiness = api.schoolReadiness()
            schoolToday = try await today
            schoolCourses = try await courses
            schoolTerms = try await terms
            schoolReviews = try await reviews
            schoolReadiness = try await readiness
            await deliverPendingNotifications()
        } catch {
            lastCaptureError = "School could not refresh: \(error.localizedDescription)"
        }
    }

    func setupSchool(
        name: String,
        startsOn: String,
        endsOn: String,
        capacityMinutes: Int,
        quietStart: String,
        quietEnd: String,
        recordingPermissionAcknowledged: Bool
    ) async -> Bool {
        do {
            let api = LifeLogAPI(configuration: configurationStore.configuration)
            _ = try await api.setupSchool(
                name: name,
                startsOn: startsOn,
                endsOn: endsOn,
                recordingPermissionAcknowledged: recordingPermissionAcknowledged
            )
            try await api.saveSchoolPlanningProfile(
                capacityMinutes: capacityMinutes,
                quietStart: quietStart,
                quietEnd: quietEnd
            )
            await refreshSchool()
            return true
        } catch {
            lastCaptureError = "School setup could not be saved: \(error.localizedDescription)"
            return false
        }
    }

    func addSchoolCourse(name: String, code: String, room: String) async -> Bool {
        guard let term = schoolTerms.first else { return false }
        do {
            _ = try await LifeLogAPI(configuration: configurationStore.configuration)
                .createSchoolCourse(termID: term.id, name: name, code: code, room: room)
            await refreshSchool()
            return true
        } catch {
            lastCaptureError = "The course could not be saved: \(error.localizedDescription)"
            return false
        }
    }

    func addSchoolWork(
        courseID: UUID,
        title: String,
        kind: String,
        dueAt: Date?,
        estimateMinutes: Int?
    ) async -> Bool {
        do {
            _ = try await LifeLogAPI(configuration: configurationStore.configuration)
                .createSchoolWork(
                    courseID: courseID,
                    title: title,
                    kind: kind,
                    dueAt: dueAt,
                    estimateMinutes: estimateMinutes
                )
            await refreshSchool()
            return true
        } catch {
            lastCaptureError = "The schoolwork could not be saved: \(error.localizedDescription)"
            return false
        }
    }

    func addMeetingPattern(
        courseID: UUID,
        weekday: Int,
        startsAt: String,
        endsAt: String
    ) async -> Bool {
        guard let term = schoolTerms.first else { return false }
        do {
            try await LifeLogAPI(configuration: configurationStore.configuration)
                .createMeetingPattern(
                    courseID: courseID,
                    weekday: weekday,
                    startsAt: startsAt,
                    endsAt: endsAt,
                    effectiveFrom: term.startsOn,
                    effectiveUntil: term.endsOn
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

    func startFocus(_ item: SchoolWorkItem, minutes: Int = 25) async {
        do {
            let api = LifeLogAPI(configuration: configurationStore.configuration)
            activeFocus = try await api.startSchoolFocus(commitmentID: item.commitment.id, plannedMinutes: minutes)
            activeFocusItem = item
        } catch {
            lastCaptureError = "Focus could not start: \(error.localizedDescription)"
        }
    }

    func finishFocus(status: String = "completed", completeCommitment: Bool = false) async {
        guard let activeFocus else { return }
        do {
            let api = LifeLogAPI(configuration: configurationStore.configuration)
            _ = try await api.finishSchoolFocus(
                activeFocus.id,
                status: status,
                completeCommitment: completeCommitment
            )
            self.activeFocus = nil
            activeFocusItem = nil
            await refreshSchool()
        } catch {
            lastCaptureError = "Focus could not finish: \(error.localizedDescription)"
        }
    }

    func deliverPendingNotifications() async {
        guard !configurationStore.configuration.bearerToken.isEmpty else { return }
        do {
            let center = UNUserNotificationCenter.current()
            let settings = await center.notificationSettings()
            if settings.authorizationStatus == .notDetermined {
                _ = try await center.requestAuthorization(options: [.alert, .badge, .sound])
            }
            let api = LifeLogAPI(configuration: configurationStore.configuration)
            for notification in try await api.pendingNotifications() where notification.status == "pending" {
                let content = UNMutableNotificationContent()
                content.title = notification.title
                content.body = notification.body ?? ""
                content.sound = .default
                content.userInfo = [
                    "lifelog_notification_id": notification.id.uuidString,
                    "deep_link": notification.deepLink ?? "lifelog://school/today"
                ]
                let delay = max(notification.scheduledFor.timeIntervalSinceNow, 1)
                let trigger = UNTimeIntervalNotificationTrigger(timeInterval: delay, repeats: false)
                let request = UNNotificationRequest(
                    identifier: notification.id.uuidString,
                    content: content,
                    trigger: trigger
                )
                try await center.add(request)
                try await api.acknowledgeNotification(notification.id)
            }
        } catch {
            // Notifications are an enrichment. Durable rows remain pending and
            // will retry next time the app becomes active.
        }
    }

    func openDeepLink(_ url: URL) {
        guard url.scheme == "lifelog" else { return }
        switch url.host {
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

final class LifeLogAppDelegate: NSObject, UIApplicationDelegate, @preconcurrency UNUserNotificationCenterDelegate {
    static var backgroundCompletionHandlers: [String: () -> Void] = [:]

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        BGTaskScheduler.shared.register(forTaskWithIdentifier: "com.lifelog.ios.processing", using: nil) { task in
            Task { @MainActor in
                guard let processing = task as? BGProcessingTask,
                      let model = LifeLogApp.sharedModel else {
                    task.setTaskCompleted(success: false)
                    return
                }
                model.syncEngine.handleBackgroundProcessing(processing)
            }
        }
        return true
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        defer { completionHandler() }
        guard let value = response.notification.request.content.userInfo["deep_link"] as? String,
              let url = URL(string: value) else { return }
        Task { @MainActor in
            NotificationCenter.default.post(name: .lifeLogDeepLink, object: url)
        }
    }

    func application(
        _ application: UIApplication,
        handleEventsForBackgroundURLSession identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        _ = BackgroundUploadManager.shared
        Self.backgroundCompletionHandlers[identifier] = completionHandler
    }
}
