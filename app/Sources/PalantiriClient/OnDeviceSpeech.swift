import AVFoundation
import Foundation
import Speech

/// Speech to text on this Mac with Apple's on-device recognizer: no key, no
/// network, live partial words while the user holds the talk keys. Audio
/// never leaves the Mac (recognition is required to run on device).
public final class OnDeviceTranscriber: @unchecked Sendable {
    public var onPartial: ((String) -> Void)?
    /// Set when macOS refused recognition (for example Siri and Dictation are
    /// turned off): the caller should stop trying it for this session.
    public private(set) var refused = false

    private var recognizer: SFSpeechRecognizer?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private let lock = NSLock()
    private var latest = ""
    private var done: ((String) -> Void)?
    private var finished = false

    public init() {}

    /// A recognizer for `languageCode` (e.g. "en", "fr-FR"; empty = the Mac's
    /// language) that can run entirely on device, or nil.
    public static func recognizer(languageCode: String) -> SFSpeechRecognizer? {
        let locale = languageCode.isEmpty ? Locale.current : Locale(identifier: languageCode)
        guard let r = SFSpeechRecognizer(locale: locale) ?? SFSpeechRecognizer(), r.supportsOnDeviceRecognition else {
            return nil
        }
        return r
    }

    public static var authorized: Bool { SFSpeechRecognizer.authorizationStatus() == .authorized }
    public static var undetermined: Bool { SFSpeechRecognizer.authorizationStatus() == .notDetermined }

    /// Asks once for speech recognition (macOS remembers the answer).
    public static func authorize(done: @escaping (Bool) -> Void) {
        if authorized { done(true); return }
        SFSpeechRecognizer.requestAuthorization { status in
            DispatchQueue.main.async { done(status == .authorized) }
        }
    }

    /// Starts a recognition. Returns false when on-device recognition is not
    /// available for this language (the caller then uses the brain instead).
    public func start(languageCode: String) -> Bool {
        cancel()
        guard Self.authorized else { AppLog.note("speech: not authorized (\(SFSpeechRecognizer.authorizationStatus().rawValue))"); return false }
        guard let r = Self.recognizer(languageCode: languageCode), r.isAvailable else {
            AppLog.note("speech: no on-device recognizer for '\(languageCode)'")
            return false
        }
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.requiresOnDeviceRecognition = true
        req.shouldReportPartialResults = true
        req.taskHint = .dictation
        if #available(macOS 13, *) { req.addsPunctuation = false }
        lock.lock()
        latest = ""
        finished = false
        done = nil
        recognizer = r
        request = req
        buffers = 0
        lock.unlock()
        AppLog.note("speech: started on-device (\(r.locale.identifier))")
        task = r.recognitionTask(with: req) { [weak self] result, error in
            guard let self else { return }
            if let error, (error as NSError).code == 201 || (error as NSError).code == 1101 { self.refused = true }
            if let error { AppLog.note("speech: task error \((error as NSError).domain) \((error as NSError).code) \(error.localizedDescription)") }
            if let result {
                let text = result.bestTranscription.formattedString
                AppLog.note("speech: result final=\(result.isFinal) chars=\(text.count)")
                self.lock.lock()
                self.latest = text
                self.lock.unlock()
                if !result.isFinal { DispatchQueue.main.async { self.onPartial?(text) } }
                if result.isFinal { self.complete() }
            }
            if error != nil { self.complete() }
        }
        return true
    }

    /// Feeds microphone audio (any format the input node produces).
    private var buffers = 0
    public func append(_ buffer: AVAudioPCMBuffer) {
        lock.lock()
        let req = request
        if req != nil { buffers += 1 }
        lock.unlock()
        req?.append(buffer)
    }

    /// Ends the audio and reports the final text (or the best so far after
    /// `timeout`), on the main thread.
    public func finish(timeout: TimeInterval = 2.5, done: @escaping (String) -> Void) {
        lock.lock()
        if finished {
            let text = latest
            lock.unlock()
            DispatchQueue.main.async { done(text) }
            return
        }
        self.done = done
        let req = request
        let count = buffers
        lock.unlock()
        AppLog.note("speech: finish after \(count) buffers, request=\(req != nil)")
        req?.endAudio()
        DispatchQueue.main.asyncAfter(deadline: .now() + timeout) { [weak self] in self?.complete() }
    }

    public func cancel() {
        task?.cancel()
        lock.lock()
        task = nil
        request = nil
        done = nil
        finished = true
        lock.unlock()
    }

    private func complete() {
        lock.lock()
        guard !finished || done != nil else { lock.unlock(); return }
        finished = true
        let callback = done
        done = nil
        let text = latest
        lock.unlock()
        if let callback { DispatchQueue.main.async { callback(text.trimmingCharacters(in: .whitespacesAndNewlines)) } }
    }
}
