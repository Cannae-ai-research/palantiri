import AppKit
import ApplicationServices
import Foundation
import PalantiriCore

/// Runs wire commands as OS input (spec 06 section 15). Implements `CommandExecutor`.
///
/// - dry-run: plans and reports the OS events (`observed.planned`), posts nothing.
/// - guide: refuses every input line with `guide_mode`.
/// - background: Accessibility first, else events posted to the target
///   process; never raises the app or moves the real pointer.
/// - drive: HID events (the real pointer moves). With a bound target
///   (Private mode) clicks must land on its windows and keys go to its process.
///
/// Every posted event carries `SystemConstants.eventTag`. All work runs on one
/// serial queue, one command at a time.
public final class InputExecutor: CommandExecutor, @unchecked Sendable {
    /// Private mode: the one app input may reach (nil = whole screen).
    public var targetPID: pid_t? {
        get { sync { _targetPID } }
        set { sync { _targetPID = newValue; targetIdentity = newValue.flatMap { ProcessIdentity(pid: $0) } } }
    }
    /// Background: try Accessibility actions before posting events.
    public var preferAX = true
    /// Called with log lines that may name other apps (never sent to the brain).
    public var localNote: ((String) -> Void)?
    /// Private mode keeps `open` to the shared app; Background's work app may change.
    public var lockedToTarget = true
    /// The app an `open` brought up (a link: the browser). Background follows it.
    public var onOpened: ((pid_t) -> Void)?

    public var held: [String] { sync { realHeld.names } }

    private let clock: SessionClock
    private let elements: AXElementReader?
    private let poster: EventPosting
    private let queue = DispatchQueue(label: "palantiri.exec", qos: .userInitiated)
    private let queueKey = DispatchSpecificKey<Bool>()

    // Queue state.
    private var _targetPID: pid_t?
    private var targetIdentity: ProcessIdentity?
    private var realHeld = HeldState()
    private var dryHeld = HeldState()
    private var pressedAt: (x: Double, y: Double)?
    private var lastPoint: (x: Double, y: Double)?
    private var lastPID: pid_t?
    private var keyPID: pid_t?
    private var lastMode: Mode = .dryRun
    private var lastFocused: AXNode?
    private var selectedAll: (pid: pid_t, node: AXNode, length: Int, hash: Int)?

    static let guideRefusal = "guide_mode: Guide never acts; point, circle or say instead"

    public init(clock: SessionClock, elements: AXElementReader? = nil, poster: EventPosting = CGEventPoster()) {
        self.clock = clock
        self.elements = elements
        self.poster = poster
        queue.setSpecific(key: queueKey, value: true)
    }

    private func sync<T>(_ body: () -> T) -> T {
        DispatchQueue.getSpecific(key: queueKey) == true ? body() : queue.sync(execute: body)
    }

    // MARK: CommandExecutor

    public func execute(_ cmd: WireCommand, mode: Mode, frame: CapturedFrame?, table: ElementTablePayload?) async -> CommandResult {
        await withCheckedContinuation { cont in
            queue.async { cont.resume(returning: self.run(cmd, mode: mode, frame: frame, table: table)) }
        }
    }

    public func releaseAll() {
        sync { _ = releaseAllLocked() }
    }

    // MARK: dispatch

    private func ok(_ id: String, _ via: String, planned: [OSEvent]? = nil, opened: String? = nil) -> CommandResult {
        CommandResult(cmdId: id, ok: true, at: clock.now(),
                      observed: .init(via: via, planned: planned.map { Array($0.map(\.describe).prefix(12)) }, openedApp: opened))
    }

    private func fail(_ id: String, _ error: String, via: String? = nil) -> CommandResult {
        CommandResult(cmdId: id, ok: false, at: clock.now(), error: error, observed: via.map { .init(via: $0) })
    }

    private func run(_ wire: WireCommand, mode: Mode, frame: CapturedFrame?, table: ElementTablePayload?) -> CommandResult {
        let id = wire.cmdId
        let parsed = CommandLineParser.parse(wire.line, width: frame?.width, height: frame?.height)
        let cmd: SystemCommand
        switch parsed {
        case let .command(c): cmd = c
        case .ignored: return fail(id, "bad_command: unparsed")
        case let .rejected(reason): return fail(id, "bad_command: \(reason)")
        }
        let armed = selectedAll
        selectedAll = nil

        if mode == .guide && !cmd.isGuideSafe { return fail(id, Self.guideRefusal) }
        if cmd.element != nil {
            return runElement(wire, cmd, mode: mode, frame: frame, table: table, armed: armed)
        }
        if case let .open(name) = cmd { return runOpen(id, name, mode: mode) }
        if case .copy = cmd { return runCopy(wire, mode: mode) }
        return runPlanned(id, cmd, mode: mode, frame: frame, armed: armed)
    }

    private func mapper(_ frame: CapturedFrame?) -> EventPlanner.Mapper? {
        guard let frame else { return nil }
        return { x, y in frame.globalPoint(x: x, y: y) }
    }

