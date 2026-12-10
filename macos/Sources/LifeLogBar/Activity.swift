import Foundation
import CoreGraphics

enum IdleMonitor {
    // kCGAnyInputEventType is (~0), not kCGEventNull (0).
    static let anyInput = CGEventType(rawValue: UInt32.max)!
    static func secondsSinceInput() -> Double {
        CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: anyInput)
    }
}

struct ActivitySample: Codable, Equatable, Sendable {
    var app: String
    var bundle: String
    var title: String
    var url: String = ""
    var audible = false
    var status: String
}

struct ActivityInterval: Sendable {
    let start: Date
    let end: Date
    let sample: ActivitySample
}

/// Intervals end at observed transitions. Idle starts at the last input plus the
/// configured threshold, rather than falsely crediting the next polling delay.
struct ActivityTimeline: Codable {
    private(set) var sample: ActivitySample?
    private(set) var start: Date?
    private(set) var lastObservation: Date?
    mutating func observe(_ next: ActivitySample, at now: Date, idleSeconds: Double, threshold: Double) -> [ActivityInterval] {
        var result: [ActivityInterval] = []
        if let lastObservation, now < lastObservation || now.timeIntervalSince(lastObservation) > 15 {
            if let sample, let start, lastObservation > start {
                result.append(ActivityInterval(start: start, end: lastObservation, sample: sample))
            }
            // Never invent usage across a process stall, sleep, or clock discontinuity.
            sample = nil; start = nil
        }
        if let current = sample, let began = start {
            if current != next {
                var boundary = now
                if current.status == "active", next.status == "afk" {
                    boundary = max(began, now.addingTimeInterval(-(idleSeconds - threshold)))
                } else if current.status == "afk", next.status == "active" {
                    boundary = max(began, now.addingTimeInterval(-max(0, idleSeconds)))
                }
                boundary = min(now, boundary)
                if boundary > began { result.append(ActivityInterval(start: began, end: boundary, sample: current)) }
                start = boundary
            } else if now.timeIntervalSince(began) >= 60 {
                result.append(ActivityInterval(start: began, end: now, sample: current))
                start = now
            }
        } else { start = now }
        sample = next; lastObservation = now
        return result
    }
    mutating func finish(at now: Date) -> [ActivityInterval] {
        defer { sample = nil; start = nil; lastObservation = nil }
        guard let sample, let start, now > start else { return [] }
        return [ActivityInterval(start: start, end: now, sample: sample)]
    }
}
