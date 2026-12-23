import AppKit
import Combine
import SwiftUI

// The on-screen companion: a pointer arrow on a click-through panel per
// screen. It follows the pointer when idle, arcs to targets with a soft trail,
// ripples on clicks, wears a status pill, asks for confirmation and speaks in
// a bubble. All positions are global top-left points (Quartz).

// MARK: - Model

final class CompanionModel: ObservableObject {
    struct Flight {
        var from: CGPoint
        var control: CGPoint
        var to: CGPoint
        var start: CFTimeInterval
        var duration: CFTimeInterval
        var preview: Bool
        var then: (() -> Void)?
    }

    struct Confirm {
        var id: String
        var summary: String
        var total: Double
        var remaining: Double
        var hovering = false
        var reply: (Bool) -> Void
    }

    struct Bubble {
        enum Style { case say, transcript }
        var text: String
        var style: Style
        var start: CFTimeInterval
        var fadeAt: CFTimeInterval   // .infinity for transcripts
    }

    struct Ripple { var at: CGPoint; var start: CFTimeInterval; var success: Bool }

    /// Bumped once per rendered frame while something moves.
    @Published private(set) var frame: UInt64 = 0

    // Visible state (read by the views)
    private(set) var tip = CGPoint(x: 400, y: 300)
    private(set) var trail: [CGPoint] = []
    private(set) var tilt: Double = 0
    private(set) var grow: Double = 0
    private(set) var ripple: Ripple?
    private(set) var state: CompanionState = .idle
    private(set) var text = ""
    private(set) var confirm: Confirm?
    private(set) var bubble: Bubble?
    private(set) var level: Double = 0
    private(set) var shakeStart: CFTimeInterval?
    private(set) var stateSince = CACurrentMediaTime()
    var visible = true
    /// Kept for old settings; Palantiri's cursor never trails the user's pointer.
    var follow = false
    /// 0 hidden ... 1 shown. The cursor appears only while Palantiri acts.
    private(set) var presence: Double = 0
    /// When the cursor last had something to do.
    private var lastActive: CFTimeInterval = 0
    /// How long it lingers after its last action before fading out.
    static let linger: CFTimeInterval = 1.5
    var speedFactor: Double = 1
    var flyToTargets = true

    /// Where each screen's pill was laid out (global points), for click routing.
    var pillRects: [CGDirectDisplayID: CGRect] = [:]

    var onStop: (() -> Void)?
    var onAnnounce: ((String, Bool) -> Void)?

    private var velocity = CGVector.zero
    private var flight: Flight?
    private var holdUntil: CFTimeInterval = 0
    private var lastTrailSample: CFTimeInterval = 0
    private var targetLevel: Double = 0
    private var resetWork: DispatchWorkItem?
    private var lastTick = CACurrentMediaTime()
    private var slowFrames: UInt64 = 0
    static let restOffset = CGVector(dx: 24, dy: 20)

    var reduceMotion: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
    var isFlying: Bool { flight != nil }
    var previewing: Bool { flight?.preview ?? false }

    // MARK: Commands (Appendix A contract)

