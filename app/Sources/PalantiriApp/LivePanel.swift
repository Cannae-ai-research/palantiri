import AppKit
import PalantiriCore
import PalantiriOrb
import SwiftUI

// The floating Live panel: a small black-glass bar under the menu bar that
// ⌃Space shows and hides. While open in Voice mode Palantiri listens all the
// time; the panel shows what it hears, what it is doing and what it says.

/// Borderless, non-activating: it floats over every app (and full-screen
/// spaces) and takes the keyboard only when the user clicks its field.
final class LivePanelWindow: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
    /// In notch mode the panel covers the menu bar around the notch: never pushed below it.
    var allowsMenuBar = false
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect {
        allowsMenuBar ? frameRect : super.constrainFrameRect(frameRect, to: screen)
    }
}

/// The camera notch of the screen the panel is on (nil: no notch, a floating panel).
final class NotchLayout: ObservableObject {
    /// The notch's size in points, and the panel's width around it.
    @Published var notch: CGSize?
    static let wing: CGFloat = 196            // the panel's part on each side of the notch
    static let compactWing: CGFloat = 92      // paused: just the orb on one side, Start on the other
    /// Bumped on every open / close: the view grows out of the notch, or back into it.
    @Published var opens = 0
    @Published var closes = 0
    static let closeSeconds = 0.24

    var width: CGFloat? { notch.map { $0.width + 2 * Self.wing } }

    /// The notch rectangle (global AppKit coordinates) of a screen, if it has one.
    static func notchRect(of screen: NSScreen) -> NSRect? {
        guard screen.safeAreaInsets.top > 0, let left = screen.auxiliaryTopLeftArea,
              let right = screen.auxiliaryTopRightArea else { return nil }
        let h = screen.safeAreaInsets.top
        let x = left.maxX, w = right.minX - left.maxX
        guard w > 40 else { return nil }
        return NSRect(x: x, y: screen.frame.maxY - h, width: w, height: h)
    }
}

final class LivePanelController: NSObject, NSWindowDelegate {
    static let width: CGFloat = 420
    private let app: AppState
    private let defaults: UserDefaults
    let panel: LivePanelWindow
    private var anchor: PanelAnchor
    private var height: CGFloat = 108
    private var settingFrame = false
    private var snapWork: DispatchWorkItem?
    private var shrinkWork: DispatchWorkItem?
    let layout = NotchLayout()
    private var currentWidth: CGFloat { layout.width ?? Self.width }

    var windowNumber: Int { panel.windowNumber }

