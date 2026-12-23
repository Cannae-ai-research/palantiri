import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import PalantiriCore

/// A confirmation the brain asks the user for (`confirm.request`).
public struct ConfirmPrompt: Equatable, Sendable {
    public var id: String
    public var cmdId: String?
    public var summary: String
    /// Seconds the pill waits before answering no.
    public var countdown: Double
}

/// The client half of the protocol (spec 06 §11): streams frames and audio up,
/// runs commands down strictly in order, acknowledges every line, NACKs on user
/// takeover and releases held input on every stop.
///
/// Main-actor only. Depends only on the Core protocols; the app passes in the
/// concrete PalantiriSystem objects.
@MainActor
public final class ClientSession {
    // MARK: Configuration

    public struct Config: Sendable {
        public var brainURL: URL = Palantiri.defaultBrainURL
        public var mode: Mode = .action
        /// Set only for a brain this app started (`BrainProcess.ownerConnection`).
        public var ownerToken: String?
        /// App name, bundle id or pid string (Private / background target).
        public var targetApp: String?
        /// The target's pid, when already known; else resolved from `targetApp`.
        public var targetPID: pid_t?
        public var captureMode: CaptureScope = .screen
        public var confirmations = true
        /// The user's pill limit in seconds (brain countdown is capped by it).
        public var confirmCountdown: Double = 10
        public var captureEnabled = true
        /// Answer for confirmations when no UI handler is set (nil = deny).
        public var autoConfirm: Bool?
        /// nil = by mode: on for drive and dry-run, off for background and guide.
        public var interruptOnUserInput: Bool?
        /// Fly the companion to targets (emits `.fly` / `.preview`).
        public var flyToTargets = true
        /// Reconnect after a lost link (0.5, 1, 2, 4, 8 s).
        public var autoReconnect = true
        public var extraCapabilities: [String] = []
        /// Ask the brain to speak replies (`session.create.speak`).
        public var speak = false
        /// Voice for spoken replies (`session.create.voice`); nil = the brain's default.
        public var voice: String?
        /// Speaking speed 0.5...2 (`session.create.speed` when not 1).
        public var speed: Double = 1

        public init() {}

        /// Private mode: one app's windows only.
        public var isPrivate: Bool { captureMode == .app && targetApp != nil }
    }

    public enum Status: Equatable, Sendable {
        case idle
        case connecting
        /// Socket open, waiting for a (verified) `session.created`.
        case handshaking
        case connected
        case reconnecting(attempt: Int, delay: Double)
        case disconnected(String)
    }

    /// Everything the UI and overlay need to hear about. Delivered on main.
    public enum Event {
        case status(Status)
        /// Verified `session.created`.
        case connected(SessionCreated)
        case disconnected(String)
        case reconnecting(attempt: Int, of: Int, delay: Double)
        /// Every reconnect try failed.
        case gaveUp(String)
        /// Every decoded brain event, after the session handled it.
        case brain(BrainEvent)
        case frameSent(CapturedFrame)
        case commandStarted(WireCommand)
        case commandFinished(WireCommand, CommandResult)
        /// Fly the companion to a global point (alongside an action, never awaited).
        case fly(x: Double, y: Double)
        /// Safety preview at a global point; `cancelPreview` withdraws it.
        case preview(x: Double, y: Double)
        case cancelPreview
        /// A `point` line: global point, optional element rect (global points) and label.
        case point(x: Double, y: Double, rect: CGRectCodable?, label: String?)
        /// A drawing line for the overlay, with the frame it refers to.
        case draw(DrawLine, frame: CapturedFrame?)
        case clearInk
        /// A pending confirmation was answered or withdrawn: hide the pill.
        case confirmClosed(id: String)
        /// The user (or Esc twice) stopped everything; the companion should show Paused.
        case stopped(NackScope)
        /// A short notice for the overlay pill (fits 40 chars).
        case notice(String)
        case captureError(String)
        case log(String)
        /// One chunk of the brain's voice (kind 3, PCM16 LE 24 kHz mono) to play.
        case voiceAudio(Data)
        /// Esc twice (from the input monitor): everything stops, Live included.
        case escapedTwice
    }

    // MARK: Public surface

    public private(set) var config: Config
    public private(set) var status: Status = .idle { didSet { if status != oldValue { emit(.status(status)) } } }
    public private(set) var sessionID: String?
    public private(set) var created: SessionCreated?
    public private(set) var label: BrainLabel = .idle
    public private(set) var latestFrame: CapturedFrame?
    public private(set) var busy = false
    public private(set) var stopped = false
    public let clock: SessionClock

    /// Event sink (main thread).
    public var onEvent: ((Event) -> Void)?
    /// Seconds until the drawn cursor reaches the target of the last `.fly` (0 when none is shown).
    public var cursorLandsIn: (() -> Double)?
    /// Shows a confirmation; call the reply closure once with the answer. Unset = deny (or `autoConfirm`).
    public var onConfirm: ((ConfirmPrompt, @escaping (Bool) -> Void) -> Void)?
    /// Speaks `say` lines when set.
    public var speech: SpeechEngine?
    /// Before each reconnect try: refresh the brain (e.g. `BrainProcess.ensure`) and
    /// hand back the config to use (fresh URL/owner token), or nil to stop trying.
    public var prepareReconnect: ((Config, @escaping (Config?) -> Void) -> Void)?

