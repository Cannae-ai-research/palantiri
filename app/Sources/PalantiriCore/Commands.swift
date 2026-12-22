import Foundation

// The command lines the client receives in `computer.commands` (spec 02 §2,
// spec 06 §4). The brain is the authority on the grammar; the client re-reads
// each line to validate it and to make session decisions (wait, stale checks,
// element lookups). The executor in PalantiriSystem has its own reader.

// MARK: - Keys

/// Key names, macOS virtual key codes and modifier flags.
public enum KeyTable {
    public static let codes: [String: UInt16] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
        "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38,
        "k": 40, "n": 45, "m": 46,
        "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
        "=": 24, "+": 24, "-": 27, "]": 30, "[": 33, "'": 39, ";": 41, "\\": 42, ",": 43, "/": 44, ".": 47, "`": 50,
        "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "forwarddelete": 117, "home": 115,
        "end": 119, "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
        "help": 114, "capslock": 57,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101,
        "f10": 109, "f11": 103, "f12": 111,
        "volumeup": 72, "volumedown": 73, "mute": 74,
        "cmd": 55, "shift": 56, "option": 58, "control": 59, "fn": 63,
        "rightcmd": 54, "rightshift": 60, "rightoption": 61, "rightcontrol": 62,
    ]

    /// CGEventFlags bits; right-side variants share the left bit.
    public static let modifierFlags: [String: UInt64] = [
        "shift": 0x20000, "rightshift": 0x20000, "control": 0x40000, "rightcontrol": 0x40000,
        "option": 0x80000, "rightoption": 0x80000, "cmd": 0x100000, "rightcmd": 0x100000, "fn": 0x800000,
    ]

    public static let aliases: [String: String] = [
        "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "⌘": "cmd",
        "rightwin": "rightcmd", "rightalt": "rightoption", "rightctrl": "rightcontrol",
        "alt": "option", "opt": "option", "⌥": "option",
        "ctrl": "control", "ctl": "control", "⌃": "control", "⇧": "shift",
        "enter": "return", "ret": "return", "↩": "return", "esc": "escape",
        "backspace": "delete", "bksp": "delete", "del": "forwarddelete",
        "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
        "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
        "spacebar": "space", "minus": "-", "equal": "=", "equals": "=", "comma": ",", "period": ".",
        "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'", "backtick": "`", "grave": "`",
        "plus": "+",
    ]

    /// Canonical key name, or nil when unknown.
    public static func canonical(_ raw: String) -> String? {
        let k = raw.trimmingCharacters(in: .whitespaces).lowercased()
        guard !k.isEmpty else { return nil }
        let name = aliases[k] ?? k
        return codes[name] != nil ? name : nil
    }

    public static func code(_ name: String) -> UInt16? { codes[name] }
    public static func isModifier(_ name: String) -> Bool { modifierFlags[name] != nil }
    public static func flag(_ name: String) -> UInt64 { modifierFlags[name] ?? 0 }

    /// `cmd+shift+t` -> ["cmd", "shift", "t"]; `cmd++` is cmd plus `+`. Nil when invalid.
    public static func parseChord(_ text: String) -> [String]? {
        let s = text.filter { !$0.isWhitespace }
        guard !s.isEmpty, s != "+" else { return nil }
        var head = s
        var tail: [String] = []
        if s.hasSuffix("++") {
            head = String(s.dropLast(2))
            tail = ["+"]
            guard !head.isEmpty else { return nil }
        }
        var keys: [String] = []
        for part in head.split(separator: "+", omittingEmptySubsequences: false) {
            guard !part.isEmpty, let k = canonical(String(part)) else { return nil }
            keys.append(k)
        }
        return keys + tail
    }
}

// MARK: - Parsed commands

public enum PointerButton: String, Sendable, Codable {
    case left, right, middle
}

/// A drawing line (`box`, `circle`, `arrow`, `clear`, ...), kept loosely: the
/// overlay owns the details.
public struct DrawLine: Equatable, Sendable {
    public var shape: String
    public var numbers: [Int]
    public var element: Int?
    public var text: String?
    public var options: [String]
    public init(shape: String, numbers: [Int] = [], element: Int? = nil, text: String? = nil, options: [String] = []) {
        self.shape = shape; self.numbers = numbers; self.element = element; self.text = text; self.options = options
    }
}