    init(app: AppState, defaults: UserDefaults) {
        self.app = app
        self.defaults = defaults
        anchor = PanelAnchor(rawValue: defaults.string(forKey: "livePanelAnchor") ?? "") ?? .center
        panel = LivePanelWindow(contentRect: NSRect(x: 0, y: 0, width: Self.width, height: height),
                                styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        super.init()
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.isMovable = true
        panel.delegate = self
        let root = LivePanelView(onHeight: { [weak self] h in self?.resize(to: h) })
            .environmentObject(app).environmentObject(layout)
        let host = NSHostingView(rootView: root)
        host.sizingOptions = []
        panel.contentView = host
    }

    var isVisible: Bool { panel.isVisible }

    /// Shows the panel at its anchor. `focus` makes it key so the field takes typing
    /// (Typing mode); in Voice mode the user's app keeps the keyboard.
    func show(focus: Bool) {
        hideWork?.cancel()
        hideWork = nil
        if !panel.isVisible {
            var target = NSScreen.screens.first { $0.frame.contains(NSEvent.mouseLocation) } ?? NSScreen.main
            // Screenshots (`PALANTIRI_PANEL_ON_NOTCH=1`): the screen with the notch, wherever the pointer is.
            if ProcessInfo.processInfo.environment["PALANTIRI_PANEL_ON_NOTCH"] == "1",
               let notched = NSScreen.screens.first(where: { NotchLayout.notchRect(of: $0) != nil }) {
                target = notched
            }
            // Screenshots (`PALANTIRI_PANEL_ON_NOTCH=0`): a screen without a notch (the floating bar).
            if ProcessInfo.processInfo.environment["PALANTIRI_PANEL_ON_NOTCH"] == "0",
               let plain = NSScreen.screens.first(where: { NotchLayout.notchRect(of: $0) == nil }) {
                target = plain
            }
            useNotch(of: target)
            place(animate: false)
            if notchRect != nil { layout.opens += 1 }
        }
        panel.orderFrontRegardless()
        if focus { panel.makeKey() }
    }

    private var hideWork: DispatchWorkItem?

    func hide() {
        guard notchRect != nil, panel.isVisible else { panel.orderOut(nil); return }
        // Back into the notch first, then gone.
        layout.closes += 1
        hideWork?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.panel.orderOut(nil) }
        hideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + NotchLayout.closeSeconds, execute: work)
    }

    // MARK: Size and position

    /// Notch mode on a screen with a camera notch; the floating panel elsewhere.
    private func useNotch(of screen: NSScreen?) {
        let rect = screen.flatMap(NotchLayout.notchRect)
        layout.notch = rect?.size
        // Both layouts follow the app's look (Dark: black like the notch; Light: white).
        panel.appearance = nil
        panel.allowsMenuBar = rect != nil
        panel.isMovable = rect == nil
        panel.hasShadow = rect == nil
        notchRect = rect
    }

    private var notchRect: NSRect?

    private func resize(to h: CGFloat) {
        let h = max(ceil(h), notchRect.map { $0.height } ?? 60)
        // The newest height always wins: a pending shrink must not cut content that grew back.
        shrinkWork?.cancel()
        guard abs(h - height) > 0.5 else { return }
        if h > height {
            apply(height: h)
        } else {
            // Let the content's own animation finish before the window shrinks.
            let work = DispatchWorkItem { [weak self] in self?.apply(height: h) }
            shrinkWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.28, execute: work)
        }
    }

    private func apply(height h: CGFloat) {
        height = h
        let f = panel.frame
        setFrame(NSRect(x: f.minX, y: f.maxY - h, width: currentWidth, height: h), animate: false)
        panel.invalidateShadow()
    }

    private var screen: NSScreen? {
        panel.screen ?? NSScreen.screens.first { $0.frame.contains(NSEvent.mouseLocation) } ?? NSScreen.main
    }

    private func place(animate: Bool) {
        if let n = notchRect, let screen {
            // Grows out of the notch: flush with the top of the screen, centred on it.
            let w = currentWidth
            setFrame(NSRect(x: n.midX - w / 2, y: screen.frame.maxY - height, width: w, height: height), animate: animate)
            return
        }
        guard let screen, case let vf = screen.visibleFrame else { return }
        // Always below the menu bar, even while it is hidden (a full-screen app): when it comes
        // back it must never cover the bar's top row.
        let menuBar = max(NSStatusBar.system.thickness, screen.safeAreaInsets.top)
        let top = min(vf.maxY, screen.frame.maxY - menuBar)
        let o = anchor.origin(width: Double(Self.width), height: Double(height), visibleMinX: Double(vf.minX),
                              visibleMaxX: Double(vf.maxX), visibleMaxY: Double(top))
        setFrame(NSRect(x: o.x, y: o.y, width: Double(Self.width), height: Double(height)), animate: animate)
    }

    private func setFrame(_ r: NSRect, animate: Bool) {
        settingFrame = true
        panel.setFrame(r, display: true, animate: animate)
        settingFrame = false
    }

    /// After the user drags the panel, it settles at the nearest top anchor.
    func windowDidMove(_ notification: Notification) {
        guard !settingFrame, notchRect == nil else { return }
        scheduleSnap()
    }

    private func scheduleSnap() {
        snapWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            if NSEvent.pressedMouseButtons != 0 { self.scheduleSnap(); return }
            guard let vf = self.screen?.visibleFrame else { return }
            self.anchor = PanelAnchor.nearest(midX: Double(self.panel.frame.midX), minX: Double(vf.minX), maxX: Double(vf.maxX))
            self.defaults.set(self.anchor.rawValue, forKey: "livePanelAnchor")
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.22
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                self.place(animate: true)
            }
        }
        snapWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12, execute: work)
    }
}

