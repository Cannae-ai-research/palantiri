import Foundation

// Global shortcut model, display and conflict rules (spec 06 §23).

public struct ShortcutModifiers: OptionSet, Codable, Hashable, Sendable {
    public let rawValue: Int
    public init(rawValue: Int) { self.rawValue = rawValue }
    public static let control = ShortcutModifiers(rawValue: 1)
    public static let option = ShortcutModifiers(rawValue: 2)
    public static let shift = ShortcutModifiers(rawValue: 4)
    public static let command = ShortcutModifiers(rawValue: 8)

    /// From CGEventFlags / NSEvent.ModifierFlags raw bits.
    public init(eventFlags: UInt64) {
        var m: ShortcutModifiers = []
        if eventFlags & 0x40000 != 0 { m.insert(.control) }
        if eventFlags & 0x80000 != 0 { m.insert(.option) }
        if eventFlags & 0x20000 != 0 { m.insert(.shift) }
        if eventFlags & 0x100000 != 0 { m.insert(.command) }
        self = m
    }

    /// Carbon modifier bits for RegisterEventHotKey.
    public var carbon: UInt32 {
        var c: UInt32 = 0
        if contains(.command) { c |= 0x0100 }
        if contains(.shift) { c |= 0x0200 }
        if contains(.option) { c |= 0x0800 }
        if contains(.control) { c |= 0x1000 }
        return c
    }

    /// Display order ⌃⌥⇧⌘.
    public var symbols: String {
        (contains(.control) ? "⌃" : "") + (contains(.option) ? "⌥" : "") +
        (contains(.shift) ? "⇧" : "") + (contains(.command) ? "⌘" : "")
    }

    var spokenParts: [String] {
        var p: [String] = []
        if contains(.control) { p.append("Control") }
        if contains(.option) { p.append("Option") }
        if contains(.shift) { p.append("Shift") }
        if contains(.command) { p.append("Command") }
        return p
    }
}

public struct Shortcut: Codable, Hashable, Sendable {
    public var keyCode: UInt16
    public var modifiers: ShortcutModifiers

    public init(keyCode: UInt16, modifiers: ShortcutModifiers) {
        self.keyCode = keyCode; self.modifiers = modifiers
    }

    public static let space: UInt16 = 49
    public static let escape: UInt16 = 53
    /// Default talk shortcut ⌃Space.
    public static let talkDefault = Shortcut(keyCode: space, modifiers: [.control])
    /// Talk default on Macs where macOS switches input source with ⌃Space.
    public static let talkFallback = Shortcut(keyCode: space, modifiers: [.control, .shift])
    /// Default open-command-box shortcut ⇧⌘Space.
    public static let openDefault = Shortcut(keyCode: space, modifiers: [.shift, .command])

    /// Parses "control+space", "cmd+shift+k" (right-side modifiers fold in;
    /// exactly one non-modifier key).
    public init?(combo: String) {
        guard let keys = KeyTable.parseChord(combo) else { return nil }
        var mods: ShortcutModifiers = []
        var main: UInt16?
        for k in keys {
            switch k {
            case "control", "rightcontrol": mods.insert(.control)
            case "option", "rightoption": mods.insert(.option)
            case "shift", "rightshift": mods.insert(.shift)
            case "cmd", "rightcmd": mods.insert(.command)
            case "fn": return nil
            default:
                guard main == nil, let c = KeyTable.code(k) else { return nil }
                main = c
            }
        }
        guard let main else { return nil }
        self.init(keyCode: main, modifiers: mods)
    }

    static let functionKeys: [UInt16: Int] = [
        122: 1, 120: 2, 99: 3, 118: 4, 96: 5, 97: 6, 98: 7, 100: 8, 101: 9, 109: 10, 103: 11, 111: 12,
        105: 13, 107: 14, 113: 15, 106: 16, 64: 17, 79: 18, 80: 19, 90: 20,
    ]

    public var isFunctionKey: Bool { Shortcut.functionKeys[keyCode] != nil }

    /// Name of the key alone: "Space", "Return", "F5", "K", or "Key N".
    public var keyName: String {
        switch keyCode {
        case 49: return "Space"
        case 36: return "Return"
        case 48: return "Tab"
        case 51: return "Delete"
        case 53: return "Esc"
        case 117: return "Fwd Delete"
        case 115: return "Home"
        case 119: return "End"
        case 116: return "Page Up"
        case 121: return "Page Down"
        case 123: return "←"
        case 124: return "→"
        case 125: return "↓"
        case 126: return "↑"
        default: break
        }
        if let f = Shortcut.functionKeys[keyCode] { return "F\(f)" }
        if let name = KeyTable.codes.first(where: { $0.value == keyCode && $0.key.count == 1 && $0.key != "+" })?.key {
            return name.uppercased()
        }
        return "Key \(keyCode)"
    }

    /// "⌃Space".
    public var display: String { modifiers.symbols + keyName }

    /// "Control and Space".
    public var spoken: String {
        let arrows: [UInt16: String] = [123: "Left Arrow", 124: "Right Arrow", 125: "Down Arrow", 126: "Up Arrow"]
        return (modifiers.spokenParts + [arrows[keyCode] ?? keyName]).joined(separator: " and ")
    }

    public var carbonModifiers: UInt32 { modifiers.carbon }
}

public enum ShortcutConflict: Equatable, Sendable {
    /// Refused: not saved.
    case blocking(String)
    /// Saved, with a warning.
    case warning(String)

