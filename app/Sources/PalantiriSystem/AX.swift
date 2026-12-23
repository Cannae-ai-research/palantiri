import AppKit
import ApplicationServices
import Foundation
import PalantiriCore

/// What an element looked like when its table was built; re-checked before acting.
public struct ElementSnapshot {
    public var node: AXNode
    public var role: String
    /// title, description, placeholder and identifier joined with U+001F
    /// (value excluded, so typing does not make a field stale).
    public var name: String
    public var frame: CGRect
    public var enabled: Bool
    public var pid: pid_t

    init?(_ node: AXNode) {
        let role = node.role
        guard !role.isEmpty, let frame = node.frame, let pid = node.pid else { return nil }
        self.node = node
        self.role = role
        name = [node.title, node.label, node.placeholder, node.identifier].joined(separator: "\u{1F}")
        self.frame = frame
        enabled = node.enabled
        self.pid = pid
    }

    /// Why the live element no longer matches, or nil when it still does.
    public func staleReason(now: ElementSnapshot?) -> String? {
        guard let now else { return "element gone" }
        if now.pid != pid { return "element in another process" }
        if now.role != role { return "role changed" }
        if now.name != name { return "label changed" }
        let a = frame, b = now.frame
        if abs(a.minX - b.minX) > 1 || abs(a.minY - b.minY) > 1 || abs(a.width - b.width) > 1 || abs(a.height - b.height) > 1 {
            return "frame changed"
        }
        return nil
    }

    /// Same app, kind and name, wherever it is on screen (a page that scrolled or shifted).
    public func sameElement(as other: ElementSnapshot) -> Bool {
        pid == other.pid && role == other.role && name == other.name && frame.width > 1 && frame.height > 1
    }

    public var center: CGPoint { CGPoint(x: frame.midX, y: frame.midY) }
}

/// Reads numbered element tables and focus reports through Accessibility
/// (spec 06 section 14). Implements `ElementReader`.
///
/// Table ids ("e1", "e2", ...) are assigned here and the last tables are
/// kept so the executor can resolve `#N` back to live elements. When a table
/// is identical to the previous one for the same frame size, the payload
/// carries the previous id with `unchanged: true` and no elements.
public final class AXElementReader: ElementReader, @unchecked Sendable {
    public static let rowLimit = 150
    static let maxNodes = 4000
    /// Lists kept so `#N` still means what the model was shown while it was thinking.
    public static let tablesKept = 64

    private let queue = DispatchQueue(label: "palantiri.ax")
    private let lock = NSLock()
    private var tables: [(id: String, rows: [ElementSnapshot])] = []
    private var counter = 0
    private var lastRows: [AXElementRow] = []
    private var lastFrameSize: [Int] = []
    public let secure: SecureFieldMask

    public init(secure: SecureFieldMask = SecureFieldMask()) {
        self.secure = secure
    }

    // MARK: ElementReader

    public func table(for frame: CapturedFrame, targetPID: pid_t?) async -> ElementTablePayload? {
        await withCheckedContinuation { cont in
            queue.async { cont.resume(returning: self.buildTable(frame: frame, targetPID: targetPID)) }
        }
    }

    public func focus(targetPID: pid_t?) -> AXFocusReport? {
        guard AXNode.trusted, let pid = targetPID ?? AppLookup.frontmostPID() else { return nil }
        let app = AXNode.app(pid)
        app.setTimeout(0.2)
        guard let f = app.focused else { return nil }
        let title = [f.title, f.label, f.placeholder].first { !$0.isEmpty } ?? ""
        let window = f.elementAttr(kAXWindowAttribute)?.title
        return AXFocusReport(role: f.role, title: String(title.prefix(120)),
                             context: window.flatMap { $0.isEmpty ? nil : String($0.prefix(120)) })
    }

    public func check(typed: [String], targetPID: pid_t?) async -> TypedCheck? {
        await withCheckedContinuation { cont in
            queue.async {
                guard AXNode.trusted, let pid = targetPID ?? AppLookup.frontmostPID() else { return cont.resume(returning: nil) }
                let app = AXNode.app(pid)
                app.setTimeout(0.5)
                guard let f = app.focused, f.pid == pid, !f.isSecure, AXNode.textRoles.contains(f.role),
                      let value = f.string(kAXValueAttribute) else { return cont.resume(returning: nil) }
                cont.resume(returning: TypedCheck(typed: typed, value: value))
            }
        }
    }

    public func secureFieldFocused(targetPID: pid_t?) -> Bool {
        let scope: SecureFieldMask.Scope = targetPID.map { .app($0) } ?? .screen(front: AppLookup.frontmostPID())
        switch secure.focusedProbe(scope) {
        case .none: return false
        default: return true
        }
    }

