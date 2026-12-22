import AVFoundation
import Foundation

/// Settings for spoken replies (off by default: spoken replies are opt-in).
public struct SpeechSettings: Codable, Equatable, Sendable {
    public var enabled: Bool
    /// An `AVSpeechSynthesisVoice` identifier; nil = system default.
    public var voice: String?
    /// 0...1, 0.5 is normal speed.
    public var rate: Double
    public init(enabled: Bool = false, voice: String? = nil, rate: Double = 0.5) {
        self.enabled = enabled; self.voice = voice; self.rate = rate
    }
}

/// Speaks `say` replies with the on-device synthesizer. Lines are queued in
/// order; `stop()` cuts the current line and drops the queue.
public final class SpeechEngine: NSObject, AVSpeechSynthesizerDelegate {
    public var settings: SpeechSettings
    /// Called on the main thread when speaking starts (true) or ends (false).
    public var onSpeaking: ((Bool) -> Void)?
    private let synth = AVSpeechSynthesizer()

    public init(settings: SpeechSettings = SpeechSettings(enabled: true)) {
        self.settings = settings
        super.init()
        synth.delegate = self
    }

    public var isSpeaking: Bool { synth.isSpeaking }

    public func speak(_ text: String) {
        guard settings.enabled else { return }
        for line in text.split(whereSeparator: \.isNewline) {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty else { continue }
            let u = AVSpeechUtterance(string: trimmed)
            let r = min(max(settings.rate, 0), 1)
            u.rate = AVSpeechUtteranceMinimumSpeechRate + Float(r) * (AVSpeechUtteranceMaximumSpeechRate - AVSpeechUtteranceMinimumSpeechRate)
            if let id = settings.voice, let v = AVSpeechSynthesisVoice(identifier: id) { u.voice = v }
            synth.speak(u)
        }
    }

    public func stop() {
        if synth.isSpeaking || synth.isPaused { synth.stopSpeaking(at: .immediate) }
    }

    /// Voices for Settings, sorted by (language, name), as (identifier, "Name (lang)").
    public static func voices() -> [(id: String, title: String)] {
        AVSpeechSynthesisVoice.speechVoices()
            .sorted { ($0.language, $0.name) < ($1.language, $1.name) }
            .map { ($0.identifier, "\($0.name) (\($0.language))") }
    }

    public func speechSynthesizer(_ s: AVSpeechSynthesizer, didStart u: AVSpeechUtterance) {
        DispatchQueue.main.async { self.onSpeaking?(true) }
    }

    public func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
        DispatchQueue.main.async { if !self.synth.isSpeaking { self.onSpeaking?(false) } }
    }

    public func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel u: AVSpeechUtterance) {
        DispatchQueue.main.async { self.onSpeaking?(false) }
    }
}