    private func runPlanned(_ id: String, _ cmd: SystemCommand, mode: Mode, frame: CapturedFrame?,
                            armed: (pid: pid_t, node: AXNode, length: Int, hash: Int)?) -> CommandResult {
        var plannedHeld = mode.postsInput ? realHeld : dryHeld
        let events: [OSEvent]
        do {
            events = try EventPlanner.plan(cmd, held: &plannedHeld, map: mapper(frame))
        } catch {
            return fail(id, "no_frame_mapping")
        }
        if cmd.isShow { return ok(id, "overlay") }
        switch mode {
        case .guide:
            return ok(id, "noop")
        case .dryRun:
            dryHeld = plannedHeld
            let via = (cmd.isMutating || cmd.point != nil) ? "dry-run" : "noop"
            return ok(id, via, planned: events)
        case .action:
            return runAction(id, cmd, events, frame: frame, armed: armed)
        case .background:
            return runBackground(id, cmd, events, frame: frame, armed: armed)
        }
    }

    struct FrontChanged: Error {}

    /// Frontmost pid read fresh (the cached NSWorkspace value can lag off the main thread).
    static func frontmostPID() -> pid_t? {
        var pid: pid_t = 0
        let sys = AXNode.systemWide
        if let app = sys.elementAttr(kAXFocusedApplicationAttribute), AXUIElementGetPid(app.element, &pid) == .success {
            return pid
        }
        return NSWorkspace.shared.frontmostApplication?.processIdentifier
    }

    /// Posts events in order, tracking what is held from what was actually posted.
    private func postAll(_ events: [OSEvent], mouseTo: PostTarget, keysTo: PostTarget, guardFront: pid_t?) throws {
        for e in events {
            let isKey = e.kind == .keyDown || e.kind == .keyUp || e.kind == .unicode
            if let g = guardFront, case .process = keysTo, e.kind == .keyDown || e.kind == .unicode {
                if Self.frontmostPID() != g || !(targetIdentity?.stillAlive ?? false) { throw FrontChanged() }
            }
            let to = (isKey ? keysTo : (e.kind == .sleep ? .system : mouseTo))
            try poster.post(e, to: to)
            switch e.kind {
            case .keyDown:
                if let k = e.key, !realHeld.keys.contains(k) { realHeld.keys.append(k) }
                if case let .process(p) = keysTo { keyPID = p } else { keyPID = nil }
            case .keyUp:
                if let k = e.key { realHeld.keys.removeAll { $0 == k } }
            case .mouseDown:
                realHeld.mouse = e.button
                pressedAt = e.hasPoint ? (e.x!, e.y!) : lastPoint
            case .mouseUp:
                realHeld.mouse = nil
                pressedAt = nil
            default: break
            }
            if let x = e.x, let y = e.y { lastPoint = (x, y) }
        }
    }

    // MARK: background

    private func resolvePID(at p: CGPoint?) -> pid_t? {
        if let t = _targetPID { return t }
        if let p, let pid = WindowList.pidAt(p) { return pid }
        // Keys with no point go where the user would type: the app in front,
        // never Palantiri itself (its panel can be key while the user talks).
        if let front = AppLookup.frontmostPID(), front != getpid() { return front }
        if let top = WindowList.topPID() { return top }
        return lastPID
    }

    // MARK: action (in front of the user)

    private func runAction(_ id: String, _ cmd: SystemCommand, _ events: [OSEvent], frame: CapturedFrame?,
                           armed: (pid: pid_t, node: AXNode, length: Int, hash: Int)?) -> CommandResult {
        lastMode = .action
        switch cmd {
        case .utility: return ok(id, "noop")
        case let .wait(ms):
            usleep(useconds_t(ms) * 1000)
            return ok(id, "noop")
        case let .inspect(x, y, w, h):
            guard let frame else { return fail(id, "no_frame_mapping") }
            let c = frame.globalPoint(x: x + w / 2, y: y + h / 2)
            let p = CGPoint(x: c.x, y: c.y)
            guard let pid = resolvePID(at: p) else { return fail(id, "no_target_app") }
            _ = AXNode.app(pid).elementOrDeepest(at: p)
            return ok(id, "ax-read")
        default: break
        }

        let point = events.first(where: { $0.hasPoint }).map { CGPoint(x: $0.x!, y: $0.y!) }
        guard let pid = resolvePID(at: point) else { return fail(id, "no_target_app") }
        if !realHeld.isEmpty, let last = lastPID, last != pid {
            _ = releaseAllLocked()
            return fail(id, "target_changed")
        }
        lastPID = pid

        if case let .type(text) = cmd, let armed {
            return replaceSelection(id, armed, text: text, pid: pid, element: nil)
        }

        let app = AXNode.app(pid)
        app.setTimeout(0.5)
        Self.exposeWebContent(app, pid: pid)
        if events.isEmpty { return ok(id, "noop") }

        // Act like a person at the keyboard and mouse: the app comes forward,
        // then real input. Apps (web pages above all) ignore input sent to
        // their process; they never ignore the real thing.
        guard bringForward(pid, app: app) else {
            let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "the app"
            return fail(id, "target_not_front: \(name) did not come to the front")
        }
        if case let .type(text) = cmd { return typeText(id, text, pid: pid, app: app, events: events) }
        if case let .click(_, _, button, count) = cmd, button == .left, count == 1, let point {
            return checkedClick(id, events, point: point, app: app)
        }
        return realInput(id, events, point: point)
    }

