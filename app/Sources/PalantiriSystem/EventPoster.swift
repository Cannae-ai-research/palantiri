import CoreGraphics
import Foundation

/// Where an event goes: the HID stream (moves the real pointer) or one process.
public enum PostTarget: Equatable, Sendable {
    case system
    case process(pid_t)
}

public enum PostError: Error, CustomStringConvertible {
    case createFailed(String)
    case unavailableKey(String)

    public var description: String {
        switch self {
        case let .createFailed(kind): return "event_failed: could not create \(kind) event"
        case let .unavailableKey(k): return "bad_command: unavailable key in active layout '\(k)'"
        }
    }
}

/// Posts planned events. Dry-run and Guide use `RecordingPoster`, which can
/// never reach the OS.
public protocol EventPosting: AnyObject {
    func post(_ event: OSEvent, to target: PostTarget) throws
}

/// Logs events without posting them.
public final class RecordingPoster: EventPosting {
    public private(set) var log: [(OSEvent, PostTarget)] = []
    public init() {}
    public func post(_ event: OSEvent, to target: PostTarget) throws { log.append((event, target)) }
}

/// Posts real CGEvents, each tagged with `SystemConstants.eventTag`.
public final class CGEventPoster: EventPosting {
    private let source: CGEventSource?
    private var lastPoint: [PostTarget: CGPoint] = [:]
    /// Stroke used at key-down, reused at key-up (the layout may change in between).
    private var downStrokes: [String: KeyStroke] = [:]
    private let layout: KeyboardLayout

    public init(layout: KeyboardLayout = .shared) {
        self.layout = layout
        source = CGEventSource(stateID: .privateState)
        source?.userData = SystemConstants.eventTag
        source?.localEventsSuppressionInterval = 0
    }

    public static var canPost: Bool { CGPreflightPostEventAccess() }

    public func post(_ e: OSEvent, to target: PostTarget) throws {
        switch e.kind {
        case .sleep:
            if e.ms > 0 { usleep(useconds_t(e.ms) * 1000) }
            return
        case .mouseMove, .mouseDown, .mouseUp, .mouseDrag:
            try postMouse(e, to: target)
        case .keyDown, .keyUp:
            try postKey(e, to: target)
        case .unicode:
            try postUnicode(e, to: target)
        case .scroll:
            try postScroll(e, to: target)
        }
    }

    private func point(_ e: OSEvent, _ target: PostTarget) -> CGPoint {
        if let x = e.x, let y = e.y { return CGPoint(x: x, y: y) }
        if let p = lastPoint[target] { return p }
        return CGEvent(source: nil)?.location ?? .zero
    }

    private func mouseType(_ e: OSEvent) -> CGEventType {
        switch (e.kind, e.button) {
        case (.mouseDown, .left): return .leftMouseDown
        case (.mouseDown, .right): return .rightMouseDown
        case (.mouseDown, .middle): return .otherMouseDown
        case (.mouseUp, .left): return .leftMouseUp
        case (.mouseUp, .right): return .rightMouseUp
        case (.mouseUp, .middle): return .otherMouseUp
        case (.mouseDrag, .left): return .leftMouseDragged
        case (.mouseDrag, .right): return .rightMouseDragged
        case (.mouseDrag, .middle): return .otherMouseDragged
        default: return .mouseMoved
        }
    }

    private func postMouse(_ e: OSEvent, to target: PostTarget) throws {
        let p = point(e, target)
        let cgButton: CGMouseButton = e.button == .left ? .left : (e.button == .right ? .right : .center)
        guard let ev = CGEvent(mouseEventSource: source, mouseType: mouseType(e), mouseCursorPosition: p, mouseButton: cgButton) else {
            throw PostError.createFailed(e.kind.rawValue)
        }
        if e.kind == .mouseDown || e.kind == .mouseUp {
            ev.setIntegerValueField(.mouseEventClickState, value: Int64(e.clickState))
        }
        if case let .process(pid) = target, let win = WindowList.windowNumber(of: pid, at: p) {
            // Process-targeted events skip the window server hit test; AppKit
            // needs the window number to route them.
            if let under = CGEventField(rawValue: 91) { ev.setIntegerValueField(under, value: Int64(win)) }
            if let handler = CGEventField(rawValue: 92) { ev.setIntegerValueField(handler, value: Int64(win)) }
        }
        finish(ev, flags: e.flags, target: target)
        lastPoint[target] = p
    }

    private func postKey(_ e: OSEvent, to target: PostTarget) throws {
        guard let name = e.key else { throw PostError.createFailed("key") }
        let stroke: KeyStroke
        if e.kind == .keyUp, let s = downStrokes[name] {
            stroke = s
        } else {
            guard let s = layout.resolveStroke(name) else { throw PostError.unavailableKey(name) }
            stroke = s
        }
        guard let ev = CGEvent(keyboardEventSource: source, virtualKey: stroke.code, keyDown: e.kind == .keyDown) else {
            throw PostError.createFailed(e.kind.rawValue)
        }
        finish(ev, flags: e.flags | stroke.flags, target: target)
        if e.kind == .keyDown { downStrokes[name] = stroke } else { downStrokes[name] = nil }
    }

    private func postUnicode(_ e: OSEvent, to target: PostTarget) throws {
        let units = Array((e.text ?? "").utf16.prefix(20))
        for down in [true, false] {
            guard let ev = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: down) else {
                throw PostError.createFailed("unicode")
            }
            ev.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
            finish(ev, flags: e.flags, target: target)
        }
        usleep(4000)
    }

    private func postScroll(_ e: OSEvent, to target: PostTarget) throws {
        guard let ev = CGEvent(scrollWheelEvent2Source: source, units: .line, wheelCount: 2,
                               wheel1: Int32(e.dy), wheel2: Int32(e.dx), wheel3: 0) else {
            throw PostError.createFailed("scroll")
        }
        ev.location = point(e, target)
        finish(ev, flags: e.flags, target: target)
    }

    private func finish(_ ev: CGEvent, flags: UInt64, target: PostTarget) {
        ev.setIntegerValueField(.eventSourceUserData, value: SystemConstants.eventTag)
        ev.flags = CGEventFlags(rawValue: flags)
        switch target {
        case .system: ev.post(tap: .cghidEventTap)
        case let .process(pid): ev.postToPid(pid)
        }
    }
}

extension PostTarget: Hashable {}