    func set(_ new: CompanionState, text: String? = nil) {
        if state == .waiting, new != .waiting, let c = confirm {
            // Leaving waiting never drops a confirmation silently.
            confirm = nil
            c.reply(false)
            cancelPreview()
        }
        let changed = new != state
        state = new
        self.text = text ?? new.word
        if changed {
            stateSince = CACurrentMediaTime()
            onAnnounce?("Palantiri is \(new == .idle ? "idle" : new.word.lowercased())", false)
        }
        resetWork?.cancel()
        if new == .error || new == .done || new == .paused {
            if new == .error && !reduceMotion { shakeStart = CACurrentMediaTime() }
            if new == .done { ripple = Ripple(at: tip, start: CACurrentMediaTime(), success: true) }
            let work = DispatchWorkItem { [weak self] in
                guard let self, self.state == new else { return }
                self.set(.idle)
            }
            resetWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 4, execute: work)
        }
        bump()
    }

    func setLabel(_ label: String, detail: String?) {
        let s = CompanionState(label: label)
        // Done and error clear themselves; a following idle label must not cut them short.
        if (s == .idle || s == .listening) && (state == .done || state == .error || state == .paused) { return }
        if s == .working {
            set(.working, text: String((detail?.isEmpty == false ? detail! : label).prefix(28)))
        } else if s == .waiting, confirm == nil {
            set(.waiting)
        } else if s != .waiting {
            set(s)
        }
    }

    func showError(_ short: String) { set(.error, text: Text40.fit(short)) }

    func say(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        let now = CACurrentMediaTime()
        let typed = min(Double(t.count) * 0.022, 0.9)
        let words = Double(t.split(separator: " ").count)
        bubble = Bubble(text: t, style: .say, start: now, fadeAt: now + typed + 3 + 0.04 * words)
        bump()
    }

    /// Nothing is ever drawn by the user's pointer: what they say shows in the
    /// Live bar's captions instead. Any old bubble of their words is cleared.
    func transcript(_ text: String) {
        if bubble?.style == .transcript { bubble = nil; bump() }
    }

    func clearBubble() { bubble = nil; bump() }

    /// Seconds until the cursor lands on its target (0: hidden, or already there), so the
    /// action can happen as it arrives.
    var landsIn: Double {
        guard visible, let f = flight else { return 0 }
        return max(0, f.start + f.duration - CACurrentMediaTime())
    }

    /// `quick`: on the way to a real action, which waits for the landing.
    func fly(to target: CGPoint, preview: Bool = false, quick: Bool = false, then: (() -> Void)? = nil) {
        flushLanding()
        lastActive = CACurrentMediaTime()
        if presence < 0.05 {
            // Appearing: glide in from just beside the target, never from the
            // user's pointer, so it never looks tied to their mouse.
            tip = CGPoint(x: target.x - 150, y: target.y - 90)
            trail = []
            velocity = .zero
        }
        guard flyToTargets else { tip = target; bump(); then?(); return }
        if reduceMotion {
            tip = target
            flight = nil
            if !preview { ripple = Ripple(at: target, start: CACurrentMediaTime(), success: false) }
            if let then { DispatchQueue.main.asyncAfter(deadline: .now() + 0.15, execute: then) }
            bump()
            return
        }
        let d = hypot(target.x - tip.x, target.y - tip.y)
        let mid = CGPoint(x: (tip.x + target.x) / 2, y: (tip.y + target.y) / 2)
        // Normal to the path that points up-screen (smaller y).
        var n = CGVector(dx: -(target.y - tip.y), dy: target.x - tip.x)
        let len = max(hypot(n.dx, n.dy), 0.001)
        n = CGVector(dx: n.dx / len, dy: n.dy / len)
        if n.dy > 0 { n = CGVector(dx: -n.dx, dy: -n.dy) }
        let lift = min(0.22 * d, 110)
        let control = CGPoint(x: mid.x + n.dx * lift, y: mid.y + n.dy * lift)
        let base = !quick ? min(max(d / 900, 0.55), 1.2) : d < 4 ? 0.02 : min(max(d / 4500, 0.18), 0.28)
        let duration = base / max(speedFactor, 0.1)
        flight = Flight(from: tip, control: control, to: target, start: CACurrentMediaTime(),
                        duration: duration, preview: preview, then: then)
        velocity = .zero
        bump()
    }

    /// A flight that is cut short still owes its caller the landing callback.
    private func flushLanding() {
        guard let pending = flight?.then else { return }
        flight?.then = nil
        DispatchQueue.main.async(execute: pending)
    }

    func preview(to target: CGPoint) { fly(to: target, preview: true, quick: true) }

    func cancelPreview() {
        guard previewing || state == .waiting else { return }
        flushLanding()
        flight = nil
        bump()
    }

    /// Guide mode: fly there and hold for 6 s.
    func point(to target: CGPoint) {
        fly(to: target, preview: true)
        holdUntil = CACurrentMediaTime() + 6 + (flight?.duration ?? 0)
    }

    func requestConfirm(id: String, summary: String, countdown: Double, reply: @escaping (Bool) -> Void) {
        let total = max(countdown.isFinite && countdown > 0 ? countdown : 10, 1)
        set(.waiting)
        confirm = Confirm(id: id, summary: summary, total: total, remaining: total, reply: reply)
        onAnnounce?("Palantiri wants to \(summary.lowercased()) in \(Int(total.rounded(.up))) seconds", true)
        bump()
    }

    func answerConfirm(_ yes: Bool) {
        guard let c = confirm else { return }
        confirm = nil
        if !yes { cancelPreview() }
        c.reply(yes)
        set(yes ? .working : .idle)
    }

    /// The session answered or withdrew the confirmation itself: hide the pill without replying.
    func closeConfirm(id: String) {
        guard confirm?.id == id else { return }
        confirm = nil
        if state == .waiting { set(.working) }
        bump()
    }

    func setConfirmHover(_ on: Bool) {
        guard confirm != nil else { return }
        confirm?.hovering = on
        bump()
    }

    func setMicLevel(_ value: Double) { targetLevel = min(max(value, 0), 1) }

    func clearInk() { holdUntil = 0 }

    // MARK: Simulation

    static func pointer() -> CGPoint {
        let p = NSEvent.mouseLocation
        let h = NSScreen.screens.first?.frame.height ?? 0
        return CGPoint(x: p.x, y: h - p.y)
    }

    func bump() { frame &+= 1 }

    func step() {
        let now = CACurrentMediaTime()
        let dt = min(now - lastTick, 0.05)
        lastTick = now
        var moved = false

        // Mic level: fast attack, slow release.
        let k = 1 - exp(-dt / (targetLevel > level ? 0.04 : 0.18))
        if abs(targetLevel - level) > 0.002 { level += (targetLevel - level) * k; moved = true }

        if var f = flight {
            let u = min((now - f.start) / f.duration, 1)
            let e = u < 0.5 ? 4 * u * u * u : 1 - pow(-2 * u + 2, 3) / 2
            let a = 1 - e
            let p = CGPoint(x: a * a * f.from.x + 2 * a * e * f.control.x + e * e * f.to.x,
                            y: a * a * f.from.y + 2 * a * e * f.control.y + e * e * f.to.y)
            let dx = p.x - tip.x
            tilt = max(min(Double(dx) * 3, 40), -40) * sin(.pi * u)
            grow = 0.12 * sin(.pi * u)
            tip = p
            if now - lastTrailSample > 0.022 {
                trail.append(p)
                if trail.count > 12 { trail.removeFirst() }
                lastTrailSample = now
            }
            moved = true
            if u >= 1 {
                trail = []
                tilt = 0
                grow = 0
                if !f.preview { ripple = Ripple(at: f.to, start: now, success: false) }
                let then = f.then
                f.then = nil
                flight = nil
                if let then { DispatchQueue.main.asyncAfter(deadline: .now() + 0.05, execute: then) }
            }
        } else if !trail.isEmpty {
            trail.removeFirst()
            moved = true
        }

        // Presence: shown while acting (flying, working, asking, pointing, a
        // result just in), then fades out after a short linger.
        let busy = flight != nil || confirm != nil || state == .working || state == .waiting || now < holdUntil
            || bubble?.style == .say
        if busy { lastActive = now }
        let want: Double = visible && (busy || now - lastActive < Self.linger) ? 1 : 0
        if abs(want - presence) > 0.001 {
            let rate = want > presence ? 0.12 : 0.35          // quick fade in, gentle fade out
            presence += (want - presence) * (1 - exp(-dt / rate))
            if abs(want - presence) < 0.01 { presence = want }
            moved = true
        }

        if var c = confirm {
            if !c.hovering { c.remaining -= dt }
            confirm = c
            moved = true
            if c.remaining <= 0 { answerConfirm(false) }
        }
        if let r = ripple, now - r.start > 0.6 { ripple = nil; moved = true } else if ripple != nil { moved = true }
        if let s = shakeStart { moved = true; if now - s > 0.4 { shakeStart = nil } }
        if let b = bubble {
            if now > b.fadeAt + 0.4 { bubble = nil }
            moved = true
        }
        // Idle breathing and state effects animate continuously, at a lower rate.
        slowFrames &+= 1
        if !moved, slowFrames % 3 == 0, !reduceMotion, state != .idle || now - stateSince > 2 { moved = true }
        if moved { bump() }
    }
}

