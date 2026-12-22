import Foundation

/// Mouse buttons as named on the wire.
public enum MouseButton: String, Sendable {
    case left, right, middle
}

/// A parsed command line, as the executor understands it. The brain is the
/// authority on the grammar (spec 02 section 2); this parser re-reads the line
/// the client receives so it can act on it and refuse anything malformed.
public enum SystemCommand: Equatable, Sendable {
    case move(x: Int, y: Int)
    case click(x: Int, y: Int, button: MouseButton, count: Int)
    case double(x: Int, y: Int)
    case drag(x1: Int, y1: Int, x2: Int, y2: Int)
    case scroll(x: Int, y: Int, dx: Int, dy: Int)
    case type(String)
    case press([String])
    case holdKey(String)
    case releaseKey(String)
    case releaseAll
    case holdMouse(MouseButton)
    case releaseMouse
    case wait(ms: Int)
    case inspect(x: Int, y: Int, w: Int, h: Int)
    case copy(x: Int, y: Int, w: Int, h: Int)
    case open(String)
    /// say, done, note, task: brain-side verbs that never touch the OS.
    case utility(verb: String)
    /// point / drawing verbs / clear: overlay only. `x,y` is the anchor if any.
    case show(verb: String, x: Int?, y: Int?)
    case elementPress(n: Int)
    case elementType(n: Int, text: String)
    case elementFocus(n: Int)
    case elementShow(verb: String, n: Int)

    /// Allowed in Guide mode (never posts input).
    public var isGuideSafe: Bool {
        switch self {
        case .utility, .wait, .inspect, .show, .elementShow: return true
        default: return false
        }
    }