    /// A click, then a split-second check that it did something: the area around
    /// the target (or the focused element) must change. If nothing did, look a
    /// little longer (slow pages), then click once more at the centre of the
    /// element under the target; if that changes nothing either, say so.
    private func checkedClick(_ id: String, _ events: [OSEvent], point: CGPoint, app: AXNode) -> CommandResult {
        let check = ClickCheck.shared
        func focusKey() -> String {
            guard let f = app.focused else { return "" }
            return "\(f.role)|\(f.string(kAXTitleAttribute) ?? "")|\(f.frame.map { "\($0)" } ?? "")"
        }
        let started = Date()
        guard let before = check.look(at: point, focus: focusKey()) else {
            return realInput(id, events, point: point)        // cannot look: click as before
        }
        let first = realInput(id, events, point: point)
        guard first.ok else { return first }
        for wait in [0.09, 0.22] {
            usleep(useconds_t(wait * 1_000_000))
            if let after = check.look(at: point, focus: focusKey()), ClickCheck.changed(before, after) {
                localNote?("click checked: changed after \(Int(Date().timeIntervalSince(started) * 1000)) ms")
                return ok(id, "hid-click-checked")
            }
        }
        // Nothing changed: aim at the centre of whatever is under the point, and once more.
        var target = point
        if let node = app.elementOrDeepest(at: point), let r = node.frame, r.width < 600, r.height < 300 {
            target = CGPoint(x: r.midX, y: r.midY)
        }
        var held = HeldState()
        let retry = (try? EventPlanner.plan(.click(x: 0, y: 0, button: .left, count: 1), held: &held,
                                            map: { _, _ in (Double(target.x), Double(target.y)) })) ?? events
        let second = realInput(id, retry, point: target)
        guard second.ok else { return second }
        usleep(220_000)
        if let after = check.look(at: point, focus: focusKey()), ClickCheck.changed(before, after) {
            localNote?("click checked: changed on the second try after \(Int(Date().timeIntervalSince(started) * 1000)) ms")
            return ok(id, "hid-click-retried")
        }
        localNote?("click checked: nothing changed after two tries")
        return fail(id, "no_effect: nothing on screen changed after the click (tried twice, the second time at the centre of the element there)",
                    via: "hid-click")
    }

    // MARK: background (out of sight)

    /// Works in the app's own window, wherever it is (even behind the user's
    /// windows): accessibility actions first, then input sent to that app alone.
    /// Never brings it forward, never moves the user's pointer, never types into
    /// the app the user is using.
    private func runBackground(_ id: String, _ cmd: SystemCommand, _ events: [OSEvent], frame: CapturedFrame?,
                               armed: (pid: pid_t, node: AXNode, length: Int, hash: Int)?) -> CommandResult {
        lastMode = .background
        switch cmd {
        case .utility: return ok(id, "noop")
        case let .wait(ms):
            usleep(useconds_t(ms) * 1000)
            return ok(id, "noop")
        case .inspect: return ok(id, "noop")
        default: break
        }
        let point = events.first(where: { $0.hasPoint }).map { CGPoint(x: $0.x!, y: $0.y!) }
        guard let pid = _targetPID ?? point.flatMap({ WindowList.pidAt($0) }) ?? lastPID else {
            return fail(id, "no_target_app: open the app to work in first")
        }
        if !realHeld.isEmpty, let last = lastPID, last != pid {
            _ = releaseAllLocked()
            return fail(id, "target_changed")
        }
        lastPID = pid
        if case let .type(text) = cmd, let armed {
            return replaceSelection(id, armed, text: text, pid: pid, element: nil)
        }
        let app = AXNode.app(pid)
        app.setTimeout(0.5)
        ElectronAccessibility.shared.enableIfNeeded(pid: pid)

        switch cmd {
        case let .click(_, _, button, count) where button == .left && count == 1:
            if let p = point, let r = axPress(app: app, at: p, id: id) { return r }
        case let .type(text):
            let fields = [app.focused, lastFocused].compactMap { $0 }
                .filter { $0.pid == pid && (AXNode.textRoles.contains($0.role) || $0.isSecure) }
            for f in fields {
                if let via = axInsert(f, text) { return ok(id, via) }
            }
        case let .press(keys) where realHeld.isEmpty && keys.count == 2 && (keys[0] == "cmd" || keys[0] == "rightcmd") && keys[1] == "a":
            if let f = app.focused, f.pid == pid, AXNode.textRoles.contains(f.role), !f.isSecure {
                return axSelectAll(id, f, pid: pid)
            }
        case let .press(keys) where keys.count == 1 && (keys[0] == "return" || keys[0] == "escape"):
            let action = keys[0] == "return" ? kAXConfirmAction : kAXCancelAction
            if let f = app.focused, f.pid == pid, f.actions.contains(action), f.perform(action) { return ok(id, "ax-confirm") }
        default: break
        }

        if events.isEmpty { return ok(id, "noop") }
        do {
            try postAll(events, mouseTo: .process(pid), keysTo: .process(pid), guardFront: nil)
        } catch {
            _ = releaseAllLocked()
            return fail(id, "\(error)", via: "pid-events")
        }
        return ok(id, "pid-events")
    }

