import CoreGraphics
import Foundation

/// One planned OS event (spec 06 section 6). Pure value: planning never
/// touches the OS, so dry-run can show exactly what would be posted.
public struct OSEvent: Equatable, Sendable {
    public enum Kind: String, Sendable {
        case mouseMove = "mouse_move", mouseDown = "mouse_down", mouseUp = "mouse_up", mouseDrag = "mouse_drag"
        case keyDown = "key_down", keyUp = "key_up", scroll, unicode, sleep
    }

    public var kind: Kind
    public var x: Double?
    public var y: Double?
    public var button: MouseButton = .left
    public var clickState: Int = 1
    public var key: String?
    public var flags: UInt64 = 0
    public var text: String?
    public var dx: Int = 0
    public var dy: Int = 0
    public var ms: Int = 0

    public init(_ kind: Kind, x: Double? = nil, y: Double? = nil) {
        self.kind = kind; self.x = x; self.y = y
    }

    var hasPoint: Bool { x != nil && y != nil }

    /// Stable human-readable form, used in `observed.planned`.
    public var describe: String {
        func pt() -> String {
            guard let x, let y else { return "" }
            return "(\(Self.fmt(x)),\(Self.fmt(y)))"
        }
        switch kind {
        case .mouseMove: return "mouse_move\(pt())"
        case .mouseDown, .mouseUp, .mouseDrag:
            return "\(kind.rawValue)\(pt()) \(button.rawValue)" + (clickState > 1 ? " n=\(clickState)" : "")
        case .keyDown, .keyUp:
            let k = key ?? "?"
            let code = KeyNames.code(k).map { String(format: "0x%02x", $0) } ?? "?"
            return "\(kind.rawValue)(\(k)=\(code)) flags=" + String(format: "0x%x", flags)
        case .scroll: return "scroll(\(x.map(Self.fmt) ?? "-"),\(y.map(Self.fmt) ?? "-") dx=\(dx) dy=\(dy))"
        case .unicode:
            let t = text ?? ""
            let shown = t.count > 40 ? String(t.prefix(40)) + "..." : t
            return "unicode(\"\(shown)\")"
        case .sleep: return "sleep(\(ms)ms)"
        }
    }

    static func fmt(_ v: Double) -> String {
        let r = (v * 10).rounded() / 10
        return r == r.rounded() ? String(Int(r)) : String(r)
    }
}

/// Keys and the mouse button Palantiri currently holds down.
public struct HeldState: Equatable, Sendable {
    public var keys: [String] = []
    public var mouse: MouseButton?

    public init() {}

    /// Wire names: keys in press order, then `mouse_<button>`.
    public var names: [String] { keys + (mouse.map { ["mouse_\($0.rawValue)"] } ?? []) }
    public var flags: UInt64 { keys.reduce(0) { $0 | (KeyNames.modifierFlags[$1] ?? 0) } }
    public var isEmpty: Bool { keys.isEmpty && mouse == nil }
}

public enum PlanError: Error, Equatable {
    case noMapping
}

/// Turns a command into OS events (spec 06 section 6). Pure.
public enum EventPlanner {
    /// Frame pixel -> global point.
    public typealias Mapper = (Int, Int) -> (x: Double, y: Double)?

