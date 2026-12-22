import AVFoundation
import AppKit
import PalantiriClient
import PalantiriCore
import ServiceManagement

// Thin UI-facing wrappers over S1's PalantiriClient / PalantiriCore services,
// so views keep small, stable names.

// MARK: Keychain (S1 `Keychain`, cached presence via `KeyPresence`)

enum KeyStore {
    /// In-memory keys instead of the login Keychain (`--preview`), so a preview
    /// never reads, replaces or deletes the person's real keys.
    static var memory: [String: String]?

    @discardableResult
    static func save(_ value: String, account: String) -> Bool {
        let v = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !v.isEmpty else { return false }
        if memory != nil { memory?[account] = v; return true }
        let ok = Keychain.save(v, for: account)
        KeyPresence.shared.invalidate()
        return ok
    }

    static func has(_ account: String) -> Bool {
        if let memory { return !(memory[account] ?? "").isEmpty }
        return KeyPresence.shared.has(account)
    }

    static func read(_ account: String) -> String? {
        if let memory { return memory[account] }
        return Keychain.read(account)
    }

    static func delete(_ account: String) {
        if memory != nil { memory?[account] = nil; return }
        _ = Keychain.delete(account)
        KeyPresence.shared.invalidate()
    }
}

// MARK: Permissions (S1 `Permissions`)

enum PermissionKind: String, CaseIterable, Identifiable {
    case accessibility, screen, microphone
    var id: String { rawValue }

    var permission: Permission {
        switch self {
        case .accessibility: return .accessibility
        case .screen: return .screenRecording
        case .microphone: return .microphone
        }
    }

    var title: String {
        switch self {
        case .accessibility: return "Accessibility"
        case .screen: return "Screen Recording"
        case .microphone: return "Microphone"
        }
    }

    var purpose: String {
        switch self {
        case .accessibility: return "Press buttons and type for you. Stops the moment you touch the mouse."
        case .screen: return "See your screen so it knows where to click."
        case .microphone: return "Hear you when you talk to it."
        }
    }

    var symbol: String {
        switch self {
        case .accessibility: return "accessibility"
        case .screen: return "rectangle.dashed.badge.record"
        case .microphone: return "mic"
        }
    }

    var granted: Bool { Permissions.isGranted(permission) }

    static var micStatus: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }
    static var allGranted: Bool { Permissions.allGranted }

    /// Microphone asks once; the others ask (so macOS lists the app) and open the pane.
    func open(done: @escaping () -> Void = {}) {
        if self == .microphone && Self.micStatus == .notDetermined {
            Permissions.request(.microphone) { _ in done() }
        } else {
            MainActor.assumeIsolated { openPermissionPane(permission) }
            done()
        }
    }
}

// MARK: Login item

enum LoginItem {
    static var enabled: Bool { SMAppService.mainApp.status == .enabled }
    static var note: String? {
        switch SMAppService.mainApp.status {
        case .requiresApproval: return "Needs approval in System Settings › General › Login Items."
        case .notFound: return "Works once Palantiri runs from the Applications folder."
        default: return nil
        }
    }
    static func set(_ on: Bool) -> String? {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            return note
        } catch {
            return note ?? error.localizedDescription
        }
    }
}

// MARK: Shortcuts (S1 `Shortcut` + `ShortcutRules`)

typealias KeyCombo = Shortcut

extension Shortcut {
    static let controlSpace = Shortcut.talkDefault
    static let controlShiftSpace = Shortcut.talkFallback
    static let shiftCommandSpace = Shortcut.openDefault

    var shift: Bool { modifiers.contains(.shift) }
    var hasRealModifier: Bool { !modifiers.intersection([.control, .option, .command]).isEmpty }
    var modifierSymbols: [String] { modifiers.symbols.map(String.init) }

    init(event: NSEvent) {
        self.init(keyCode: event.keyCode, modifiers: ShortcutModifiers(eventFlags: UInt64(event.modifierFlags.rawValue)))
    }

    /// A blocking problem with this combo as a Palantiri shortcut, or nil.
    func problem(others: [Shortcut]) -> String? {
        guard let c = ShortcutRules.check(self, others: others), c.isBlocking else { return nil }
        return c.message
    }

    /// A soft warning (saved anyway), or nil.
    var warning: String? {
        guard let c = ShortcutRules.check(self), !c.isBlocking else { return nil }
        return c.message
    }
}

// MARK: Audio devices and voices

enum AudioDevices {
    struct Device: Hashable { var uid: String; var name: String }
    static func inputs() -> [Device] { VoiceIO.inputDevices().map { Device(uid: $0.uid, name: $0.name) } }
}

/// Spoken replies (S1 `SpeechEngine`).
final class ReplyVoice {
    private var engine: SpeechEngine?

    static func voices() -> [(id: String, name: String)] { SpeechEngine.voices().map { ($0.id, $0.title) } }

    /// Main thread: the system voice started (true) or stopped (false) speaking.
    var onSpeaking: ((Bool) -> Void)?

    func speak(_ text: String, voice: String, rate: Double) {
        let settings = SpeechSettings(enabled: true, voice: voice.isEmpty ? nil : voice, rate: rate)
        if let engine { engine.settings = settings } else {
            let e = SpeechEngine(settings: settings)
            e.onSpeaking = { [weak self] on in self?.onSpeaking?(on) }
            engine = e
        }
        engine?.speak(text)
    }

    var isSpeaking: Bool { engine?.isSpeaking ?? false }

    func stop() { engine?.stop() }
}