    // MARK: Collaborators

    private let frames: FrameSource?
    private let executor: CommandExecutor
    private let elements: ElementReader?
    private let input: InputWatcher?

    // MARK: State

    private var socket: URLSessionWebSocketTask?
    private var urlSession: URLSession?
    private var linkID = 0
    private var socketOpen = false
    private var brainVerified = false
    private var expectedNonce: String?
    private var handshakeTimer: Timer?
    private var stateTimer: Timer?
    private var reconnectTimer: Timer?
    private var reconnect = ReconnectPolicy()
    private var everConnected = false
    private var userClosed = false

    private var queue: [WireCommand] = []
    private var inFlight: WireCommand?
    private var generation = UUID()
    private var seen = SeenCommands()
    private var planning = false
    private var takeoverPending = false
    private var insertPending = false
    private var lastRanCmd: String?

    private var history = FrameHistory()
    private var framesBySeq: [UInt32: CapturedFrame] = [:]
    private var lastFrameSeq: UInt32 = 0
    private var capturing = false
    private var lastCaptureError: String?
    private var tables: [String: ElementTablePayload] = [:]
    private var tableOrder: [String] = []
    private var tableReading = false
    private var pendingTableFrame: CapturedFrame?

    private var audioSeq: UInt32 = 0
    private var framesHeld: (reason: String, since: Double)?
    private var lastState: ClientState?
    private var focus: AXFocusReport?
    private var focusReading = false

    private var pendingConfirm: (id: String, timer: Timer?)?
    /// Set when this client stopped the voice: chunks still in flight are dropped
    /// until the next `voice.started`.
    private var voiceMuted = false

    // MARK: Init

    /// - Parameters:
    ///   - frames: screen capture (`ScreenCapture`); nil = no frames.
    ///   - executor: runs command lines (`InputExecutor`); handles dry-run itself.
    ///   - elements: accessibility reader (`AXElementReader`), the same instance the executor uses.
    ///   - input: takeover / Esc-twice watcher (`InputMonitor`).
    ///   - clock: the clock shared with capture and executor.
    public init(config: Config, frames: FrameSource?, executor: CommandExecutor, elements: ElementReader?,
                input: InputWatcher?, clock: SessionClock) {
        self.config = config
        self.frames = frames
        self.executor = executor
        self.elements = elements
        self.input = input
        self.clock = clock
        if self.config.targetPID == nil, let t = config.targetApp { self.config.targetPID = ClientSession.resolvePID(t) }
    }

    // MARK: Lifecycle