// MARK: - View

struct LivePanelView: View {
    @Environment(\.colorScheme) private var scheme
    @EnvironmentObject var app: AppState
    @EnvironmentObject var layout: NotchLayout
    var onHeight: (CGFloat) -> Void
    @State private var text = ""
    @State private var replyHidden = false
    @State private var replyGen = 0
    @FocusState private var fieldFocused: Bool
    @State private var notchOpen = false
    @Namespace private var notchSpace
    @State private var contentHeight: CGFloat = 0

    private static let radius: CGFloat = 18

    /// What Palantiri is saying: the live reply, or a typed request's answer.
    private var reply: String {
        if !app.liveReply.isEmpty { return app.liveReply }
        return app.answerIsProblem ? "" : app.answer ?? ""
    }

    private var busy: Bool { app.label.isActive && app.label != .listening }

    /// The text box shows only when the user picked the keyboard (or the
    /// microphone is unavailable). Paused or not, the mic icon hides it.
    private var showsField: Bool { app.typingShown }

    /// Anything to show under the notch row (captions, an error, the text box).
    private var hasBelow: Bool {
        !app.liveHeard.isEmpty || !(reply.isEmpty || replyHidden) || app.liveError != nil || showsField
    }

    var body: some View {
        if let notch = layout.notch {
            notchBody(notch)
        } else {
            floatingBody
        }
    }

    // MARK: Notch

    /// Out of the notch: status left of it, controls right of it, the rest below,
    /// all in black so it reads as the notch growing.
    private func notchBody(_ notch: CGSize) -> some View {
        let w = notch.width + 2 * NotchLayout.wing
        // Paused: a slim pill around the notch with only the orb and Start.
        let compact = app.paused
        let compactW = notch.width + 2 * NotchLayout.compactWing
        let openW = compact ? compactW : w
        let openH = compact ? notch.height : max(contentHeight, notch.height)
        // The black shape grows from the notch's own size to the panel's; the
        // content fades in as it does (and the reverse on close).
        let shapeW = notchOpen ? openW : notch.width
        let shapeH = notchOpen ? openH : notch.height
        let radius: CGFloat = notchOpen ? (compact ? 14 : 22) : 10
        return Group {
            if compact {
                compactContent(notch, width: compactW)
                    .transition(.opacity.animation(.easeOut(duration: 0.12)))
            } else {
                notchContent(notch, width: w)
                    .transition(.asymmetric(insertion: .opacity.animation(.easeOut(duration: 0.22).delay(0.1)),
                                            removal: .opacity.animation(.easeIn(duration: 0.1))))
            }
        }
            .opacity(notchOpen ? 1 : 0)
            .scaleEffect(notchOpen ? 1 : 0.92, anchor: .top)
            .frame(width: w, height: compact ? notch.height : max(contentHeight, notch.height), alignment: .top)
            .background(alignment: .top) {
                NotchShape(radius: radius).fill(Theme.black).frame(width: shapeW, height: shapeH)
            }
            .mask(alignment: .top) {
                NotchShape(radius: radius).frame(width: shapeW, height: shapeH)
            }
            .frame(maxHeight: .infinity, alignment: .top)
            .animation(.spring(response: 0.42, dampingFraction: 0.82), value: compact)
            .animation(.spring(response: 0.36, dampingFraction: 0.86), value: contentHeight)
            .onChange(of: layout.opens) {
                notchOpen = false
                DispatchQueue.main.async {
                    withAnimation(.spring(response: 0.42, dampingFraction: 0.8)) { notchOpen = true }
                }
            }
            .onChange(of: layout.closes) {
                withAnimation(.easeIn(duration: NotchLayout.closeSeconds)) { notchOpen = false }
            }
            .onAppear {
                if layout.opens > 0 && !notchOpen {
                    withAnimation(.spring(response: 0.42, dampingFraction: 0.8)) { notchOpen = true }
                }
            }
    }