// MARK: - Controller (windows)

final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

final class CompanionController {
    let model = CompanionModel()
    private var panels: [CGDirectDisplayID: OverlayPanel] = [:]
    private var timer: Timer?
    private var screenObserver: Any?
    private var lastAnnounce: CFTimeInterval = 0

    /// When true the model may see Palantiri's windows in captures.
    var visibleToCapture = false { didSet { applySharing() } }

    var windowNumbers: [Int] { panels.values.map(\.windowNumber) + attached.map(\.windowNumber) }
    /// Other Palantiri overlays (the Live panel): kept out of captures like the companion.
    private var attached: [NSWindow] = []

    func attach(_ window: NSWindow) {
        attached.append(window)
        applySharing()
    }

    init() {
        model.onAnnounce = { [weak self] text, high in self?.announce(text, high: high) }
    }

    func start() {
        rebuild()
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.rebuild() }
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in self?.tick() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    func setVisible(_ on: Bool) {
        model.visible = on
        for p in panels.values { if on { p.orderFrontRegardless() } else { p.orderOut(nil) } }
    }

    private func rebuild() {
        panels.values.forEach { $0.close() }
        panels = [:]
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        for screen in NSScreen.screens {
            guard let id = screen.displayID else { continue }
            let panel = OverlayPanel(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel],
                                     backing: .buffered, defer: false)
            panel.isOpaque = false
            panel.backgroundColor = .clear
            panel.hasShadow = false
            panel.level = .screenSaver
            panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
            panel.ignoresMouseEvents = true
            panel.isReleasedWhenClosed = false
            panel.hidesOnDeactivate = false
            panel.becomesKeyOnlyIfNeeded = true
            let originTL = CGPoint(x: screen.frame.minX, y: primaryHeight - screen.frame.maxY)
            let root = CompanionOverlay(model: model, displayID: id, origin: originTL, size: screen.frame.size)
            panel.contentView = NSHostingView(rootView: root)
            panel.setFrame(screen.frame, display: false)
            if model.visible { panel.orderFrontRegardless() }
            panels[id] = panel
        }
        applySharing()
    }

    private func applySharing() {
        for p in panels.values { p.sharingType = visibleToCapture ? .readOnly : .none }
        // The Live bar can always be screenshotted. The model still never sees it: Palantiri's
        // own capture leaves its windows out unless "let the model see Palantiri" is on.
        for w in attached { w.sharingType = .readOnly }
    }

    private func tick() {
        guard model.visible else { return }
        model.step()
        let pointer = CompanionModel.pointer()
        for (id, panel) in panels {
            let over = model.pillRects[id].map { $0.insetBy(dx: -2, dy: -2).contains(pointer) } ?? false
            if panel.ignoresMouseEvents == over { panel.ignoresMouseEvents = !over }
        }
        if model.confirm != nil, let id = screenID(containing: model.tip), let panel = panels[id], !panel.isKeyWindow {
            panel.makeKey()
        }
    }

    private func screenID(containing p: CGPoint) -> CGDirectDisplayID? {
        let h = NSScreen.screens.first?.frame.height ?? 0
        let cocoa = CGPoint(x: p.x, y: h - p.y)
        return NSScreen.screens.first { $0.frame.contains(cocoa) }?.displayID
    }

    private func announce(_ text: String, high: Bool) {
        let now = CACurrentMediaTime()
        guard high || now - lastAnnounce > 1.5 else { return }
        lastAnnounce = now
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested, userInfo: [
            .announcement: text,
            .priority: (high ? NSAccessibilityPriorityLevel.high : .medium).rawValue,
        ])
    }
}