    /// A left click done through accessibility: focus a field, or press the
    /// button or link under the point (or the nearest pressable parent).
    private func axPress(app: AXNode, at p: CGPoint, id: String) -> CommandResult? {
        guard var node = app.elementOrDeepest(at: p) else { return nil }
        for _ in 0...5 {
            let role = node.role
            if node.isSecure || AXNode.textRoles.contains(role) {
                if node.set(kAXFocusedAttribute, kCFBooleanTrue) {
                    lastFocused = node
                    return ok(id, "ax-focus")
                }
                return nil
            }
            if node.actions.contains(kAXPressAction), AXNode.pressRoles.contains(role) || role == "AXGroup"
                || role == "AXImage" || role == "AXCell" || role == "AXStaticText", node.perform(kAXPressAction) {
                return ok(id, "ax-press")
            }
            guard let parent = node.parent, !AXNode.containerRoles.contains(parent.role) || parent.actions.contains(kAXPressAction)
            else { return nil }
            node = parent
        }
        return nil
    }

    /// Brings `pid` to the front (accessibility first: it works from a background
    /// app on every macOS). True once it is frontmost.
    private func bringForward(_ pid: pid_t, app: AXNode) -> Bool {
        if NSWorkspace.shared.frontmostApplication?.processIdentifier == pid { return true }
        _ = app.set(kAXFrontmostAttribute, kCFBooleanTrue)
        NSRunningApplication(processIdentifier: pid)?.activate()
        for _ in 0..<60 {
            if NSWorkspace.shared.frontmostApplication?.processIdentifier == pid {
                usleep(60_000)                      // let its window settle in front
                return true
            }
            usleep(10_000)
        }
        return NSWorkspace.shared.frontmostApplication?.processIdentifier == pid
    }

    /// Real events, paced like a hand: the pointer goes to the target, presses
    /// and releases with a short hold, then returns to where the user left it.
    private func realInput(_ id: String, _ events: [OSEvent], point: CGPoint?) -> CommandResult {
        let saved = point != nil ? CGEvent(source: nil)?.location : nil
        defer {
            if let saved {
                usleep(10_000)
                CGWarpMouseCursorPosition(saved)
                CGAssociateMouseAndMouseCursorPosition(1)
            }
        }
        if let point {
            CGWarpMouseCursorPosition(point)        // hover first: menus and web buttons need it
            CGAssociateMouseAndMouseCursorPosition(1)
            usleep(25_000)
        }
        do {
            for e in events {
                try postAll([e], mouseTo: .system, keysTo: .system, guardFront: nil)
                switch e.kind {
                case .mouseDown: usleep(35_000)     // a real press lasts a few tens of ms
                case .mouseUp: usleep(20_000)
                case .keyDown: usleep(8_000)
                case .keyUp: usleep(6_000)
                default: break
                }
            }
        } catch {
            _ = releaseAllLocked()
            return fail(id, "\(error)", via: "hid-events")
        }
        if point == nil, events.contains(where: { $0.kind == .keyDown && $0.flags != 0 }) {
            usleep(90_000)                          // a shortcut (cmd+l, cmd+t) moves focus: let it land
        }
        return ok(id, point != nil ? "hid-click" : "hid-keys")
    }

    /// Text goes in whole: straight into the field through accessibility when it
    /// takes it (and shows it), else pasted in one piece; then checked, and fixed
    /// if the field does not hold all of it. The user's clipboard is restored.
    private func typeText(_ id: String, _ text: String, pid: pid_t, app: AXNode, events: [OSEvent]) -> CommandResult {
        let field = [app.focused, lastFocused].compactMap { $0 }
            .first { $0.pid == pid && (AXNode.textRoles.contains($0.role) || $0.isSecure) }
        // Never set the text through accessibility here: address bars and web
        // forms show it but do not register it as typed (Return then does
        // nothing). A real paste is typed input to every app.
        let before = field.flatMap { $0.isSecure ? nil : $0.string(kAXValueAttribute) }
        let board = NSPasteboard.general
        let saved = Self.snapshot(board)
        board.clearContents()
        board.setString(text, forType: .string)
        board.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.TransientType"))
        let changeCount = board.changeCount
        var held = HeldState()
        let paste = (try? EventPlanner.plan(.press(["cmd", "v"]), held: &held, map: nil)) ?? []
        let r = realInput(id, paste, point: nil)
        usleep(150_000)
        // Put the user's clipboard back once the app has read ours.
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.6) {
            if board.changeCount == changeCount { Self.restore(board, saved) }
        }
        guard r.ok else { return r }

