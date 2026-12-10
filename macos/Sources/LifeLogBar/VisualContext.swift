import Foundation
@preconcurrency import ScreenCaptureKit
import Vision
import CoreGraphics

/// Text-only visual fallback: pixels live only for this recognition request.
/// Select a specific foreground-app window, never the whole desktop.
actor VisualContextReader {
    func read(pid: pid_t, title: String) async throws -> String? {
        guard CGPreflightScreenCaptureAccess() else { return nil }
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        let candidates = content.windows.filter { $0.owningApplication?.processID == pid && $0.windowLayer == 0 && $0.frame.width > 100 && $0.frame.height > 100 }
        let matching = candidates.filter { !title.isEmpty && $0.title == title }
        guard let window = matching.count == 1 ? matching.first : candidates.count == 1 ? candidates.first : nil else { return nil }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let configuration = SCStreamConfiguration()
        let scale = min(2, 1600 / max(window.frame.width, window.frame.height))
        configuration.width = max(1, Int(window.frame.width * scale))
        configuration.height = max(1, Int(window.frame.height * scale))
        configuration.showsCursor = false
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        try VNImageRequestHandler(cgImage: image).perform([request])
        let lines = (request.results ?? []).compactMap { observation -> String? in
            guard let candidate = observation.topCandidates(1).first, candidate.confidence >= 0.5 else { return nil }
            return candidate.string
        }
        let text = String(lines.joined(separator: "\n").prefix(24000))
        return text.count >= 40 ? text : nil
    }
}
