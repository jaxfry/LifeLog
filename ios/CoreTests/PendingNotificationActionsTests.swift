import Foundation
import Testing
@testable import LifeLogCore

// CH2: written on a VM with no Swift toolchain/Xcode — NOT RUN here.
// Run via ios/scripts/test-core.sh on a Mac before trusting on a phone.
struct PendingNotificationActionsTests {
    private func defaults() -> UserDefaults {
        let name = "lifelog.tests.\(UUID().uuidString)"
        let value = UserDefaults(suiteName: name)!
        value.removePersistentDomain(forName: name)
        return value
    }

    private func action(
        kind: PendingNotificationAction.Kind = .snooze,
        id: UUID = UUID(), minutes: Int? = 10, scope: String = "scope-a"
    ) -> PendingNotificationAction {
        PendingNotificationAction(
            kind: kind, notificationID: id, minutes: minutes,
            idempotencyKey: "k-\(id.uuidString)", scope: scope, queuedAt: .now)
    }

    @Test func test_enqueueDedupesIdenticalTap() {
        let defaults = defaults()
        let tap = action()
        PendingNotificationActionQueue.enqueue(tap, defaults: defaults)
        PendingNotificationActionQueue.enqueue(tap, defaults: defaults)
        expect(PendingNotificationActionQueue.load(defaults: defaults).count == 1)
        // A different snooze length is a different decision, not a dupe.
        var other = tap; other.minutes = 60
        PendingNotificationActionQueue.enqueue(other, defaults: defaults)
        expect(PendingNotificationActionQueue.load(defaults: defaults).count == 2)
    }

    @Test func test_pendingFiltersByAccountScope() {
        let defaults = defaults()
        PendingNotificationActionQueue.enqueue(action(scope: "scope-a"), defaults: defaults)
        PendingNotificationActionQueue.enqueue(action(scope: "scope-b"), defaults: defaults)
        expect(PendingNotificationActionQueue.pending(scope: "scope-a", defaults: defaults).count == 1)
        expect(PendingNotificationActionQueue.pending(scope: "scope-b", defaults: defaults).count == 1)
        expect(PendingNotificationActionQueue.pending(scope: "scope-c", defaults: defaults).isEmpty)
    }

    @Test func test_queueCapsAtFiftyDroppingOldest() {
        let defaults = defaults()
        var ids: [UUID] = []
        for _ in 0..<55 {
            let id = UUID(); ids.append(id)
            PendingNotificationActionQueue.enqueue(action(id: id), defaults: defaults)
        }
        let loaded = PendingNotificationActionQueue.load(defaults: defaults)
        expect(loaded.count == 50)
        expect(loaded.first?.notificationID == ids[5])
        expect(loaded.last?.notificationID == ids[54])
    }

    @Test func test_removeDeletesOnlyThatAction() {
        let defaults = defaults()
        let first = action(); let second = action()
        PendingNotificationActionQueue.enqueue(first, defaults: defaults)
        PendingNotificationActionQueue.enqueue(second, defaults: defaults)
        PendingNotificationActionQueue.remove(first, defaults: defaults)
        let loaded = PendingNotificationActionQueue.load(defaults: defaults)
        expect(loaded.count == 1 && loaded.first?.notificationID == second.notificationID)
        PendingNotificationActionQueue.remove(second, defaults: defaults)
        expect(PendingNotificationActionQueue.load(defaults: defaults).isEmpty)
    }

    @Test func test_scheduledAlertMatchesOnlyWithReminderCategory() throws {
        let json = #"{"id":"21C2A35E-8E97-41BD-9B8B-9E9CB35B4087","kind":"commitment_due","title":"Return camera","body":"Due soon","scheduled_for":"2027-01-02T03:00:00","status":"delivered","deep_link":"lifelog://today"}"#
        let item = try LifeLogDates.decoder.decode(
            LifeLogNotification.self, from: Data(json.utf8))
        let base = ScheduledAlert(
            id: item.id.uuidString, scope: "scope-a",
            scheduledAt: item.scheduledFor.timeIntervalSince1970,
            title: item.title, body: item.body ?? "", link: item.deepLink,
            category: LifeLogNotificationCategory.reminder)
        expect(base.matches(item, scope: "scope-a"))
        expect(!base.matches(item, scope: "scope-b"))
        var legacy = base; legacy.category = nil
        expect(!legacy.matches(item, scope: "scope-a"))
    }

    @Test func test_truncatedScheduleNeverPrunesFutureAlerts() {
        // retained == nil is the truncation-safe path AppModel uses when
        // the server says X-Truncated: unknown != gone.
        let future = ScheduledAlert(
            id: UUID().uuidString, scope: "scope-a",
            scheduledAt: Date.now.addingTimeInterval(3600).timeIntervalSince1970,
            title: "t", body: "", link: nil,
            category: LifeLogNotificationCategory.reminder)
        expect(!future.shouldRemove(scope: "scope-a", retained: nil, now: .now))
        expect(future.shouldRemove(scope: "scope-a", retained: [], now: .now))
        expect(future.shouldRemove(scope: "scope-b", retained: nil, now: .now))
    }

    @Test func test_onceOnlyGateClaimsExactlyOnce() {
        let gate = OnceOnlyGate()
        expect(gate.claim())
        expect(!gate.claim())
        expect(!gate.claim())
    }

    @Test func test_secondaryWarningKeyIsAccountScoped() {
        let a = LifeLogAPI.alertsSuppressedKey(scope: "scope-a")
        let b = LifeLogAPI.alertsSuppressedKey(scope: "scope-b")
        expect(a != b)
        expect(!a.hasSuffix("alerts_suppressed_primary_name"))
    }
}
