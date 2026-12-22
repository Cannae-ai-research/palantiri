import AppKit
import AVFoundation
import Combine
import PalantiriClient
import PalantiriCore
import SwiftUI

/// The one observable object behind every screen: persisted settings, the
/// session lifecycle, tasks and history, consent, and the companion.
final class AppState: ObservableObject {
    enum DemoState: Equatable {
        case idle
        case running(instant: Bool)
        case done(planned: Int, said: String?, instant: Bool)
        case failed(String)
    }

    enum Pane: String, CaseIterable, Identifiable {
        case general, appearance, shortcuts, updates, models, voice, memory, safety, privacy, permissions, advanced, about
        var id: String { rawValue }
        var title: String { rawValue.prefix(1).uppercased() + rawValue.dropFirst() }
        /// The settings sidebar, in groups.
        static let groups: [(String, [Pane])] = [
            ("Palantiri", [.general, .appearance, .shortcuts, .updates]),
            ("Intelligence", [.models, .voice, .memory]),
            ("Privacy & Safety", [.safety, .privacy, .permissions]),
            ("More", [.advanced, .about]),
        ]

        /// One line under the page title.
        var blurb: String {
            switch self {
            case .general: return "How Palantiri works and starts."
            case .appearance: return "Dark, light, or follow your Mac."
            case .shortcuts: return "Keys that call, stop and open Palantiri."
            case .updates: return "Keep Palantiri up to date."
            case .models: return "The AI that plans and the voice model for Live."
            case .voice: return "How Palantiri listens and talks back."
            case .memory: return "What Palantiri remembers between sessions."
            case .safety: return "When Palantiri asks before acting, and how to stop it."
            case .privacy: return "What Palantiri sees and what leaves your Mac."
            case .permissions: return "What macOS lets Palantiri do."
            case .advanced: return "The brain and your task history."
            case .about: return ""
            }
        }

        /// The tile colour in the sidebar.
        var tint: Color {
            switch self {
            case .general, .shortcuts: return Color(hex: 0x6B6B76)
            case .appearance: return Color(hex: 0x3A3A44)
            case .updates: return Color(hex: 0x2E9C6A)
            case .models: return Color(hex: 0x2E6BF0)
            case .voice: return Color(hex: 0xE0457B)
            case .memory: return Color(hex: 0x8E5BE8)
            case .safety: return Color(hex: 0xE26A2C)
            case .privacy: return Color(hex: 0x2E9C6A)
            case .permissions: return Color(hex: 0x1E8FBF)
            case .advanced: return Color(hex: 0x55555F)
            case .about: return Color(hex: 0x2E6BF0)
            }
        }

        var symbol: String {
            switch self {
            case .appearance: return "circle.lefthalf.filled"
            case .general: return "gearshape"
            case .models: return "cpu"
            case .voice: return "waveform"
            case .memory: return "brain"
            case .safety: return "hand.raised"
            case .shortcuts: return "command"
            case .updates: return "arrow.down.circle"
            case .permissions: return "checkmark.shield"
            case .privacy: return "lock"
            case .advanced: return "slider.horizontal.3"
            case .about: return "info.circle"
            }
        }
    }

    let defaults: UserDefaults
    let companion: CompanionController
    var orb: CompanionModel { companion.model }

    // MARK: Persisted settings

    @Published var mode: Mode { didSet { save(mode.rawValue, "mode"); if mode != oldValue { modeChanged() } } }
    @Published var brainURL: String { didSet { save(brainURL, "brainURL") } }
    @Published var provider: String { didSet { save(provider, "provider") } }
    @Published var model: String { didSet { save(model, "model") } }
    @Published var confirmRisky: Bool { didSet { save(confirmRisky, "confirmRisky"); reconnectIfOpen() } }
    @Published var countdown: Int {
        didSet {
            let c = min(max(countdown, 1), 10)
            if c != countdown { countdown = c; return }
            save(countdown, "countdown"); link?.setCountdown(Double(countdown))
        }
    }
    /// Dark (the night look), Light (day: white with dark stars) or the Mac's own.
    @Published var appearance: String = UserDefaults.standard.string(forKey: "appearance") ?? "dark" {
        didSet {
            UserDefaults.standard.set(appearance, forKey: "appearance")
            Self.applyAppearance(appearance)
        }
    }

    static func applyAppearance(_ look: String) {
        switch look {
        case "light": NSApp.appearance = NSAppearance(named: .aqua)
        case "system": NSApp.appearance = nil
        default: NSApp.appearance = NSAppearance(named: .darkAqua)
        }
        // Window backgrounds are plain NSColors: refresh them for the new look.
        for w in NSApp.windows where w.backgroundColor != .clear { w.backgroundColor = NSColor(Theme.black) }
    }

    /// The main window's page: Live (voice) or Text (chat).
    enum Surface: String { case live, text }
    @Published var surface: Surface = Surface(rawValue: UserDefaults.standard.string(forKey: "surface") ?? "") ?? .live {
        didSet {
            UserDefaults.standard.set(surface.rawValue, forKey: "surface")
            if surface == .live && mode == .dryRun { mode = .action }     // Live always really acts
        }
    }
    @Published var showCompanion: Bool { didSet { save(showCompanion, "showBuddy"); companion.setVisible(showCompanion) } }
    @Published var followCursor: Bool { didSet { save(followCursor, "followCursor") } }
    @Published var cursorSpeed: String { didSet { save(cursorSpeed, "cursorSpeed"); applySpeed() } }
    @Published var letModelSeeApp: Bool { didSet { save(letModelSeeApp, "modelSeesApp") } }
    @Published var onboarded: Bool { didSet { save(onboarded, "onboarded") } }
    @Published var captureMode: CaptureScope { didSet { save(captureMode.rawValue, "captureMode"); reconnectIfOpen() } }
    @Published var privateApp: String { didSet { save(privateApp, "privateApp"); if captureMode == .app { reconnectIfOpen() } } }
    @Published var consent: [String]? { didSet { defaults.set(consent?.sorted(), forKey: "disclosureRecipients") } }
    @Published var autoStartBrain: Bool { didSet { save(autoStartBrain, "autoStartBrain") } }
    @Published var voiceLanguage: String { didSet { save(voiceLanguage, "voiceLanguage") } }
    @Published var pointerTolerance: String { didSet { save(pointerTolerance, "pointerTolerance"); reconnectIfOpen() } }
    /// Speak replies (on by default): the brain's natural voice, or the Mac's when it has none.
    @Published var voiceOn: Bool {
        didSet { save(voiceOn, "voiceOn"); if !voiceOn { stopSpeaking() }; voiceSettingsChanged() }
    }
    /// The brain's voice (a realtime voice such as `marin`).
    @Published var naturalVoice: String { didSet { save(naturalVoice, "liveVoice"); voiceSettingsChanged() } }
    /// The brain's speaking speed, 0.5...2.
    @Published var voiceSpeed: Double { didSet { save(voiceSpeed, "voiceSpeed"); voiceSettingsChanged(debounce: true) } }
    /// Turn Live on when Palantiri opens (only if the microphone is already allowed).
    @Published var liveAtStart: Bool { didSet { save(liveAtStart, "liveAtStart") } }
    /// ⌃Space held to talk (the old way) instead of toggling the Live panel.
    @Published var pushToTalk: Bool { didSet { save(pushToTalk, "pushToTalk") } }
    /// The realtime model (or Azure deployment) Live uses.
    /// Sent to the brain it starts as PALANTIRI_LIVE_MODEL.
    @Published var liveModel: String { didSet { save(liveModel, "liveModel") } }
    @Published var voiceName: String { didSet { save(voiceName, "voiceName") } }
    @Published var voiceRate: Double { didSet { save(voiceRate, "voiceRate") } }
    @Published var talkCombo: KeyCombo { didSet { saveShortcuts() } }
    @Published var stopCombo: KeyCombo? { didSet { saveShortcuts() } }
    @Published var openCombo: KeyCombo? { didSet { saveShortcuts() } }
    @Published var microphoneUID: String? { didSet { saveShortcuts() } }
    @Published var onboardingStep: String? { didSet { defaults.set(onboardingStep, forKey: "onboardingStep") } }

    // MARK: Runtime