/// One parsed command line, in frame pixels.
public enum ParsedCommand: Equatable, Sendable {
    case move(x: Int, y: Int)
    case click(x: Int, y: Int, button: PointerButton, count: Int)
    case double(x: Int, y: Int)
    case drag(x1: Int, y1: Int, x2: Int, y2: Int)
    case scroll(x: Int, y: Int, dx: Int, dy: Int)
    case type(String)
    case press([String])
    case holdKey(String)
    case releaseKey(String)
    case releaseAll
    case holdMouse(PointerButton)
    case releaseMouse
    case wait(ms: Int)
    case inspect(x: Int, y: Int, w: Int, h: Int)
    case copy(x: Int, y: Int, w: Int, h: Int)
    case open(String)
    case say(String)
    case done(String)
    case note(String)
    case taskAdd(String)
    case taskActivate(String)
    case taskDone(String)
    case pointAt(x: Int, y: Int, label: String?)
    case elementPress(Int)
    case elementType(Int, String)
    case elementFocus(Int)
    case elementPoint(Int, label: String?)
    case draw(DrawLine)

    /// Lines Guide lets through: say, done, note, task, wait, inspect, point, drawings.
    public var isGuideSafe: Bool {
        switch self {
        case .say, .done, .note, .taskAdd, .taskActivate, .taskDone, .wait, .inspect, .pointAt, .elementPoint, .draw:
            return true
        default:
            return false
        }
    }

    /// Overlay-only lines (never OS input).
    public var isShow: Bool {
        switch self {
        case .pointAt, .elementPoint, .draw: return true
        default: return false
        }
    }

    public var isMutating: Bool {
        switch self {
        case .click, .double, .drag, .type, .press, .holdKey, .holdMouse, .scroll, .open, .copy,
             .elementPress, .elementType, .elementFocus:
            return true
        default:
            return false
        }
    }

    /// The acting point (drag: start; inspect: centre).
    public var point: (x: Int, y: Int)? {
        switch self {
        case .move(let x, let y), .click(let x, let y, _, _), .double(let x, let y), .drag(let x, let y, _, _),
             .scroll(let x, let y, _, _), .pointAt(let x, let y, _):
            return (x, y)
        case .copy(let x, let y, _, _):
            return (x, y)
        case .inspect(let x, let y, let w, let h):
            return (x + w / 2, y + h / 2)
        case .draw(let d) where d.element == nil && d.numbers.count >= 2 && d.shape != "step":
            return (d.numbers[0], d.numbers[1])
        case .draw(let d) where d.element == nil && d.shape == "step" && d.numbers.count >= 3:
            return (d.numbers[1], d.numbers[2])
        default:
            return nil
        }
    }

    /// `#N` for element lines (and drawings on an element).
    public var element: Int? {
        switch self {
        case .elementPress(let n), .elementType(let n, _), .elementFocus(let n), .elementPoint(let n, _): return n
        case .draw(let d): return d.element
        default: return nil
        }
    }

    public var isWait: Bool { if case .wait = self { return true }; return false }
}

/// The result of reading a line that is a command (prose and blanks give nil).
public enum ParseOutcome: Equatable, Sendable {
    case command(ParsedCommand)
    case rejected(String)

    public var command: ParsedCommand? { if case .command(let c) = self { return c }; return nil }
}

// MARK: - Parser

public enum CommandParser {
    static let drawVerbs: Set<String> = ["box", "highlight", "circle", "ellipse", "line", "arrow", "stroke", "step",
                                         "label", "card", "text", "pen", "marker", "erase", "clear", "answer"]
    static let verbAliases: [String: String] = [
        "doubleclick": "double", "double_click": "double", "dblclick": "double",
        "rightclick": "click", "right_click": "click", "mouse_move": "move", "hover": "move",
        "key": "press", "hotkey": "press", "keypress": "press", "sleep": "wait", "finish": "done", "write": "type",
        "rect": "box", "rectangle": "box", "oval": "ellipse", "polyline": "stroke", "highlighter": "marker",
        "badge": "step", "eraser": "erase", "callout": "card",
    ]
    static let verbs: Set<String> = drawVerbs.union(["move", "click", "double", "drag", "scroll", "type", "press",
        "hold", "release", "wait", "inspect", "say", "done", "note", "task", "open", "copy", "point", "focus"])