        // Check: a readable field must now hold the whole text.
        if let field, !field.isSecure, let after = field.string(kAXValueAttribute) {
            let nText = Self.normalise(text), nAfter = Self.normalise(after)
            if !nAfter.contains(nText) || nAfter == Self.normalise(before ?? "\u{0}") {
                // Pasting was refused or cut: type it for real, every character.
                let typed = realInput(id, events, point: nil)
                if typed.ok, let again = field.string(kAXValueAttribute), Self.normalise(again).contains(nText) {
                    return ok(id, "hid-typed")
                }
                return fail(id, "text_incomplete: the field does not show the whole text", via: "paste")
            }
        }
        return ok(id, "paste")
    }

    private static func snapshot(_ board: NSPasteboard) -> [[NSPasteboard.PasteboardType: Data]] {
        (board.pasteboardItems ?? []).map { item in
            var d: [NSPasteboard.PasteboardType: Data] = [:]
            for t in item.types { if let v = item.data(forType: t) { d[t] = v } }
            return d
        }
    }

    private static func restore(_ board: NSPasteboard, _ items: [[NSPasteboard.PasteboardType: Data]]) {
        board.clearContents()
        guard !items.isEmpty else { return }
        board.writeObjects(items.map { d in
            let item = NSPasteboardItem()
            for (t, v) in d { item.setData(v, forType: t) }
            return item
        })
    }


    /// Chrome and Electron apps only expose their page contents (links, buttons,
    /// fields) to accessibility when asked; asked once per process.
    private static var exposed: Set<pid_t> = []
    private static func exposeWebContent(_ app: AXNode, pid: pid_t) {
        guard !exposed.contains(pid) else { return }
        exposed.insert(pid)
        _ = app.set("AXManualAccessibility", kCFBooleanTrue)
    }


    private static func normalise(_ s: String) -> String {
        s.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
            .replacingOccurrences(of: "\u{00A0}", with: " ")
    }

    private static func occurrences(_ needle: String, in hay: String) -> Int {
        guard !needle.isEmpty else { return 0 }
        return hay.components(separatedBy: needle).count - 1
    }

    /// Inserts text through AX and waits up to 0.2 s for the value to show it.
    /// Returns the `via` on success, nil to fall back to key events.
    private func axInsert(_ node: AXNode, _ text: String) -> String? {
        let secure = node.isSecure
        let before = secure ? "" : (node.string(kAXValueAttribute) ?? "")
        let nText = Self.normalise(text)
        func reflects(countRule: Bool) -> Bool {
            for i in 0..<21 {
                if i > 0 { usleep(10_000) }
                let after = Self.normalise(node.string(kAXValueAttribute) ?? "")
                let nBefore = Self.normalise(before)
                guard !nText.isEmpty, after != nBefore, after.contains(nText) else { continue }
                if countRule, nBefore.contains(nText), Self.occurrences(nText, in: after) <= Self.occurrences(nText, in: nBefore) { continue }
                return true
            }
            return false
        }
        if node.isSettable(kAXSelectedTextAttribute), node.set(kAXSelectedTextAttribute, text as CFString) {
            if secure || reflects(countRule: false) { return "ax-insert" }
            return nil   // set reported success but nothing changed: do not set again (duplicate risk)
        }
        if node.isSettable(kAXValueAttribute) {
            let newValue = (before == "\n" || before == "\r\n") && !text.hasPrefix("\n") ? text : before + text
            if node.set(kAXValueAttribute, newValue as CFString) {
                if secure || reflects(countRule: true) { return "ax-value" }
            }
        }
        return nil
    }

    private func axSelectAll(_ id: String, _ node: AXNode, pid: pid_t) -> CommandResult {
        guard let value = node.string(kAXValueAttribute) else { return fail(id, "stale_target: no value") }
        let len = value.utf16.count
        var range = CFRange(location: 0, length: len)
        guard let axRange = AXValueCreate(.cfRange, &range), node.set(kAXSelectedTextRangeAttribute, axRange) else {
            return fail(id, "selection_unverified")
        }
        guard let rv = node.attribute(kAXSelectedTextRangeAttribute), CFGetTypeID(rv) == AXValueGetTypeID() else {
            return fail(id, "selection_unverified")
        }
        var got = CFRange()
        guard AXValueGetValue(rv as! AXValue, .cfRange, &got), got.location == 0, got.length == len else {
            return fail(id, "selection_unverified")
        }
        selectedAll = (pid, node, len, value.hashValue)
        return ok(id, "ax-select-all")
    }

    /// Replaces a verified Cmd+A selection with `text`; never retried as an append.
    private func replaceSelection(_ id: String, _ armed: (pid: pid_t, node: AXNode, length: Int, hash: Int), text: String,
                                  pid: pid_t, element: AXNode?) -> CommandResult {
        guard preferAX, realHeld.isEmpty, armed.pid == pid, armed.node.isAlive else { return fail(id, "stale_target: selection lost") }
        let app = AXNode.app(pid)
        guard let f = app.focused, CFEqual(f.element, armed.node.element) else { return fail(id, "stale_target: focus changed") }
        if let element, !CFEqual(element.element, armed.node.element) { return fail(id, "stale_target: another element") }
        guard let value = f.string(kAXValueAttribute), value.utf16.count == armed.length, value.hashValue == armed.hash else {
            return fail(id, "stale_target: value changed")
        }
        var via = "ax-insert"
        if !(f.isSettable(kAXSelectedTextAttribute) && f.set(kAXSelectedTextAttribute, text as CFString)) {
            via = "ax-value"
            guard f.set(kAXValueAttribute, text as CFString) else { return fail(id, "replacement_unverified") }
        }
        let want = Self.normalise(text)
        for i in 0..<21 {
            if i > 0 { usleep(10_000) }
            if Self.normalise(f.string(kAXValueAttribute) ?? "") == want { return ok(id, via) }
        }
        return fail(id, "replacement_unverified")
    }

    // MARK: element commands

    private func runElement(_ wire: WireCommand, _ cmd: SystemCommand, mode: Mode, frame: CapturedFrame?,
                            table: ElementTablePayload?, armed: (pid: pid_t, node: AXNode, length: Int, hash: Int)?) -> CommandResult {
        let id = wire.cmdId
        guard let n = cmd.element, let elements,
              let tableID = wire.element?.table ?? table?.table,
              wire.element == nil || wire.element?.n == n,
              let snap = elements.resolve(table: tableID, n: n) else {
            return fail(id, "stale_target: element table entry not found")
        }
        if let t = _targetPID {
            guard targetIdentity?.stillAlive ?? false else { return fail(id, "no_target_app") }
            guard snap.pid == t else { return fail(id, "off_target_element") }
        }
        guard NSRunningApplication(processIdentifier: snap.pid) != nil else { return fail(id, "no_target_app") }
        if let reason = snap.staleReason(now: ElementSnapshot(snap.node)) { return fail(id, "stale_target: \(reason)") }
        if cmd.isShow { return ok(id, "overlay") }
        let isFocus: Bool = { if case .elementFocus = cmd { return true }; return false }()
        if !isFocus && !snap.enabled { return fail(id, "element_disabled") }
        if mode == .dryRun { return ok(id, "dry-run") }
        if mode == .guide { return fail(id, Self.guideRefusal) }

        lastMode = mode
        if !realHeld.isEmpty, let last = lastPID, last != snap.pid {
            _ = releaseAllLocked()
            return fail(id, "target_changed")
        }
        lastPID = snap.pid
        let node = snap.node
        let axOnly = wire.axOnly ?? false

        switch cmd {
        case .elementPress:
            if AXNode.textRoles.contains(snap.role), node.set(kAXFocusedAttribute, kCFBooleanTrue) {
                lastFocused = node
                return ok(id, "ax-focus")
            }
            if node.actions.contains(kAXPressAction), node.perform(kAXPressAction) { return ok(id, "ax-press") }
            return clickCentre(id, snap, mode: mode, frame: frame, axOnly: axOnly)
        case .elementFocus:
            if node.set(kAXFocusedAttribute, kCFBooleanTrue) {
                lastFocused = node
                return ok(id, "ax-focus")
            }
            return clickCentre(id, snap, mode: mode, frame: frame, axOnly: axOnly)
        case let .elementType(_, text):
            if let armed { return replaceSelection(id, armed, text: text, pid: snap.pid, element: node) }
            return typeIntoElement(id, snap, text: text, mode: mode, frame: frame, axOnly: axOnly)
        default:
            return fail(id, "bad_command: unsupported element command")
        }
    }

    private func clickCentre(_ id: String, _ snap: ElementSnapshot, mode: Mode, frame: CapturedFrame?, axOnly: Bool) -> CommandResult {
        if axOnly { return fail(id, "ax_focus_failed: the field refused AX focus; nothing was clicked or typed") }
        guard let frame, let px = frame.framePixel(x: Double(snap.center.x), y: Double(snap.center.y)) else {
            return fail(id, "no_frame_mapping")
        }
        return runPlanned(id, .click(x: px.x, y: px.y, button: .left, count: 1), mode: mode, frame: frame, armed: nil)
    }

    private func typeIntoElement(_ id: String, _ snap: ElementSnapshot, text: String, mode: Mode, frame: CapturedFrame?,
                                 axOnly: Bool) -> CommandResult {
        let node = snap.node
        if node.set(kAXFocusedAttribute, kCFBooleanTrue) {
            lastFocused = node
        } else {
            let r = clickCentre(id, snap, mode: mode, frame: frame, axOnly: axOnly)
            if !r.ok { return r }
        }
        if mode != .action, let via = axInsert(node, text) { return ok(id, via) }
        let saved = preferAX
        preferAX = false
        defer { preferAX = saved }
        return runPlanned(id, .type(text), mode: mode, frame: frame, armed: nil)
    }

    // MARK: release

    private func releaseAllLocked() -> [String] {
        selectedAll = nil
        dryHeld = HeldState()
        guard !realHeld.isEmpty else { return [] }
        let names = realHeld.names
        let events = EventPlanner.releaseAll(realHeld, at: pressedAt)
        let mouseTo: PostTarget
        let keysTo: PostTarget
        switch lastMode {
        case .background:
            let t: PostTarget = lastPID.map { .process($0) } ?? .system
            mouseTo = t; keysTo = t
        default:
            mouseTo = .system
            keysTo = keyPID.map { .process($0) } ?? .system
        }
        for e in events {
            let isKey = e.kind == .keyDown || e.kind == .keyUp
            try? poster.post(e, to: isKey ? keysTo : mouseTo)
        }
        realHeld = HeldState()
        pressedAt = nil
        keyPID = nil
        return names
    }

    // MARK: copy

    private func runCopy(_ wire: WireCommand, mode: Mode) -> CommandResult {
        let id = wire.cmdId
        guard let b64 = wire.image?.png, !b64.isEmpty, let data = Data(base64Encoded: b64, options: .ignoreUnknownCharacters),
              data.count <= 12 * 1024 * 1024, data.starts(with: [0x89, 0x50, 0x4E, 0x47]) else {
            return fail(id, "bad_command: copy came without a picture")
        }
        if mode == .dryRun { return ok(id, "dry-run") }
        guard NSImage(data: data) != nil else { return fail(id, "copy_failed") }
        // NSPasteboard is safe off the main thread; hopping to main here could
        // deadlock against a main-thread releaseAll() waiting on this queue.
        let pb = NSPasteboard.general
        pb.clearContents()
        let written = pb.setData(data, forType: .png)
        return written ? ok(id, "clipboard") : fail(id, "copy_failed")
    }

    // MARK: open

    private func runOpen(_ id: String, _ name: String, mode: Mode) -> CommandResult {
        let target: OpenTarget
        if name.range(of: #"^[A-Za-z][A-Za-z0-9+.\-]*:"#, options: .regularExpression) != nil {
            switch OpenResolver.validateLink(name) {
            case let .failure(err): return fail(id, err.code)
            case let .success(url): target = .link(url)
            }
        } else if let t = OpenResolver.resolve(name) {
            target = t
        } else {
            return fail(id, "open_not_found")
        }

        var browser: URL?
        if let pid = _targetPID, lockedToTarget {
            let app = NSRunningApplication(processIdentifier: pid)
            switch target {
            case .folder:
                return fail(id, "off_target_app")
            case let .app(url):
                guard let app, OpenResolver.matches(app: app, bundleURL: url) else { return fail(id, "off_target_app") }
            case let .link(url):
                guard url.scheme?.lowercased() != "mailto", let app, let bu = app.bundleURL,
                      OpenResolver.isBrowser(bu) else { return fail(id, "off_target_app") }
                browser = bu
            }
        }
        if mode == .dryRun { return ok(id, "dry-run") }

        let config = NSWorkspace.OpenConfiguration()
        config.activates = mode == .action      // Background never takes the screen
        // Browsers raise themselves when handed a link anyway: in Background, the app the user was
        // using goes back in front afterwards.
        let userFront = mode == .background ? NSWorkspace.shared.frontmostApplication : nil
        let sem = DispatchSemaphore(value: 0)
        var opened: NSRunningApplication?
        var failure: Error?
        let done: (NSRunningApplication?, Error?) -> Void = { app, err in opened = app; failure = err; sem.signal() }
        let ws = NSWorkspace.shared
        switch target {
        case let .link(url):
            if let browser { ws.open([url], withApplicationAt: browser, configuration: config, completionHandler: done) }
            else { ws.open(url, configuration: config, completionHandler: done) }
        case let .app(url):
            ws.openApplication(at: url, configuration: config, completionHandler: done)
        case let .folder(url):
            if let finder = ws.urlForApplication(withBundleIdentifier: "com.apple.finder") {
                ws.open([url], withApplicationAt: finder, configuration: config, completionHandler: done)
            } else {
                ws.open(url, configuration: config, completionHandler: done)
            }
        }
        guard sem.wait(timeout: .now() + 5) == .success else { return fail(id, "open_timeout") }
        if failure != nil { return fail(id, "open_failed") }
        if let userFront, let opened, opened.processIdentifier != userFront.processIdentifier {
            // Browsers can raise themselves a moment later too: check over the first 1.5 s.
            for delay in [0.15, 0.4, 0.8, 1.5] {
                DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
                    if NSWorkspace.shared.frontmostApplication?.processIdentifier == opened.processIdentifier {
                        userFront.activate()
                    }
                }
            }
        }
        if realHeld.isEmpty, let pid = opened?.processIdentifier { lastPID = pid }
        if let pid = opened?.processIdentifier { onOpened?(pid) }
        var openedName: String?
        if case let .app(url) = target, let app = opened, app.bundleURL?.standardizedFileURL == url.standardizedFileURL {
            openedName = app.localizedName
        }
        return ok(id, "workspace", opened: openedName)
    }
}

