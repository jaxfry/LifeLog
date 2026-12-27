import AVFoundation
import Foundation
import Speech
import SwiftUI

/// Spoken Ask (CH2): push-to-talk -> transcript -> POST /voice/ask ->
/// speak the cited line (or the abstention verbatim) and show citations.
///
/// COMPILE-UNCHECKED: written without a Swift toolchain/Xcode on the
/// build VM; verify on the pilot Mac/device before trusting it.
/// Privacy: recognition is on-device where the recognizer supports it;
/// otherwise Apple may process audio off-device, which the Ask UI says
/// plainly before first use. Nothing is recorded to the vault by this.
@MainActor
final class SpokenAskController: NSObject, ObservableObject {
    @Published private(set) var listening = false
    @Published private(set) var speaking = false
    @Published private(set) var transcript = ""
    @Published private(set) var reply: VoiceAskReply?
    @Published private(set) var error: String?

    private let synthesizer = AVSpeechSynthesizer()
    private let recognizer = SFSpeechRecognizer()
    private var audioEngine: AVAudioEngine?
    private var recognitionTask: SFSpeechRecognitionTask?
    private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    var speechAvailable: Bool { recognizer?.isAvailable == true }

    /// Read any assistant text aloud (also used for spoken replies).
    func speak(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        synthesizer.stopSpeaking(at: .immediate)
        let utterance = AVSpeechUtterance(string: trimmed)
        utterance.voice = AVSpeechSynthesisVoice(language: Locale.current.identifier)
        speaking = true
        synthesizer.speak(utterance)
    }

    func stopSpeaking() {
        synthesizer.stopSpeaking(at: .immediate)
        speaking = false
    }

    /// Start listening, or stop and ask with what was heard.
    func toggleListening(api: LifeLogAPI, areaID: UUID?) async {
        if listening {
            await finishAndAsk(api: api, areaID: areaID)
            return
        }
        error = nil
        reply = nil
        transcript = ""
        let speechStatus = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { status in
                continuation.resume(returning: status)
            }
        }
        guard speechStatus == .authorized else {
            error = "Speech recognition is off for LifeLog. You can type instead, or allow it in iPhone Settings."
            return
        }
        let micAllowed = await AVAudioApplication.requestRecordPermission()
        guard micAllowed else {
            error = "Microphone access is off for LifeLog. You can type instead, or allow it in iPhone Settings."
            return
        }
        guard let recognizer, recognizer.isAvailable else {
            error = "Speech recognition isn't available right now. Typing still works."
            return
        }
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
            try session.setActive(true, options: .notifyOthersOnDeactivation)
            let request = SFSpeechAudioBufferRecognitionRequest()
            request.shouldReportPartialResults = true
            if recognizer.supportsOnDeviceRecognition {
                request.requiresOnDeviceRecognition = true
            }
            recognitionRequest = request
            let engine = AVAudioEngine()
            audioEngine = engine
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
                request.append(buffer)
            }
            engine.prepare()
            try engine.start()
            listening = true
            recognitionTask = recognizer.recognitionTask(with: request) { [weak self] result, taskError in
                Task { @MainActor in
                    guard let self else { return }
                    if let result {
                        self.transcript = result.bestTranscription.formattedString
                    }
                    if taskError != nil || result?.isFinal == true {
                        self.stopListening()
                    }
                }
            }
        } catch {
            stopListening()
            self.error = "Listening couldn't start. Typing still works."
        }
    }

    private func stopListening() {
        audioEngine?.inputNode.removeTap(onBus: 0)
        audioEngine?.stop()
        audioEngine = nil
        recognitionRequest?.endAudio()
        recognitionRequest = nil
        recognitionTask?.cancel()
        recognitionTask = nil
        listening = false
    }

    private func finishAndAsk(api: LifeLogAPI, areaID: UUID?) async {
        stopListening()
        let question = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty else {
            error = "I didn't catch that. Try again, or type your question."
            return
        }
        do {
            let answer = try await api.voiceAsk(question, areaID: areaID)
            reply = answer
            // Abstention is spoken verbatim too: silence would read as
            // "no answer exists" vs "LifeLog couldn't ground one".
            speak(answer.spokenText)
        } catch {
            self.error = error.localizedDescription
        }
    }
}

extension SpokenAskController: @preconcurrency AVSpeechSynthesizerDelegate {
    func speechSynthesizer(
        _ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance
    ) {
        Task { @MainActor in self.speaking = false }
    }

    func speechSynthesizer(
        _ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance
    ) {
        Task { @MainActor in self.speaking = false }
    }
}

/// Spoken reply card: what was heard, what was said, and its sources.
struct SpokenAskCard: View {
    @ObservedObject var spoken: SpokenAskController

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if spoken.listening {
                Label("Listening… tap the microphone again when you're done.",
                      systemImage: "mic.fill")
                    .font(.subheadline.bold()).foregroundStyle(.teal)
                if !spoken.transcript.isEmpty {
                    Text(spoken.transcript).font(.body)
                }
                Text("Recognition runs on this iPhone where supported; otherwise Apple may process the audio. Nothing is saved to your LifeLog by asking out loud.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let reply = spoken.reply {
                Text(reply.displayText).font(.body)
                    .fixedSize(horizontal: false, vertical: true)
                ForEach(Array(reply.citations.enumerated()), id: \.offset) { _, citation in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(citation.title ?? "Source").font(.caption.bold())
                        if let quote = citation.quote {
                            Text(quote).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                HStack(spacing: 10) {
                    if spoken.speaking {
                        Button("Stop speaking") { spoken.stopSpeaking() }
                            .buttonStyle(.bordered)
                    } else {
                        Button("Hear it again") { spoken.speak(reply.spokenText) }
                            .buttonStyle(.bordered)
                    }
                }
            }
            if let error = spoken.error {
                Text(error).font(.body).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.teal.opacity(0.08), in: RoundedRectangle(cornerRadius: 16))
    }
}