extension NSScreen {
    var displayID: CGDirectDisplayID? {
        (deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber).map { CGDirectDisplayID($0.uint32Value) }
    }
}

// MARK: - Views

struct CompanionOverlay: View {
    @ObservedObject var model: CompanionModel
    let displayID: CGDirectDisplayID
    let origin: CGPoint
    let size: CGSize

    private let body_: CGFloat = 34

    var body: some View {
        let _ = model.frame
        let p = CGPoint(x: model.tip.x - origin.x, y: model.tip.y - origin.y)
        let onScreen = p.x > -60 && p.y > -60 && p.x < size.width + 60 && p.y < size.height + 60
        ZStack(alignment: .topLeading) {
            Color.clear
            if onScreen && model.visible && model.presence > 0.01 {
                Group {
                    trail(p)
                    if let r = model.ripple { ripple(r) }
                    orb.position(x: p.x + shakeOffset, y: p.y)
                    pill.position(x: p.x, y: p.y + 22 + (model.confirm != nil ? 17 : 13))
                    if let b = model.bubble, b.style == .say { bubble(b, at: p) }
                }
                .opacity(model.presence)
                .scaleEffect(0.85 + 0.15 * model.presence, anchor: UnitPoint(x: p.x / max(size.width, 1),
                                                                               y: p.y / max(size.height, 1)))
            }
        }
        .frame(width: size.width, height: size.height)
        .accessibilityHidden(model.confirm == nil)
    }

