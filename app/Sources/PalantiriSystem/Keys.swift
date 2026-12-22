import CoreGraphics
import Foundation

/// Constants the system layer shares with the brain and the rest of the app.
public enum SystemConstants {
    /// Placed in `eventSourceUserData` of every event Palantiri posts, so the
    /// listen-only input tap can tell agent input from the user's own.
    /// ASCII "PALT". The brain must use the same value.
    public static let eventTag: Int64 = 0x5041_4C54
}

/// The key table: canonical key names, aliases, ANSI virtual key codes and
/// modifier flag bits (spec 02 section 2.7, spec 06 section 4).
public enum KeyNames {
    /// ANSI positions. Single printable keys are normally resolved through the
    /// active keyboard layout instead; these codes are the fallback for named keys.
    public static let codes: [String: CGKeyCode] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
        "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32,
        "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
        "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
        "=": 24, "+": 24, "-": 27, "]": 30, "[": 33, "'": 39, ";": 41, "\\": 42, ",": 43,
        "/": 44, ".": 47, "`": 50,
        "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "forwarddelete": 117,
        "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
        "left": 123, "right": 124, "down": 125, "up": 126, "help": 114, "capslock": 57,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
        "f9": 101, "f10": 109, "f11": 103, "f12": 111,
        "volumeup": 72, "volumedown": 73, "mute": 74,
        "cmd": 55, "shift": 56, "option": 58, "control": 59, "fn": 63,
        "rightcmd": 54, "rightshift": 60, "rightoption": 61, "rightcontrol": 62,
    ]

    /// CGEventFlags bit for each modifier name (right-side keys share the bit).
    public static let modifierFlags: [String: UInt64] = [
        "shift": 0x20000, "rightshift": 0x20000,
        "control": 0x40000, "rightcontrol": 0x40000,
        "option": 0x80000, "rightoption": 0x80000,
        "cmd": 0x100000, "rightcmd": 0x100000,
        "fn": 0x800000,
    ]

    static let aliases: [String: String] = [
        "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "⌘": "cmd",
        "rightwin": "rightcmd", "rightalt": "rightoption", "rightctrl": "rightcontrol",
        "alt": "option", "opt": "option", "⌥": "option",
        "ctrl": "control", "ctl": "control", "⌃": "control", "⇧": "shift",
        "enter": "return", "ret": "return", "↩": "return", "esc": "escape",
        "backspace": "delete", "bksp": "delete", "del": "forwarddelete",
        "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
        "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
        "spacebar": "space", "minus": "-", "equal": "=", "equals": "=", "comma": ",",
        "period": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'",
        "backtick": "`", "grave": "`", "plus": "+",
    ]

    /// Canonical name for a key or alias (case-insensitive), or nil when unknown.
    public static func canonical(_ raw: String) -> String? {
        let low = raw.lowercased()
        let name = aliases[low] ?? low
        return codes[name] != nil ? name : nil
    }

    public static func isModifier(_ name: String) -> Bool { modifierFlags[name] != nil }

    /// Fixed code for a canonical key name.
    public static func code(_ name: String) -> CGKeyCode? { codes[name] }

    /// Splits a chord such as `cmd+shift+t` or `cmd++`; nil when any part is unknown.
    public static func parseChord(_ raw: String) -> [String]? {
        var s = raw.replacingOccurrences(of: " ", with: "")
        guard !s.isEmpty, s != "+" else { return nil }
        var trailingPlus = false
        if s.hasSuffix("++") { trailingPlus = true; s.removeLast(2) }
        var parts = s.isEmpty ? [] : s.split(separator: "+", omittingEmptySubsequences: false).map(String.init)
        if trailingPlus { parts.append("+") }
        guard !parts.isEmpty else { return nil }
        var out: [String] = []
        for p in parts {
            guard !p.isEmpty, let c = canonical(p) else { return nil }
            out.append(c)
        }
        return out
    }
}
