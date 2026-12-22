import CoreGraphics
import Foundation
import PalantiriCore

/// How much pointer motion counts as the user taking over (Settings > Safety).
public enum PointerTolerance: String, CaseIterable, Sendable {
    case sensitive, standard, assistive

    var threshold: Int { self == .sensitive ? 2 : 3 }
    var window: Double { self == .assistive ? 0.5 : 0.25 }
    var minTravel: Double { self == .assistive ? 48 : 0 }
}

/// One user input event, as the arbiter sees it.
public struct ObservedInput: Sendable {
    public enum Kind: Sendable { case keyDown, keyUp, flagsChanged, mouseDown, mouseUp, mouseMove, mouseDrag, scroll }
    public var kind: Kind
    public var keyCode: Int?
    public var userData: Int64
    public var time: Double
    public var x: Double?
    public var y: Double?
    public var flags: UInt64?

    public var isOurs: Bool { userData == SystemConstants.eventTag }
}

/// Decides what a user event means (spec 06 sections 7.2 and 7.4). Pure logic.
public struct InputArbiter: Sendable {
    public enum Decision: Equatable, Sendable { case ignore, interrupt, killAll }

    public var tolerance: PointerTolerance = .standard { didSet { moves = [] } }
    public private(set) var lastUserInput: Double?
    private var lastFlags: UInt64 = 0
    private var lastEsc: Double?
    private var moves: [(t: Double, x: Double?, y: Double?)] = []

    public init() {}

    public mutating func resetKillSwitch() { lastEsc = nil }

    public mutating func decide(_ e: ObservedInput, busy: Bool) -> Decision {
        if e.isOurs { return .ignore }
        if e.kind == .flagsChanged, let f = e.flags {
            // Keyboard remappers emit identical untagged flag events on app switches.
            if f == lastFlags { return .ignore }
            lastFlags = f
        }
        if e.kind == .keyDown, e.keyCode == 53 {
            lastUserInput = e.time
            if let last = lastEsc, e.time - last >= 0, e.time - last <= 1.0 {
                lastEsc = nil
                return .killAll
            }
            lastEsc = e.time
            return busy ? .interrupt : .ignore
        }
        lastUserInput = e.time
        guard busy else { return .ignore }
        switch e.kind {
        case .keyDown, .mouseDown, .scroll, .mouseDrag, .flagsChanged:
            return .interrupt
        case .mouseMove:
            moves = moves.filter { e.time - $0.t <= tolerance.window }
            moves.append((e.time, e.x, e.y))
            if moves.count < tolerance.threshold { return .ignore }
            if tolerance.minTravel > 0, let a = moves.first, let b = moves.last,
               let ax = a.x, let ay = a.y, let bx = b.x, let by = b.y {
                return hypot(bx - ax, by - ay) >= tolerance.minTravel ? .interrupt : .ignore
            }
            return .interrupt
        case .keyUp, .mouseUp:
            return .ignore
        }
    }

    public func idleFor(_ now: Double) -> Double { lastUserInput.map { now - $0 } ?? .infinity }
}

