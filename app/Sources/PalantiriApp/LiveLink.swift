import AppKit
import Foundation
import PalantiriClient
import PalantiriCore
import PalantiriSystem

/// The real link: starts (or finds) the brain with S1's `BrainProcess`, then
/// runs S1's `ClientSession` over S2's capture, executor, AX reader and input
/// monitor. Overlay events from the session drive the companion directly.
/// Every call arrives on the main thread (AppState is main-thread only), so
/// session access uses `MainActor.assumeIsolated`.
final class LiveLink: BrainLink {
    /// One brain process per app run; stopped at quit.
    static let brain = BrainProcess()

    var onEvent: ((LinkEvent) -> Void)?
    let reconnectsItself = true

    private weak var companion: CompanionModel?
    private let overlayWindows: () -> [Int]
    private var session: ClientSession?
    private var capture: ScreenCapture?
    private var executor: InputExecutor?
    private var config: LinkConfig?
    private var generation = 0
    private var confirmStarted: [String: Date] = [:]   // cmd id -> when its confirmation opened
    private var waited: [String: Double] = [:]         // cmd id -> ms spent waiting for the user

    init(companion: CompanionModel, overlayWindows: @escaping () -> [Int]) {
        self.companion = companion
        self.overlayWindows = overlayWindows
    }

    // MARK: Open / close

    func open(_ config: LinkConfig) {
        self.config = config
        generation += 1
        let g = generation
        guard let url = BrainLaunch.sessionURL(config.brainURL) ?? URL(string: config.brainURL) else {
            onEvent?(.disconnected("Enter a valid ws:// or wss:// address in Settings › Advanced."))
            return
        }
        let local = BrainLaunch.localEndpoint(url) != nil
        guard config.autoStartBrain && local else {
            startSession(url: url, token: nil)
            return
        }
        onEvent?(.note("Starting the brain"))
        ensureBrain(url: url, config: config) { [weak self] result in
            guard let self, self.generation == g else { return }
            switch result {
            case let .success(conn): self.startSession(url: conn.url, token: conn.token)
            case let .failure(why): self.onEvent?(.disconnected(why.message))
            }
        }
    }

    private struct Why: Error { var message: String }

    private func ensureBrain(url: URL, config: LinkConfig,
                             done: @escaping (Result<(url: URL, token: String), Why>) -> Void) {
        let flags = BrainLaunch.voiceFlags(localModel: nil, whisperLocal: false,
                                           language: config.voiceLanguage.isEmpty ? nil : config.voiceLanguage)
        let plain = config.plainEnv
        let readKeys = config.keys
        Self.brain.ensure(url: url, provider: config.providerSpec, extraArgs: flags,
                          keys: { readKeys().merging(plain) { a, _ in a } }) { outcome in
            switch outcome {
            case .started, .alreadyRunning:
                if let conn = Self.brain.ownerConnection(for: url) {
                    done(.success(conn))
                } else {
                    done(.failure(Why(message: "Something else is answering on the brain's port, and Palantiri did not start it, so nothing was sent to it. If you run your own brain on purpose, turn off “Start the brain automatically” in Settings › Advanced.")))
                }
            case let .failed(reason):
                done(.failure(Why(message: reason)))
            }
        }
    }

    private func startSession(url: URL, token: String?) {
        MainActor.assumeIsolated { startSessionOnMain(url: url, token: token) }
    }