    public static func plan(_ cmd: SystemCommand, held: inout HeldState, map: Mapper?) throws -> [OSEvent] {
        func at(_ x: Int, _ y: Int) throws -> (Double, Double) {
            guard let map, let p = map(x, y) else { throw PlanError.noMapping }
            return (p.x, p.y)
        }
        func mouse(_ k: OSEvent.Kind, _ p: (Double, Double), _ b: MouseButton = .left, _ n: Int = 1) -> OSEvent {
            var e = OSEvent(k, x: p.0, y: p.1); e.button = b; e.clickState = n; return e
        }
        let f = held.flags

        switch cmd {
        case let .move(x, y):
            let p = try at(x, y)
            if let b = held.mouse { return [mouse(.mouseDrag, p, b)] }
            return [mouse(.mouseMove, p)]

        case let .click(x, y, button, count):
            let p = try at(x, y)
            var out = [mouse(.mouseMove, p)]
            for n in 1...max(1, count) {
                var d = mouse(.mouseDown, p, button, n); d.flags = f
                var u = mouse(.mouseUp, p, button, n); u.flags = f
                out += [d, u]
            }
            return out

        case let .double(x, y):
            return try plan(.click(x: x, y: y, button: .left, count: 2), held: &held, map: map)

        case let .drag(x1, y1, x2, y2):
            let a = try at(x1, y1), b = try at(x2, y2)
            var out = [mouse(.mouseMove, a), mouse(.mouseDown, a), sleep(50)]
            for i in 1...8 {
                let t = Double(i) / 8
                out.append(mouse(.mouseDrag, (a.0 + (b.0 - a.0) * t, a.1 + (b.1 - a.1) * t)))
                out.append(sleep(12))
            }
            out.append(mouse(.mouseUp, b))
            return out

        case let .scroll(x, y, dx, dy):
            let p = try at(x, y)
            var e = OSEvent(.scroll, x: p.0, y: p.1)
            e.dx = lines(dx); e.dy = lines(dy)
            return [mouse(.mouseMove, p), e]

        case let .type(text):
            return chunks(text).map { var e = OSEvent(.unicode); e.text = $0; e.flags = f; return e }

        case let .press(keys):
            let mods = keys.filter(KeyNames.isModifier)
            let mains = keys.filter { !KeyNames.isModifier($0) }
            var out: [OSEvent] = []
            var flags = f
            for m in mods {
                flags |= KeyNames.modifierFlags[m] ?? 0
                out.append(key(.keyDown, m, flags))
            }
            for k in mains {
                out.append(key(.keyDown, k, flags))
                out.append(key(.keyUp, k, flags))
            }
            for m in mods.reversed() {
                flags &= ~(KeyNames.modifierFlags[m] ?? 0)
                out.append(key(.keyUp, m, flags | f))
            }
            return out

        case let .holdMouse(b):
            if held.mouse != nil { return [] }
            held.mouse = b
            var e = OSEvent(.mouseDown); e.button = b; e.flags = f
            return [e]

        case .releaseMouse:
            guard let b = held.mouse else { return [] }
            held.mouse = nil
            var e = OSEvent(.mouseUp); e.button = b; e.flags = f
            return [e]

        case let .holdKey(k):
            if held.keys.contains(k) { return [] }
            held.keys.append(k)
            return [key(.keyDown, k, held.flags)]

        case let .releaseKey(k):
            guard let i = held.keys.firstIndex(of: k) else { return [] }
            held.keys.remove(at: i)
            return [key(.keyUp, k, held.flags)]

        case .releaseAll:
            let out = releaseAll(held, at: nil)
            held = HeldState()
            return out

        case let .wait(ms):
            return [sleep(ms)]

        default:
            return []
        }
    }

    /// Events that let go of everything held. The mouse goes first: with
    /// `at` (where the button went down) it returns there before releasing.
    public static func releaseAll(_ held: HeldState, at: (x: Double, y: Double)?) -> [OSEvent] {
        var out: [OSEvent] = []
        var flags = held.flags
        if let b = held.mouse {
            if let at {
                var d = OSEvent(.mouseDrag, x: at.x, y: at.y); d.button = b; d.flags = flags
                var u = OSEvent(.mouseUp, x: at.x, y: at.y); u.button = b; u.flags = flags
                out += [d, u]
            } else {
                var u = OSEvent(.mouseUp); u.button = b; u.flags = flags
                out.append(u)
            }
        }
        for k in held.keys.reversed() {
            flags &= ~(KeyNames.modifierFlags[k] ?? 0)
            out.append(key(.keyUp, k, flags))
        }
        return out
    }

    /// Pixel amount -> wheel lines (40 px per line; positive DY scrolls down,
    /// which is a negative wheel delta).
    public static func lines(_ d: Int) -> Int {
        let n = -Int((Double(d) / 40).rounded(.toNearestOrEven))
        if n == 0 && d != 0 { return d > 0 ? -1 : 1 }
        return n
    }

    /// Splits text into chunks of at most 20 UTF-16 units without splitting a character.
    public static func chunks(_ text: String, limit: Int = 20) -> [String] {
        var out: [String] = []
        var cur = ""
        var units = 0
        for ch in text {
            let n = ch.utf16.count
            if units + n > limit, !cur.isEmpty { out.append(cur); cur = ""; units = 0 }
            cur.append(ch); units += n
        }
        if !cur.isEmpty { out.append(cur) }
        return out
    }

    static func key(_ k: OSEvent.Kind, _ name: String, _ flags: UInt64) -> OSEvent {
        var e = OSEvent(k); e.key = name; e.flags = flags; return e
    }

    static func sleep(_ ms: Int) -> OSEvent { var e = OSEvent(.sleep); e.ms = ms; return e }
}
