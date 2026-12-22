import Carbon.HIToolbox
import Foundation
import PalantiriCore

/// One system-wide shortcut registered with Carbon, reporting key down and up.
/// Unregisters on deinit. Callbacks arrive on the main thread.
public final class GlobalHotkey {
    public enum Role: UInt32, Sendable {
        case talk = 1   // hold: down = start listening, up = stop
        case stop = 2
        case open = 3   // open the command box
    }

    public let shortcut: Shortcut
    public let role: Role
    /// False when another app (or macOS) holds the combination.
    public private(set) var registered = false
    public var onDown: (() -> Void)?
    public var onUp: (() -> Void)?

    private var ref: EventHotKeyRef?
    private var handler: EventHandlerRef?
    private static let signature: OSType = 0x504C_4E54   // 'PLNT'

    public init(_ shortcut: Shortcut, role: Role, onDown: (() -> Void)? = nil, onUp: (() -> Void)? = nil) {
        self.shortcut = shortcut
        self.role = role
        self.onDown = onDown
        self.onUp = onUp
        install()
    }

    deinit {
        if let ref { UnregisterEventHotKey(ref) }
        if let handler { RemoveEventHandler(handler) }
    }

    private func install() {
        var types = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
                     EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased))]
        let me = Unmanaged.passUnretained(self).toOpaque()
        let status = InstallEventHandler(GetApplicationEventTarget(), { _, event, user -> OSStatus in
            guard let event, let user else { return OSStatus(eventNotHandledErr) }
            var id = EventHotKeyID()
            let got = GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                                        nil, MemoryLayout<EventHotKeyID>.size, nil, &id)
            let hk = Unmanaged<GlobalHotkey>.fromOpaque(user).takeUnretainedValue()
            guard got == noErr, id.signature == GlobalHotkey.signature, id.id == hk.role.rawValue else {
                return OSStatus(eventNotHandledErr)
            }
            let down = GetEventKind(event) == UInt32(kEventHotKeyPressed)
            DispatchQueue.main.async { down ? hk.onDown?() : hk.onUp?() }
            return noErr
        }, types.count, &types, me, &handler)
        guard status == noErr else { return }
        let hkID = EventHotKeyID(signature: GlobalHotkey.signature, id: role.rawValue)
        let r = RegisterEventHotKey(UInt32(shortcut.keyCode), shortcut.carbonModifiers, hkID,
                                    GetApplicationEventTarget(), 0, &ref)
        registered = r == noErr && ref != nil
    }
}

/// The app's three shortcuts: hold-to-talk, an optional stop, and an optional
/// open-command-box. Call `apply` again whenever settings change.
public final class Hotkeys {
    public private(set) var talk: GlobalHotkey?
    public private(set) var stop: GlobalHotkey?
    public private(set) var open: GlobalHotkey?
    /// Talk/stop problem for the UI, or nil.
    public private(set) var shortcutNote: String?
    /// Why the open shortcut does not work, or nil.
    public private(set) var openShortcutNote: String?

    public var onTalkDown: (() -> Void)?
    public var onTalkUp: (() -> Void)?
    public var onStop: (() -> Void)?
    public var onOpen: (() -> Void)?

    public init() {}

    /// The talk default for this Mac (⌃⇧Space when macOS switches input source with ⌃Space).
    public static var talkDefault: Shortcut { InputSourceHotkeys.talkDefault(held: InputSources.macOSHeld()) }

    public func apply(talk talkShortcut: Shortcut, stop stopShortcut: Shortcut?, open openShortcut: Shortcut?) {
        talk = nil; stop = nil; open = nil
        let held = InputSources.macOSHeld()
        let t = GlobalHotkey(talkShortcut, role: .talk,
                             onDown: { [weak self] in self?.onTalkDown?() }, onUp: { [weak self] in self?.onTalkUp?() })
        talk = t
        var taken: [String] = []
        if !t.registered { taken.append(talkShortcut.display) }
        if let s = stopShortcut, s != talkShortcut {
            let h = GlobalHotkey(s, role: .stop, onDown: { [weak self] in self?.onStop?() })
            stop = h
            if !h.registered { taken.append(s.display) }
        }
        if !taken.isEmpty {
            shortcutNote = "\(Disclosure.list(taken)) \(taken.count == 1 ? "is" : "are") already used by another app. Pick another shortcut."
        } else if held.contains(talkShortcut) {
            shortcutNote = "\(talkShortcut.display) also switches the keyboard input source on this Mac. Pick another shortcut, for example ⌃⇧Space."
        } else {
            shortcutNote = nil
        }

        openShortcutNote = nil
        if let o = openShortcut {
            if o == talkShortcut || o == stopShortcut {
                openShortcutNote = "\(o.display) is already a Palantiri shortcut; each needs its own keys."
            } else if held.contains(o) {
                openShortcutNote = "\(o.display) switches the keyboard input source on this Mac."
            } else {
                let h = GlobalHotkey(o, role: .open, onDown: { [weak self] in self?.onOpen?() })
                if h.registered { open = h } else { openShortcutNote = "\(o.display) is already used by another app." }
            }
        }
    }

    public func removeAll() { talk = nil; stop = nil; open = nil }
}

/// Reads macOS input-source switching shortcuts from the system preferences.
public enum InputSources {
    public static func macOSHeld() -> [Shortcut] {
        let sources = CFPreferencesCopyAppValue("AppleEnabledInputSources" as CFString, "com.apple.HIToolbox" as CFString)
            as? [[String: Any]]
        let hotkeys = CFPreferencesCopyAppValue("AppleSymbolicHotKeys" as CFString, "com.apple.symbolichotkeys" as CFString)
            as? [String: Any]
        return InputSourceHotkeys.held(symbolicHotkeys: hotkeys,
                                       keyboardSources: InputSourceHotkeys.keyboardSourceCount(sources))
    }
}
