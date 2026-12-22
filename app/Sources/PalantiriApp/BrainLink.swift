import AppKit
import Foundation
import PalantiriCore

// The seam between the UI and the session. AppState talks only to `BrainLink`.
// `SimulatedBrain` drives the UI and companion with scripted runs so every
// screen can be built and screenshotted without a brain; the real link wraps
// S1's ClientSession (see LiveLink.swift when present).

struct LinkConfig {
    var brainURL: String
    var providerSpec: String
    var mode: Mode
    var captureMode: CaptureScope
    var targetApp: String?
    var confirmations: Bool
    var countdown: Double
    var pointerTolerance: String
    var includeOwnWindows: Bool
    var autoStartBrain: Bool
    var voiceLanguage: String
    /// Spoken replies: on/off, the brain's voice name, speed 0.5...2.
    var speak: Bool = false
    var voice: String = ""
    var speed: Double = 1
    /// Non-secret provider settings (endpoints, regions) by env name.
    var plainEnv: [String: String]
    /// Lazy Keychain read for the accounts handed to an owned brain.
    var keys: () -> [String: String]
}

enum LinkEvent {
    case connected(session: String, voiceLocal: Bool?)
    case disconnected(String)
    case reconnecting(attempt: Int, of: Int)
    case gaveUp(String)
    case note(String?)
    case label(String, detail: String?)
    case say(String)
    case transcript(String)
    case taskUpdated(id: String, state: String, title: String, notes: [String])
    case commandStarted(cmdId: String, line: String)
    case commandWaiting(cmdId: String, waiting: Bool)
    case commandDone(cmdId: String, line: String, ok: Bool, via: String?, error: String?)
    case clock(cmdId: String, ms: [Double], waitedMs: Double)
    case error(code: String, message: String)
    /// From `session.created`: whether the brain speaks (kind-3 audio) and its voices.
    case voiceInfo(voiceOut: Bool, voices: [VoiceOption])
    /// One chunk of the brain's voice (PCM16 LE 24 kHz mono).
    case voiceAudio(Data)
    case voiceStarted(id: String, text: String)
    case voiceFinished(id: String, interrupted: Bool)
    case liveState(on: Bool, provider: String?, error: String?)
    case liveTranscript(role: String, text: String, final: Bool)
    case liveActivity(who: String, active: Bool, interrupted: Bool)
    /// Esc twice from the input monitor.
    case escapeTwice
}

protocol BrainLink: AnyObject {
    var onEvent: ((LinkEvent) -> Void)? { get set }
    /// True when the link retries a lost connection itself (AppState then only reports).
    var reconnectsItself: Bool { get }
    func open(_ config: LinkConfig)
    func close()
    func sendText(_ text: String, replay: Bool)
    func sendAudio(_ chunk: Data)
    func endAudio()
    func userStop()
    func insertAnswer(_ text: String)
    func setCountdown(_ seconds: Double)
    /// `voice.set`: change spoken replies without reconnecting.
    func setVoice(speak: Bool, voice: String, speed: Double)
    /// `voice.stop`: stop speaking now.
    func stopVoice()
    /// `live.start` / `live.stop`: hands-free Live mode.
    func startLive(speak: Bool, model: String?)
    func stopLive()
    /// A key was pressed while Live listens (never which key).
    func typing()
    /// Text typed into Live.
    func liveSay(_ text: String)
}

extension BrainLink {
    func typing() {}
    func liveSay(_ text: String) {}
}

/// A scripted brain: plans a few believable steps on the main screen and
/// drives the companion exactly as the real session would (preview, confirm,
/// fly, say). It never captures, sends or posts anything.
final class SimulatedBrain: BrainLink {
    var onEvent: ((LinkEvent) -> Void)?
    let reconnectsItself = false
    private weak var companion: CompanionModel?
    private var config: LinkConfig?
    private var session = ""
    private var taskCounter = 0
    private var cmdCounter = 0
    private var generation = 0
    private var currentTask: String?
    private var heardAudio = false

    init(companion: CompanionModel) { self.companion = companion }

    func open(_ config: LinkConfig) {
        self.config = config
        generation += 1
        let g = generation
        session = "sim-" + UUID().uuidString.prefix(6).lowercased()
        after(0.5, g) { [self] in
            onEvent?(.connected(session: session, voiceLocal: false))
            onEvent?(.voiceInfo(voiceOut: false, voices: []))
            label("Listening", nil)
        }
    }

    func close() {
        generation += 1
        currentTask = nil
    }

    func sendText(_ text: String, replay: Bool) { run(text) }

    func sendAudio(_ chunk: Data) { heardAudio = true }

    func endAudio() {
        let g = generation
        after(0.4, g) { [self] in
            companion?.transcript("open Notes and start a shopping list")
            after(1.0, g) { [self] in run("Open Notes and start a shopping list") }
        }
    }

    func userStop() {
        generation += 1
        if let t = currentTask {
            onEvent?(.taskUpdated(id: t, state: "stopped", title: "", notes: ["You stopped it."]))
        }
        currentTask = nil
        companion?.cancelPreview()
        label("Paused", nil)
        companion?.set(.paused, text: "Stopped")
    }

    func insertAnswer(_ text: String) {
        let g = generation
        let id = nextCmd()
        let line = "type \"\(text.prefix(40))\""
        onEvent?(.commandStarted(cmdId: id, line: line))
        after(0.6, g) { [self] in
            let dry = config?.mode == .dryRun || config?.mode == .guide
            onEvent?(.commandDone(cmdId: id, line: line, ok: true, via: dry ? "dry-run" : "ax-insert", error: nil))
        }
    }