    @Published var status: ConnectionStatus = .off
    @Published var label: CompanionState = .idle
    @Published var tasks: [TaskRecord] = []
    @Published var draft = ""
    @Published var listening = false
    @Published var brainNote: String?
    @Published var answer: String?
    @Published var answerNote: String?
    @Published var answerIsProblem = false
    @Published var shortcutNote: String?
    /// Permissions Palantiri needs that macOS has not granted. Checked at every
    /// launch and whenever the app comes forward; never prompts.
    @Published var missingPermissions: [Permission] = []
    /// True while looking for a working model provider on this Mac.
    @Published var detectingProviders = false
    /// "Connected to Codex automatically" and similar, shown once.
    @Published var providerNote: String?
    /// Connect to a detected provider when the selected one cannot work.
    @Published var autoConnectProviders: Bool { didSet { save(autoConnectProviders, "autoConnectProviders") } }
    private var detectedThisLaunch = false
    @Published var openShortcutNote: String?
    @Published var needsDisclosure = false
    @Published var demo: DemoState = .idle
    @Published var forcedMode: Mode?
    /// A replay runs once as a dry run; the user's own mode comes back after it.
    private var replaying = false
    @Published var micLevel: Double = 0
    @Published var keysVersion = 0
    @Published var selectedTaskID: UUID?
    @Published var settingsPane: Pane = .general
    @Published var brainReportsVoiceLocal: Bool?
    /// From `session.created`: the brain speaks replies itself (nil = not connected yet).
    @Published var brainVoiceOut: Bool?
    /// The brain's voice names.
    @Published var brainVoices: [VoiceOption] = []
    /// Live mode: the mic stays open and Palantiri answers out loud.
    /// The Text page's conversation with Live (typed and spoken turns, and replies).
    struct ChatLine: Identifiable, Equatable, Codable {
        var id = UUID()
        let user: Bool
        let text: String
        /// A Palantiri note (an error), not a reply.
        var note = false
    }
    /// One saved Text-page conversation.
    struct Conversation: Identifiable, Equatable, Codable {
        var id = UUID()
        var title: String
        var started: Date
        var updated: Date
        var lines: [ChatLine]
    }
    @Published var chat: [ChatLine] = [] { didSet { if chat != oldValue { storeChat() } } }
    /// Every Text-page conversation, newest first (saved on this Mac).
    @Published private(set) var conversations: [Conversation] = []
    @Published private(set) var conversationID: UUID?
    /// User lines already shown while their echo from Live is on its way.
    private var echoes: [String] = []
    private var conversationsURL: URL?
    /// When the Text page last sent a request (the bar pops out if Palantiri then loses focus).
    private var lastTextRequest: Date?
    private var resignObserver: NSObjectProtocol?
    /// Typed before Live was ready: sent once it is on.
    private var pendingTyped: [String] = []
    /// Live without the microphone (started by typing on the Text page).
    @Published private(set) var liveTyping = false
    @Published var liveOn = false { didSet { if liveOn != oldValue { watchTyping(liveOn) } } }
    private var typingMonitors: [Any] = []
    private var lastTypingSent = Date.distantPast
    /// Stopped from the Live bar: no listening, no screen, no work, until the user
    /// turns Palantiri back on (Start, ⌃Space or a typed request).
    @Published var paused = false
    /// What the user is saying in Live (partial, then final).
    @Published var liveHeard = ""
    /// What Palantiri is saying in Live.
    @Published var liveReply = ""
    /// Palantiri's voice is playing.
    @Published var speaking = false
    /// Level 0...1 of Palantiri's voice while it plays.
    @Published var speakLevel: Double = 0
    /// The floating Live panel is on screen.
    @Published var panelShown = false
    /// The panel's mode: Voice (mic open, Live) or Typing (mic off, field focused).
    @Published var panelVoice = true
    /// The Live bar's text box is open: type to Live (Live keeps listening).
    @Published var panelTyping = false
    /// The text box shows (and the keyboard icon is lit): the user picked it, or
    /// Live cannot listen (an error or the microphone off) so typing is the way in.
    var typingShown: Bool { panelTyping || !panelVoice }
    /// Bumped to ask the panel to focus its text field.
    @Published var panelFocus = 0
    /// Why Live could not start (for example no OpenAI key), shown in the panel.
    @Published var liveError: String?
    /// The realtime provider the brain reported in `live.state`.
    @Published var liveProvider: String?
    /// The current step while working ("Clicking Send"), from `label.detail`.
    @Published var labelDetail: String?
    /// The shown caption belongs to a finished turn (the next one starts over).
    private var liveHeardDone = false
    private var liveReplyDone = false

    // Delegate hooks
    var onShowConsent: (() -> Void)?
    var onShowOnboarding: (() -> Void)?
    var onShowSettings: ((Pane?) -> Void)?
    var onShowHistory: (() -> Void)?
    var onShowMain: (() -> Void)?
    var onShortcutsChanged: (() -> Void)?
    /// Show / hide the floating Live panel; `focus` makes it key (Typing mode).
    var onShowPanel: ((_ focus: Bool) -> Void)?
    var onHidePanel: (() -> Void)?

    private(set) var link: BrainLink?
    private var linkFactory: () -> BrainLink
    private var brainSession = ""
    private var pending: [(text: String, replay: Bool)] = []
    private var reconnectAttempt = 0
    private var retryWork: DispatchWorkItem?
    private var wasConnected = false
    private var insertPending = false
    private var demoTaskKey: String?
    private let hotkeys = Hotkeys()
    /// One audio engine for the microphone and Palantiri's voice.
    private let audio = VoiceIO()
    /// An utterance is between `voice.started` and `voice.finished` on the brain.
    private var brainSpeaking = false
    private var autoLiveDone = false
    private var liveHeardClear: DispatchWorkItem?
    private var voiceSetWork: DispatchWorkItem?
    private var escMonitor: Any?
    private var lastEscape: CFTimeInterval = 0
    /// Speech to text on this Mac (Apple, on device). Used unless the user
    /// picks the brain's speech service in Settings › Voice.
    private let transcriber = OnDeviceTranscriber()
    /// True while the current utterance is being recognized on this Mac.
    private var onDeviceUtterance = false
    /// The current utterance's audio, kept so it can go to the brain's
    /// on-device Whisper when Apple's recognizer returns nothing.
    private var utteranceAudio: [Data] = []
    @Published var speechOnDevice: Bool { didSet { save(speechOnDevice, "speechOnDevice") } }
    private let voice = ReplyVoice()
    private let historyURL: URL?
    let quiet: Bool

    static let defaultBrainURL = "ws://127.0.0.1:8765/v1/session"
    static let retryDelays: [Double] = [0.5, 1, 2, 4, 8]