    /// Overlay-only commands.
    public var isShow: Bool {
        switch self {
        case .show, .elementShow: return true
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

    /// The acting point in frame pixels (drag: start; inspect: centre).
    public var point: (x: Int, y: Int)? {
        switch self {
        case let .move(x, y), let .click(x, y, _, _), let .double(x, y), let .scroll(x, y, _, _):
            return (x, y)
        case let .drag(x1, y1, _, _): return (x1, y1)
        case let .inspect(x, y, w, h): return (x + w / 2, y + h / 2)
        case let .show(_, x, y): if let x, let y { return (x, y) }; return nil
        default: return nil
        }
    }

    public var element: Int? {
        switch self {
        case let .elementPress(n), let .elementType(n, _), let .elementFocus(n), let .elementShow(_, n): return n
        default: return nil
        }
    }
}

/// Result of parsing one line.
public enum ParsedLine: Equatable, Sendable {
    case command(SystemCommand)
    /// Blank, comment or prose: not a command and not an error.
    case ignored
    case rejected(String)
}

/// Parser for the command lines the executor receives.
public enum CommandLineParser {
    static let verbAliases: [String: String] = [
        "doubleclick": "double", "double_click": "double", "dblclick": "double",
        "rightclick": "click", "right_click": "click",
        "mouse_move": "move", "hover": "move",
        "key": "press", "hotkey": "press", "keypress": "press",
        "sleep": "wait", "finish": "done", "write": "type",
        "rect": "box", "rectangle": "box", "oval": "ellipse", "polyline": "stroke",
        "highlighter": "marker", "badge": "step", "eraser": "erase", "callout": "card",
    ]
    static let drawVerbs: Set<String> = [
        "box", "highlight", "circle", "ellipse", "line", "arrow", "stroke", "step", "label",
        "card", "text", "pen", "marker", "erase", "answer", "clear",
    ]
    static let verbs: Set<String> = Set([
        "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait",
        "inspect", "say", "done", "note", "task", "open", "copy", "point", "focus", "ink",
    ]).union(drawVerbs)

    /// Parses `line` against a frame of `width` x `height` pixels (bounds are
    /// only "non-negative" when the size is unknown).
    public static func parse(_ line: String, width: Int? = nil, height: Int? = nil) -> ParsedLine {
        var s = clean(line)
        if s.isEmpty || s.hasPrefix("#") || s.hasPrefix("//") { return .ignored }

        // Verb: leading letters and underscores.
        let verbEnd = s.firstIndex { !($0.isLetter || $0 == "_") } ?? s.endIndex
        let rawVerb = String(s[..<verbEnd])
        guard !rawVerb.isEmpty else { return .ignored }
        let capitalised = rawVerb.first?.isUppercase ?? false
        var verb = rawVerb.lowercased()
        var forcedRight = false
        if verb == "rightclick" || verb == "right_click" { forcedRight = true }
        verb = verbAliases[verb] ?? verb
        guard verbs.contains(verb) else { return .ignored }
        s = String(s[verbEnd...]).trimmingCharacters(in: .whitespaces)
        if s.hasPrefix(":") { s.removeFirst(); s = s.trimmingCharacters(in: .whitespaces) }

        if verb == "ink" {
            let parts = s.split(separator: " ", maxSplits: 1).map(String.init)
            let shape = parts.first.map { verbAliases[$0.lowercased()] ?? $0.lowercased() } ?? ""
            guard drawVerbs.contains(shape) else { return capitalised ? .ignored : .rejected("ink needs a shape") }
            verb = shape
            s = parts.count > 1 ? parts[1] : ""
        }

        let tokens: [Token]
        switch tokenize(s) {
        case let .success(t): tokens = t
        case let .failure(err): return capitalised ? .ignored : .rejected(err.message)
        }
        let result = build(verb: verb, tokens: tokens, forcedRight: forcedRight, width: width, height: height)
        if case .rejected = result, capitalised { return .ignored }
        return result
    }

    // MARK: cleaning and tokens

    static func clean(_ line: String) -> String {
        var s = line
        for (a, b) in [("\u{201C}", "\""), ("\u{201D}", "\""), ("\u{201E}", "\""), ("\u{2018}", "'"), ("\u{2019}", "'")] {
            s = s.replacingOccurrences(of: a, with: b)
        }
        s = s.trimmingCharacters(in: .whitespacesAndNewlines)
        // One leading decoration: bullets, "1. " / "2) ", or backticks.
        if let r = s.range(of: #"^[-*•>]+\s+"#, options: .regularExpression)
            ?? s.range(of: #"^\d+[.)]\s+"#, options: .regularExpression)
            ?? s.range(of: #"^`+"#, options: .regularExpression) {
            s.removeSubrange(r)
        }
        while s.hasSuffix("`") { s.removeLast() }
        s = s.trimmingCharacters(in: .whitespaces)
        // verb(args) [;] -> verb args
        if let r = s.range(of: #"^([A-Za-z_]+)\((.*)\);?$"#, options: .regularExpression), r == s.startIndex..<s.endIndex,
           let open = s.firstIndex(of: "("), let close = s.lastIndex(of: ")") {
            s = String(s[..<open]) + " " + String(s[s.index(after: open)..<close])
        }
        return s.trimmingCharacters(in: .whitespaces)
    }

    enum Token: Equatable {
        case number(Int)
        case string(String)
        case word(String)
        case element(Int)
    }

    struct TokenError: Error { let message: String }

    static func tokenize(_ s: String) -> Result<[Token], TokenError> {
        var out: [Token] = []
        let chars = Array(s)
        var i = 0
        while i < chars.count {
            let c = chars[i]
            if c == " " || c == "," || c == "\t" { i += 1; continue }
            if c == "\"" || c == "'" {
                var text = ""
                var j = i + 1
                var closed = false
                while j < chars.count {
                    let d = chars[j]
                    if d == "\\", j + 1 < chars.count {
                        let e = chars[j + 1]
                        switch e {
                        case "n": text.append("\n")
                        case "t": text.append("\t")
                        case "\"", "'", "\\": text.append(e)
                        default: text.append("\\"); text.append(e)
                        }
                        j += 2
                        continue
                    }
                    if d == c { closed = true; break }
                    text.append(d)
                    j += 1
                }
                guard closed else { return .failure(TokenError(message: "unterminated quoted string")) }
                out.append(.string(text))
                i = j + 1
                continue
            }
            var j = i
            while j < chars.count, chars[j] != " ", chars[j] != ",", chars[j] != "\t" { j += 1 }
            let word = String(chars[i..<j])
            i = j
            if word.hasPrefix("#"), word.count > 1, word.count <= 7, let n = Int(word.dropFirst()), word.dropFirst().allSatisfy(\.isNumber) {
                out.append(.element(n))
            } else if word.range(of: #"^-?\d+(\.\d+)?$"#, options: .regularExpression) != nil {
                guard let d = Double(word) else { return .failure(TokenError(message: "bad number '\(word)'")) }
                let r = d.rounded(.toNearestOrEven)
                guard r >= Double(Int32.min), r <= Double(Int32.max) else {
                    return .failure(TokenError(message: "number out of range '\(word)'"))
                }
                out.append(.number(Int(r)))
            } else {
                out.append(.word(word))
            }
        }
        return .success(out)
    }

    // MARK: building

    static func build(verb: String, tokens: [Token], forcedRight: Bool, width: Int?, height: Int?) -> ParsedLine {
        func nums(_ n: Int) -> [Int]? {
            guard tokens.count >= n else { return nil }
            var out: [Int] = []
            for t in tokens.prefix(n) { guard case let .number(v) = t else { return nil }; out.append(v) }
            return out
        }
        func inBounds(_ x: Int, _ y: Int) -> String? {
            if x < 0 || y < 0 { return "point \(x),\(y) outside screenshot" }
            if let width, x >= width { return "point \(x),\(y) outside screenshot" }
            if let height, y >= height { return "point \(x),\(y) outside screenshot" }
            return nil
        }
        func onlyString() -> String? {
            guard tokens.count == 1, case let .string(s) = tokens[0] else { return nil }
            return s
        }
        let firstIsElement: Int? = { if case let .element(n)? = tokens.first { return n }; return nil }()
        if let n = firstIsElement, !(1...100_000).contains(n) { return .rejected("element number out of range") }

        switch verb {
        case "move", "double":
            if firstIsElement == nil, case .number? = tokens.first {} else if firstIsElement == nil { return .ignored }
            guard let v = nums(2), tokens.count == 2 else { return .rejected("\(verb) needs X Y") }
            if let e = inBounds(v[0], v[1]) { return .rejected(e) }
            return .command(verb == "move" ? .move(x: v[0], y: v[1]) : .double(x: v[0], y: v[1]))

        case "click":
            if let n = firstIsElement {
                guard tokens.count == 1, !forcedRight else {
                    return .rejected("press #N takes no options; use coordinates for right or multiple clicks")
                }
                return .command(.elementPress(n: n))
            }
            guard case .number? = tokens.first else { return .ignored }
            guard let v = nums(2) else { return .rejected("click needs X Y") }
            if let e = inBounds(v[0], v[1]) { return .rejected(e) }
            var button: MouseButton = forcedRight ? .right : .left
            var count = 1
            for t in tokens.dropFirst(2) {
                guard case let .word(w) = t else { return .rejected("unknown click option") }
                let lw = w.lowercased()
                if let b = MouseButton(rawValue: lw) { button = b }
                else if lw.hasPrefix("x"), let n = Int(lw.dropFirst()), (1...3).contains(n) { count = n }
                else { return .rejected("unknown click option") }
            }
            return .command(.click(x: v[0], y: v[1], button: button, count: count))

        case "drag":
            guard let v = nums(4), tokens.count == 4 else { return .rejected("drag needs X1 Y1 X2 Y2") }
            if let e = inBounds(v[0], v[1]) ?? inBounds(v[2], v[3]) { return .rejected(e) }
            return .command(.drag(x1: v[0], y1: v[1], x2: v[2], y2: v[3]))

        case "scroll":
            guard let v = nums(4), tokens.count == 4 else { return .rejected("scroll needs X Y DX DY") }
            if let e = inBounds(v[0], v[1]) { return .rejected(e) }
            return .command(.scroll(x: v[0], y: v[1], dx: v[2], dy: v[3]))

        case "type":
            if let n = firstIsElement {
                guard tokens.count == 2, case let .string(text) = tokens[1] else { return .rejected("type #N needs quoted text") }
                guard !text.isEmpty, text.count <= 2000 else { return .rejected("type needs 1 to 2000 characters") }
                return .command(.elementType(n: n, text: text))
            }
            guard let text = onlyString() else { return .rejected("type needs quoted text") }
            guard !text.isEmpty, text.count <= 2000 else { return .rejected("type needs 1 to 2000 characters") }
            return .command(.type(text))

        case "press":
            if let n = firstIsElement {
                guard tokens.count == 1 else {
                    return .rejected("press #N takes no options; use coordinates for right or multiple clicks")
                }
                return .command(.elementPress(n: n))
            }
            let rest = tokens.map(tokenText).joined(separator: " ")
            let chordText = rest.contains("+") ? rest : (tokens.first.map(tokenText) ?? "")
            guard let keys = KeyNames.parseChord(chordText) else { return .rejected("unknown key in '\(rest)'") }
            return .command(.press(keys))

        case "hold", "release":
            guard let first = tokens.first.map(tokenText)?.lowercased() else { return .rejected("\(verb) needs a key") }
            if first == "mouse" {
                if verb == "release" { return .command(.releaseMouse) }
                if tokens.count > 1 {
                    guard let b = MouseButton(rawValue: tokenText(tokens[1]).lowercased()) else { return .rejected("unknown mouse button") }
                    return .command(.holdMouse(b))
                }
                return .command(.holdMouse(.left))
            }
            if verb == "release", first == "all" { return .command(.releaseAll) }
            guard let key = KeyNames.canonical(first) else { return .rejected("unknown key in '\(first)'") }
            return .command(verb == "hold" ? .holdKey(key) : .releaseKey(key))

        case "wait":
            guard let v = nums(1), tokens.count == 1 else { return .rejected("wait needs MS") }
            guard (0...10_000).contains(v[0]) else { return .rejected("wait must be 0 to 10000 ms") }
            return .command(.wait(ms: v[0]))

        case "inspect":
            guard let v = nums(4), tokens.count == 4 else { return .rejected("inspect needs X Y W H") }
            guard v[2] > 0, v[3] > 0 else { return .rejected("inspect needs W and H > 0") }
            return .command(.inspect(x: v[0], y: v[1], w: v[2], h: v[3]))

        case "copy":
            guard let v = nums(4), tokens.count == 4 else { return .rejected("copy needs X Y W H") }
            guard v[2] >= 8, v[3] >= 8 else { return .rejected("copy needs W and H of at least 8") }
            if let e = inBounds(v[0], v[1]) { return .rejected(e) }
            return .command(.copy(x: v[0], y: v[1], w: v[2], h: v[3]))

        case "open":
            guard let name = onlyString() else { return .rejected("open needs a quoted name") }
            guard (1...200).contains(name.count), !name.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else {
                return .rejected("open needs 1 to 200 printable characters")
            }
            return .command(.open(name))

        case "say", "done", "note", "task":
            return .command(.utility(verb: verb))

        case "focus":
            guard let n = firstIsElement, tokens.count == 1 else { return .rejected("focus needs #N") }
            return .command(.elementFocus(n: n))

        case "point":
            if let n = firstIsElement { return .command(.elementShow(verb: "point", n: n)) }
            if let v = nums(2) {
                if let e = inBounds(v[0], v[1]) { return .rejected(e) }
                return .command(.show(verb: "point", x: v[0], y: v[1]))
            }
            return .command(.show(verb: "point", x: nil, y: nil))

        default: // drawing verbs
            if let n = firstIsElement { return .command(.elementShow(verb: verb, n: n)) }
            if let v = nums(2) { return .command(.show(verb: verb, x: v[0], y: v[1])) }
            return .command(.show(verb: verb, x: nil, y: nil))
        }
    }

    static func tokenText(_ t: Token) -> String {
        switch t {
        case let .number(n): return String(n)
        case let .string(s): return s
        case let .word(w): return w
        case let .element(n): return "#\(n)"
        }
    }
}