    private var shakeOffset: CGFloat {
        guard let s = model.shakeStart else { return 0 }
        let t = CACurrentMediaTime() - s
        return CGFloat(6 * (1 - t / 0.4) * sin(t / 0.4 * 3 * 2 * .pi))
    }

    private var breathe: CGFloat {
        guard model.state == .idle, !model.reduceMotion, CACurrentMediaTime() - model.stateSince > 2 else { return 1 }
        return 1 + 0.035 * CGFloat(sin(CACurrentMediaTime() * 2 * .pi / 3.6))
    }

    @ViewBuilder private var orb: some View {
        let s = body_ * (1 + CGFloat(model.grow)) * breathe
        ZStack {
            CompanionPointer(tint: model.state.color, size: s)
            if let glyph {
                Image(systemName: glyph)
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(.white)
                    .frame(width: 16, height: 16)
                    .background(Circle().fill(model.state.color))
                    .overlay(Circle().strokeBorder(.black.opacity(0.4), lineWidth: 0.5))
                    .offset(x: s * 0.36, y: s * 0.36)
            }
        }
        .rotationEffect(.degrees(model.tilt))
        .animation(.easeInOut(duration: 0.18), value: model.state)
    }

    private var glyph: String? {
        switch model.state {
        case .waiting, .paused: return "pause.fill"
        case .error: return "exclamationmark"
        case .done: return "checkmark"
        default: return nil
        }
    }

    @ViewBuilder private func trail(_ p: CGPoint) -> some View {
        let n = model.trail.count
        ForEach(Array(model.trail.enumerated()), id: \.offset) { i, q in
            let f = CGFloat(i + 1) / CGFloat(max(n, 1))
            Circle()
                .fill(Theme.brand.opacity(0.5 * Double(f)))
                .frame(width: 1 + 6 * f, height: 1 + 6 * f)
                .position(x: q.x - origin.x, y: q.y - origin.y)
        }
    }

    private func ripple(_ r: CompanionModel.Ripple) -> some View {
        let t = min((CACurrentMediaTime() - r.start) / 0.6, 1)
        let color = r.success ? Theme.success : Theme.brand
        return Circle()
            .strokeBorder(color.opacity(1 - t), lineWidth: 2)
            .frame(width: 12 + 50 * t, height: 12 + 50 * t)
            .position(x: r.at.x - origin.x, y: r.at.y - origin.y)
    }