    public var message: String {
        switch self { case .blocking(let m), .warning(let m): return m }
    }
    public var isBlocking: Bool { if case .blocking = self { return true }; return false }
}

public enum ShortcutRules {
    /// Hard macOS shortcuts, by display string.
    public static let systemShortcuts: [Shortcut: String] = {
        func s(_ code: UInt16, _ m: ShortcutModifiers) -> Shortcut { Shortcut(keyCode: code, modifiers: m) }
        var t: [Shortcut: String] = [
            s(49, [.command]): "Spotlight", s(49, [.option, .command]): "Finder search",
            s(49, [.control, .command]): "the emoji picker",
            s(48, [.command]): "the app switcher", s(48, [.shift, .command]): "the app switcher",
            s(50, [.command]): "switching windows",
            s(12, [.command]): "quitting apps", s(12, [.shift, .command]): "logging out",
            s(12, [.control, .command]): "locking the screen", s(53, [.option, .command]): "Force Quit",
            s(13, [.command]): "closing windows", s(4, [.command]): "hiding apps",
            s(4, [.option, .command]): "hiding other apps", s(46, [.command]): "minimizing windows",
            s(43, [.command]): "app settings", s(3, [.control, .command]): "full screen",
            s(8, [.command]): "copy", s(9, [.command]): "paste", s(7, [.command]): "cut", s(6, [.command]): "undo",
            s(6, [.shift, .command]): "redo", s(0, [.command]): "select all", s(1, [.command]): "save",
            s(35, [.command]): "print", s(45, [.command]): "new windows", s(31, [.command]): "open",
            s(3, [.command]): "find", s(17, [.command]): "new tabs",
            s(20, [.shift, .command]): "screenshots", s(21, [.shift, .command]): "screenshots",
            s(23, [.shift, .command]): "screenshots", s(44, [.shift, .command]): "the Help menu",
        ]
        t[s(126, [.control])] = "Mission Control"
        t[s(125, [.control])] = "App Exposé"
        t[s(123, [.control])] = "switching Spaces"
        t[s(124, [.control])] = "switching Spaces"
        return t
    }()

    /// Shortcuts macOS uses for input-source switching by default.
    public static let inputSourceDefaults: [Shortcut] = [
        Shortcut(keyCode: 49, modifiers: [.control]), Shortcut(keyCode: 49, modifiers: [.control, .option]),
    ]

    /// Checks a candidate against the rules; `others` are the other Palantiri shortcuts.
    public static func check(_ s: Shortcut, others: [Shortcut] = []) -> ShortcutConflict? {
        if s.keyCode == Shortcut.escape && s.modifiers.isEmpty { return .blocking("Esc is kept for stopping.") }
        if others.contains(s) { return .blocking("\(s.display) is already a Palantiri shortcut; each needs its own keys.") }
        let strong = s.modifiers.intersection([.control, .option, .command])
        if strong.isEmpty && !s.isFunctionKey {
            return .blocking("Add ⌃, ⌥ or ⌘ so normal typing never triggers it.")
        }
        if let feature = systemShortcuts[s] { return .blocking("\(s.display) is used by macOS for \(feature).") }
        if inputSourceDefaults.contains(s) {
            return .warning("\(s.display) may switch the keyboard input source on this Mac.")
        }
        return nil
    }
}

/// Reads whether macOS holds a shortcut for input-source switching (spec 06 §23.3).
/// Pure: the caller passes the two preference dictionaries.
public enum InputSourceHotkeys {
    /// Number of keyboard input sources in `com.apple.HIToolbox` `AppleEnabledInputSources`.
    public static func keyboardSourceCount(_ sources: [[String: Any]]?) -> Int {
        (sources ?? []).filter { ($0["InputSourceKind"] as? String) != "Non Keyboard Input Method" }.count
    }

    /// Shortcuts macOS uses to switch input sources (symbolic hotkeys 60 and 61),
    /// empty when there is only one keyboard source.
    /// - Parameter symbolicHotkeys: `AppleSymbolicHotKeys` from `com.apple.symbolichotkeys`.
    public static func held(symbolicHotkeys: [String: Any]?, keyboardSources: Int) -> [Shortcut] {
        guard keyboardSources > 1 else { return [] }
        let defaults: [String: Shortcut] = ["60": ShortcutRules.inputSourceDefaults[0],
                                            "61": ShortcutRules.inputSourceDefaults[1]]
        var out: [Shortcut] = []
        for id in ["60", "61"] {
            guard let entry = symbolicHotkeys?[id] as? [String: Any] else { out.append(defaults[id]!); continue }
            let enabled = (entry["enabled"] as? Bool) ?? ((entry["enabled"] as? Int) == 1)
            guard enabled else { continue }
            if let value = entry["value"] as? [String: Any], let params = value["parameters"] as? [Any], params.count >= 3,
               let code = (params[1] as? NSNumber)?.intValue, let flags = (params[2] as? NSNumber)?.uint64Value,
               code >= 0, code < 0xFFFF {
                out.append(Shortcut(keyCode: UInt16(code), modifiers: ShortcutModifiers(eventFlags: flags)))
            } else {
                out.append(defaults[id]!)
            }
        }
        return out
    }

    /// The talk default for this Mac: ⌃⇧Space when macOS holds ⌃Space.
    public static func talkDefault(held: [Shortcut]) -> Shortcut {
        held.contains(Shortcut.talkDefault) ? Shortcut.talkFallback : Shortcut.talkDefault
    }
}