    /// Live element for `#n` of a table built here.
    public func resolve(table: String, n: Int) -> ElementSnapshot? {
        lock.lock(); defer { lock.unlock() }
        guard let t = tables.first(where: { $0.id == table }), n >= 1, n <= t.rows.count else { return nil }
        return t.rows[n - 1]
    }

    // MARK: building

    struct Candidate {
        var snap: ElementSnapshot
        var row: AXElementRow
        var inLayer: Bool
        var actionable: Bool
        var order: Int
    }

    func buildTable(frame: CapturedFrame, targetPID: pid_t?) -> ElementTablePayload? {
        guard AXNode.trusted else { return nil }
        guard let pid = targetPID ?? AppLookup.frontmostPID() else { return nil }
        ElectronAccessibility.shared.enableIfNeeded(pid: pid)
        // Chrome and other Chromium browsers list a page's links and buttons only once
        // something has asked the app itself for its role.
        _ = AXNode.app(pid).role
        let (cands, capped) = walk(app: AXNode.app(pid), frame: frame, limit: Self.rowLimit * 3)
        let sorted = cands.sorted { a, b in
            func group(_ c: Candidate) -> Int { (c.inLayer ? 0 : 3) + (c.actionable ? (c.snap.enabled ? 0 : 1) : 2) }
            let ga = group(a), gb = group(b)
            if ga != gb { return ga < gb }
            if a.row.y / 8 != b.row.y / 8 { return a.row.y / 8 < b.row.y / 8 }
            if a.row.x != b.row.x { return a.row.x < b.row.x }
            return a.order < b.order
        }
        let kept = Array(sorted.prefix(Self.rowLimit))
        var rows: [AXElementRow] = []
        for (i, c) in kept.enumerated() {
            var r = c.row
            r.n = i + 1
            r.enabled = c.snap.enabled ? nil : false
            rows.append(r)
        }
        let truncated = capped || sorted.count > Self.rowLimit
        let size = [frame.width, frame.height]

        lock.lock(); defer { lock.unlock() }
        if rows == lastRows, size == lastFrameSize, let last = tables.last {
            tables[tables.count - 1] = (last.id, kept.map(\.snap))
            return ElementTablePayload(table: last.id, frameSeq: Int(frame.seq), frame: size, unchanged: true)
        }
        counter += 1
        let id = "e\(counter)"
        tables.append((id, kept.map(\.snap)))
        if tables.count > Self.tablesKept { tables.removeFirst(tables.count - Self.tablesKept) }
        lastRows = rows
        lastFrameSize = size
        return ElementTablePayload(table: id, frameSeq: Int(frame.seq), frame: size, elements: rows,
                                   truncated: truncated ? true : nil)
    }

    static func layer(of n: AXNode) -> String? {
        switch n.role {
        case "AXMenu": return "menu"
        case "AXPopover": return "popover"
        case "AXSheet": return "sheet"
        case "AXDialog": return "dialog"
        default: break
        }
        if ["AXDialog", "AXSystemDialog", "AXApplicationDialog", "AXApplicationAlertDialog"].contains(n.subrole) { return "dialog" }
        return nil
    }

    static func isDialog(_ n: AXNode) -> Bool {
        let r = n.role
        return r == "AXSheet" || r == "AXDialog"
            || ["AXDialog", "AXSystemDialog", "AXApplicationDialog", "AXApplicationAlertDialog"].contains(n.subrole)
    }

    /// Title plus static text inside a dialog (bounded walk, never under secure fields).
    static func dialogText(_ n: AXNode) -> String {
        var parts: [String] = []
        if !n.title.isEmpty { parts.append(n.title) }
        var stack = n.children
        var seen = 0
        while let c = stack.popLast(), seen < 80 {
            seen += 1
            if c.isSecure { continue }
            if c.role == "AXStaticText", let v = c.value, !v.isEmpty { parts.append(v) }
            stack.append(contentsOf: c.children.reversed())
        }
        var out: [String] = []
        for p in parts {
            let collapsed = p.split(whereSeparator: \.isWhitespace).joined(separator: " ")
            if !collapsed.isEmpty, !out.contains(collapsed) { out.append(collapsed) }
        }
        return String(out.joined(separator: " ").prefix(200))
    }

    /// Open menus, popovers, sheets and dialogs: walked first so they rank on top.
    static func transientRoots(app: AXNode, windows: [AXNode]) -> [AXNode] {
        var out: [AXNode] = []
        func add(_ n: AXNode) {
            guard let f = n.frame, f.width > 1, f.height > 1 else { return }
            if !out.contains(where: { CFEqual($0.element, n.element) }) { out.append(n) }
        }
        for c in app.children where layer(of: c) != nil { add(c) }
        for w in windows {
            if isDialog(w) { add(w) }
            for c in w.children where layer(of: c) != nil { add(c) }
        }
        if let bar = app.elementAttr(kAXMenuBarAttribute) {
            for item in bar.children where (item.attribute(kAXSelectedAttribute) as? Bool) == true {
                for m in item.children { add(m) }
            }
        }
        var cur = app.focused
        var depth = 0
        while let c = cur, depth < 16 {
            let r = c.role
            if r == "AXApplication" || r == "AXWindow" { break }
            if layer(of: c) != nil { add(c); break }
            cur = c.parent
            depth += 1
        }
        return out
    }