/// Listen-only event tap: detects the user taking over and Esc pressed twice
/// (spec 06 section 18). Ignores every event carrying Palantiri's tag.
/// Implements `InputWatcher`.
///
/// `acting` means "Palantiri is busy (planning or acting)": takeover is only
/// reported while it is set. Esc twice is reported always. Callbacks arrive on
/// the main thread.
public final class InputMonitor: InputWatcher, @unchecked Sendable {
    public var onTakeover: (() -> Void)?
    public var onEscapeTwice: (() -> Void)?
    /// Every single user Esc key-down (stop speech, clear ink), before the arbiter.
    public var onEscape: (() -> Void)?
    public var acting: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _acting }
        set { lock.lock(); _acting = newValue; lock.unlock() }
    }
    public var tolerance: PointerTolerance {
        get { lock.lock(); defer { lock.unlock() }; return arbiter.tolerance }
        set { lock.lock(); arbiter.tolerance = newValue; lock.unlock() }
    }
    /// Set when the tap could not be created.
    public private(set) var lastError: String?

    private let clock: SessionClock
    private let lock = NSLock()
    private var _acting = false
    private var arbiter = InputArbiter()
    private var tap: CFMachPort?
    private var source: CFRunLoopSource?

    public init(clock: SessionClock = SessionClock()) {
        self.clock = clock
    }

    deinit { stop() }

    public func resetKillSwitch() {
        lock.lock(); arbiter.resetKillSwitch(); lock.unlock()
    }

    public func idleFor() -> Double {
        lock.lock(); defer { lock.unlock() }
        return arbiter.idleFor(clock.now())
    }

    public func start() {
        if Thread.isMainThread { install() } else { DispatchQueue.main.sync { _ = self.install() } }
    }

    @discardableResult
    private func install() -> Bool {
        guard tap == nil else { return true }
        let types: [CGEventType] = [.keyDown, .keyUp, .flagsChanged, .leftMouseDown, .rightMouseDown, .otherMouseDown,
                                    .leftMouseUp, .mouseMoved, .leftMouseDragged, .rightMouseDragged, .scrollWheel]
        let mask = types.reduce(CGEventMask(0)) { $0 | (CGEventMask(1) << CGEventMask($1.rawValue)) }
        let refcon = Unmanaged.passUnretained(self).toOpaque()
        guard let port = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
                                           eventsOfInterest: mask, callback: inputTapCallback, userInfo: refcon) else {
            lastError = "cannot create the input tap (grant Accessibility or Input Monitoring)"
            return false
        }
        tap = port
        let src = CFMachPortCreateRunLoopSource(nil, port, 0)
        source = src
        CFRunLoopAddSource(CFRunLoopGetMain(), src, .commonModes)
        CGEvent.tapEnable(tap: port, enable: true)
        lastError = nil
        return true
    }

    public func stop() {
        let work = { [self] in
            if let tap { CGEvent.tapEnable(tap: tap, enable: false) }
            if let source { CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes) }
            tap = nil
            source = nil
        }
        if Thread.isMainThread { work() } else { DispatchQueue.main.sync(execute: work) }
    }

    fileprivate func handle(type: CGEventType, event: CGEvent) {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let tap { CGEvent.tapEnable(tap: tap, enable: true) }
            return
        }
        let kind: ObservedInput.Kind
        switch type {
        case .keyDown: kind = .keyDown
        case .keyUp: kind = .keyUp
        case .flagsChanged: kind = .flagsChanged
        case .leftMouseDown, .rightMouseDown, .otherMouseDown: kind = .mouseDown
        case .leftMouseUp, .rightMouseUp, .otherMouseUp: kind = .mouseUp
        case .mouseMoved: kind = .mouseMove
        case .leftMouseDragged, .rightMouseDragged, .otherMouseDragged: kind = .mouseDrag
        case .scrollWheel: kind = .scroll
        default: return
        }
        let isKey = kind == .keyDown || kind == .keyUp || kind == .flagsChanged
        let isMouse = !isKey
        var e = ObservedInput(kind: kind, keyCode: isKey ? Int(event.getIntegerValueField(.keyboardEventKeycode)) : nil,
                              userData: event.getIntegerValueField(.eventSourceUserData), time: clock.now())
        if isMouse { e.x = Double(event.location.x); e.y = Double(event.location.y) }
        if kind == .flagsChanged {
            let deviceIndependent: UInt64 = 0x10000 | 0x20000 | 0x40000 | 0x80000 | 0x100000 | 0x800000
            e.flags = event.flags.rawValue & deviceIndependent
        }
        if !e.isOurs, kind == .keyDown, e.keyCode == 53 { onEscape?() }
        lock.lock()
        let decision = arbiter.decide(e, busy: _acting)
        lock.unlock()
        switch decision {
        case .ignore: break
        case .interrupt: onTakeover?()
        case .killAll: onEscapeTwice?()
        }
    }
}

private func inputTapCallback(proxy: CGEventTapProxy, type: CGEventType, event: CGEvent,
                              refcon: UnsafeMutableRawPointer?) -> Unmanaged<CGEvent>? {
    if let refcon {
        Unmanaged<InputMonitor>.fromOpaque(refcon).takeUnretainedValue().handle(type: type, event: event)
    }
    return Unmanaged.passUnretained(event)
}