    @ViewBuilder private var pill: some View {
        Group {
            if let c = model.confirm {
                ConfirmPill(confirm: c, model: model)
            } else if model.state != .idle && !model.text.isEmpty {
                LabelPill(state: model.state, text: model.text) { model.onStop?() }
            }
        }
        .background(GeometryReader { g in
            Color.clear.preference(key: PillFrameKey.self, value: g.frame(in: .global))
        })
        .onPreferenceChange(PillFrameKey.self) { rect in
            model.pillRects[displayID] = rect.isEmpty ? nil : rect.offsetBy(dx: origin.x, dy: origin.y)
        }
    }

    @ViewBuilder private func bubble(_ b: CompanionModel.Bubble, at p: CGPoint) -> some View {
        let now = CACurrentMediaTime()
        let typed = b.style == .transcript ? b.text.count
            : min(b.text.count, Int((now - b.start) / min(0.022, 0.9 / Double(max(b.text.count, 1)))))
        let fade = b.fadeAt.isFinite ? max(0, min(1, (now - b.fadeAt) / 0.4)) : 0
        let flip = p.x + 16 + 260 > size.width
        SpeechBubble(text: String(b.text.prefix(typed)), transcript: b.style == .transcript, tailLeft: !flip)
            .frame(maxWidth: 260, alignment: flip ? .trailing : .leading)
            .fixedSize(horizontal: false, vertical: true)
            .opacity(1 - fade)
            .offset(y: -6 * fade)
            .position(x: flip ? p.x - 16 - 130 : p.x + 16 + 130, y: p.y - 6)
    }
}

private struct PillFrameKey: PreferenceKey {
    static var defaultValue: CGRect = .zero
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
        let n = nextValue()
        if !n.isEmpty { value = n }
    }
}

/// A dark capsule with a hairline edge: the overlay's surface.
struct OverlayCapsule: ViewModifier {
    func body(content: Content) -> some View {
        content
            .background(Capsule().fill(.ultraThinMaterial))
            .background(Capsule().fill(Theme.black.opacity(0.72)))
            .overlay(Capsule().strokeBorder(.white.opacity(0.12), lineWidth: 0.5))
            .shadow(color: .black.opacity(0.35), radius: 10, y: 4)
            .environment(\.colorScheme, .dark)
    }
}

struct LabelPill: View {
    let state: CompanionState
    let text: String
    let stop: () -> Void
    @State private var pulse = false

    var body: some View {
        HStack(spacing: 7) {
            Circle().fill(state.color).frame(width: 7, height: 7)
                .opacity(state == .listening && pulse ? 0.35 : 1)
                .animation(state == .listening ? .easeInOut(duration: 0.6).repeatForever() : .default, value: pulse)
            Text(text)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(Theme.text)
                .lineLimit(1)
            if state == .thinking || state == .working || state == .listening || state == .waiting {
                Button(action: stop) {
                    Image(systemName: "stop.fill").font(.system(size: 7, weight: .bold))
                        .foregroundStyle(Theme.text)
                        .frame(width: 18, height: 18)
                        .background(Circle().fill(.white.opacity(0.14)))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Stop task")
            }
        }
        .padding(.leading, 10)
        .padding(.trailing, 4)
        .frame(height: 26)
        .modifier(OverlayCapsule())
        .fixedSize()
        .onAppear { pulse = true }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Palantiri, \(text)")
    }
}

struct ConfirmPill: View {
    let confirm: CompanionModel.Confirm
    let model: CompanionModel