    func walk(app: AXNode, frame: CapturedFrame, limit: Int) -> ([Candidate], Bool) {
        app.setTimeout(0.25)
        let windows = app.allWindows
        let transients = Self.transientRoots(app: app, windows: windows)
        let listed = AXNode.textRoles.union(AXNode.pressRoles).union(["AXStaticText", "AXCell", "AXRow", "AXImage"])
        let actionable = AXNode.textRoles.union(AXNode.pressRoles).union(["AXCell", "AXRow"])
        var out: [Candidate] = []
        var visited = 0
        var capped = false

        struct Item { var node: AXNode; var ancestor: String; var dialog: String; var layer: String?; var isRoot: Bool }
        var roots: [Item] = []
        for t in transients {
            // Inherit dialog text from the nearest dialog ancestor (up to its window).
            var dialog = ""
            var p = t.parent
            var d = 0
            while let n = p, d < 32, n.role != "AXApplication" {
                if Self.isDialog(n) { dialog = Self.dialogText(n); break }
                if n.role == "AXWindow" { break }
                p = n.parent; d += 1
            }
            roots.append(Item(node: t, ancestor: "", dialog: dialog, layer: Self.layer(of: t), isRoot: true))
        }
        for w in windows where !transients.contains(where: { CFEqual($0.element, w.element) }) {
            roots.append(Item(node: w, ancestor: "", dialog: "", layer: nil, isRoot: true))
        }

        for root in roots {
            var stack = [root]
            while let item = stack.popLast() {
                if visited >= Self.maxNodes || out.count >= limit { capped = true; break }
                visited += 1
                let n = item.node
                if !item.isRoot, transients.contains(where: { CFEqual($0.element, n.element) }) { continue }
                if n.isSecure { continue }   // never list secure fields or anything under them
                n.setTimeout(0.08)
                let role = n.role
                let layer = Self.layer(of: n) ?? item.layer
                let ownDialog = Self.isDialog(n) ? Self.dialogText(n) : item.dialog

                if listed.contains(role), let c = candidate(n, role: role, frame: frame, ancestor: item.ancestor,
                                                            dialog: ownDialog, layer: layer, actionable: actionable,
                                                            order: out.count) {
                    out.append(c)
                }
                if AXNode.textRoles.contains(role) { continue }
                let ownName = !n.title.isEmpty ? n.title : n.label
                let childAncestor = role == "AXWindow" ? "" : (ownName.isEmpty ? item.ancestor : ownName)
                for child in n.children.reversed() {
                    stack.append(Item(node: child, ancestor: childAncestor, dialog: ownDialog, layer: layer, isRoot: false))
                }
            }
        }
        return (out, capped)
    }

    func candidate(_ n: AXNode, role: String, frame: CapturedFrame, ancestor: String, dialog: String,
                   layer: String?, actionable: Set<String>, order: Int) -> Candidate? {
        guard let snap = ElementSnapshot(n), snap.frame.width > 1, snap.frame.height > 1 else { return nil }
        let r = snap.frame
        guard let tl = frame.framePixel(x: Double(r.minX), y: Double(r.minY)) else { return nil }
        let reg = frame.region
        let brX = min(Double(r.maxX), reg.x + reg.width - 0.5)
        let brY = min(Double(r.maxY), reg.y + reg.height - 0.5)
        guard let br = frame.framePixel(x: brX, y: brY) else { return nil }
        let value = n.value.map { String($0.prefix(120)) }
        let named = [n.title, n.label, n.identifier, n.placeholder, value ?? ""].contains { !$0.isEmpty }
        let help = n.help
        let isPress = AXNode.pressRoles.contains(role)
        guard named || (isPress && (!help.isEmpty || !ancestor.isEmpty)) else { return nil }
        var row = AXElementRow(role: role, x: tl.x, y: tl.y, w: max(1, br.x - tl.x), h: max(1, br.y - tl.y))
        func opt(_ s: String) -> String? { s.isEmpty ? nil : s }
        row.title = opt(n.title)
        row.label = opt(n.label)
        row.placeholder = opt(n.placeholder)
        row.id = opt(n.identifier)
        row.value = value.flatMap(opt)
        row.help = opt(String(help.prefix(120)))
        row.ancestor = named ? nil : opt(ancestor)
        row.dialog = opt(dialog)
        row.layer = layer
        return Candidate(snap: snap, row: row, inLayer: layer != nil, actionable: actionable.contains(role), order: order)
    }
}