/// What `open "name"` resolved to.
enum OpenTarget {
    case folder(URL)
    case app(URL)
    case link(URL)
}

/// Resolution and validation for `open "name"` (spec 06 section 15.6).
enum OpenResolver {
    struct LinkError: Error { let code: String }

    static func validateLink(_ text: String) -> Result<URL, LinkError> {
        let invalid = LinkError(code: "open_invalid_url")
        guard let colon = text.firstIndex(of: ":") else { return .failure(invalid) }
        let scheme = text[..<colon].lowercased()
        guard ["http", "https", "mailto"].contains(scheme) else { return .failure(LinkError(code: "open_scheme_refused")) }
        guard text.count <= 200, !text.contains("\\") else { return .failure(invalid) }
        let decoded = text.removingPercentEncoding ?? text
        if decoded.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) { return .failure(invalid) }
        guard let comps = URLComponents(string: text), let url = comps.url else { return .failure(invalid) }
        if comps.user != nil || comps.password != nil { return .failure(invalid) }
        if scheme == "mailto" {
            guard comps.host == nil, comps.fragment == nil else { return .failure(invalid) }
            let path = comps.path
            let parts = path.split(separator: "@", omittingEmptySubsequences: false)
            guard parts.count == 2, !parts[0].isEmpty, !parts[1].isEmpty,
                  !parts[0].contains(where: { "/:,;?&%".contains($0) }) else { return .failure(invalid) }
            for item in comps.queryItems ?? [] {
                guard ["subject", "body"].contains(item.name.lowercased()), item.value != nil else { return .failure(invalid) }
            }
        } else {
            guard let host = comps.host, !host.isEmpty, !host.contains("%") else { return .failure(invalid) }
            if let port = comps.port, !(1...65535).contains(port) { return .failure(invalid) }
        }
        return .success(url)
    }

    static let spokenFolders: [String: String] = [
        "home": "~", "home folder": "~", "desktop": "~/Desktop", "documents": "~/Documents",
        "downloads": "~/Downloads", "pictures": "~/Pictures", "music": "~/Music", "movies": "~/Movies",
        "public": "~/Public", "applications": "/Applications",
    ]

    static var appDirs: [String] {
        ["/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
         NSHomeDirectory() + "/Applications"]
    }

    static func plainFolder(_ path: String) -> URL? {
        var isDir: ObjCBool = false
        let expanded = (path as NSString).expandingTildeInPath
        guard FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir), isDir.boolValue,
              !NSWorkspace.shared.isFilePackage(atPath: expanded) else { return nil }
        return URL(fileURLWithPath: expanded, isDirectory: true)
    }

    static func resolve(_ raw: String) -> OpenTarget? {
        let name = raw.trimmingCharacters(in: .whitespaces)
        if name.hasPrefix("/") || name == "~" || name.hasPrefix("~/") {
            return plainFolder(name).map { .folder($0) }
        }
        if let p = spokenFolders[name.lowercased()], let u = plainFolder(p) { return .folder(u) }
        if name.contains("/") { return nil }

        let base = name.lowercased().hasSuffix(".app") ? String(name.dropLast(4)) : name
        let fm = FileManager.default
        for dir in appDirs {
            guard let items = try? fm.contentsOfDirectory(atPath: dir) else { continue }
            if let hit = items.first(where: { $0.lowercased() == base.lowercased() + ".app" }) {
                return .app(URL(fileURLWithPath: dir).appendingPathComponent(hit))
            }
        }
        if let running = AppLookup.find(base), let url = running.bundleURL { return .app(url) }

        // Installed-bundle scan: identity matches beat localized names; a tie means nothing.
        var identity: [URL] = []
        var localized: [URL] = []
        let q = base.lowercased()
        for dir in appDirs {
            guard let items = try? fm.contentsOfDirectory(atPath: dir) else { continue }
            for item in items where item.hasSuffix(".app") {
                let url = URL(fileURLWithPath: dir).appendingPathComponent(item)
                let b = Bundle(url: url)
                let names = [b?.bundleIdentifier, b?.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String,
                             b?.object(forInfoDictionaryKey: "CFBundleName") as? String].compactMap { $0?.lowercased() }
                if names.contains(q) { identity.append(url) }
                else if fm.displayName(atPath: url.path).lowercased().replacingOccurrences(of: ".app", with: "") == q {
                    localized.append(url)
                }
            }
        }
        if identity.count == 1 { return .app(identity[0]) }
        if identity.isEmpty, localized.count == 1 { return .app(localized[0]) }
        return nil
    }

    static func matches(app: NSRunningApplication, bundleURL: URL) -> Bool {
        if app.bundleURL?.standardizedFileURL == bundleURL.standardizedFileURL { return true }
        if let id = Bundle(url: bundleURL)?.bundleIdentifier, id == app.bundleIdentifier { return true }
        return false
    }

    static func isBrowser(_ bundleURL: URL) -> Bool {
        guard let probe = URL(string: "https://example.com") else { return false }
        return NSWorkspace.shared.urlsForApplications(toOpen: probe).contains { $0.standardizedFileURL == bundleURL.standardizedFileURL }
    }
}