    var body: some View {
        let fraction = max(confirm.remaining / confirm.total, 0)
        let secs = Int(max(confirm.remaining, 0).rounded(.up))
        HStack(spacing: 10) {
            ZStack {
                Circle().stroke(Theme.warning.opacity(confirm.hovering ? 0.35 : 0.18), lineWidth: 2.5)
                Circle().trim(from: 0, to: fraction)
                    .stroke(Theme.warning, style: StrokeStyle(lineWidth: 2.5, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                Text("\(secs)").font(.system(size: 10, weight: .semibold).monospacedDigit())
                    .foregroundStyle(Theme.text)
            }
            .frame(width: 22, height: 22)
            VStack(alignment: .leading, spacing: 0) {
                Text(confirm.summary).font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text)
                    .lineLimit(1)
                Text(confirm.hovering ? "Paused while you look" : "in \(secs) s")
                    .font(.system(size: 10)).foregroundStyle(Theme.text2)
            }
            Rectangle().fill(.white.opacity(0.14)).frame(width: 0.5, height: 18)
            Button("Cancel") { model.answerConfirm(false) }
                .buttonStyle(PillButton(prominent: false))
                .keyboardShortcut(.cancelAction)
            Button("Now") { model.answerConfirm(true) }
                .buttonStyle(PillButton(prominent: true))
                .keyboardShortcut(.defaultAction)
        }
        .padding(.leading, 8)
        .padding(.trailing, 5)
        .frame(height: 34)
        .modifier(OverlayCapsule())
        .fixedSize()
        .onHover { model.setConfirmHover($0) }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Palantiri wants to \(confirm.summary.lowercased()) in \(secs) seconds")
        .accessibilityAction(named: "Cancel") { model.answerConfirm(false) }
        .accessibilityAction(named: "Do it now") { model.answerConfirm(true) }
    }
}

struct PillButton: ButtonStyle {
    var prominent: Bool
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .semibold))
            .foregroundStyle(prominent ? .white : Theme.text)
            .padding(.horizontal, 11)
            .frame(height: 24)
            .background(Capsule().fill(prominent ? Theme.brandDeep : .white.opacity(0.1)))
            .opacity(configuration.isPressed ? 0.75 : 1)
    }
}

struct SpeechBubble: View {
    let text: String
    let transcript: Bool
    let tailLeft: Bool
    @State private var caret = true

    var body: some View {
        (Text(text) + Text(transcript && caret ? "▏" : " ").foregroundColor(Theme.brand))
            .font(.system(size: 13, weight: transcript ? .regular : .medium))
            .foregroundStyle(transcript ? Theme.text2 : Theme.text)
            .lineLimit(4)
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.ultraThinMaterial))
            .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Theme.black.opacity(0.7)))
            .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(.white.opacity(0.12), lineWidth: 0.5))
            .shadow(color: .black.opacity(0.35), radius: 12, y: 5)
            .environment(\.colorScheme, .dark)
            .onAppear {
                guard transcript else { return }
                withAnimation(.easeInOut(duration: 0.5).repeatForever()) { caret.toggle() }
            }
            .accessibilityHidden(true)
    }
}

// MARK: - Pointer

/// The companion's own pointer: a soft white arrow with a tinted glow. Its tip
/// sits at the centre of the frame, which is where the companion is aimed.
/// (The orb is the app's logo, so it is not used as a cursor.)
struct CompanionPointer: View {
    let tint: Color
    let size: CGFloat

    var body: some View {
        let h = size * 0.62
        let w = h * 0.72
        ZStack {
            PointerArrow()
                .fill(tint.opacity(0.35))
                .frame(width: w, height: h)
                .blur(radius: 3)
            PointerArrow()
                .fill(LinearGradient(colors: [.white, Color(white: 0.86)], startPoint: .top, endPoint: .bottom))
                .frame(width: w, height: h)
                .overlay(PointerArrow().stroke(tint.opacity(0.9), lineWidth: 1.2))
                .shadow(color: .black.opacity(0.35), radius: 2, y: 1)
        }
        // The arrow's tip (its top-left corner) lands on the frame's centre.
        .position(x: size / 2 + w / 2, y: size / 2 + h / 2)
        .frame(width: size, height: size)
    }
}

/// A classic pointer silhouette with slightly rounded joins, drawn in a unit box.
struct PointerArrow: Shape {
    func path(in r: CGRect) -> Path {
        func p(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: r.minX + x * r.width, y: r.minY + y * r.height) }
        var path = Path()
        path.move(to: p(0, 0))
        path.addLine(to: p(0, 0.80))
        path.addLine(to: p(0.27, 0.60))
        path.addLine(to: p(0.46, 1.0))
        path.addLine(to: p(0.62, 0.93))
        path.addLine(to: p(0.44, 0.55))
        path.addLine(to: p(0.80, 0.55))
        path.closeSubpath()
        return path
    }
}