    /// Paused: the orb and its grey dot on the left of the notch, Start on the right.
    private func compactContent(_ notch: CGSize, width cw: CGFloat) -> some View {
        HStack(spacing: 0) {
            HStack(spacing: 7) {
                OrbView(state: app.uiOrb, radius: 0.92)
                    .frame(width: 20, height: 20)
                    .matchedGeometryEffect(id: "orb", in: notchSpace)
                    .accessibilityHidden(true)
                Circle().fill(statusColor).frame(width: 5, height: 5)
                    .matchedGeometryEffect(id: "dot", in: notchSpace)
                Spacer(minLength: 0)
            }
            .padding(.leading, 14)
            .frame(width: NotchLayout.compactWing, height: notch.height)
            Color.clear.frame(width: notch.width, height: notch.height)     // the camera
            HStack(spacing: 0) {
                Spacer(minLength: 0)
                StopStartButton(busy: false)
                    .matchedGeometryEffect(id: "stop", in: notchSpace)
            }
            .padding(.trailing, 8)
            .frame(width: NotchLayout.compactWing, height: notch.height)
        }
        .frame(width: cw, height: notch.height)
        .background(GeometryReader { g in
            Color.clear.preference(key: PanelHeightKey.self, value: g.size.height)
        })
        .onPreferenceChange(PanelHeightKey.self) {
            guard layout.notch != nil, app.paused else { return }
            onHeight($0)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Palantiri is paused")
    }

    private func notchContent(_ notch: CGSize, width w: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 0) {
                HStack(spacing: 8) {
                    OrbView(state: app.uiOrb, radius: 0.92)
                        .frame(width: 20, height: 20)
                        .matchedGeometryEffect(id: "orb", in: notchSpace)
                        .accessibilityHidden(true)
                    Circle().fill(statusColor).frame(width: 5, height: 5)
                        .matchedGeometryEffect(id: "dot", in: notchSpace)
                    Text(app.panelStatus)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(Theme.text2)
                        .lineLimit(1).truncationMode(.tail)
                        .contentTransition(.opacity)
                    Spacer(minLength: 0)
                }
                .padding(.leading, 18)
                .frame(width: NotchLayout.wing, height: notch.height)
                .animation(Theme.quick, value: app.panelStatus)
                Color.clear.frame(width: notch.width, height: notch.height)     // the camera
                HStack(spacing: 6) {
                    Spacer(minLength: 0)
                    controls
                }
                .padding(.trailing, 14)
                .frame(width: NotchLayout.wing, height: notch.height)
            }
            if hasBelow {
                VStack(alignment: .leading, spacing: 10) {
                    captions
                    if let error = app.liveError { errorRow(error) }
                    if showsField { field }
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .padding(.bottom, 14)
            } else {
                Color.clear.frame(height: 6)            // a little air under the controls
            }
        }
        .frame(width: w, alignment: .top)
        .fixedSize(horizontal: false, vertical: true)       // its own height, whatever the window's
        .background(GeometryReader { g in
            Color.clear.preference(key: PanelHeightKey.self, value: g.size.height)
        })
        .onPreferenceChange(PanelHeightKey.self) {
            guard layout.notch != nil, !app.paused else { return }
            contentHeight = $0
            onHeight($0)
        }
        .animation(Theme.spring, value: app.liveHeard.isEmpty)
        .animation(Theme.spring, value: reply.isEmpty || replyHidden)
        .animation(Theme.spring, value: app.liveError)
        .onChange(of: reply) { scheduleCollapse(reset: true) }
        .onChange(of: app.speaking) { if !app.speaking { scheduleCollapse(reset: false) } }
        .onChange(of: busy) { if !busy { scheduleCollapse(reset: false) } }
        .onChange(of: app.panelFocus) { DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { fieldFocused = true } }
        .onAppear { if !app.panelVoice { fieldFocused = true } }
    }