    @MainActor private func startSessionOnMain(url: URL, token: String?) {
        guard let config else { return }
        let clock = SessionClock()
        let reader = AXElementReader()
        var options = CaptureOptions()
        options.includeOwnWindows = config.includeOwnWindows
        let capture = ScreenCapture(clock: clock, options: options)
        let executor = InputExecutor(clock: clock, elements: reader)
        executor.localNote = { AppLog.note($0) }
        ClickCheck.warm()
        let monitor = InputMonitor(clock: clock)

        var c = ClientSession.Config()
        c.brainURL = url
        c.ownerToken = token
        c.mode = config.mode
        c.captureMode = config.captureMode
        c.targetApp = config.targetApp
        c.confirmations = config.confirmations
        c.confirmCountdown = config.countdown
        c.flyToTargets = config.mode != .background   // Background: no drawn cursor flying to targets
        c.autoReconnect = true
        c.speak = config.speak
        c.voice = config.voice.isEmpty ? nil : config.voice
        c.speed = config.speed
        if config.captureMode == .app, let app = config.targetApp { executor.targetPID = ClientSession.resolvePID(app) }
        // Background (like freefall): the whole display is watched, as in Action; input goes to the
        // app under the click (keys: the app last clicked or opened), never moving the pointer or
        // bringing an app forward.

        // Check, never ask: start capture and the input monitor only when macOS
        // already allows them, so a launch never raises a permission prompt.
        // Onboarding (first launch) and the app's buttons are the only places
        // that ask; until then the main window shows what is missing.
        c.captureEnabled = Permissions.isGranted(.screenRecording)
        let watcher: InputWatcher? = Permissions.isGranted(.inputMonitoring) ? monitor : nil

        let s = ClientSession(config: c, frames: capture, executor: executor, elements: reader, input: watcher, clock: clock)
        capture.onHold = { [weak s] reason, since in DispatchQueue.main.async { s?.reportFramesHeld(reason, since: since) } }
        capture.onError = { [weak s] message in DispatchQueue.main.async { s?.reportCaptureError(message) } }
        s.onEvent = { [weak self] event in self?.handle(event) }
        s.cursorLandsIn = { [weak self] in self?.companion?.landsIn ?? 0 }
        s.onConfirm = { [weak self] prompt, reply in self?.confirm(prompt, reply: reply) }
        let autoStart = config.autoStartBrain
        s.prepareReconnect = { [weak self] current, done in
            guard let self, autoStart, let cfg = self.config else { done(current); return }
            self.ensureBrain(url: current.brainURL, config: cfg) { result in
                switch result {
                case let .success(conn):
                    var next = current
                    next.brainURL = conn.url
                    next.ownerToken = conn.token
                    done(next)
                case .failure:
                    done(nil)
                }
            }
        }
        session = s
        self.capture = capture
        self.executor = executor
        KeyboardLayout.shared.warmUp()
        s.start()
    }

    func close() {
        generation += 1
        let s = session
        MainActor.assumeIsolated { s?.close() }
        session = nil
        capture = nil
        executor = nil
        ElectronAccessibility.shared.restore()
    }

    // MARK: Outgoing

    private func onMain(_ body: @MainActor (ClientSession) -> Void) {
        guard let s = session else { return }
        MainActor.assumeIsolated { body(s) }
    }

    func sendText(_ text: String, replay: Bool) { onMain { $0.sendText(text, replay: replay) } }
    func sendAudio(_ chunk: Data) { onMain { $0.sendAudio(chunk) } }
    func endAudio() { onMain { $0.endAudio() } }
    func userStop() { onMain { $0.userStop() } }
    func insertAnswer(_ text: String) { onMain { $0.insertAnswer(text) } }
    func setCountdown(_ seconds: Double) { onMain { $0.update { $0.confirmCountdown = seconds } } }
    func setVoice(speak: Bool, voice: String, speed: Double) {
        config?.speak = speak; config?.voice = voice; config?.speed = speed
        onMain { $0.setVoice(speak: speak, voice: voice.isEmpty ? nil : voice, speed: speed) }
    }
    func stopVoice() { onMain { $0.stopVoice() } }
    func startLive(speak: Bool, model: String?) { onMain { $0.startLive(speak: speak, model: model) } }
    func stopLive() { onMain { $0.stopLive() } }
    func typing() { onMain { $0.typing() } }
    func liveSay(_ text: String) { onMain { $0.liveSay(text) } }

    // MARK: Confirmations

    private func confirm(_ prompt: ConfirmPrompt, reply: @escaping (Bool) -> Void) {
        let cmd = prompt.cmdId
        if let cmd {
            confirmStarted[cmd] = Date()
            onEvent?(.commandWaiting(cmdId: cmd, waiting: true))
        }
        guard let companion else { reply(false); return }
        companion.requestConfirm(id: prompt.id, summary: prompt.summary, countdown: prompt.countdown) { [weak self] yes in
            if let self, let cmd {
                if let start = self.confirmStarted.removeValue(forKey: cmd) {
                    self.waited[cmd] = Date().timeIntervalSince(start) * 1000
                }
                self.onEvent?(.commandWaiting(cmdId: cmd, waiting: false))
            }
            reply(yes)
        }
    }