    /// Connects and runs the session.
    public func start() {
        userClosed = false
        stopped = false
        input?.onTakeover = { [weak self] in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.userTookOver() } }
        }
        input?.onEscapeTwice = { [weak self] in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.escapeTwice() } }
        }
        input?.start()
        frames?.onFrame = { [weak self] f in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.sendFrame(f) } }
        }
        connect()
    }

    /// Closes for good (no reconnect). Releases held input without a NACK.
    public func close() {
        userClosed = true
        stopped = true
        reconnectTimer?.invalidate(); reconnectTimer = nil
        halt(nil)
        tearDownLink()
        input?.stop()
        frames?.onFrame = nil
        status = .idle
    }

    /// Updates settings that do not need a new socket (consent, confirmation limit, autoConfirm).
    public func update(_ change: (inout Config) -> Void) {
        change(&config)
    }

    // MARK: Outgoing

    /// Lets input flow again after a stop.
    public func resumeInput() { stopped = false; refreshActing() }

    public func sendText(_ text: String, replay: Bool = false) {
        resumeInput()
        send(.textAppend(text, replay: replay, pointer: ClientSession.pointer()))
    }

    /// One push-to-talk chunk (PCM16 LE 24 kHz mono). Call from main.
    public func sendAudio(_ chunk: Data) {
        guard mayTalk, socketOpen, !chunk.isEmpty else { return }
        audioSeq &+= 1
        sendBinary(MediaHeader(kind: .audio, ts: clock.now(), seq: audioSeq).packet(chunk))
    }

    /// End of a push-to-talk utterance, with the pointer so "click here" lands where the user points.
    public func endAudio() { send(.audioEnd(pointer: ClientSession.pointer())) }

    public func taskAction(_ action: ClientEvent.TaskAction, id: String) { send(.task(action, id: id)) }

    public func setMemory(_ text: String) { send(.memorySet(text)) }

    /// Changes spoken replies without reconnecting (`voice.set`).
    public func setVoice(speak: Bool, voice: String?, speed: Double) {
        let changed = speak != config.speak || voice != config.voice || speed != config.speed
        config.speak = speak; config.voice = voice; config.speed = speed
        guard changed, created != nil else { return }
        send(.voiceSet(speak: speak, voice: voice, speed: speed))
    }

    /// Stops the brain's voice now (`voice.stop`); chunks already on the way are dropped.
    public func stopVoice() {
        voiceMuted = true
        send(.voiceStop())
    }

    /// Hands-free Live mode: from now on audio streams continuously with no `input.audio.end`.
    /// Mic chunks should be ~100 ms in Live (see `VoiceIO.start(chunkMs:)`).
    public func startLive(speak: Bool, model: String? = nil) {
        resumeInput()
        // Live always has the screen: if capture never started on this connection (macOS can
        // report Screen Recording as off for a moment right after launch), start it now.
        if !capturing, frames != nil, Permissions.isGranted(.screenRecording) {
            if !config.captureEnabled { AppLog.note("capture: starting at Live start (was off for this connection)") }
            config.captureEnabled = true
            startCapture()
        }
        send(.liveStart(speak: speak, model: model))
    }

    public func stopLive() { send(.liveStop()) }
    /// The user is typing (sent at most every 250 ms while Live is on).
    public func typing() { send(.inputTyping()) }
    /// Text typed into Live.
    public func liveSay(_ text: String) { send(.liveSay(text)) }

    /// Asks the brain to type `text` into the focused field (through its safety gate).
    public func insertAnswer(_ text: String) {
        guard let clean = AnswerText.forInsert(text) else { return }
        insertPending = true
        resumeInput()
        send(.answerInsert(clean))
    }

    /// Stop button / stop shortcut: drop everything, release held input, NACK.
    public func userStop() {
        stopped = true
        halt(.escape)
        emit(.stopped(.escape))
    }

    /// From the capturer: frames have been held for a while (`reason`), or flow again (nil).
    public func reportFramesHeld(_ reason: String?, since: Double) {
        if let reason {
            guard framesHeld?.reason != reason else { return }
            framesHeld = (reason, since)
            emit(.notice(reason.contains("ccessibility") ? "Allow Accessibility to share the screen" : "Screen paused: a password field"))
        } else {
            guard framesHeld != nil else { return }
            framesHeld = nil
        }
        publishState(force: true)
    }

    /// From the capturer: a capture failure (reported once per distinct message).
    public func reportCaptureError(_ message: String) {
        capturing = false
        guard message != lastCaptureError else { return }
        AppLog.note("capture: \(message)")
        lastCaptureError = message
        emit(.captureError(message))
    }

    // MARK: Connection

    private var mayTalk: Bool { brainVerified || config.ownerToken == nil }

    private var interruptsOnInput: Bool {
        config.interruptOnUserInput ?? (config.mode == .dryRun)
    }

    /// Whether user input now counts as a takeover.
    public var acceptsTakeover: Bool {
        interruptsOnInput && !takeoverPending && !stopped && (planning || busy || !executor.held.isEmpty)
    }

    private func connect() {
        tearDownLink()
        let id = linkID
        status = .connecting
        let delegate = SocketDelegate(
            onOpen: { [weak self] in DispatchQueue.main.async { MainActor.assumeIsolated { self?.opened(id) } } },
            onClose: { [weak self] why in DispatchQueue.main.async { MainActor.assumeIsolated { self?.closed(id, why) } } })
        let session = URLSession(configuration: .ephemeral, delegate: delegate, delegateQueue: nil)
        let task = session.webSocketTask(with: config.brainURL)
        task.maximumMessageSize = 16 << 20
        urlSession = session
        socket = task
        task.resume()
        receive(task, id)
    }

    private func receive(_ task: URLSessionWebSocketTask, _ id: Int) {
        task.receive { [weak self] result in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, id == self.linkID else { return }
                    switch result {
                    case .failure(let e):
                        self.closed(id, "connection lost: \(e.localizedDescription)")
                    case .success(let msg):
                        switch msg {
                        case .string(let text): if let env = try? Envelope.decode(text) { self.handle(env) }
                        case .data(let data): self.handleBinary(data)
                        @unknown default: break
                        }
                        if let t = self.socket, id == self.linkID { self.receive(t, id) }
                    }
                }
            }
        }
    }

    private func opened(_ id: Int) {
        guard id == linkID, !userClosed else { return }
        socketOpen = true
        status = .handshaking
        var nonce: String?
        var proof: String?
        if let token = config.ownerToken {
            let n = OwnerProof.newNonce()
            nonce = n
            proof = OwnerProof.appProof(token: token, nonce: n)
        }
        expectedNonce = nonce
        let displays = frames?.displays() ?? ClientSession.displays()
        let create = SessionCreate(mode: config.mode, displays: displays, targetApp: config.targetApp,
                                   capture: config.captureMode, confirmations: config.confirmations,
                                   capabilities: Palantiri.capabilities + config.extraCapabilities,
                                   ownerNonce: nonce, ownerProof: proof,
                                   speak: config.speak, voice: config.voice,
                                   speed: config.speed == 1 ? nil : config.speed)
        sendRaw(ClientEvent.sessionCreate(create))
        handshakeTimer?.invalidate()
        handshakeTimer = Timer.scheduledTimer(withTimeInterval: 10, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, id == self.linkID, self.created == nil, !self.userClosed else { return }
                self.fail("The brain did not answer in time, so nothing was sent to it.", reconnect: true)
            }
        }
    }

    private func closed(_ id: Int, _ why: String) {
        guard id == linkID else { return }
        fail(why, reconnect: true)
    }

    /// Drops the link; reconnects when it had been up (or was already retrying).
    private func fail(_ why: String, reconnect allowRetry: Bool) {
        let wasUp = everConnected
        halt(nil)
        tearDownLink()
        status = .disconnected(why)
        emit(.disconnected(why))
        guard allowRetry, !userClosed, config.autoReconnect, wasUp || reconnect.attempt > 0 else { return }
        scheduleReconnect(why)
    }

    private func scheduleReconnect(_ why: String) {
        guard let delay = reconnect.nextDelay() else {
            everConnected = false
            emit(.gaveUp("Can't reach the brain after \(reconnect.tries) tries: \(why)"))
            return
        }
        let attempt = reconnect.attempt
        status = .reconnecting(attempt: attempt, delay: delay)
        emit(.reconnecting(attempt: attempt, of: reconnect.tries, delay: delay))
        reconnectTimer = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.userClosed else { return }
                if let prepare = self.prepareReconnect {
                    prepare(self.config) { [weak self] newConfig in
                        guard let self, !self.userClosed else { return }
                        guard let newConfig else { self.reconnect.reset(); self.emit(.gaveUp(why)); return }
                        self.config = newConfig
                        self.connect()
                    }
                } else {
                    self.connect()
                }
            }
        }
    }

    private func tearDownLink() {
        linkID += 1   // late callbacks from the old socket are ignored
        handshakeTimer?.invalidate(); handshakeTimer = nil
        stateTimer?.invalidate(); stateTimer = nil
        if capturing || frames != nil { frames?.stop() }
        capturing = false
        socket?.cancel(with: .normalClosure, reason: nil)
        socket = nil
        urlSession?.invalidateAndCancel()
        urlSession = nil
        socketOpen = false
        brainVerified = false
        created = nil
        sessionID = nil
        expectedNonce = nil
        lastState = nil
        closePendingConfirm(answer: nil)
    }

    // MARK: Sending

    private func send(_ event: ClientEvent) {
        guard mayTalk else { return }
        sendRaw(event)
    }

    private func sendRaw(_ event: ClientEvent) {
        guard let socket, socketOpen else { return }
        let env = event.envelope(session: sessionID, ts: clock.now())
        guard let text = try? env.encoded() else { emit(.log("could not encode \(event.type)")); return }
        let id = linkID
        socket.send(.string(text)) { [weak self] err in
            guard let err else { return }
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.closed(id, "send failed: \(err.localizedDescription)") } }
        }
    }

    private func sendBinary(_ data: Data) {
        guard let socket, socketOpen else { return }
        let id = linkID
        socket.send(.data(data)) { [weak self] err in
            guard let err else { return }
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.closed(id, "send failed: \(err.localizedDescription)") } }
        }
    }

    private func emit(_ e: Event) { onEvent?(e) }

    // MARK: Incoming

    /// Binary from the brain: kind 3 is its voice.
    private func handleBinary(_ data: Data) {
        guard brainVerified || (config.ownerToken == nil && created != nil) else { return }
        guard let (header, payload) = try? MediaHeader.parse(data), header.kind == .voice else { return }
        guard !voiceMuted, !payload.isEmpty else { return }
        emit(.voiceAudio(payload))
    }

    private func handle(_ env: Envelope) {
        let event = BrainEvent(env)
        if case .sessionCreated(let c) = event { sessionCreated(c); return }
        guard brainVerified || (config.ownerToken == nil && created != nil) else { return }
        switch event {
        case .sessionCreated: return
        case .label(let l):
            let previous = label
            label = l.kind
            planning = label == .thinking || label == .working
            if label == .paused || label == .listening {
                takeoverPending = false
                halt(nil)
            }
            if previous == .waiting && label != .waiting { closePendingConfirm(answer: false) }
            refreshActing()
        case .commands(let batch):
            guard !takeoverPending else { break }
            for var cmd in batch.cmds {
                guard seen.take(cmd.cmdId) else { emit(.log("\(cmd.cmdId) delivered again, not run")); continue }
                if cmd.frameSeq == nil { cmd.frameSeq = batch.frameSeq ?? cmd.seq }
                queue.append(cmd)
            }
            pump()
        case .safetyStarted(let s):
            if let t = s.target, !takeoverPending, !stopped, config.flyToTargets,
               let f = frame(for: s.frameSeq) ?? latestFrame {
                let g = f.globalPoint(x: t.x, y: t.y)
                emit(.preview(x: g.x, y: g.y))
            }
        case .safetyFinished(let s):
            if s.outcome == "block" || s.withdrawn == true {
                emit(.cancelPreview)
                if s.outcome == "block" { emit(.notice(s.reason ?? "Blocked for safety")) }
            }
        case .confirmRequest(let r):
            guard !takeoverPending else { break }
            confirm(r)
        case .say(let text):
            if !stopped { speech?.speak(text) }
        case .error(let e):
            if e.code == "insert" || e.code == "bad_event" { insertPending = false }
        case .axQuery(let q):
            answer(q)
        case .voiceStarted:
            voiceMuted = false
        default:
            break
        }
        emit(.brain(event))
    }

    private func sessionCreated(_ c: SessionCreated) {
        guard created == nil else { return }
        if let token = config.ownerToken, let nonce = expectedNonce {
            guard OwnerProof.verifyBrain(c.ownerProof, token: token, nonce: nonce) else {
                emit(.notice("Another program answered as the brain"))
                fail("Another program is answering on the brain's port and could not prove it is the brain Palantiri started. Nothing was sent to it.",
                     reconnect: false)
                return
            }
        }
        handshakeTimer?.invalidate(); handshakeTimer = nil
        brainVerified = true
        created = c
        sessionID = c.session
        seen.clear()
        tables.removeAll(); tableOrder.removeAll()
        everConnected = true
        reconnect.reset()
        voiceMuted = false
        status = .connected
        startCapture()
        stateTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.publishState(force: false) }
        }
        publishState(force: true)
        emit(.connected(c))
    }

    // MARK: Confirmations

    private func confirm(_ r: ConfirmRequest) {
        closePendingConfirm(answer: false)
        guard let handler = onConfirm else {
            send(.confirmReply(id: r.confirmId, approved: config.autoConfirm ?? false))
            return
        }
        let wait = ConfirmTiming.wait(requested: r.countdownS, limit: config.confirmCountdown)
        let id = r.confirmId
        let timer = Timer.scheduledTimer(withTimeInterval: wait, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.answerConfirm(id, false) }
        }
        pendingConfirm = (id, timer)
        handler(ConfirmPrompt(id: id, cmdId: r.cmdId, summary: r.summary, countdown: wait)) { [weak self] yes in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.answerConfirm(id, yes) } }
        }
    }

    private func answerConfirm(_ id: String, _ yes: Bool) {
        guard pendingConfirm?.id == id else { return }   // answered once only
        closePendingConfirm(answer: yes)
    }

    /// Ends the pending confirmation; `answer` nil = drop it without replying.
    private func closePendingConfirm(answer: Bool?) {
        guard let p = pendingConfirm else { return }
        pendingConfirm = nil
        p.timer?.invalidate()
        if let answer { send(.confirmReply(id: p.id, approved: answer)) }
        emit(.confirmClosed(id: p.id))
    }

    // MARK: Command pump

    private func pump() {
        guard inFlight == nil, !queue.isEmpty else { return }
        let cmd = queue.removeFirst()
        inFlight = cmd
        busy = true
        refreshActing()
        emit(.commandStarted(cmd))
        let gen = generation
        let now = clock.now()

        // Which mode may run it: dry-run always maps only; otherwise it must be the
        // session's own mode (a wire mode can never upgrade input).
        let wire = cmd.mode
        let runMode: Mode?
        if stopped { runMode = nil }
        else if wire == .dryRun { runMode = .dryRun }
        else if wire == config.mode { runMode = wire }
        else { runMode = nil }
        guard let mode = runMode else { return finish(cmd, .refused(cmd.cmdId, at: now, "mode_unavailable")) }

        let frame = frame(for: cmd.frameSeq) ?? latestFrame
        guard let outcome = CommandParser.parse(cmd.line, width: frame?.width, height: frame?.height) else {
            return finish(cmd, .refused(cmd.cmdId, at: now, "bad_command: unparsed"))
        }
        let parsed: ParsedCommand
        switch outcome {
        case .rejected(let why): return finish(cmd, .refused(cmd.cmdId, at: now, "bad_command: \(why)"))
        case .command(let c): parsed = c
        }

        if mode == .guide && !parsed.isGuideSafe {
            return finish(cmd, .refused(cmd.cmdId, at: now, "guide_mode: Guide mode never acts"))
        }

        if insertPending, case .type = parsed {
            insertPending = false
        }

        var table: ElementTablePayload?
        if let n = parsed.element {
            guard let ref = cmd.element, ref.n == n, let t = tables[ref.table],
                  t.elements?.contains(where: { $0.n == n }) == true else {
                return finish(cmd, .refused(cmd.cmdId, at: now, "stale_target: element table changed"))
            }
            table = t
            if config.flyToTargets, !parsed.isShow, let row = t.elements?.first(where: { $0.n == n }), let f = frame {
                let g = f.globalPoint(x: row.x + row.w / 2, y: row.y + row.h / 2)
                emit(.fly(x: g.x, y: g.y))
            }
        }

        if let p = parsed.point, parsed.element == nil {
            // A scroll moves whatever is under the point: the screen changing (often by an
            // earlier scroll) never makes it wrong.
            if case .inspect = parsed {} else if case .copy = parsed {} else if case .scroll = parsed {}
            else if history.isStale(seq: cmd.frameSeq, now: now, point: p) {
                return finish(cmd, .refused(cmd.cmdId, at: now, "stale_target: the screen changed under the target"))
            }
        }

        if case .wait(let ms) = parsed {
            DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(ms)) { [weak self] in
                MainActor.assumeIsolated {
                    guard let self, self.generation == gen else { return }
                    self.finish(cmd, CommandResult(cmdId: cmd.cmdId, ok: true, at: self.clock.now(),
                                                   observed: .init(via: "noop")))
                }
            }
            return
        }

        showOnOverlay(parsed, frame: frame, table: table)
        if parsed.isMutating, parsed.element == nil, config.flyToTargets, let p = parsed.point, let f = frame {
            let g = f.globalPoint(x: p.x, y: p.y)
            emit(.fly(x: g.x, y: g.y))
        }

        // Act as the drawn cursor lands, not before (half a second at most).
        let landing = config.flyToTargets && parsed.isMutating ? min(cursorLandsIn?() ?? 0, 0.5) : 0
        let executor = self.executor
        Task { [weak self] in
            if landing > 0.005 { try? await Task.sleep(nanoseconds: UInt64(landing * 1_000_000_000)) }
            guard let self, self.generation == gen else { return }
            let result = await executor.execute(cmd, mode: mode, frame: frame, table: table)
            guard self.generation == gen else { return }
            self.finish(cmd, result)
        }
    }

    /// Point and drawing lines go to the overlay as events.
    private func showOnOverlay(_ c: ParsedCommand, frame: CapturedFrame?, table: ElementTablePayload?) {
        switch c {
        case .pointAt(let x, let y, let label):
            guard let f = frame else { return }
            let g = f.globalPoint(x: x, y: y)
            emit(.point(x: g.x, y: g.y, rect: nil, label: label))
        case .elementPoint(let n, let label):
            guard let f = frame, let row = table?.elements?.first(where: { $0.n == n }) else { return }
            let a = f.globalPoint(x: row.x, y: row.y)
            let b = f.globalPoint(x: row.x + row.w, y: row.y + row.h)
            let rect = CGRectCodable(x: a.x, y: a.y, width: b.x - a.x, height: b.y - a.y)
            emit(.point(x: rect.x + rect.width / 2, y: rect.y + rect.height / 2, rect: rect, label: label ?? (row.name.isEmpty ? nil : row.name)))
        case .draw(let d):
            if d.shape == "clear" { emit(.clearInk) } else { emit(.draw(d, frame: frame)) }
        default:
            break
        }
    }

    private func finish(_ cmd: WireCommand, _ result: CommandResult) {
        guard inFlight?.cmdId == cmd.cmdId else { return }   // NACKed meanwhile
        inFlight = nil
        busy = !queue.isEmpty
        lastRanCmd = cmd.cmdId
        var r = result
        if var planned = r.observed?.planned, planned.count > 12 { planned = Array(planned.prefix(12)); r.observed?.planned = planned }
        send(.commandResults([r]))
        AppLog.note("command: \(r.ok ? "ok" : "failed") via \(r.observed?.via ?? "-")\(r.ok ? "" : " \(r.error ?? "")".prefix(120))")
        emit(.commandFinished(cmd, r))
        refreshActing()
        DispatchQueue.main.async { MainActor.assumeIsolated { self.pump() } }
    }

    // MARK: Stops

    private func userTookOver() {
        guard acceptsTakeover else { return }
        halt(.userInput)
    }

    private func escapeTwice() {
        halt(.escape)
        stopped = true
        refreshActing()
        emit(.stopped(.escape))
        emit(.escapedTwice)
    }

    /// Drops queued and in-flight commands, releases held input and, with a
    /// scope, tells the brain (`computer.input.nack`).
    private func halt(_ scope: NackScope?) {
        let interruptPlan = scope == .userInput && interruptsOnInput && planning && !takeoverPending
        planning = false
        emit(.cancelPreview)
        let ids = (inFlight.map { [$0.cmdId] } ?? []) + queue.map(\.cmdId)
        queue.removeAll()
        insertPending = false
        if scope == .escape {
            speech?.stop()
            voiceMuted = true
            emit(.clearInk)
        }
        inFlight = nil
        busy = false
        generation = UUID()
        let released = executor.held
        executor.releaseAll()
        if let scope, interruptPlan || !ids.isEmpty || scope == .escape || !released.isEmpty {
            if scope == .userInput {
                if takeoverPending { refreshActing(); return }   // a second interrupt sends nothing
                takeoverPending = true
            }
            send(.inputNack(scope: scope, cmdIds: ids, released: released))
        }
        refreshActing()
    }

    private func refreshActing() { input?.acting = acceptsTakeover }

    /// Background: the app Palantiri works in changed (it opened another app or a
    /// link); watch that app's window from now on.
    public func setWorkApp(_ pid: pid_t) {
        guard config.mode == .background, !config.isPrivate, pid != getpid(), pid != config.targetPID else { return }
        config.targetPID = pid
        AppLog.note("background: now working in \(NSRunningApplication(processIdentifier: pid)?.localizedName ?? "another app")")
        guard capturing, let frames else { return }
        frames.stop()
        capturing = false
        startCapture()
    }

    // MARK: Frames

    private func startCapture() {
        guard config.captureEnabled, let frames, !capturing else { return }
        if config.captureMode == .app && config.targetPID == nil {
            reportCaptureError(config.targetApp == nil ? "Choose an app to share" : "Show the shared app's window")
            return
        }
        capturing = true
        // Private mode and Background watch one app's own windows (even covered ones).
        let pid = config.isPrivate ? config.targetPID : nil     // Private watches one app; the rest, the display
        let display = pid != nil ? nil : ClientSession.displayUnderPointer()
        let id = linkID
        Task { [weak self] in
            do {
                try await frames.start(display: display, targetPID: pid)
            } catch {
                guard let self, id == self.linkID, self.capturing else { return }
                // Background whose work app has no window to watch (minimised, on another
                // Space): watch the display until Palantiri opens the app it works in.
                if self.config.mode == .background, !self.config.isPrivate, pid != nil, (error as NSError).code == 2,
                   Permissions.isGranted(.screenRecording) {
                    AppLog.note("background: work app has no window to watch; watching the display")
                    do {
                        try await frames.start(display: ClientSession.displayUnderPointer(), targetPID: nil)
                        return
                    } catch {
                        guard id == self.linkID, self.capturing else { return }
                    }
                }
                let msg = Permissions.isGranted(.screenRecording)
                    ? ((error as NSError).code == 2 ? "Show the shared app's window" : "Screen capture failed. Try reconnecting.")
                    : "Check Screen Recording permission"
                self.reportCaptureError(msg)
            }
        }
    }

    private func sendFrame(_ f: CapturedFrame) {
        guard socketOpen, mayTalk, created != nil, !userClosed else { return }
        guard f.seq > lastFrameSeq || lastFrameSeq == 0 else { return }   // the brain refuses non-increasing seqs
        lastCaptureError = nil
        lastFrameSeq = f.seq
        let ts = max(clock.now(), f.captured)
        sendBinary(MediaHeader(kind: .frame, ts: ts, seq: f.seq).packet(f.jpeg))
        // The frame's area in global points always goes along: a frame can be
        // cropped (Private mode) or span every connected display.
        send(.frameMeta(FrameMeta(frame: f, ts: ts, cropped: true)))
        history.record(seq: Int(f.seq), ts: f.captured, changedRect: f.changedRect)
        var light = f
        light.jpeg = Data()
        framesBySeq[f.seq] = light
        if framesBySeq.count > 64, let lowest = framesBySeq.keys.min() { framesBySeq.removeValue(forKey: lowest) }
        latestFrame = f
        emit(.frameSent(f))
        refreshTable(f)
    }

    private func frame(for seq: Int?) -> CapturedFrame? {
        guard let seq, seq >= 0, let s = UInt32(exactly: seq) else { return nil }
        return framesBySeq[s]
    }

    /// Reads and pushes an element table for the frame (target app only; one read at a time).
    private func refreshTable(_ f: CapturedFrame) {
        // The front app's on-screen controls (or the shared app's in Private mode): the
        // model then presses links and buttons by name instead of guessing pixels.
        guard let elements, !stopped else { return }
        let pid = config.targetPID
        if tableReading { pendingTableFrame = f; return }
        tableReading = true
        let id = linkID
        Task { [weak self] in
            let table = await elements.table(for: f, targetPID: pid)
            guard let self, id == self.linkID else { return }
            self.tableReading = false
            if var t = table {
                t.frameSeq = Int(f.seq)
                if t.unchanged != true {
                    self.tables[t.table] = t
                    self.tableOrder.append(t.table)
                    if self.tableOrder.count > 64 { self.tables.removeValue(forKey: self.tableOrder.removeFirst()) }
                } else if var known = self.tables[t.table] {
                    known.frameSeq = t.frameSeq
                    self.tables[t.table] = known
                }
                self.send(.axElements(t))
            }
            if let next = self.pendingTableFrame { self.pendingTableFrame = nil; self.refreshTable(next) }
        }
    }

    private func answer(_ q: AXQuery) {
        let frame = latestFrame
        let pid = config.targetPID
        let app = pid.flatMap { NSRunningApplication(processIdentifier: $0)?.localizedName }
            ?? NSWorkspace.shared.frontmostApplication?.localizedName
        if let typed = q.typed {
            Task { [weak self, elements] in
                let check = await elements?.check(typed: typed, targetPID: pid)
                self?.send(.axResult(queryId: q.queryId, app: app, elements: [], frame: nil, typed: check))
            }
            return
        }
        guard let elements, let frame else {
            send(.axResult(queryId: q.queryId, app: app, elements: [], frame: latestFrame.map { [$0.width, $0.height] }))
            return
        }
        Task { [weak self] in
            let table = await elements.table(for: frame, targetPID: pid)
            self?.send(.axResult(queryId: q.queryId, app: app, elements: table?.elements ?? [], frame: [frame.width, frame.height]))
        }
    }

    // MARK: client.state

    private func publishState(force: Bool) {
        guard mayTalk, created != nil else { return }
        if busy && !force { return }
        let front = NSWorkspace.shared.frontmostApplication
        let frontName: String?
        if config.isPrivate {
            frontName = (front?.processIdentifier == config.targetPID) ? front?.localizedName : nil
        } else {
            frontName = front?.localizedName
        }
        readFocusInBackground()
        let p = ClientSession.pointer() ?? WirePoint(x: 0, y: 0)
        var state = ClientState(held: executor.held, pointer: p, frontmostApp: frontName, axFocus: focus,
                                framesHeld: framesHeld?.reason, framesHeldSince: framesHeld?.since)
        state.frontWindow = Self.frontWindow(pid: front?.processIdentifier)
        if !force, let last = lastState, state.sameReport(as: last) { return }
        lastState = state
        send(.clientState(state))
    }

    /// The front app's top normal window, in global points (nil for Palantiri itself).
    nonisolated static func frontWindow(pid: pid_t?) -> [Double]? {
        guard let pid, pid != getpid(),
              let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                as? [[String: Any]] else { return nil }
        for w in list where (w[kCGWindowOwnerPID as String] as? Int).map(pid_t.init) == pid
            && (w[kCGWindowLayer as String] as? Int ?? 0) == 0 {
            guard let bd = w[kCGWindowBounds as String] as? NSDictionary, let r = CGRect(dictionaryRepresentation: bd),
                  r.width >= 80, r.height >= 80 else { continue }
            return [Double(r.minX), Double(r.minY), Double(r.width), Double(r.height)]
        }
        return nil
    }

    /// Reads the focused element off the main thread; the result goes in the next report.
    private func readFocusInBackground() {
        guard let elements, !focusReading, AXIsProcessTrusted() else { return }
        focusReading = true
        let pid = config.targetPID
        let after = lastRanCmd
        let reader = UncheckedBox(elements)
        DispatchQueue.global(qos: .utility).async { [weak self] in
            var report = reader.value.focus(targetPID: pid)
            report?.afterCmd = after
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.focus = report
                    self?.focusReading = false
                }
            }
        }
    }

    // MARK: System helpers

    /// The pointer in global points (top-left origin).
    public nonisolated static func pointer() -> WirePoint? {
        guard let loc = CGEvent(source: nil)?.location else { return nil }
        return WirePoint(x: loc.x, y: loc.y)
    }

    /// Active displays, main first, as `session.create` wants them.
    public nonisolated static func displays() -> [DisplayInfo] {
        var count: UInt32 = 0
        CGGetActiveDisplayList(0, nil, &count)
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
        CGGetActiveDisplayList(count, &ids, &count)
        let main = CGMainDisplayID()
        return ids.sorted { a, _ in a == main }.map { id in
            let b = CGDisplayBounds(id)
            var scale = 1.0
            if let mode = CGDisplayCopyDisplayMode(id), mode.width > 0 { scale = Double(mode.pixelWidth) / Double(mode.width) }
            return DisplayInfo(id: id, widthPt: b.width, heightPt: b.height, scale: scale, origin: [b.minX, b.minY])
        }
    }

    nonisolated static func displayUnderPointer() -> CGDirectDisplayID? {
        guard let p = pointer() else { return nil }
        return displays().first { d in
            p.x >= d.origin[0] && p.x < d.origin[0] + d.widthPt && p.y >= d.origin[1] && p.y < d.origin[1] + d.heightPt
        }?.id
    }

    /// A running app's pid from a name, bundle id or pid string.
    public nonisolated static func resolvePID(_ target: String) -> pid_t? {
        if let n = Int32(target), NSRunningApplication(processIdentifier: n) != nil { return n }
        let apps = NSWorkspace.shared.runningApplications
        if let a = apps.first(where: { $0.bundleIdentifier?.caseInsensitiveCompare(target) == .orderedSame }) { return a.processIdentifier }
        return apps.first { $0.localizedName?.caseInsensitiveCompare(target) == .orderedSame }?.processIdentifier
    }
}

/// Carries a non-Sendable reference to another queue (the reader is thread-safe by contract).
private struct UncheckedBox<T>: @unchecked Sendable { let value: T; init(_ v: T) { value = v } }

/// URLSession delegate that forwards open/close; the session hops to main.
private final class SocketDelegate: NSObject, URLSessionWebSocketDelegate, @unchecked Sendable {
    let onOpen: () -> Void
    let onClose: (String) -> Void
    private var closedOnce = false
    private let lock = NSLock()

    init(onOpen: @escaping () -> Void, onClose: @escaping (String) -> Void) {
        self.onOpen = onOpen
        self.onClose = onClose
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?) {
        onOpen()
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        var why = "closed (\(closeCode.rawValue))"
        if let reason, let s = String(data: reason, encoding: .utf8), !s.isEmpty { why += ": \(s)" }
        once(why)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        once(error.map { "connection failed: \($0.localizedDescription)" } ?? "closed")
    }

    private func once(_ why: String) {
        lock.lock()
        let first = !closedOnce
        closedOnce = true
        lock.unlock()
        if first { onClose(why) }
    }
}