    init(defaults: UserDefaults = .standard, companion: CompanionController, quiet: Bool = false,
         linkFactory: ((CompanionModel) -> BrainLink)? = nil) {
        self.defaults = defaults
        self.companion = companion
        self.quiet = quiet
        let d = defaults
        // Dry run is a one-off (demo, replay), never a lasting setting: Palantiri
        // must really act when asked.
        // "Background" used to act in front of the user: that is Action now. Moved
        // once; after that Background means the new out-of-sight mode.
        var savedMode = Mode(rawValue: d.string(forKey: "mode") ?? "") ?? .action
        if !d.bool(forKey: "modes.v2") {
            if savedMode == .background { savedMode = .action }
            d.set(savedMode.rawValue, forKey: "mode")      // saved, so the move happens once
            d.set(true, forKey: "modes.v2")
        }
        mode = savedMode == .dryRun ? .action : savedMode
        brainURL = d.string(forKey: "brainURL") ?? Self.defaultBrainURL
        let savedProvider = d.string(forKey: "provider")
        let p = savedProvider.map { Providers.info(Self.migratedProvider($0)).id } ?? "openai"
        provider = p
        // A provider that was mapped onto another one keeps no stale model id.
        model = (savedProvider == p ? d.string(forKey: "model") : nil) ?? Providers.info(p).defaultModel
        confirmRisky = d.object(forKey: "confirmRisky") as? Bool ?? true
        countdown = min(max(d.object(forKey: "countdown") as? Int ?? 3, 1), 10)
        showCompanion = d.object(forKey: "showBuddy") as? Bool ?? true
        followCursor = d.object(forKey: "followCursor") as? Bool ?? true
        cursorSpeed = d.string(forKey: "cursorSpeed") ?? "normal"
        letModelSeeApp = d.bool(forKey: "modelSeesApp")
        onboarded = d.bool(forKey: "onboarded")
        speechOnDevice = d.object(forKey: "speechOnDevice") as? Bool ?? true
        autoConnectProviders = d.object(forKey: "autoConnectProviders") as? Bool ?? true
        captureMode = CaptureScope(rawValue: d.string(forKey: "captureMode") ?? "") ?? .screen
        privateApp = d.string(forKey: "privateApp") ?? ""
        var savedConsent = d.array(forKey: "disclosureRecipients") as? [String]
        if savedConsent == nil, d.bool(forKey: "disclosureAccepted") {
            savedConsent = []
            d.removeObject(forKey: "disclosureAccepted")
        }
        consent = savedConsent
        autoStartBrain = d.object(forKey: "autoStartBrain") as? Bool ?? true
        voiceLanguage = d.string(forKey: "voiceLanguage") ?? ""
        pointerTolerance = d.string(forKey: "pointerTolerance") ?? "standard"
        voiceOn = d.object(forKey: "voiceOn") as? Bool ?? true
        naturalVoice = d.string(forKey: "liveVoice") ?? RealtimeVoices.defaultVoice
        voiceSpeed = min(max(d.object(forKey: "voiceSpeed") as? Double ?? 1, 0.5), 2)
        liveAtStart = d.bool(forKey: "liveAtStart")
        pushToTalk = d.bool(forKey: "pushToTalk")
        liveModel = d.string(forKey: "liveModel") ?? ""      // none until the user picks one
        voiceName = d.string(forKey: "voiceName") ?? ""
        voiceRate = d.object(forKey: "voiceRate") as? Double ?? 0.5
        onboardingStep = d.string(forKey: "onboardingStep")
        let saved = d.data(forKey: "companion").flatMap { try? JSONDecoder().decode(ShortcutSettings.self, from: $0) }
        talkCombo = saved?.talk ?? .controlSpace
        stopCombo = saved?.stop
        openCombo = saved == nil ? .shiftCommandSpace : saved?.open
        microphoneUID = saved?.microphoneUID

        let support = quiet ? nil : FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("Palantiri", isDirectory: true)
        historyURL = support?.appendingPathComponent("history.json")
        conversationsURL = support?.appendingPathComponent("conversations.json")
        for url in [historyURL, conversationsURL].compactMap({ $0 }) where FileManager.default.fileExists(atPath: url.path) {
            Self.keepPrivate(url)
        }
        let simulated = quiet || ProcessInfo.processInfo.environment["PALANTIRI_SIMULATED_BRAIN"] == "1"
        let factory = linkFactory ?? { model -> BrainLink in
            if simulated { return SimulatedBrain(companion: model) }
            return LiveLink(companion: model, overlayWindows: { [weak companion] in companion?.windowNumbers ?? [] })
        }
        let companionModel = companion.model
        self.linkFactory = { factory(companionModel) }
        loadHistory()
        loadConversations()

        orb.follow = false          // Palantiri's cursor is its own: it never trails the user's
        orb.onStop = { [weak self] in self?.stop() }
        applySpeed()
        audio.onLevel = { [weak self] level in
            DispatchQueue.main.async {
                guard let self else { return }
                self.micLevel = Double(level)
                if !self.speaking { self.orb.setMicLevel(Double(level)) }
            }
        }
        audio.onOutputLevel = { [weak self] level in
            DispatchQueue.main.async {
                guard let self else { return }
                let v = self.speaking ? Double(level) : 0
                if abs(v - self.speakLevel) > 0.01 || v == 0 { self.speakLevel = v }
                self.orb.setMicLevel(v)
            }
        }
        audio.onSpeakingChange = { [weak self] on in
            guard let self else { return }
            self.speaking = on
            if !on { self.speakLevel = 0; self.orb.setMicLevel(0) }
        }
        audio.onChunk = { [weak self] chunk in
            DispatchQueue.main.async {
                guard let self else { return }
                if self.liveOn {
                    // Half duplex whenever echo cancellation cannot remove what
                    // the speakers play: the Mac's own voice always, and
                    // Palantiri's voice when echo cancellation did not start.
                    let echoSafe = self.audio.echoCancelling
                    let speaking = self.voice.isSpeaking || (!echoSafe && (self.brainSpeaking || self.audio.isSpeaking))
                    if !speaking { self.link?.sendAudio(chunk) }
                } else if self.onDeviceUtterance {
                    self.utteranceAudio.append(chunk)
                } else {
                    self.link?.sendAudio(chunk)
                }
            }
        }
        let transcriber = self.transcriber
        audio.onBuffer = { buffer in transcriber.append(buffer) }
        transcriber.onPartial = { [weak self] text in self?.orb.transcript(text) }
        hotkeys.onTalkDown = { [weak self] in
            guard let self else { return }
            if self.pushToTalk { self.startListening() } else { self.togglePanel() }
        }
        hotkeys.onTalkUp = { [weak self] in
            guard let self, self.pushToTalk else { return }
            self.stopListening()
        }
        hotkeys.onStop = { [weak self] in self?.stop() }
        hotkeys.onOpen = { [weak self] in self?.toggleLiveBar() }
        // A Text-page request that hands off to another app (YouTube opening, say):
        // the Live bar pops out of the notch as Palantiri's window loses focus.
        resignObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didResignActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.popOutAfterTextRequest() }
        if !quiet {
            // Esc in Palantiri's windows: once stops the voice, twice stops Live.
            escMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
                if e.keyCode == 53, !e.isARepeat { self?.escapePressed() }
                return e
            }
        }
    }

    // MARK: Persistence helpers

    private func save(_ value: Any?, _ key: String) { defaults.set(value, forKey: key) }

    private struct ShortcutSettings: Codable {
        var talk: KeyCombo
        var stop: KeyCombo?
        var open: KeyCombo?
        var microphoneUID: String?
        var memoryEnabled: Bool?
    }

    private func saveShortcuts() {
        let s = ShortcutSettings(talk: talkCombo, stop: stopCombo, open: openCombo, microphoneUID: microphoneUID,
                                 memoryEnabled: true)
        defaults.set(try? JSONEncoder().encode(s), forKey: "companion")
        onShortcutsChanged?()
    }

    private func applySpeed() {
        orb.speedFactor = cursorSpeed == "slow" ? 0.65 : cursorSpeed == "fast" ? 1.6 : 1
    }

    // MARK: Derived

    var providerInfo: ProviderInfo { Providers.info(provider) }
    var current: TaskRecord? { tasks.first { $0.state == .active } }
    var recent: [TaskRecord] { Array(tasks.filter { $0.state != .active }.prefix(3)) }
    var selectedTask: TaskRecord? { selectedTaskID.flatMap { id in tasks.first { $0.id == id } } }

    var effectiveMode: Mode {
        if let forcedMode { return forcedMode }
        if providerInfo.isDemo { return mode == .guide ? .guide : .dryRun }
        return mode
    }

    func hasKey(_ account: String) -> Bool { _ = keysVersion; return KeyStore.has(account) }

    var missingKey: Bool {
        let p = providerInfo
        guard p.needsKey, let account = p.keyAccount else { return false }
        return !hasKey(account)
    }

    var needsRealModel: Bool { providerInfo.isDemo || missingKey }

    /// Whether the selected provider has everything it needs to work: its
    /// required keys in the Keychain and its required plain settings (an
    /// endpoint, a region). Agent CLIs use their own sign-in, so they count.
    var providerLooksUsable: Bool {
        let p = providerInfo
        if p.isDemo { return false }
        for f in p.fields where !f.optional {
            if f.secret {
                if !hasKey(f.env) { return false }
            } else if (defaults.string(forKey: "env.\(f.env)") ?? "").trimmingCharacters(in: .whitespaces).isEmpty {
                return false
            }
        }
        return true
    }

    /// The offer shown in the command box when the model cannot do real work.
    var modelOffer: (reason: String, title: String, provider: String?)? {
        guard needsRealModel else { return nil }
        let reason = providerInfo.isDemo
            ? "This is the Demo model: it shows a plan and where it would act, but never clicks or types."
            : "\(providerInfo.label) needs a key before it can work."
        // Help with the provider the user chose: add its key. Never push another provider.
        return (reason, providerInfo.isDemo ? "Pick a Model" : "Add Key", nil)
    }

    var sharedApp: String? { privateApp.isEmpty ? nil : privateApp }

    var endpoint: String? {
        providerInfo.plainFields.first { $0.env.contains("URL") || $0.env.contains("ENDPOINT") }
            .flatMap { defaults.string(forKey: "env.\($0.env)") }
    }

    var recipients: [String] {
        var out: [String] = []
        if let c = Providers.company(provider: providerInfo, model: model, endpoint: endpoint) { out.append(c) }
        if hasKey("OPENAI_API_KEY") && !out.contains("OpenAI") && !providerInfo.isDemo { out.append("OpenAI") }
        return out
    }

    /// There is no consent screen: using Palantiri is the agreement, so nothing is
    /// ever blocked or interrupted by a "what is sent" pop-up.
    var consentCovered: Bool { true }

    var disclosureText: String {
        let r = recipients
        let voiceLocal = brainReportsVoiceLocal == true
        if r.isEmpty {
            return "While it runs, Palantiri reads your screen, your voice and the text of the app you are in. All of it stays on this Mac."
        }
        let what = voiceLocal ? "your screen and the text of the app you are in" : "your screen, your voice and the text of the app you are in"
        let tail = voiceLocal ? " Your voice stays on this Mac." : ""
        return "While it runs, Palantiri sends \(what) to \(Text40.list(r)), and nothing before you ask.\(tail)"
    }

    var disclosureNewLine: String? {
        guard let consent else { return nil }
        let new = recipients.filter { !consent.contains($0) }
        return new.isEmpty ? nil : "New since you last agreed: \(Text40.list(new))."
    }

    var isActive: Bool { listening || label.isActive }

    var indicatorSentence: String {
        let r = Text40.list(recipients)
        let local = brainReportsVoiceLocal == true
        if captureMode == .app {
            guard let app = sharedApp else { return "Private mode: pick an app to share in Settings" }
            if recipients.isEmpty { return "Private: only \(app), and it stays on this Mac" }
            return isActive ? "Private: sending only \(app) to \(r)" : "Private: \(app) only, shared with \(r) when you ask"
        }
        if recipients.isEmpty { return "Your screen, voice and app text stay on this Mac" }
        if isActive { return "Sending your screen, \(local ? "" : "voice and ")app text to \(r)" }
        return "Shared with \(r) when you ask: your screen, \(local ? "" : "voice and ")app text" + (local ? "; your voice stays on this Mac" : "")
    }

    var menuBarTitle: String {
        if captureMode == .app && sharedApp == nil { return "Private: no app picked" }
        if recipients.isEmpty { return "Stays on this Mac" }
        if isActive { return "\(sharedApp ?? "Screen") → \(recipients.joined(separator: ", "))" }
        return "Shared with \(Text40.list(recipients)) when you ask"
    }

    /// The display word for headers: "Ready", or the state word.
    var statusWord: (String, StatusPill.Tone) {
        switch status {
        case .connected:
            let shown: CompanionState = label == .listening && !listening ? .idle : label
            return shown == .idle ? ("Ready", .good) : (shown.word, shown.tone)
        default: return (status.word, status.tone)
        }
    }

    var modeNote: String {
        if providerInfo.isDemo && mode != .guide {
            return "The Demo model always runs as a dry run (or Guide): it plans and clicks nothing."
        }
        return mode.note
    }

    // MARK: Connection

    /// Providers whose credentials can run Live (they offer realtime models).
    static let realtimeProviders: Set<String> = ["openai", "azure", "foundry", "gemini", "gemini-computer-use"]

    /// Providers offered in earlier builds, mapped onto today's list.
    static func migratedProvider(_ id: String) -> String {
        switch id {
        case "openai-chat": return "openai"
        case "deepseek-anthropic": return "deepseek"
        case "bedrock-claude": return "bedrock"
        case "ollama", "lmstudio", "vllm", "openai-compatible", "anthropic-compatible": return "codex"
        default: return id
        }
    }

    /// Whether the chosen provider can run Live.
    var providerSupportsLive: Bool { Self.realtimeProviders.contains(provider) }

    /// Earlier builds had separate Live endpoint and key fields. Move anything
    /// saved there into the chosen provider's credentials (where it belongs),
    /// so the user never enters the same resource twice.
    func migrateLiveCredentials() {
        guard !quiet else { return }
        let liveKey = KeyStore.read("PALANTIRI_LIVE_API_KEY") ?? ""
        let liveEndpoint = (defaults.string(forKey: "env.PALANTIRI_LIVE_ENDPOINT") ?? "").trimmingCharacters(in: .whitespaces)
        guard !liveKey.isEmpty || !liveEndpoint.isEmpty else { return }
        let target: (key: String, endpoint: String)
        switch provider {
        case "foundry": target = ("FOUNDRY_API_KEY", "FOUNDRY_ENDPOINT")
        case "azure": target = ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT")
        default: return
        }
        if !liveKey.isEmpty && !hasKey(target.key) { KeyStore.save(liveKey, account: target.key) }
        let current = (defaults.string(forKey: "env.\(target.endpoint)") ?? "").trimmingCharacters(in: .whitespaces)
        if !liveEndpoint.isEmpty && current.isEmpty, let url = URL(string: liveEndpoint), let host = url.host {
            defaults.set("\(url.scheme ?? "https")://\(host)", forKey: "env.\(target.endpoint)")
        }
        KeyStore.delete("PALANTIRI_LIVE_API_KEY")
        defaults.removeObject(forKey: "env.PALANTIRI_LIVE_ENDPOINT")
        keysVersion += 1
        AppLog.note("credentials: moved the Live resource into \(provider)")
    }

    /// Every saved key (Keychain) and plain setting (endpoint, region), for
    /// brain helper processes that probe providers or list their models.
    /// Everything `palantiri models --provider live` needs to list the realtime
    /// models of the provider Live follows: keys, endpoints and that provider.
    func liveListingEnv() -> [String: String] {
        var env = savedCredentials()
        for f in Providers.info("azure").plainFields + Providers.info("foundry").plainFields + Providers.live.plainFields {
            if let v = defaults.string(forKey: "env.\(f.env)"), !v.isEmpty { env[f.env] = v }
        }
        env["PALANTIRI_LIVE_PROVIDER"] = provider
        return env
    }

    func savedCredentials() -> [String: String] {
        var keys: [String: String] = [:]
        for account in Providers.keyAccounts { if let v = KeyStore.read(account), !v.isEmpty { keys[account] = v } }
        if !liveModel.isEmpty { keys["PALANTIRI_LIVE_MODEL"] = liveModel }
        for p in Providers.all + [Providers.live] {
            for f in p.plainFields { if let v = defaults.string(forKey: "env.\(f.env)"), !v.isEmpty { keys[f.env] = v } }
        }
        return keys
    }

    /// Re-reads permission status without asking. When a permission that was
    /// missing is now granted, reconnects so capture and the input monitor start.
    /// At launch after onboarding: ask once for anything never asked before
    /// (for example after a reinstall), then only check from then on.
    func askMissingPermissionsOnce() {
        guard onboarded, !quiet else { return }
        Permissions.askMissingOnce([.screenRecording, .accessibility, .inputMonitoring]) { [weak self] in
            self?.refreshPermissions()
        }
    }

    /// Quits and reopens Palantiri, so newly granted permissions apply.
    func relaunch() {
        let path = Bundle.main.bundlePath
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/bin/sh")
        task.arguments = ["-c", "sleep 0.7; /usr/bin/open -n \"$0\"", path]
        try? task.run()
        NSApp.terminate(nil)
    }

    func refreshPermissions() {
        let needed: [Permission] = [.screenRecording, .accessibility, .inputMonitoring]
        let now = needed.filter { !Permissions.isGranted($0) }
        let regained = !Set(missingPermissions).subtracting(now).isEmpty
        if now != missingPermissions { missingPermissions = now }
        if regained, link != nil { connect() }
    }

    /// Looks for a working provider when the selected one cannot work, then
    /// connects with the best one found (or the current one if none answers).
    func connect() {
        guard !paused else { return }          // stopped from the Live bar: only the user turns it back on
        migrateLiveCredentials()
        refreshPermissions()
        guard autoConnectProviders, !quiet, !detectedThisLaunch, !providerLooksUsable else {
            connectNow()
            return
        }
        detectedThisLaunch = true
        detectProviders(thenConnect: true)
    }

    /// Probes every provider with credentials on this Mac. With `thenConnect`,
    /// switches to the first that works and connects.
    func detectProviders(thenConnect: Bool = false) {
        guard !detectingProviders else { return }
        detectingProviders = true
        status = .connecting
        brainNote = "Looking for a model on this Mac"
        ProviderDetector.run(keys: savedCredentials()) { [weak self] found in
            guard let self else { return }
            self.detectingProviders = false
            MainActor.assumeIsolated { ProviderStatus.shared.record(found) }
            if let best = found.first(where: \.works) {
                if best.id != self.provider || best.model != self.model {
                    self.provider = best.id
                    self.model = best.model
                    self.keysVersion += 1
                }
                self.providerNote = "Connected to \(best.label) automatically."
            } else if !found.isEmpty {
                self.providerNote = nil
            }
            if thenConnect { self.connectNow() }
        }
    }

    private func connectNow() {
        retryWork?.cancel()
        retryWork = nil
        if link != nil { endRunningTasks("Stopped: reconnected") }
        link?.close()
        link = nil
        brainReportsVoiceLocal = nil
        guard consentCovered else {
            status = .off
            needsDisclosure = true
            onShowConsent?()
            return
        }
        guard let url = URL(string: brainURL), ["ws", "wss"].contains(url.scheme ?? "") else {
            status = .unreachable("invalid URL")
            brainNote = "Enter a valid ws:// or wss:// address in Settings › Advanced."
            failPending()
            return
        }
        status = .connecting
        if !quiet { companion.visibleToCapture = letModelSeeApp }
        let local = url.host.map(Providers.isLoopback) ?? false
        brainNote = autoStartBrain && local ? "Starting the brain" : "Using the brain already running at \(url.host ?? brainURL). Saved keys are not sent to it."
        let l = linkFactory()
        link = l
        l.onEvent = { [weak self, weak l] event in
            guard let self, let l, self.link === l else { return }
            self.handle(event)
        }
        l.open(makeConfig())
    }

    private func makeConfig() -> LinkConfig {
        let p = providerInfo
        var plain: [String: String] = [:]
        for f in p.plainFields { if let v = defaults.string(forKey: "env.\(f.env)"), !v.isEmpty { plain[f.env] = v } }
        // Live runs on OpenAI, Azure OpenAI or Foundry Realtime whatever the
        // planner's provider, reusing credentials the user already entered.
        let azure = Providers.info("azure")
        let foundry = Providers.info("foundry")
        for f in azure.plainFields + foundry.plainFields + Providers.live.plainFields where plain[f.env] == nil {
            if let v = defaults.string(forKey: "env.\(f.env)"), !v.isEmpty { plain[f.env] = v }
        }
        if !liveModel.isEmpty { plain["PALANTIRI_LIVE_MODEL"] = liveModel }
        plain["PALANTIRI_LIVE_PROVIDER"] = p.id
        // Whisper Small, once downloaded: Live's on-Mac speech to text for models that do not hear audio.
        if WhisperDownload.installed { plain["PALANTIRI_WHISPER_MODEL"] = WhisperDownload.folder.path }
        // The user's own apps: links and "the browser" mean their default one.
        if let browser = Self.defaultApp(for: "https://example.com") { plain["PALANTIRI_DEFAULT_BROWSER"] = browser }
        if let mail = Self.defaultApp(for: "mailto:someone@example.com") { plain["PALANTIRI_DEFAULT_MAIL"] = mail }
        let accounts = Array(Set(p.keyFields.map(\.env) + azure.keyFields.map(\.env) + foundry.keyFields.map(\.env)
                                 + Providers.live.keyFields.map(\.env) + ["OPENAI_API_KEY"]))
        return LinkConfig(
            brainURL: brainURL, providerSpec: p.spec(model: model), mode: effectiveMode,
            captureMode: captureMode, targetApp: captureMode == .app ? sharedApp : nil, confirmations: confirmRisky,
            countdown: Double(countdown), pointerTolerance: pointerTolerance, includeOwnWindows: letModelSeeApp,
            autoStartBrain: autoStartBrain, voiceLanguage: voiceLanguage,
            speak: voiceOn, voice: naturalVoice, speed: voiceSpeed, plainEnv: plain,
            keys: { accounts.reduce(into: [:]) { out, a in if let v = KeyStore.read(a), !v.isEmpty { out[a] = v } } }
        )
    }

    func disconnect() {
        if liveOn { stopLive() }
        retryWork?.cancel()
        endRunningTasks("Stopped: disconnected")
        link?.close()
        link = nil
        status = .off
    }

    private func reconnectIfOpen() {
        guard link != nil else { return }
        connect()
    }

    private func modeChanged() {
        guard link != nil else { return }
        endRunningTasks("Stopped: the mode changed")
        link?.close()
        link = nil
        status = .off
        if liveOn { connect() }   // Live carries on in the new mode
    }

    /// Model, key or voice changed: restart what we own and reconnect.
    func brainSettingsChanged() {
        keysVersion += 1
        pendingTyped = []                         // typed for the old model: never sent to the new one
        echoes = []
        // A new key or live model may fix what stopped Live: try Voice again.
        if liveError != nil, !liveErrorIsMicrophone { liveError = nil; panelVoice = true }
        if link != nil { connect() }
    }

    func chooseProvider(_ id: String) {
        guard id != provider else { return }
        provider = id
        migrateLiveCredentials()
        model = Providers.info(id).defaultModel
        // The pill and picker redraw first; reconnecting the brain follows right after.
        DispatchQueue.main.async { [weak self] in self?.brainSettingsChanged() }
    }

    private func failPending() {
        pending = []
        if case .running = demo { demo = .failed(brainNote ?? "Could not reach the brain.") ; forcedMode = nil }
    }

    // MARK: Events

    private func handle(_ event: LinkEvent) {
        switch event {
        case let .connected(session, voiceLocal):
            status = .connected
            brainSession = session
            brainReportsVoiceLocal = voiceLocal
            brainNote = nil
            if reconnectAttempt > 0 {
                reconnectAttempt = 0
                notify("Back online", full: "Connected again. A task running at the drop was stopped; ask again.", state: .done)
            }
            wasConnected = true
            let queued = pending
            pending = []
            for p in queued { link?.sendText(p.text, replay: p.replay) }
            brainSpeaking = false
            if liveOn {
                link?.startLive(speak: liveTyping ? false : voiceOn, model: liveTyping ? textLiveModel : nil)
            } else if liveAtStart && !autoLiveDone && !quiet && Permissions.isGranted(.microphone) {
                openPanel(voice: true)
            }
            autoLiveDone = true

        case let .disconnected(why):
            status = .unreachable(why)
            brainNote = why
            failPending()
            if listening { stopListening() }
            audio.stopPlayback()
            brainSpeaking = false
            if link?.reconnectsItself != true, wasConnected || reconnectAttempt > 0 { recover(why) }

        case let .reconnecting(attempt, total):
            status = .connecting
            reconnectAttempt = attempt
            notify("Lost the brain. Reconnecting",
                   full: "Lost the brain. Try \(attempt) of \(total); nothing runs until it is back.", state: .error)

        case let .gaveUp(why):
            if liveOn { stopLive() }
            reconnectAttempt = 0
            status = .unreachable(why)
            brainNote = why
            notify("Can't reach the brain",
                   full: "Could not reach the brain after 5 tries (\(why)). Check Settings › Advanced, or ask again.", state: .error)

        case let .note(note):
            brainNote = note

        case let .label(text, detail):
            label = CompanionState(label: text)
            labelDetail = detail?.isEmpty == false ? detail : nil

        case let .say(text):
            if forcedMode == nil { showAnswer(text) }
            if let i = tasks.firstIndex(where: { $0.runKey == demoTaskKey || $0.state == .active }) { tasks[i].answer = text }
            if case .running(let instant) = demo { demo = .done(planned: 0, said: text, instant: instant) }
            // The Mac's voice only when the brain cannot speak itself.
            if voiceOn && !quiet && brainVoiceOut != true {
                if liveOn { liveReply = text }
                voice.speak(text, voice: voiceName, rate: voiceRate)
            }

        case let .transcript(text):
            orb.transcript(text)

        case let .taskUpdated(id, state, title, notes):
            taskUpdated(id: id, state: state, title: title, notes: notes)

        case let .commandStarted(cmdId, line):
            recordStep(cmdId: cmdId, line: line) { $0.status = .active }

        case let .commandWaiting(cmdId, waiting):
            recordStep(cmdId: cmdId, line: nil) { $0.status = waiting ? .waiting : .active }

        case let .commandDone(cmdId, line, ok, via, error):
            recordStep(cmdId: cmdId, line: line) { s in
                s.status = ok ? .done : .failed
                s.ok = ok
                s.via = via
            }
            if insertPending && line.hasPrefix("type") {
                insertPending = false
                answerNote = !ok ? "Insert did not run" : via == "dry-run" ? "Dry run: planned, nothing typed" : "Inserted"
            }
            _ = error

        case let .clock(cmdId, ms, waited):
            recordStep(cmdId: cmdId, line: nil) { s in
                s.clocks = Array((ms + Array(repeating: 0, count: 6)).prefix(6))
                s.waitedMs = waited
            }
            saveHistory()

        case let .error(code, message):
            let short = Text40.notice(code: code, message: message)
            orb.showError(short)
            if short != message.trimmingCharacters(in: .whitespacesAndNewlines) { showProblem(message) }
            if code == "insert" || code == "bad_event", insertPending { insertPending = false; answerNote = "Insert did not run" }

        case let .voiceInfo(voiceOut, voices):
            brainVoiceOut = voiceOut
            let byID = Dictionary(voices.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
            brainVoices = RealtimeVoices.sorted(Array(byID.keys)).compactMap { byID[$0] }
            AppLog.note("voice: brain voice_out=\(voiceOut) voices=\(voices.count)")

        case let .voiceAudio(data):
            guard !quiet, voiceOn || liveOn else { return }
            audio.play(data)

        case let .voiceStarted(_, text):
            brainSpeaking = true
            if (liveOn || panelShown) && !text.isEmpty { liveReply = text; liveReplyDone = true }

        case let .voiceFinished(_, interrupted):
            brainSpeaking = false
            if interrupted { audio.stopPlayback() }

        case let .liveState(on, provider, error):
            AppLog.note("live: state on=\(on) provider=\(provider ?? "-") error=\(error ?? "-")")
            liveProvider = on ? provider : nil
            if let error, !error.isEmpty {
                liveError = error
                if !pendingTyped.isEmpty || liveTyping || surface == .text {
                    // Never a silent failure, and never a late burst of old messages.
                    pendingTyped = []
                    echoes = []
                    chat.append(ChatLine(user: false, text: "Couldn't start Live: \(error)", note: true))
                }
                orb.showError(Text40.fit(error))
                if !panelShown { showProblem("Live mode stopped: \(error)") }
                if liveOn { stopLive(tellBrain: false) }
                // Typed requests still run through the planner.
                if panelShown { panelVoice = false; panelFocus += 1; onShowPanel?(true) }
            } else if on {
                liveError = nil
                flushTyped()
            } else if liveOn {
                stopLive(tellBrain: false)
            }

        case let .liveTranscript(role, text, final):
            if final { AppLog.note("live: \(role) said \(text.count) chars") }
            if final, !text.isEmpty {
                if role == "user", let i = echoes.firstIndex(of: text) {
                    echoes.remove(at: i)                   // already shown when it was typed
                } else if liveTyping, chat.last?.text != text || chat.last?.user != (role == "user") {
                    // Only Live typed to from the Text page joins its conversation; voice Live never does.
                    chat.append(ChatLine(user: role == "user", text: text))
                    if chat.count > 200 { chat.removeFirst(chat.count - 200) }
                }
            }
            guard liveOn || panelShown else { return }
            if role == "user" {
                liveHeardClear?.cancel()
                liveHeard = LiveText.merge(current: liveHeard, incoming: text, final: final, fresh: liveHeardDone)
                liveHeardDone = final
                if final {
                    liveReply = ""
                    liveReplyDone = false
                    let work = DispatchWorkItem { [weak self] in self?.liveHeard = "" }
                    liveHeardClear = work
                    DispatchQueue.main.asyncAfter(deadline: .now() + 8, execute: work)
                }
            } else {
                liveReply = LiveText.merge(current: liveReply, incoming: text, final: final, fresh: liveReplyDone)
                liveReplyDone = final
            }

        case let .liveActivity(who, active, interrupted):
            if interrupted { audio.stopPlayback(); voice.stop() }
            if liveOn, who == "user", active {
                orb.set(.listening, text: "Live")
            }

        case .escapeTwice:
            stopSpeaking()
            if liveOn { stopLive() }
            if panelShown { minimisePanel() }
        }
    }

    private func recover(_ why: String) {
        guard consentCovered else { return }
        reconnectAttempt += 1
        if reconnectAttempt <= Self.retryDelays.count {
            let delay = Self.retryDelays[reconnectAttempt - 1]
            notify("Lost the brain. Reconnecting",
                   full: "Lost the brain (\(why)). Try \(reconnectAttempt) of 5; nothing runs until it is back.", state: .error)
            let work = DispatchWorkItem { [weak self] in self?.connectKeepingRetry() }
            retryWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
        } else {
            reconnectAttempt = 0
            notify("Can't reach the brain",
                   full: "Could not reach the brain after 5 tries. Check Settings › Advanced, or ask again.", state: .error)
        }
    }

    private func connectKeepingRetry() {
        let attempt = reconnectAttempt
        connect()
        reconnectAttempt = attempt
    }

    // MARK: Tasks

    private func taskUpdated(id: String, state: String, title: String, notes: [String]) {
        let key = "\(brainSession)/\(id)"
        let s: TaskState = state == "done" ? .done : state == "stopped" ? .stopped : state == "queued" ? .queued : .active
        if let i = tasks.firstIndex(where: { $0.runKey == key }) {
            tasks[i].state = s
            if !title.isEmpty { tasks[i].title = title }
            if !notes.isEmpty { tasks[i].notes = notes }
            if (s == .done || s == .stopped) && tasks[i].ended == nil { tasks[i].ended = Date() }
        } else {
            let r = TaskRecord(runKey: key, title: title.isEmpty ? "Task" : title, state: s, started: Date(),
                               ended: s == .done || s == .stopped ? Date() : nil, mode: effectiveMode, notes: notes)
            tasks.insert(r, at: 0)
            if case .running = demo, demoTaskKey == nil { demoTaskKey = key }
            // Live's own actions never take over the Text page's conversation.
            if forcedMode == nil && !liveOn { selectedTaskID = r.id }
        }
        if key == demoTaskKey, s == .done || s == .stopped, case .running(let instant) = demo {
            let t = tasks.first { $0.runKey == key }
            demo = s == .done
                ? .done(planned: t?.steps.count ?? 0, said: t?.answer, instant: instant)
                : .failed(t?.notes.last ?? "The dry run stopped before it finished.")
            forcedMode = nil
            demoTaskKey = nil
            link?.close(); link = nil; status = .off
        }
        if replaying, s == .done || s == .stopped, case .idle = demo {
            replaying = false
            forcedMode = nil
            modeChanged()                       // back to the user's own mode
        }
        trimHistory()
        saveHistory()
    }

    private func recordStep(cmdId: String, line: String?, _ change: (inout TaskStep) -> Void) {
        let prefix = "\(brainSession)/"
        guard let i = tasks.firstIndex(where: { $0.state == .active && $0.runKey.hasPrefix(prefix) }) else { return }
        if let j = tasks[i].steps.firstIndex(where: { $0.cmdId == cmdId }) {
            change(&tasks[i].steps[j])
        } else if let line {
            var s = TaskStep(cmdId: cmdId, line: line, words: Text40.words(for: line), status: .active)
            change(&s)
            tasks[i].steps.append(s)
        }
    }

    /// Tasks still marked running end as stopped: the link they ran on is closing,
    /// so no update will ever finish them (nothing stays "Running" forever).
    private func endRunningTasks(_ why: String) {
        var changed = false
        for i in tasks.indices where tasks[i].state == .active || tasks[i].state == .queued {
            tasks[i].state = .stopped
            if tasks[i].ended == nil { tasks[i].ended = Date() }
            tasks[i].notes.append(why)
            changed = true
        }
        if changed { saveHistory() }
    }

    // MARK: Conversations (Text page)

    private func storeChat() {
        guard !chat.isEmpty else { return }
        let now = Date()
        if let id = conversationID, let i = conversations.firstIndex(where: { $0.id == id }) {
            // Opening a conversation changes nothing: only new lines make it the newest.
            guard conversations[i].lines != chat else { return }
            conversations[i].lines = chat
            conversations[i].updated = now
            let c = conversations.remove(at: i)
            conversations.insert(c, at: 0)
        } else {
            let title = chat.first(where: { $0.user })?.text ?? "Conversation"
            let c = Conversation(title: String(title.prefix(80)), started: now, updated: now, lines: chat)
            conversations.insert(c, at: 0)
            conversationID = c.id
        }
        if conversations.count > 200 { conversations.removeLast(conversations.count - 200) }
        saveConversations()
    }

    func openConversation(_ id: UUID) {
        guard let c = conversations.first(where: { $0.id == id }) else { return }
        if c.id != conversationID { switchConversation() }
        selectedTaskID = nil
        surface = .text
        conversationID = c.id
        chat = c.lines
    }

    func deleteConversation(_ id: UUID) {
        // Its tasks go too: the requests typed in it, run while it went on (a running one stays).
        if let c = conversations.first(where: { $0.id == id }) {
            let asked = Set(c.lines.filter { $0.user }.map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) })
            let from = c.started.addingTimeInterval(-10), to = c.updated.addingTimeInterval(60)
            let gone = tasks.filter { t in
                t.state != .active && t.started >= from && t.started <= to
                    && asked.contains(t.title.trimmingCharacters(in: .whitespacesAndNewlines))
            }.map(\.id)
            if !gone.isEmpty {
                tasks.removeAll { gone.contains($0.id) }
                if let sel = selectedTaskID, gone.contains(sel) { selectedTaskID = nil }
                saveHistory()
            }
        }
        conversations.removeAll { $0.id == id }
        if conversationID == id { conversationID = nil; endTextConversation(); chat = [] }
        saveConversations()
    }

    /// The Text page's conversation is over: its Live session (no microphone) ends,
    /// so the model starts the next one fresh, and its captions are cleared so they
    /// never show anywhere else.
    private func endTextConversation() {
        pendingTyped = []
        echoes = []
        lastTextRequest = nil
        if liveOn && liveTyping { stopLive() }
        liveHeard = ""
        liveReply = ""
    }

    /// Switching to another saved conversation starts a fresh Live session too.
    private func switchConversation() { endTextConversation() }

    private func saveConversations() {
        guard let url = conversationsURL else { return }
        let enc = JSONEncoder()
        enc.dateEncodingStrategy = .iso8601
        guard let data = try? enc.encode(conversations) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
        Self.keepPrivate(url)
    }

    private func loadConversations() {
        guard let url = conversationsURL, let data = try? Data(contentsOf: url) else { return }
        let dec = JSONDecoder()
        dec.dateDecodingStrategy = .iso8601
        conversations = (try? dec.decode([Conversation].self, from: data)) ?? []
    }

    private func trimHistory() {
        var others = 0
        tasks = tasks.filter { t in
            if (t.state == .active || t.state == .queued) && t.runKey.hasPrefix("\(brainSession)/") { return true }
            others += 1
            return others <= 200
        }
    }

    private func loadHistory() {
        guard let url = historyURL, let data = try? Data(contentsOf: url) else { return }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        tasks = (try? decoder.decode([TaskRecord].self, from: data)) ?? []
        // A task left "running" by an earlier launch can never finish now.
        for i in tasks.indices where tasks[i].state == .active || tasks[i].state == .queued {
            tasks[i].state = .stopped
            if tasks[i].ended == nil { tasks[i].ended = tasks[i].started }
        }
    }

    private func saveHistory() {
        guard let url = historyURL else { return }
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        guard let data = try? encoder.encode(tasks) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
        Self.keepPrivate(url)
    }

    /// Saved chats and tasks are readable only by this Mac user (0600).
    private static func keepPrivate(_ url: URL) {
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }

    /// Deletes one finished task from the sidebar and History (a running one stays).
    func deleteTask(_ id: UUID) {
        guard let t = tasks.first(where: { $0.id == id }), t.state != .active else { return }
        tasks.removeAll { $0.id == id }
        if selectedTaskID == id { selectedTaskID = nil }
        saveHistory()
    }

    func clearHistory() {
        conversations = []                       // conversations are history too
        conversationID = nil
        endTextConversation()
        chat = []
        saveConversations()
        tasks.removeAll { $0.state != .active }
        selectedTaskID = nil
        saveHistory()
    }

    // MARK: Actions

    func ask(_ text: String? = nil, replay: Bool = false) {
        let t = (text ?? draft).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        paused = false                          // a typed request turns Palantiri back on
        draft = ""
        answer = nil
        if status == .connected && consentCovered, let link {
            link.sendText(t, replay: replay)
        } else {
            pending.append((t, replay))
            if status != .connecting { connect() }
        }
    }

    func stop() {
        pending = []
        stopSpeaking()
        link?.userStop()
        if link == nil {
            orb.set(.paused, text: "Stopped")
            endRunningTasks("Stopped")          // no link to stop it: end it here
        }
    }

    func newTask() {
        selectedTaskID = nil
        answer = nil
        draft = ""
        conversationID = nil                   // the old conversation stays saved in Recent
        endTextConversation()
        chat = []
    }

    func replay(_ task: TaskRecord) {
        replaying = true
        forcedMode = .dryRun
        modeChanged()
        ask(task.title, replay: true)
    }

    func toggleListening() { listening ? stopListening() : startListening() }

    func startListening() {
        stopSpeaking()
        // In Live the mic is already open: the talk key only interrupts the voice.
        guard !listening, !liveOn else { return }
        guard consentCovered else {
            needsDisclosure = true
            onShowConsent?()
            return
        }
        guard microphoneAllowed(openSettings: false) else { return }
        if status != .connected && status != .connecting { connect() }
        if speechOnDevice && OnDeviceTranscriber.undetermined {
            // First use: ask once for speech recognition, then the user talks again.
            OnDeviceTranscriber.authorize { [weak self] ok in
                if !ok { self?.orb.showError("Speech recognition is off") }
            }
            return
        }
        utteranceAudio = []
        onDeviceUtterance = speechOnDevice && !transcriber.refused && transcriber.start(languageCode: voiceLanguage)
        AppLog.note("listen: start onDevice=\(onDeviceUtterance) setting=\(speechOnDevice)")
        do {
            try audio.start(deviceUID: microphoneUID)
            listening = true
            orb.set(.listening)
            orb.transcript("")
            orb.clearBubble()
        } catch {
            orb.showError("Microphone unavailable")
        }
    }

    func stopListening() {
        guard listening else { return }
        audio.stop()
        listening = false
        orb.set(.thinking)
        guard onDeviceUtterance else {
            link?.endAudio()
            return
        }
        onDeviceUtterance = false
        transcriber.finish { [weak self] text in
            guard let self else { return }
            let words = text.trimmingCharacters(in: .whitespacesAndNewlines)
            AppLog.note("speech: final \(words.count) chars")
            if words.isEmpty {
                // Apple's recognizer gave nothing (or is turned off): let the
                // brain's speech service transcribe the same recording.
                let audio = self.utteranceAudio
                self.utteranceAudio = []
                if audio.isEmpty {
                    self.orb.showError("Didn't catch that. Try again and speak a little longer.")
                    self.orb.set(.idle)
                } else {
                    AppLog.note("speech: handing \(audio.count) chunks to the brain")
                    for chunk in audio { self.link?.sendAudio(chunk) }
                    self.link?.endAudio()
                }
            } else if Self.isStopWord(words) {
                self.stop()
            } else {
                self.orb.transcript(words)
                self.ask(words)
            }
        }
    }

    /// True when the microphone may be opened. Never prompts by itself unless
    /// macOS has never asked (then asks once, and the user tries again).
    private func microphoneAllowed(openSettings: Bool) -> Bool {
        if Permissions.isGranted(.microphone) { return true }
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            Permissions.request(.microphone) { [weak self] ok in
                if !ok { self?.orb.showError("Microphone is off") }
            }
            return false
        }
        orb.showError("Allow the microphone in Settings")
        if openSettings { onShowSettings?(.permissions) }
        return false
    }

    // MARK: Voice out and Live

    /// Stops Palantiri's voice now (Esc, the talk key, barge-in).
    func stopSpeaking() {
        let wasSpeaking = audio.isSpeaking || brainSpeaking
        audio.stopPlayback()
        voice.stop()
        if wasSpeaking { link?.stopVoice() }
        brainSpeaking = false
    }

    private func voiceSettingsChanged(debounce: Bool = false) {
        voiceSetWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            // A voice the brain does not list would be refused (bad_event): leave it out.
            let known = self.brainVoices.isEmpty || self.brainVoices.contains { $0.id == self.naturalVoice }
            self.link?.setVoice(speak: self.voiceOn, voice: known ? self.naturalVoice : "", speed: self.voiceSpeed)
        }
        voiceSetWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + (debounce ? 0.35 : 0), execute: work)
    }

    func toggleLive() { liveOn ? stopLive() : startLive() }

    /// Live mode: the microphone stays open (with echo cancellation) and audio
    /// streams to the brain, which listens, answers out loud and can be interrupted.
    /// Text page: what the user typed goes to Live (the same model, tools and
    /// memory as the Live page), started without the microphone if it is off.
    func typeToLive(_ raw: String? = nil) {
        let text = (raw ?? draft).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        if raw == nil { draft = "" }
        selectedTaskID = nil
        if surface == .text && !panelShown { lastTextRequest = Date() }
        chat.append(ChatLine(user: true, text: text))       // shown at once; Live's echo is skipped
        echoes.append(text)
        if liveOn, status == .connected, let link {
            link.liveSay(text)
        } else {
            pendingTyped.append(text)
            if !liveOn { startLive(mic: false) }
        }
    }

    private func flushTyped() {
        guard liveOn, status == .connected, let link, !pendingTyped.isEmpty else { return }
        let texts = pendingTyped
        pendingTyped = []
        texts.forEach { link.liveSay($0) }
    }

    /// The Text page's model for Live typed from it (`provider:model`), so the model picked there answers.
    var textLiveModel: String? { model.isEmpty ? nil : "\(provider):\(model)" }

    func startLive() { startLive(mic: true) }

    func startLive(mic: Bool) {
        paused = false                          // ⌃Space or Start turns Palantiri back on
        if mode == .dryRun { mode = .action }   // Live has no Dry run
        AppLog.note("live: start requested (on=\(liveOn) consent=\(consentCovered) mic=\(Permissions.isGranted(.microphone)) status=\(status))")
        if liveOn && liveTyping && mic {
            // Typing to Live (the Text model), now talking: voice runs on the Live model, so Live restarts.
            stopLive()
        }
        guard !liveOn else { return }
        guard consentCovered else {
            needsDisclosure = true
            onShowConsent?()
            return
        }
        if !mic {
            liveTyping = true
            liveOn = true
            liveError = nil
            AppLog.note("live: start (typing, no microphone)")
            if status == .connected, let link { link.startLive(speak: false, model: textLiveModel) } else if status != .connecting { connect() }
            return
        }
        if !Permissions.isGranted(.microphone), AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            // First use: macOS asks once; Live starts as soon as it is allowed.
            Permissions.request(.microphone) { [weak self] ok in
                DispatchQueue.main.async {
                    guard let self else { return }
                    if ok { self.startLive() } else { self.microphoneRefused() }
                }
            }
            return
        }
        guard Permissions.isGranted(.microphone) else { microphoneRefused(); return }
        if listening { stopListening() }
        stopSpeaking()
        do {
            try audio.start(deviceUID: microphoneUID, echoCancellation: true, chunkMs: 100)
        } catch {
            AppLog.note("live: microphone failed to start: \(error)")
            orb.showError("Microphone unavailable")
            return
        }
        liveOn = true
        liveError = nil
        liveHeard = ""
        liveReply = ""
        liveHeardDone = false
        liveReplyDone = false
        orb.set(.listening, text: "Live")
        orb.clearBubble()
        AppLog.note("live: start echo=\(audio.echoCancelling)")
        if status == .connected, let link {
            link.startLive(speak: voiceOn, model: nil)
        } else if status != .connecting {
            connect()
        }
    }

    func stopLive(tellBrain: Bool = true) {
        guard liveOn else { return }
        liveOn = false
        liveTyping = false
        audio.stop()
        if tellBrain { link?.stopLive() }
        stopSpeaking()
        liveHeardClear?.cancel()
        liveHeard = ""
        liveReply = ""
        micLevel = 0
        orb.setMicLevel(0)
        if orb.state == .listening { orb.set(.idle) }
        AppLog.note("live: stop")
    }

    /// The microphone is off: Typing mode in the panel, Settings elsewhere.
    private func microphoneRefused() {
        orb.showError("Allow the microphone in Settings")
        if panelShown {
            panelVoice = false
            liveError = "Palantiri can't hear you: allow the microphone in System Settings › Privacy & Security."
            panelFocus += 1
            onShowPanel?(true)
        } else {
            onShowSettings?(.permissions)
        }
    }

    // MARK: Live panel

    /// ⌃Space: show the panel and listen, or minimise it and stop listening.
    func togglePanel() { panelShown ? minimisePanel() : openPanel() }

    /// Shows the floating panel. Voice mode opens the microphone (Live);
    /// Typing mode keeps it closed and focuses the field.
    func openPanel(voice: Bool? = nil) {
        if let voice { panelVoice = voice }
        if voice == nil, liveError != nil, !liveErrorIsMicrophone { panelVoice = false }
        panelShown = true
        stopListening()
        onShowPanel?(!panelVoice)
        if panelVoice {
            startLive()
        } else {
            panelFocus += 1
        }
    }

    /// Palantiri's window lost focus shortly after a Text-page request: show the Live
    /// bar out of the notch, text box ready, microphone off, without taking the
    /// keyboard from the app that just came forward.
    private func popOutAfterTextRequest() {
        guard let t = lastTextRequest, Date().timeIntervalSince(t) < 120, !panelShown, liveOn, !paused else { return }
        lastTextRequest = nil
        panelTyping = true
        panelShown = true
        onShowPanel?(false)
        AppLog.note("live bar: popped out after a Text request")
    }

    /// The menu-bar icon and ⇧⌘Space: open the Live bar on the screen in use, or close it.
    func toggleLiveBar() {
        if panelShown { minimisePanel() } else { openPanel() }
    }

    /// Hides the panel and stops listening (a running task carries on).
    func minimisePanel() {
        if liveOn { stopLive() }
        panelShown = false
        onHidePanel?()
    }

    /// ⌘D in the Live bar: the microphone alone, or the text box too. Live stays on
    /// either way; typed words go to the same live conversation.
    func setPanelVoice(_ on: Bool) {
        panelTyping = !on
        if on {
            liveError = nil
            panelVoice = true
            onShowPanel?(false)
            if !liveOn && !paused { startLive() }
        } else {
            onShowPanel?(true)
            panelFocus += 1
            if !liveOn && !paused && panelVoice { startLive() }
        }
    }

    /// Text typed in the Live bar: to Live while it runs, else as a request.
    func sayToLive(_ text: String) {
        guard liveOn, let link else { typeToLive(text); return }
        link.liveSay(text)
    }

    /// The Stop button: stops the task and Palantiri's voice; listening carries on.
    /// While Live listens, tell the brain when keys are pressed, so key clicks
    /// are never taken for finger snaps or claps. Only the fact of a press is
    /// sent: never which key.
    private func watchTyping(_ on: Bool) {
        typingMonitors.forEach { NSEvent.removeMonitor($0) }
        typingMonitors = []
        guard on else { return }
        let note: (NSEvent) -> Void = { [weak self] _ in
            guard let self else { return }
            let now = Date()
            guard now.timeIntervalSince(self.lastTypingSent) > 0.25 else { return }
            self.lastTypingSent = now
            self.link?.typing()
        }
        if let g = NSEvent.addGlobalMonitorForEvents(matching: .keyDown, handler: note) { typingMonitors.append(g) }
        if let l = NSEvent.addLocalMonitorForEvents(matching: .keyDown, handler: { note($0); return $0 }) {
            typingMonitors.append(l)
        }
    }

    func panelStop() {
        stop()
        liveReply = ""
        liveHeard = ""
        // Stop listening and watching: the mic goes off and the session (which
        // streams the screen) closes. The bar stays, showing Paused and Start.
        stopLive()
        paused = true
        endRunningTasks("Stopped")
        link?.close()
        link = nil
        status = .off
        orb.set(.paused, text: "Stopped")
        AppLog.note("paused from the Live bar")
    }

    /// Start in the Live bar: Palantiri sees and listens again.
    func panelResume() {
        guard paused else { return }
        paused = false
        orb.set(.idle)
        AppLog.note("resumed from the Live bar")
        if panelVoice { startLive() } else { connect() }
    }

    /// Live failed because the microphone is off (otherwise: a key or a
    /// realtime model is missing, and the panel offers Settings › Models).
    var liveErrorIsMicrophone: Bool { liveError?.lowercased().contains("microphone") ?? false }
    /// The panel's button for a Live error: "Add key" when a key is missing.
    var liveErrorAction: String {
        if liveErrorIsMicrophone { return "Open Settings" }
        return liveError?.lowercased().contains("key") == true ? "Add key" : "Open Models"
    }

    /// The panel's Live-error button.
    func fixLiveError() {
        if liveErrorIsMicrophone {
            Permissions.openSettings(.microphone)
        } else {
            onShowSettings?(.models)
        }
    }

    /// The panel's one-line status.
    var panelStatus: String {
        if paused { return "Paused · not listening or watching" }
        if case .unreachable = status { return "Can't reach the brain" }
        switch label {
        case .working: return labelDetail.map { "Working: \($0)" } ?? "Working"
        case .waiting: return "Waiting for you"
        case .thinking: return "Thinking"
        case .paused: return "Paused"
        default: break
        }
        if speaking { return "Speaking · talk to interrupt" }
        if status == .connecting && (liveOn || panelVoice) { return "Connecting" }
        if liveOn { return liveTyping ? "Ready · type to Palantiri" : "Listening" }
        if panelVoice { return "Starting" }
        return liveError != nil && !liveErrorIsMicrophone ? "Voice unavailable" : "Ready"
    }

    private func escapePressed() {
        let now = CACurrentMediaTime()
        if now - lastEscape < 0.6 {
            lastEscape = 0
            if liveOn { stopLive() }
            if panelShown { minimisePanel() }
        } else {
            lastEscape = now
            stopSpeaking()
        }
    }

    /// A spoken "stop" (in a few languages) stops instead of starting a task.
    static func isStopWord(_ text: String) -> Bool {
        let t = text.lowercased().trimmingCharacters(in: .punctuationCharacters.union(.whitespaces))
        return ["stop", "stop it", "stop now", "cancel", "para", "detente", "arrête", "arrete", "stopp", "halt"].contains(t)
    }

    // MARK: Consent

    func acceptDisclosure() {
        consent = Array(Set((consent ?? []) + recipients)).sorted()
        let wanted = needsDisclosure || !pending.isEmpty
        needsDisclosure = false
        if wanted || { if case .running = demo { return true }; return false }() { connect() }
    }

    // MARK: Answer

    func showAnswer(_ text: String) { answer = text; answerNote = nil; answerIsProblem = false }
    func showProblem(_ text: String) { answer = text; answerNote = nil; answerIsProblem = true }

    func notify(_ short: String, full: String, state: CompanionState) {
        orb.set(state, text: Text40.fit(short))
        if state == .error { showProblem(full) }
    }

    func copyAnswer() {
        guard let answer else { return }
        NSPasteboard.general.clearContents()
        answerNote = NSPasteboard.general.setString(answer, forType: .string) ? "Copied" : "Could not copy"
    }

    func insertAnswer() {
        guard let answer, !answer.isEmpty else { answerNote = "Nothing to insert"; return }
        guard status == .connected, let link else { answerNote = "Not connected to the brain."; return }
        insertPending = true
        answerNote = "Inserting"
        NSApp.hide(nil)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { link.insertAnswer(answer) }
    }

    func dismissAnswer() { answer = nil; answerNote = nil }

    func testVoice() {
        stopSpeaking()
        voice.speak(pushToTalk ? "Hi, I'm Palantiri. Hold the talk keys and tell me what to do."
                                : "Hi, I'm Palantiri. Open Live and tell me what to do.", voice: voiceName, rate: voiceRate)
    }

    // MARK: First-run demos

    func runDemo() {
        if missingKey {
            demo = .failed("\(providerInfo.label) needs a key. Go back and add it, or pick the Demo model.")
            return
        }
        demo = .running(instant: false)
        forcedMode = .dryRun
        demoTaskKey = nil
        pending.append(("Find the most obvious button on this screen and say what it does. Do not change anything.", false))
        connect()
    }

    func runInstantDemo() {
        demo = .running(instant: true)
        forcedMode = .dryRun
        demoTaskKey = nil
        pending.append(("scroll down", false))
        connect()
    }

    var demoLine: String? {
        switch demo {
        case .idle: return nil
        case .running: return brainNote ?? "Planning on your screen"
        case let .done(planned, _, instant):
            return instant ? "Ran instantly. Dry run, nothing moved."
                : "Planned \(planned) step\(planned == 1 ? "" : "s"). Nothing was clicked."
        case let .failed(why): return why
        }
    }

    // MARK: Shortcuts

    /// Keeps the chat model usable for typed tasks: a realtime (Live-only)
    /// deployment chosen as the chat model moves to the provider's first chat
    /// deployment. Live keeps its own realtime model.
    func reconcileChatModel(provider listed: String, models: [String]) {
        guard listed == provider, Self.isRealtime(model),
              let chat = models.first(where: { !Self.isRealtime($0) }) else { return }
        if liveModel.isEmpty || !Self.isRealtime(liveModel) { liveModel = model }
        AppLog.note("models: chat model moved from a realtime deployment to \(chat)")
        model = chat
        brainSettingsChanged()
    }

    /// Display name of the app macOS opens this kind of link with.
    static func defaultApp(for link: String) -> String? {
        guard let url = URL(string: link), let app = NSWorkspace.shared.urlForApplication(toOpen: url) else { return nil }
        let name = FileManager.default.displayName(atPath: app.path)
        return name.hasSuffix(".app") ? String(name.dropLast(4)) : name
    }

    /// Realtime (voice-only) models by name: gpt-realtime-*, gpt-live-*, *-live (as the brain decides).
    static func isRealtime(_ model: String) -> Bool {
        model.lowercased().range(of: #"realtime|(^|[-_ .])live([-_ .]|$)"#, options: .regularExpression) != nil
    }

    func registerShortcuts() {
        guard !quiet else { hotkeys.removeAll(); return }
        hotkeys.apply(talk: talkCombo, stop: stopCombo, open: openCombo)
        shortcutNote = hotkeys.shortcutNote
        openShortcutNote = hotkeys.openShortcutNote
    }

    var workingOpenShortcut: KeyCombo? { openShortcutNote == nil ? openCombo : nil }

    // MARK: Onboarding

    func finishOnboarding() {
        onboarded = true
        onboardingStep = nil
        forcedMode = nil
        demo = .idle
    }
}
