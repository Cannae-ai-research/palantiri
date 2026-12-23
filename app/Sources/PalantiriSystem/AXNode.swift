import AppKit
import ApplicationServices
import Foundation

/// A fail-soft wrapper around an accessibility element: every read returns
/// nil/empty on error, nothing throws (spec 06 section 14.1).
public struct AXNode {
    public let element: AXUIElement

    public init(_ element: AXUIElement) { self.element = element }

    public static func app(_ pid: pid_t) -> AXNode { AXNode(AXUIElementCreateApplication(pid)) }
    public static var systemWide: AXNode { AXNode(AXUIElementCreateSystemWide()) }

    public static let textRoles: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"]
    public static let pressRoles: Set<String> = [
        "AXButton", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXMenuButton", "AXPopUpButton",
        "AXLink", "AXDisclosureTriangle", "AXMenuBarItem", "AXTab",
    ]
    static let containerRoles: Set<String> = ["AXApplication", "AXWindow", "AXGroup", "AXScrollArea", "AXSplitGroup", "AXLayoutArea"]

    // MARK: reads

    public func raw(_ attr: String) -> (AXError, CFTypeRef?) {
        var v: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(element, attr as CFString, &v)
        return (err, v)
    }

    public func attribute(_ attr: String) -> CFTypeRef? {
        let (err, v) = raw(attr)
        return err == .success ? v : nil
    }

    public func string(_ attr: String) -> String? {
        guard let v = attribute(attr) else { return nil }
        if let s = v as? String { return s }
        if let n = v as? NSNumber { return n.stringValue }
        return nil
    }

    public var role: String { string(kAXRoleAttribute) ?? "" }
    public var subrole: String { string(kAXSubroleAttribute) ?? "" }
    public var title: String { string(kAXTitleAttribute) ?? "" }
    public var identifier: String { string(kAXIdentifierAttribute) ?? "" }
    public var label: String { string(kAXDescriptionAttribute) ?? "" }
    public var placeholder: String { string(kAXPlaceholderValueAttribute) ?? "" }
    public var help: String { string(kAXHelpAttribute) ?? "" }
    /// Never read for secure fields.
    public var value: String? { isSecure ? nil : string(kAXValueAttribute) }
    public var enabled: Bool { (attribute(kAXEnabledAttribute) as? Bool) ?? true }

    public var pid: pid_t? {
        var p: pid_t = 0
        return AXUIElementGetPid(element, &p) == .success ? p : nil
    }

    public var isSecure: Bool { role == "AXSecureTextField" || subrole == "AXSecureTextField" }

    public func elementAttr(_ attr: String) -> AXNode? {
        guard let v = attribute(attr), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
        return AXNode(v as! AXUIElement)
    }

    public var parent: AXNode? { elementAttr(kAXParentAttribute) }
    public var focused: AXNode? { elementAttr(kAXFocusedUIElementAttribute) }

    public var children: [AXNode] {
        guard let v = attribute(kAXChildrenAttribute) as? [AnyObject] else { return [] }
        return v.compactMap { CFGetTypeID($0) == AXUIElementGetTypeID() ? AXNode($0 as! AXUIElement) : nil }
    }

    /// Window list incl. main/focused windows (AXWindows can be empty on another Space).
    public var allWindows: [AXNode] {
        var out: [AXNode] = []
        func add(_ n: AXNode?) {
            guard let n, !out.contains(where: { CFEqual($0.element, n.element) }) else { return }
            out.append(n)
        }
        if let ws = attribute(kAXWindowsAttribute) as? [AnyObject] {
            for w in ws where CFGetTypeID(w) == AXUIElementGetTypeID() { add(AXNode(w as! AXUIElement)) }
        }
        add(elementAttr(kAXMainWindowAttribute))
        add(elementAttr(kAXFocusedWindowAttribute))
        if let f = focused {
            add(f.elementAttr(kAXWindowAttribute))
            if f.role == "AXWindow" { add(f) }
        }
        for c in children where c.role == "AXWindow" { add(c) }
        return out
    }

    /// Frame in Quartz global points (Y down), or nil.
    public var frame: CGRect? {
        guard let pv = attribute(kAXPositionAttribute), let sv = attribute(kAXSizeAttribute),
              CFGetTypeID(pv) == AXValueGetTypeID(), CFGetTypeID(sv) == AXValueGetTypeID() else { return nil }
        var p = CGPoint.zero, s = CGSize.zero
        guard AXValueGetValue(pv as! AXValue, .cgPoint, &p), AXValueGetValue(sv as! AXValue, .cgSize, &s) else { return nil }
        let r = CGRect(origin: p, size: s)
        guard r.origin.x.isFinite, r.origin.y.isFinite, r.width.isFinite, r.height.isFinite else { return nil }
        return r
    }

