import AppKit
import ApplicationServices
import Foundation

/// Finds password fields so capture can black them out before encoding
/// (spec 06 section 13). Bounds only, never values. Fails closed: whenever
/// it cannot tell, the verdict is `hold` and no frame is sent.
public final class SecureFieldMask: @unchecked Sendable {
    public enum Scope: Equatable {
        case screen(front: pid_t?)
        case app(pid_t)
    }

    public enum HoldReason: String, Equatable {
        case focusedUnknown = "frame held: the focused element may be a password field and could not be checked"
        case noBounds = "frame held: focused password field has no bounds"
        case noAccess = "frame held: Accessibility is off, so password fields cannot be hidden"
    }

    public enum Verdict: Equatable {
        /// Rects to black out, in global points (may be empty).
        case mask([CGRect])
        case hold(HoldReason)
    }

    public enum Probe: Equatable {
        case none
        case secure(CGRect)
        case noBounds
        case unknown
        case noAccess
    }

    private let probeQueue = DispatchQueue(label: "palantiri.secure.probe")
    private let scanQueue = DispatchQueue(label: "palantiri.secure.scan", qos: .utility)
    private let lock = NSLock()
    private var probing = false
    private var trustedCache: (value: Bool, at: TimeInterval)?
    private var scan: (pid: pid_t, rects: [CGRect], at: TimeInterval)?
    private var scanning = false
    private var cappedLogged: Set<pid_t> = []
    /// Called with log lines (no values, no field contents).
    public var log: ((String) -> Void)?

    public init() {}

    /// The verdict for one frame.
    public func verdict(_ scope: Scope) -> Verdict {
        guard trusted() else { return .hold(.noAccess) }
        var rects: [CGRect] = []
        switch focusedProbe(scope) {
        case .none: break
        case let .secure(r): rects.append(r)
        case .noBounds: return .hold(.noBounds)
        case .unknown: return .hold(.focusedUnknown)
        case .noAccess: return .hold(.noAccess)
        }
        let pid: pid_t? = {
            switch scope {
            case let .app(p): return p
            case let .screen(front): return front
            }
        }()
        if let pid { rects += scannedRects(pid) }
        return .mask(rects)
    }

    private func trusted() -> Bool {
        let now = ProcessInfo.processInfo.systemUptime
        lock.lock(); defer { lock.unlock() }
        if let c = trustedCache, now - c.at < 1 { return c.value }
        let v = AXIsProcessTrusted()
        trustedCache = (v, now)
        return v
    }

    /// Classifies the focused element. Runs on a serial queue with at most
    /// 0.1 s wait; a hung previous probe answers `unknown` at once.
    public func focusedProbe(_ scope: Scope) -> Probe {
        guard trusted() else { return .noAccess }
        lock.lock()
        if probing { lock.unlock(); return .unknown }
        probing = true
        lock.unlock()
        let sem = DispatchSemaphore(value: 0)
        var result: Probe = .unknown
        let box = NSLock()
        probeQueue.async {
            let r = Self.probe(scope)
            box.lock(); result = r; box.unlock()
            self.lock.lock(); self.probing = false; self.lock.unlock()
            sem.signal()
        }
        guard sem.wait(timeout: .now() + 0.1) == .success else { return .unknown }
        box.lock(); defer { box.unlock() }
        return result
    }

    static func probe(_ scope: Scope) -> Probe {
        var focusedRef: CFTypeRef?
        let err: AXError
        switch scope {
        case let .screen(front):
            if let front { ElectronAccessibility.shared.enableIfNeeded(pid: front) }
            // No messaging timeout on the system-wide element.
            err = AXUIElementCopyAttributeValue(AXUIElementCreateSystemWide(), kAXFocusedUIElementAttribute as CFString, &focusedRef)
        case let .app(pid):
            let app = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(app, 0.08)
            err = AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &focusedRef)
        }
        switch err {
        case .success: break
        case .noValue, .attributeUnsupported: return .none
        case .apiDisabled: return .noAccess
        default: return .unknown
        }
        guard let ref = focusedRef, CFGetTypeID(ref) == AXUIElementGetTypeID() else { return .none }
        let node = AXNode(ref as! AXUIElement)
        func str(_ attr: String) -> String?? {   // nil = failed, .some(nil) = absent
            let (e, v) = node.raw(attr)
            switch e {
            case .success: return .some(v as? String)
            case .noValue, .attributeUnsupported: return .some("")
            default: return nil
            }
        }
        guard let role = str(kAXRoleAttribute), let subrole = str(kAXSubroleAttribute),
              let r = role, let s = subrole else {
            return node.raw(kAXRoleAttribute).0 == .apiDisabled ? .noAccess : .unknown
        }
        guard r == "AXSecureTextField" || s == "AXSecureTextField" else { return .none }
        guard let f = node.frame, f.width > 0, f.height > 0 else { return .noBounds }
        return .secure(f)
    }

    /// Last background scan for this pid; starts a new one when stale.
    private func scannedRects(_ pid: pid_t) -> [CGRect] {
        let now = ProcessInfo.processInfo.systemUptime
        lock.lock()
        let current = scan
        let start = !scanning && (current?.pid != pid || now - (current?.at ?? 0) >= 0.5)
        if start { scanning = true }
        lock.unlock()
        if start {
            scanQueue.async {
                let (rects, capped) = Self.scanFields(pid)
                self.lock.lock()
                self.scan = (pid, rects, ProcessInfo.processInfo.systemUptime)
                self.scanning = false
                let logIt = capped && !self.cappedLogged.contains(pid)
                if logIt { self.cappedLogged.insert(pid) }
                self.lock.unlock()
                if logIt { self.log?("password scan of pid \(pid) stopped at its limit; fields past it are not masked") }
            }
        }
        return current?.pid == pid ? current!.rects : []
    }

    /// Walks the app's windows for secure fields: web areas first, never below
    /// a secure field, at most 1500 nodes or 0.3 s.
    static func scanFields(_ pid: pid_t) -> ([CGRect], Bool) {
        let app = AXNode.app(pid)
        app.setTimeout(0.08)
        let deadline = ProcessInfo.processInfo.systemUptime + 0.3
        var stack = app.allWindows
        var out: [CGRect] = []
        var visited = 0
        while let n = stack.popLast() {
            if visited >= 1500 || ProcessInfo.processInfo.systemUptime > deadline { return (out, true) }
            visited += 1
            n.setTimeout(0.08)
            if n.isSecure {
                if let f = n.frame, f.width > 0, f.height > 0 { out.append(f) }
                continue
            }
            let kids = n.children
            // Web areas go last on the stack so they are popped first.
            stack.append(contentsOf: kids.filter { $0.role != "AXWebArea" })
            stack.append(contentsOf: kids.filter { $0.role == "AXWebArea" })
        }
        return (out, false)
    }
}