    /// Talk back, Voice/Typing and Stop (shared by both layouts).
    @ViewBuilder private var controls: some View {
        PanelIconButton(symbol: app.voiceOn ? "speaker.wave.2.fill" : "speaker.slash",
                        on: app.voiceOn,
                        help: app.voiceOn ? "Talk back is on: Palantiri answers out loud" : "Talk back is off: replies are written only") {
            app.voiceOn.toggle()
        }
        .accessibilityLabel(app.voiceOn ? "Turn talk back off" : "Turn talk back on")
        ModeToggle()
        StopStartButton(busy: busy)
            .matchedGeometryEffect(id: "stop", in: notchSpace, isSource: layout.notch != nil)
    }

    // MARK: Floating

    private var floatingBody: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            captions
            if let error = app.liveError { errorRow(error) }
            if showsField { field }
        }
        .padding(.horizontal, 14)
        .padding(.top, 12)
        .padding(.bottom, 12)
        .frame(width: LivePanelController.width, alignment: .top)
        .background(glass)
        .clipShape(RoundedRectangle(cornerRadius: Self.radius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: Self.radius, style: .continuous)
            .strokeBorder(Color.white.opacity(0.09), lineWidth: 0.5))
        .background(GeometryReader { g in
            Color.clear.preference(key: PanelHeightKey.self, value: g.size.height)
        })
        .onPreferenceChange(PanelHeightKey.self) { if layout.notch == nil { onHeight($0) } }
        .frame(maxHeight: .infinity, alignment: .top)
        .environment(\.colorScheme, scheme)
        .animation(Theme.spring, value: app.liveHeard.isEmpty)
        .animation(Theme.spring, value: reply.isEmpty || replyHidden)
        .animation(Theme.spring, value: app.liveError)
        .onChange(of: reply) { scheduleCollapse(reset: true) }
        .onChange(of: app.speaking) { if !app.speaking { scheduleCollapse(reset: false) } }
        .onChange(of: busy) { if !busy { scheduleCollapse(reset: false) } }
        .onChange(of: app.panelFocus) { DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { fieldFocused = true } }
        .onAppear { if !app.panelVoice { fieldFocused = true } }
    }

    private var glass: some View {
        ZStack {
            Rectangle().fill(.ultraThinMaterial)
            Theme.black.opacity(0.92)
            // A faint brand glow along the top edge while Palantiri listens or speaks.
            LinearGradient(colors: [Theme.brand.opacity(app.liveOn || app.speaking ? 0.10 : 0), .clear],
                           startPoint: .top, endPoint: .center)
                .animation(Theme.quick, value: app.liveOn || app.speaking)
        }
        .overlay(WindowDragArea())
    }

    // MARK: Header

    private var header: some View {
        HStack(spacing: 10) {
            OrbView(state: app.uiOrb, radius: 0.92)
                .frame(width: 28, height: 28)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                Text("Palantiri").font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Theme.text)
                HStack(spacing: 5) {
                    Circle().fill(statusColor).frame(width: 5, height: 5)
                    Text(app.panelStatus)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(Theme.text2)
                        .lineLimit(1).truncationMode(.tail)
                        .contentTransition(.opacity)
                }
                .animation(Theme.quick, value: app.panelStatus)
            }
            .allowsHitTesting(false)
            Spacer(minLength: 6)
            PanelIconButton(symbol: app.voiceOn ? "speaker.wave.2.fill" : "speaker.slash",
                            on: app.voiceOn,
                            help: app.voiceOn ? "Talk back is on: Palantiri answers out loud" : "Talk back is off: replies are written only") {
                app.voiceOn.toggle()
            }
            .accessibilityLabel(app.voiceOn ? "Turn talk back off" : "Turn talk back on")
            ModeToggle()
            StopStartButton(busy: busy)
        }
    }

    private var statusColor: Color {
        if app.liveError != nil { return Theme.warning }
        switch app.label {
        case .working, .thinking: return Theme.brand
        case .waiting, .paused: return Theme.warning
        case .error: return Theme.danger
        default: return app.liveOn ? Theme.success : Theme.text3
        }
    }

    // MARK: Captions

    @ViewBuilder private var captions: some View {
        let showReply = !reply.isEmpty && !replyHidden
        if !app.liveHeard.isEmpty || showReply {
            VStack(alignment: .leading, spacing: 6) {
                if !app.liveHeard.isEmpty {
                    Text(app.liveHeard)
                        .font(.system(size: 13))
                        .foregroundStyle(Theme.text2)
                        .lineLimit(3)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .accessibilityLabel("You said: \(app.liveHeard)")
                        .transition(.opacity)
                }
                if showReply {
                    Text(reply)
                        .font(.system(size: 14.5, weight: .medium))
                        .foregroundStyle(Theme.text)
                        .lineLimit(6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .accessibilityLabel("Palantiri: \(reply)")
                        .transition(.opacity.combined(with: .move(edge: .top)))
                }
            }
            .textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 2)
            .transition(.opacity)
        }
    }

    private func scheduleCollapse(reset: Bool) {
        if reset { replyHidden = false }
        replyGen += 1
        let gen = replyGen
        let seconds = 4 + min(Double(reply.count) * 0.04, 6)
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds) {
            guard gen == replyGen, !app.speaking, !busy else { return }
            withAnimation(Theme.spring) { replyHidden = true }
        }
    }

    // MARK: Error

    private func errorRow(_ error: String) -> some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 11)).foregroundStyle(Theme.warning)
                .padding(.top, 2)
            VStack(alignment: .leading, spacing: 3) {
                Text(error).font(.system(size: 12)).foregroundStyle(Theme.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Text("Typed requests still work.").font(.system(size: 11)).foregroundStyle(Theme.text3)
            }
            Spacer(minLength: 6)
            Button(app.liveErrorAction, action: app.fixLiveError)
                .buttonStyle(PrimaryButtonStyle(compact: true))
                .fixedSize()
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 11, style: .continuous).fill(Theme.warning.opacity(0.08)))
        .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).strokeBorder(Theme.warning.opacity(0.22), lineWidth: 0.5))
        .transition(.opacity.combined(with: .move(edge: .top)))
    }

    // MARK: Field

    private var placeholder: String {
        if app.liveOn { return "Type to Palantiri…" }
        return "Type a request…"
    }

    private var field: some View {
        HStack(spacing: 8) {
            TextField("", text: $text, prompt: Text(placeholder).foregroundColor(Theme.text3))
                .textFieldStyle(.plain)
                .font(.system(size: 13.5))
                .foregroundStyle(Theme.text)
                .focused($fieldFocused)
                .onSubmit(send)
            Button(action: send) {
                Image(systemName: "arrow.up")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(text.isEmpty ? Theme.text3 : Theme.black)
                    .frame(width: 24, height: 24)
                    .background(Circle().fill(text.isEmpty ? Theme.raisedHover : Theme.text))
            }
            .buttonStyle(.plain)
            .disabled(text.trimmingCharacters(in: .whitespaces).isEmpty)
            .accessibilityLabel("Send")
        }
        .padding(.leading, 12)
        .padding(.trailing, 5)
        .frame(height: 34)
        .background(Capsule().fill(Theme.raised))
        .overlay(Capsule().strokeBorder(fieldFocused ? Theme.brand.opacity(0.45) : Theme.hairline,
                                        lineWidth: fieldFocused ? 1 : 0.5))
        .animation(Theme.quick, value: fieldFocused)
    }

    private func send() {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        text = ""
        app.liveHeard = t
        app.liveReply = ""
        app.sayToLive(t)
    }
}