    // MARK: Incoming

    private func handle(_ event: ClientSession.Event) {
        switch event {
        case .status: break
        case let .connected(created):
            onEvent?(.connected(session: created.session, voiceLocal: created.voiceLocal))
            onEvent?(.voiceInfo(voiceOut: created.voiceOut ?? false, voices: created.voices ?? []))
        case let .disconnected(why):
            onEvent?(.disconnected(why))
        case let .reconnecting(attempt, total, _):
            onEvent?(.reconnecting(attempt: attempt, of: total))
        case let .gaveUp(why):
            onEvent?(.gaveUp(why))
        case let .brain(b):
            handleBrain(b)
        case .frameSent: break
        case let .commandStarted(cmd):
            onEvent?(.commandStarted(cmdId: cmd.cmdId, line: cmd.line))
        case let .commandFinished(cmd, result):
            onEvent?(.commandDone(cmdId: cmd.cmdId, line: cmd.line, ok: result.ok, via: result.observed?.via, error: result.error))
        case let .fly(x, y):
            // Background works out of sight: no cursor flying over the user's screen.
            if config?.mode != .background { companion?.fly(to: CGPoint(x: x, y: y), quick: true) }
        case let .preview(x, y):
            if config?.mode != .background { companion?.preview(to: CGPoint(x: x, y: y)) }
        case .cancelPreview:
            companion?.cancelPreview()
        case let .point(x, y, _, label):
            companion?.point(to: CGPoint(x: x, y: y))
            if let label, !label.isEmpty { companion?.set(.working, text: Text40.fit(label, 28)) }
        case .draw: break // the drawing layer is LATER
        case .clearInk:
            companion?.clearInk()
        case let .confirmClosed(id):
            companion?.closeConfirm(id: id)
        case .stopped:
            companion?.cancelPreview()
            companion?.set(.paused, text: "Stopped")
        case let .notice(text):
            companion?.showError(text)
        case let .captureError(text):
            companion?.showError(text)
            onEvent?(.note(text))
        case .log: break
        case let .voiceAudio(data):
            onEvent?(.voiceAudio(data))
        case .escapedTwice:
            onEvent?(.escapeTwice)
        }
    }

    private func handleBrain(_ event: BrainEvent) {
        switch event {
        case let .label(l):
            onEvent?(.label(l.label, detail: l.detail))
            companion?.setLabel(l.label, detail: l.detail)
        case let .say(text):
            companion?.say(text)
            onEvent?(.say(text))
        case let .taskUpdated(t):
            onEvent?(.taskUpdated(id: t.taskId, state: t.state, title: t.title, notes: t.notes))
            if t.state == "done", companion?.state != .error { companion?.set(.done) }
        case let .clock(c):
            let act = (c.line ?? 0) + (c.disp ?? 0)
            let w = waited.removeValue(forKey: c.cmdId) ?? 0
            onEvent?(.clock(cmdId: c.cmdId, ms: [c.obs ?? 0, c.net ?? 0, c.inf ?? 0, act, c.app ?? 0, c.fb ?? 0], waitedMs: w))
        case let .error(e):
            onEvent?(.error(code: e.code, message: e.message))
        case let .liveTranscript(t):
            if t.role == "user" { companion?.transcript(t.text) }
            onEvent?(.liveTranscript(role: t.role, text: t.text, final: t.final ?? false))
        case let .liveState(l):
            onEvent?(.liveState(on: l.on, provider: l.provider, error: l.error))
        case let .liveActivity(a):
            onEvent?(.liveActivity(who: a.who, active: a.active, interrupted: a.interrupted ?? false))
        case let .voiceStarted(v):
            onEvent?(.voiceStarted(id: v.id, text: v.text))
        case let .voiceFinished(v):
            onEvent?(.voiceFinished(id: v.id, interrupted: v.interrupted))
        default: break
        }
    }
}
