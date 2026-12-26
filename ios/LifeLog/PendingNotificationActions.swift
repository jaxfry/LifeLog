import Foundation

/// One snooze/dismiss tap on a delivered alert, persisted before any
/// network attempt.
///
/// The c3 disprover found the silent-loss shape: `didReceive` snooze and
/// dismiss were `try? await …` with no queue, retry, or warning, so a
/// tap while offline (or signed out, or server down) was dropped while
/// the user believed they had snoozed. Actions now land in this queue
/// first and replay on every alert reconcile until the server accepts
/// them or terminally refuses (409 closed work / 404 gone / 422), which
/// is surfaced instead of retried forever.
///
/// COMPILE-UNCHECKED: written without a Swift toolchain in the build VM;
/// verify on the pilot Mac before trusting it on a phone.
struct PendingNotificationAction: Codable, Equatable {
    enum Kind: String, Codable {
        case snooze
        case dismiss
    }

    var kind: Kind
    var notificationID: UUID
    /// Snooze length; nil for dismiss.
    var minutes: Int?
    /// Stable across replays and re-deliveries of the same alert row, so
    /// a replayed snooze cannot mint a second snooze row.
    var idempotencyKey: String?
    /// `alertScope` the alert was scheduled under (from its userInfo).
    /// Replay only under the same account scope: a queued action for a
    /// previous account must never fire against a new account's server.
    var scope: String
    var queuedAt: Date
}

enum PendingNotificationActionQueue {
    private static let storageKey = "lifelog.pendingNotificationActions.v1"
    /// Bounded: a phone offline for weeks must not replay a month of
    /// stale snoozes. Oldest actions drop first.
    private static let maxQueued = 50

    static func load(defaults: UserDefaults = .standard) -> [PendingNotificationAction] {
        guard let data = defaults.data(forKey: storageKey),
              let actions = try? JSONDecoder().decode(
                [PendingNotificationAction].self, from: data)
        else { return [] }
        return actions
    }

    private static func save(
        _ actions: [PendingNotificationAction], defaults: UserDefaults
    ) {
        if actions.isEmpty {
            defaults.removeObject(forKey: storageKey)
        } else if let data = try? JSONEncoder().encode(actions) {
            defaults.set(data, forKey: storageKey)
        }
    }

    /// Persist an action, deduping an identical tap already queued.
    static func enqueue(
        _ action: PendingNotificationAction, defaults: UserDefaults = .standard
    ) {
        var actions = load(defaults: defaults)
        let duplicate = actions.contains {
            $0.kind == action.kind
                && $0.notificationID == action.notificationID
                && $0.minutes == action.minutes
                && $0.scope == action.scope
        }
        guard !duplicate else { return }
        actions.append(action)
        if actions.count > maxQueued {
            actions.removeFirst(actions.count - maxQueued)
        }
        save(actions, defaults: defaults)
    }

    static func remove(
        _ action: PendingNotificationAction, defaults: UserDefaults = .standard
    ) {
        save(load(defaults: defaults).filter { $0 != action }, defaults: defaults)
    }

    static func pending(
        scope: String, defaults: UserDefaults = .standard
    ) -> [PendingNotificationAction] {
        load(defaults: defaults).filter { $0.scope == scope }
    }
}