/// Stop pauses Palantiri (no listening, no screen) and becomes Start.
private struct StopStartButton: View {
    @EnvironmentObject var app: AppState
    var busy: Bool

    var body: some View {
        let paused = app.paused
        Button(action: paused ? app.panelResume : app.panelStop) {
            HStack(spacing: 4) {
                Image(systemName: paused ? "play.fill" : "stop.fill").font(.system(size: 8.5, weight: .bold))
                Text(paused ? "Start" : "Stop").font(.system(size: 11.5, weight: .semibold))
            }
            .foregroundStyle(paused || busy || app.speaking ? Color.white : Theme.text2)
            .padding(.horizontal, 9)
            .frame(height: 24)
            .background(Capsule().fill(paused ? Theme.brandDeep
                                       : (busy || app.speaking ? Theme.danger.opacity(0.75) : Theme.raisedHover)))
            .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(paused ? "Turn Palantiri back on: it listens and sees the screen again"
                     : "Stop Palantiri: it stops working, listening and watching the screen until you start it again")
        .accessibilityLabel(paused ? "Start" : "Stop")
        .animation(Theme.quick, value: paused)
    }
}

/// The notch, grown: square top corners against the screen edge, rounded bottom ones.
struct NotchShape: Shape {
    var radius: CGFloat
    func path(in r: CGRect) -> Path {
        var p = Path()
        let rr = min(radius, r.height / 2, r.width / 2)
        p.move(to: CGPoint(x: r.minX, y: r.minY))
        p.addLine(to: CGPoint(x: r.maxX, y: r.minY))
        p.addLine(to: CGPoint(x: r.maxX, y: r.maxY - rr))
        p.addQuadCurve(to: CGPoint(x: r.maxX - rr, y: r.maxY), control: CGPoint(x: r.maxX, y: r.maxY))
        p.addLine(to: CGPoint(x: r.minX + rr, y: r.maxY))
        p.addQuadCurve(to: CGPoint(x: r.minX, y: r.maxY - rr), control: CGPoint(x: r.minX, y: r.maxY))
        p.closeSubpath()
        return p
    }
}

/// Voice ⇄ Typing (⌘D).
private struct ModeToggle: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        HStack(spacing: 0) {
            segment("mic.fill", selected: !app.typingShown, help: "Talk to Palantiri (⌘D)") { app.setPanelVoice(true) }
            segment("keyboard", selected: app.typingShown, help: "Type to Palantiri: Live keeps listening (⌘D)") { app.setPanelVoice(false) }
        }
        .padding(2)
        .background(Capsule().fill(Theme.raised))
        .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
        .background(
            Button("") { app.setPanelVoice(app.typingShown) }
                .keyboardShortcut("d", modifiers: .command)
                .opacity(0).allowsHitTesting(false).accessibilityHidden(true)
        )
        .accessibilityElement(children: .contain)
        .accessibilityLabel(app.typingShown ? "Typing to Live" : "Talking to Live")
    }

    private func segment(_ symbol: String, selected: Bool, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundStyle(selected ? Color.white : Theme.text3)
                .frame(width: 26, height: 20)
                .background(Capsule().fill(selected ? Theme.brandDeep : .clear))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(help)
        .animation(Theme.quick, value: selected)
    }
}

private struct PanelIconButton: View {
    let symbol: String
    let on: Bool
    let help: String
    let action: () -> Void
    @State private var hover = false

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(on ? Theme.text : Theme.text3)
                .frame(width: 26, height: 24)
                .background(Capsule().fill(hover ? Theme.raisedHover : Theme.raised))
                .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .help(help)
    }
}

private struct PanelHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

/// Dragging the panel's background moves the window.
private struct WindowDragArea: NSViewRepresentable {
    final class DragView: NSView {
        override func mouseDown(with event: NSEvent) { window?.performDrag(with: event) }
        override var mouseDownCanMoveWindow: Bool { true }
    }

    func makeNSView(context: Context) -> NSView { DragView() }
    func updateNSView(_ nsView: NSView, context: Context) {}
}