    public var actions: [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(element, &names) == .success else { return [] }
        return (names as? [String]) ?? []
    }

    public func isSettable(_ attr: String) -> Bool {
        var b: DarwinBoolean = false
        return AXUIElementIsAttributeSettable(element, attr as CFString, &b) == .success && b.boolValue
    }

    // MARK: writes

    @discardableResult
    public func perform(_ action: String) -> Bool {
        AXUIElementPerformAction(element, action as CFString) == .success
    }

    /// Presses it. True also when the app took the press but did not answer in time (a press
    /// that opens a dialog often does that): clicking on top of it could undo it.
    public func press() -> Bool {
        let err = AXUIElementPerformAction(element, kAXPressAction as CFString)
        return err == .success || err == .cannotComplete
    }

    @discardableResult
    public func set(_ attr: String, _ value: CFTypeRef) -> Bool {
        AXUIElementSetAttributeValue(element, attr as CFString, value) == .success
    }

    public func setTimeout(_ seconds: Float) { AXUIElementSetMessagingTimeout(element, seconds) }

    // MARK: hit testing and search

    public func hit(_ p: CGPoint) -> AXNode? {
        var out: AXUIElement?
        guard AXUIElementCopyElementAtPosition(element, Float(p.x), Float(p.y), &out) == .success, let out else { return nil }
        return AXNode(out)
    }

    /// The hit element, or for container hits the smallest descendant containing p.
    public func elementOrDeepest(at p: CGPoint) -> AXNode? {
        var start: [AXNode]
        if let h = hit(p) {
            let r = h.role
            if r != "AXApplication", let f = h.frame, !f.contains(p) {
                start = allWindows
            } else if !Self.containerRoles.contains(r) {
                return h
            } else {
                start = [h]
            }
        } else {
            start = allWindows
        }
        var best: (AXNode, CGFloat)?
        var stack = start
        var visited = 0
        while let n = stack.popLast(), visited < 3000 {
            visited += 1
            guard let f = n.frame, f.contains(p) else { continue }
            let area = f.width * f.height
            if best == nil || area < best!.1 { best = (n, area) }
            stack.append(contentsOf: n.children)
        }
        return best?.0
    }

    /// Short description, never including a secure value.
    public var summary: [String: String] {
        var d: [String: String] = ["role": role]
        if !title.isEmpty { d["title"] = title }
        if !identifier.isEmpty { d["id"] = identifier }
        if !label.isEmpty { d["label"] = label }
        if let v = value, !v.isEmpty { d["value"] = String(v.prefix(200)) }
        return d
    }

    public var isAlive: Bool { raw(kAXRoleAttribute).0 != .invalidUIElement }

    public static var trusted: Bool { AXIsProcessTrusted() }
}

/// Electron apps only build their accessibility tree when asked
/// (spec 06 section 13.3). Turned on once per process, restored on close.
public final class ElectronAccessibility: @unchecked Sendable {
    public static let shared = ElectronAccessibility()
    private let lock = NSLock()
    private var checked: [ProcessIdentity] = []
    private var enabledByUs: [ProcessIdentity] = []

    public func enableIfNeeded(pid: pid_t) {
        guard let id = ProcessIdentity(pid: pid) else { return }
        lock.lock()
        if checked.contains(id) { lock.unlock(); return }
        checked.append(id)
        lock.unlock()
        guard let url = NSRunningApplication(processIdentifier: pid)?.bundleURL else { return }
        // Electron apps and Chromium browsers (Chrome, Brave, Edge, Arc, Vivaldi, Opera...)
        // only expose page contents to accessibility when asked.
        let frameworks = url.appendingPathComponent("Contents/Frameworks")
        let names = (try? FileManager.default.contentsOfDirectory(atPath: frameworks.path)) ?? []
        let chromium = names.contains { $0 == "Electron Framework.framework" || $0.hasSuffix("Framework.framework")
            && ($0.contains("Chrome") || $0.contains("Chromium") || $0.contains("Edge") || $0.contains("Brave")
                || $0.contains("Arc") || $0.contains("Vivaldi") || $0.contains("Opera")) }
        guard chromium else { return }
        let app = AXNode.app(pid)
        if (app.attribute("AXManualAccessibility") as? Bool) == true { return }
        if app.set("AXManualAccessibility", kCFBooleanTrue) {
            lock.lock(); enabledByUs.append(id); lock.unlock()
        }
    }

    /// Turns it back off for every live process we enabled. Call when the session closes.
    public func restore() {
        lock.lock()
        let ids = enabledByUs
        enabledByUs = []
        checked = []
        lock.unlock()
        for id in ids where id.stillAlive { AXNode.app(id.pid).set("AXManualAccessibility", kCFBooleanFalse) }
    }
}