    func setCountdown(_ seconds: Double) { config?.countdown = seconds }

    func setVoice(speak: Bool, voice: String, speed: Double) {
        config?.speak = speak; config?.voice = voice; config?.speed = speed
    }

    func stopVoice() {}

    func startLive(speak: Bool, model: String?) {
        let g = generation
        after(0.2, g) { [self] in onEvent?(.liveState(on: true, provider: "simulated", error: nil)) }
    }

    func stopLive() { onEvent?(.liveState(on: false, provider: nil, error: nil)) }

    // MARK: Script

    /// Labels go to the UI and, as the real session does, to the companion.
    private func label(_ text: String, _ detail: String?) {
        onEvent?(.label(text, detail: detail))
        companion?.setLabel(text, detail: detail)
    }

    private func nextCmd() -> String { cmdCounter += 1; return "c\(cmdCounter)" }

    private func after(_ s: Double, _ g: Int, _ body: @escaping () -> Void) {
        DispatchQueue.main.asyncAfter(deadline: .now() + s) { [weak self] in
            guard let self, self.generation == g else { return }
            body()
        }
    }

    private func point(_ fx: CGFloat, _ fy: CGFloat) -> CGPoint {
        let f = NSScreen.screens.first?.frame ?? CGRect(x: 0, y: 0, width: 1440, height: 900)
        return CGPoint(x: f.width * fx, y: f.height * fy)
    }

    private func run(_ text: String) {
        generation += 1
        let g = generation
        taskCounter += 1
        let task = "\(taskCounter)"
        currentTask = task
        let lower = text.lowercased()
        let title = text.prefix(1).uppercased() + text.dropFirst()
        onEvent?(.taskUpdated(id: task, state: "active", title: title, notes: []))

        if lower.contains("scroll") {
            let id = nextCmd()
            label("Working", "Scrolling down")
            onEvent?(.commandStarted(cmdId: id, line: "scroll down 5"))
            after(0.5, g) { [self] in
                onEvent?(.commandDone(cmdId: id, line: "scroll down 5", ok: true, via: via(), error: nil))
                onEvent?(.clock(cmdId: id, ms: [0, 4, 0, 12, 30, 0], waitedMs: 0))
                finish(task, g, say: nil)
            }
            return
        }

        label("Thinking", nil)
        let steps: [(String, CGPoint, String, Bool)] = [
            ("open \"Notes\"", point(0.5, 0.97), "Opening Notes", false),
            ("click 412 88", point(0.32, 0.16), "Clicking New Note", false),
            ("type \"Shopping list\"", point(0.55, 0.3), "Typing the title", false),
            ("press cmd s", point(0.55, 0.3), "Saving the note", config?.confirmations ?? true),
        ]
        var t = 1.1
        for (i, s) in steps.enumerated() {
            let (line, target, detail, ask) = s
            let id = nextCmd()
            after(t, g) { [self] in
                label("Working", detail)
                onEvent?(.commandStarted(cmdId: id, line: line))
                companion?.preview(to: target)
            }
            t += 0.9
            if ask {
                let countdown = config?.countdown ?? 3
                after(t, g) { [self] in
                    onEvent?(.commandWaiting(cmdId: id, waiting: true))
                    label("Waiting for you", nil)
                    let started = Date()
                    companion?.requestConfirm(id: "k\(id)", summary: "Save the note", countdown: countdown) { [weak self] yes in
                        guard let self, self.generation == g else { return }
                        let waited = Date().timeIntervalSince(started) * 1000
                        self.onEvent?(.commandWaiting(cmdId: id, waiting: false))
                        if yes {
                            self.act(id, line, target, task, g, waited: waited, last: true)
                        } else {
                            self.onEvent?(.commandDone(cmdId: id, line: line, ok: false, via: nil, error: "declined"))
                            self.onEvent?(.taskUpdated(id: task, state: "stopped", title: "", notes: ["You said no to saving."]))
                            self.label("Idle", nil)
                            self.currentTask = nil
                        }
                    }
                }
                return
            }
            after(t, g) { [self] in act(id, line, target, task, g, waited: 0, last: i == steps.count - 1) }
            t += 1.4
        }
    }

    private func via() -> String {
        switch config?.mode ?? .background {
        case .dryRun, .guide: return "dry-run"
        case .action: return "hid-click"
        case .background: return "ax-press"
        }
    }

    private func act(_ id: String, _ line: String, _ target: CGPoint, _ task: String, _ g: Int, waited: Double, last: Bool) {
        companion?.fly(to: target) { [weak self] in
            guard let self, self.generation == g else { return }
            self.onEvent?(.commandDone(cmdId: id, line: line, ok: true, via: self.via(), error: nil))
            self.onEvent?(.clock(cmdId: id, ms: [38, 12, Double.random(in: 380...900), 22 + waited, 60, 45], waitedMs: waited))
            if last {
                self.finish(task, g, say: "Your shopping list is in Notes, saved as “Shopping list”.")
            }
        }
    }

    private func finish(_ task: String, _ g: Int, say: String?) {
        after(0.4, g) { [self] in
            if let say {
                onEvent?(.say(say))
                companion?.say(say)
            }
            onEvent?(.taskUpdated(id: task, state: "done", title: "", notes: []))
            companion?.set(.done)
            label("Idle", nil)
            currentTask = nil
        }
    }
}