    /// Whether `word` (any case) is a verb or alias.
    public static func isVerb(_ word: String) -> Bool {
        let w = word.lowercased()
        return verbs.contains(verbAliases[w] ?? w) || w == "ink"
    }

    /// Normalises decorations: curly quotes, list bullets, numbering, backticks, `verb(args)`.
    public static func clean(_ line: String) -> String {
        var s = line
        for (a, b) in [("\u{201C}", "\""), ("\u{201D}", "\""), ("\u{201E}", "\""), ("\u{2018}", "'"), ("\u{2019}", "'")] {
            s = s.replacingOccurrences(of: a, with: b)
        }
        s = s.trimmingCharacters(in: .whitespaces)
        if let r = s.range(of: #"^[-*•>]+\s+"#, options: .regularExpression) { s.removeSubrange(r) }
        else if let r = s.range(of: #"^\d+[.)]\s+"#, options: .regularExpression) { s.removeSubrange(r) }
        // Backticks may wrap the line on their own or inside a bullet ("- `click 1 2`").
        if let r = s.range(of: "^`+", options: .regularExpression) { s.removeSubrange(r) }
        while s.hasSuffix("`") { s.removeLast() }
        s = s.trimmingCharacters(in: .whitespaces)
        if let r = s.range(of: #"^([A-Za-z_]+)\((.*)\);?$"#, options: .regularExpression), r == s.startIndex..<s.endIndex,
           let open = s.firstIndex(of: "("), let close = s.lastIndex(of: ")") {
            s = String(s[..<open]) + " " + String(s[s.index(after: open)..<close])
        }
        return s
    }

    enum Token: Equatable { case word(String), quoted(String) }

    /// Splits on whitespace and commas outside quotes. Nil for an unterminated quote.
    static func tokenize(_ text: String) -> [Token]? {
        var out: [Token] = []
        var cur = ""
        let it = Array(text)
        var i = 0
        func flush() { if !cur.isEmpty { out.append(.word(cur)); cur = "" } }
        while i < it.count {
            let ch = it[i]
            if ch == "\"" || ch == "'", cur.isEmpty {
                var s = ""
                var j = i + 1
                var closed = false
                while j < it.count {
                    let c = it[j]
                    if c == "\\", j + 1 < it.count {
                        let n = it[j + 1]
                        switch n {
                        case "n": s.append("\n")
                        case "t": s.append("\t")
                        case "\"", "'", "\\": s.append(n)
                        default: s.append("\\"); s.append(n)
                        }
                        j += 2
                        continue
                    }
                    if c == ch { closed = true; break }
                    s.append(c); j += 1
                }
                guard closed else { return nil }
                out.append(.quoted(s))
                i = j + 1
                continue
            }
            if ch.isWhitespace || ch == "," { flush() } else { cur.append(ch) }
            i += 1
        }
        flush()
        return out
    }

    /// A grammar number: `-?\d+(\.\d+)?`, rounded half-to-even, within Int32.
    static func number(_ t: Token?) -> Int? {
        guard case .word(let w)? = t, w.range(of: #"^-?\d+(\.\d+)?$"#, options: .regularExpression) != nil,
              let d = Double(w) else { return nil }
        let r = d.rounded(.toNearestOrEven)
        guard r >= Double(Int32.min), r <= Double(Int32.max) else { return nil }
        return Int(r)
    }

    static func elementRef(_ t: Token?) -> Int? {
        guard case .word(let w)? = t, w.range(of: #"^#\d{1,6}$"#, options: .regularExpression) != nil,
              let n = Int(w.dropFirst()), n >= 1, n <= 100_000 else { return nil }
        return n
    }

    static func printable(_ s: String) -> Bool {
        !s.unicodeScalars.contains { $0.properties.generalCategory == .control }
    }

    /// Parses one line. Nil for blanks, comments and prose; `.rejected` for a
    /// command whose arguments do not fit. `width`/`height` are the frame size.
    public static func parse(_ line: String, width: Int? = nil, height: Int? = nil) -> ParseOutcome? {
        let s = clean(line)
        if s.isEmpty || s.hasPrefix("#") || s.hasPrefix("//") { return nil }
        let wordEnd = s.firstIndex { !($0.isLetter && $0.isASCII) && $0 != "_" } ?? s.endIndex
        let word = String(s[..<wordEnd])
        guard !word.isEmpty else { return nil }
        var rest = String(s[wordEnd...])
        if let f = rest.first, !f.isWhitespace, f != ":" { return nil }
        rest = rest.trimmingCharacters(in: .whitespaces)
        if rest.hasPrefix(":") { rest = String(rest.dropFirst()).trimmingCharacters(in: .whitespaces) }

        let capital = word.first?.isUppercase ?? false
        var verb = word.lowercased()
        func fail(_ reason: String) -> ParseOutcome? { capital ? nil : .rejected(reason) }

        if verb == "ink" {
            let parts = rest.split(separator: " ", maxSplits: 1).map(String.init)
            let shape = parts.first.map { verbAliases[$0.lowercased()] ?? $0.lowercased() } ?? ""
            guard drawVerbs.contains(shape) else { return fail("ink needs a shape (box, circle, arrow, ...)") }
            verb = shape
            rest = parts.count > 1 ? parts[1] : ""
        }
        let forcedRight = verb == "rightclick" || verb == "right_click"
        verb = verbAliases[verb] ?? verb
        guard verbs.contains(verb) else { return nil }

        guard let tokens = tokenize(rest) else { return fail("unterminated quoted string") }
        func inBounds(_ x: Int, _ y: Int) -> Bool {
            x >= 0 && y >= 0 && (width.map { x < $0 } ?? true) && (height.map { y < $0 } ?? true)
        }
        func numbers(_ n: Int) -> [Int]? {
            guard tokens.count >= n else { return nil }
            let v = tokens.prefix(n).compactMap { number($0) }
            return v.count == n ? v : nil
        }
        func outside(_ x: Int, _ y: Int) -> ParseOutcome? { fail("point \(x),\(y) outside screenshot") }
        func quotedText(at i: Int = 0) -> String? {
            guard tokens.count == i + 1, case .quoted(let t) = tokens[i] else { return nil }
            return t
        }
        let firstIsNumber = number(tokens.first) != nil

        switch verb {
        case "move", "double":
            guard firstIsNumber else { return nil }   // "Move the mouse..." is prose
            guard tokens.count == 2, let v = numbers(2) else { return fail("\(verb) needs X Y") }
            guard inBounds(v[0], v[1]) else { return outside(v[0], v[1]) }
            return .command(verb == "move" ? .move(x: v[0], y: v[1]) : .double(x: v[0], y: v[1]))

        case "click":
            if let n = elementRef(tokens.first) {
                guard tokens.count == 1, !forcedRight else {
                    return fail("press #N takes no options; use coordinates for right or multiple clicks")
                }
                return .command(.elementPress(n))
            }
            guard firstIsNumber else { return nil }
            guard let v = numbers(2) else { return fail("click needs X Y") }
            guard inBounds(v[0], v[1]) else { return outside(v[0], v[1]) }
            var button: PointerButton = forcedRight ? .right : .left
            var count = 1
            for t in tokens.dropFirst(2) {
                guard case .word(let w) = t else { return fail("unknown click option") }
                switch w.lowercased() {
                case "left", "right", "middle": button = PointerButton(rawValue: w.lowercased())!
                case "x1": count = 1
                case "x2": count = 2
                case "x3": count = 3
                default: return fail("unknown click option")
                }
            }
            return .command(.click(x: v[0], y: v[1], button: button, count: count))

        case "drag":
            guard tokens.count == 4, let v = numbers(4) else { return fail("drag needs X1 Y1 X2 Y2") }
            guard inBounds(v[0], v[1]) else { return outside(v[0], v[1]) }
            guard inBounds(v[2], v[3]) else { return outside(v[2], v[3]) }
            return .command(.drag(x1: v[0], y1: v[1], x2: v[2], y2: v[3]))

        case "scroll":
            guard tokens.count == 4, let v = numbers(4) else { return fail("scroll needs X Y DX DY") }
            guard inBounds(v[0], v[1]) else { return outside(v[0], v[1]) }
            return .command(.scroll(x: v[0], y: v[1], dx: v[2], dy: v[3]))

        case "type":
            if let n = elementRef(tokens.first) {
                guard let t = quotedText(at: 1) else { return fail("type #N needs quoted text") }
                guard (1...2000).contains(t.unicodeScalars.count) else { return fail("type text must be 1-2000 characters") }
                return .command(.elementType(n, t))
            }
            guard let t = quotedText() else { return fail("type needs quoted text") }
            guard (1...2000).contains(t.unicodeScalars.count) else { return fail("type text must be 1-2000 characters") }
            return .command(.type(t))

        case "press":
            if let n = elementRef(tokens.first) {
                guard tokens.count == 1, !forcedRight else {
                    return fail("press #N takes no options; use coordinates for right or multiple clicks")
                }
                return .command(.elementPress(n))
            }
            let chordText: String
            if rest.contains("+") { chordText = rest }
            else if case .word(let w)? = tokens.first { chordText = w }
            else { return fail("press needs a key") }
            guard let keys = KeyTable.parseChord(chordText) else { return fail("unknown key in '\(chordText)'") }
            return .command(.press(keys))

        case "focus":
            guard let n = elementRef(tokens.first), tokens.count == 1 else { return fail("focus needs #N") }
            return .command(.elementFocus(n))

        case "hold", "release":
            guard case .word(let w)? = tokens.first else { return fail("\(verb) needs a key") }
            let lw = w.lowercased()
            if lw == "mouse" {
                if verb == "release" { return tokens.count == 1 ? .command(.releaseMouse) : fail("release mouse takes no options") }
                var button = PointerButton.left
                if tokens.count == 2 {
                    guard case .word(let b) = tokens[1], let pb = PointerButton(rawValue: b.lowercased()) else {
                        return fail("unknown mouse button")
                    }
                    button = pb
                } else if tokens.count > 2 { return fail("unknown mouse button") }
                return .command(.holdMouse(button))
            }
            if verb == "release", lw == "all", tokens.count == 1 { return .command(.releaseAll) }
            guard tokens.count == 1, let k = KeyTable.canonical(w) else { return fail("unknown key in '\(rest)'") }
            return .command(verb == "hold" ? .holdKey(k) : .releaseKey(k))

        case "wait":
            guard tokens.count == 1, let ms = number(tokens.first), (0...10_000).contains(ms) else {
                return fail("wait needs 0-10000 ms")
            }
            return .command(.wait(ms: ms))

        case "inspect", "copy":
            guard tokens.count == 4, let v = numbers(4) else { return fail("\(verb) needs X Y W H") }
            if verb == "inspect" {
                guard v[2] > 0, v[3] > 0 else { return fail("inspect needs W and H above 0") }
                return .command(.inspect(x: v[0], y: v[1], w: v[2], h: v[3]))
            }
            guard v[2] >= 8, v[3] >= 8 else { return fail("copy needs W and H of at least 8") }
            guard inBounds(v[0], v[1]) else { return outside(v[0], v[1]) }
            return .command(.copy(x: v[0], y: v[1], w: v[2], h: v[3]))

        case "open":
            guard let t = quotedText() else { return fail("open needs a quoted name") }
            guard (1...200).contains(t.count), printable(t) else { return fail("open needs 1-200 printable characters") }
            return .command(.open(t))

        case "say", "note":
            guard let t = quotedText() else { return fail("\(verb) needs quoted text") }
            return .command(verb == "say" ? .say(t) : .note(t))

        case "done":
            if tokens.isEmpty { return .command(.done("done")) }
            guard let t = quotedText() else { return fail("done needs quoted text") }
            return .command(.done(t.isEmpty ? "done" : t))

        case "task":
            guard case .word(let op)? = tokens.first, tokens.count == 2 else { return fail("task needs add|activate|done") }
            let arg: String
            switch tokens[1] { case .word(let w): arg = w; case .quoted(let q): arg = q }
            switch op.lowercased() {
            case "add":
                guard case .quoted(let t) = tokens[1], !t.trimmingCharacters(in: .whitespaces).isEmpty else {
                    return fail("task add needs quoted text")
                }
                return .command(.taskAdd(t))
            case "activate", "done":
                guard arg.range(of: #"^\d{1,18}$"#, options: .regularExpression) != nil else {
                    return fail("task needs add|activate|done")
                }
                return .command(op.lowercased() == "activate" ? .taskActivate(arg) : .taskDone(arg))
            default:
                return fail("task needs add|activate|done")
            }

        case "point":
            func label(at i: Int) -> (ok: Bool, value: String?) {
                if tokens.count == i { return (true, nil) }
                guard tokens.count == i + 1, case .quoted(let l) = tokens[i] else { return (false, nil) }
                let collapsed = l.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
                guard collapsed.count <= 120, printable(collapsed) else { return (false, nil) }
                return (true, collapsed.isEmpty ? nil : collapsed)
            }
            if let n = elementRef(tokens.first) {
                let l = label(at: 1)
                return l.ok ? .command(.elementPoint(n, label: l.value)) : fail("point label must be one quoted line of at most 120 characters")
            }
            guard let v = numbers(2) else { return fail("point needs X Y") }
            guard inBounds(v[0], v[1]) else { return outside(v[0], v[1]) }
            let l = label(at: 2)
            return l.ok ? .command(.pointAt(x: v[0], y: v[1], label: l.value)) : fail("point label must be one quoted line of at most 120 characters")

        default:
            // Drawing verbs: numbers, an optional #N, optional quoted text, then options.
            var d = DrawLine(shape: verb)
            for t in tokens {
                switch t {
                case .quoted(let q): d.text = q
                case .word(let w):
                    if let n = elementRef(t), d.numbers.isEmpty || verb == "step" { d.element = n }
                    else if d.options.isEmpty, d.text == nil, let n = number(t) { d.numbers.append(n) }
                    else { d.options.append(w) }
                }
            }
            if verb == "answer", d.text == nil, !capital, !rest.isEmpty, d.numbers.isEmpty, d.element == nil {
                d = DrawLine(shape: verb, text: rest)
            }
            if verb != "clear", verb != "answer", verb != "erase", d.numbers.isEmpty, d.element == nil {
                return fail("\(verb) needs coordinates or #N")
            }
            if let p = ParsedCommand.draw(d).point, !inBounds(p.x, p.y) { return outside(p.x, p.y) }
            return .command(.draw(d))
        }
    }
}

/// Streaming reader: feed text chunks, get complete command lines back. Code
/// fences toggle on lines starting with ```; prose is collected separately.
public struct StreamingLineParser: Sendable {
    public var width: Int?
    public var height: Int?
    public private(set) var prose: [String] = []
    private var buffer = ""
    private var inFence = false

    public init(width: Int? = nil, height: Int? = nil) { self.width = width; self.height = height }

    public mutating func feed(_ chunk: String) -> [ParseOutcome] {
        buffer += chunk
        var out: [ParseOutcome] = []
        while let nl = buffer.firstIndex(of: "\n") {
            let line = String(buffer[..<nl])
            buffer = String(buffer[buffer.index(after: nl)...])
            if let r = handle(line) { out.append(r) }
        }
        return out
    }

    public mutating func flush() -> [ParseOutcome] {
        let line = buffer
        buffer = ""
        return handle(line).map { [$0] } ?? []
    }

    private mutating func handle(_ raw: String) -> ParseOutcome? {
        var line = raw.trimmingCharacters(in: .whitespaces)
        if line.hasPrefix("```") {
            inFence.toggle()
            let tail = line.drop { $0 == "`" }.trimmingCharacters(in: .whitespaces)
            // A bare word is a language tag (```swift, ```text) unless it is a complete command (```clear).
            let bare = tail.range(of: #"^[A-Za-z0-9_-]+$"#, options: .regularExpression) != nil
            if tail.isEmpty { return nil }
            if bare, CommandParser.parse(tail, width: width, height: height)?.command == nil { return nil }
            line = tail
        }
        let r = CommandParser.parse(line, width: width, height: height)
        if r == nil, !line.isEmpty { prose.append(line) }
        return r
    }
}
