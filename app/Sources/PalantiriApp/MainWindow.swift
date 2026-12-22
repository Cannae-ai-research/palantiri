import AppKit
import PalantiriClient
import PalantiriCore
import PalantiriOrb
import SwiftUI

/// Palantiri's main window: a black sidebar and a starfield stage with the
/// glowing title, or the running task's cards, above a wide ask bar.
struct MainView: View {
    @EnvironmentObject var app: AppState
    /// The sidebar's width at the normal window size, set by dragging its edge.
    @AppStorage("sidebarWidth") private var sidebarBase: Double = 250
    @State private var dragStart: Double?
    static let sidebarRange: ClosedRange<Double> = 200...380

    /// How much everything grows with the window: 1 at the default size, up to 1.7 in full screen.
    static func scale(_ size: CGSize) -> CGFloat {
        min(max(min((size.width - Stage.sidebar) / 830, size.height / 720), 1), 1.7)
    }

    /// The sidebar's edge: drag to resize (the resize cursor shows), double-click to reset.
    private func resizeHandle(scale s: CGFloat) -> some View {
        Color.clear
            .frame(width: 9)
            .contentShape(Rectangle())
            .onHover { inside in
                if inside { NSCursor.resizeLeftRight.push() } else if dragStart == nil { NSCursor.pop() }
            }
            .gesture(
                DragGesture(minimumDistance: 1, coordinateSpace: .global)
                    .onChanged { v in
                        let start = dragStart ?? sidebarBase
                        dragStart = start
                        NSCursor.resizeLeftRight.set()
                        sidebarBase = min(max(start + Double(v.translation.width / s), Self.sidebarRange.lowerBound),
                                          Self.sidebarRange.upperBound)
                    }
                    .onEnded { _ in dragStart = nil; NSCursor.arrow.set() }
            )
            .onTapGesture(count: 2) { withAnimation(Theme.spring) { sidebarBase = 250 } }
            .help("Drag to resize the sidebar. Double-click to reset.")
    }

    var body: some View {
        GeometryReader { geo in
            let stage = Self.scale(geo.size)
            // The sidebar grows far less than the stage: 40% as much (about 1.15× in full screen).
            let s = 1 + (stage - 1) * 0.4
            HStack(spacing: 0) {
                // Laid out at its normal size, then scaled as a whole: text, icons and rows together.
                let base = CGFloat(min(max(sidebarBase, Self.sidebarRange.lowerBound), Self.sidebarRange.upperBound))
                Sidebar()
                    .frame(width: base, height: geo.size.height / s)
                    .scaleEffect(s, anchor: .topLeading)
                    .frame(width: base * s, height: geo.size.height, alignment: .topLeading)
                Hairline(vertical: true)
                    .overlay(resizeHandle(scale: s))
                Stage(scale: stage, sidebarWidth: base * s)
            }
        }
        .background(Theme.black)
        .ignoresSafeArea()
        .frame(minWidth: 860, minHeight: 580)
    }
}

// MARK: - Sidebar

private struct Sidebar: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        Group {
            if app.surface == .live { liveSidebar } else { textSidebar }
        }
        .background(Theme.black)
        .animation(Theme.spring, value: app.surface)
    }

    /// Live: just the modes, on top (and the status and settings row at the bottom).
    private var liveSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            Color.clear.frame(height: 44) // traffic lights
            VStack(alignment: .leading, spacing: 6) {
                SectionLabel("Mode").padding(.horizontal, 4)
                ModeList()
            }
            .padding(.horizontal, 12)
            .padding(.top, 8)
            Spacer()
            VStack(alignment: .leading, spacing: 12) {
                Hairline()
                UpdateBanner()
                statusRow
            }
            .padding(12)
        }
    }

    /// Bottom of the sidebar: Settings on the left, light/dark on the right.
    private var statusRow: some View {
        HStack(spacing: 8) {
            Button { app.onShowSettings?(nil) } label: {
                HStack(spacing: 8) {
                    Image(systemName: "gearshape").font(.system(size: 13)).foregroundStyle(Theme.text2)
                    Text("Settings").font(.system(size: 12.5, weight: .medium)).foregroundStyle(Theme.text2)
                }
                .padding(.horizontal, 6)
                .frame(height: 28)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Settings")
            Spacer()
            AppearanceToggle()
        }
    }

    /// Text: tasks, history and the modes.
    private var textSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            Color.clear.frame(height: 44) // traffic lights
            SidebarButton(title: "New task", symbol: "square.and.pencil", selected: app.selectedTaskID == nil) {
                app.newTask()
            }
            .keyboardShortcut("n", modifiers: .command)
            .padding(.horizontal, 10)

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    if let now = app.current {
                        VStack(alignment: .leading, spacing: 4) {
                            SectionLabel("Now").padding(.horizontal, 10)
                            taskRow(now)
                        }
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        SectionLabel("Recent").padding(.horizontal, 10)
                        let recent = Array(app.conversations.prefix(30))
                        if recent.isEmpty {
                            Text("Nothing yet. Ask for something.")
                                .font(Theme.caption).foregroundStyle(Theme.text3).padding(.horizontal, 10).padding(.top, 2)
                        }
                        ForEach(recent) { conversationRow($0) }
                    }
                }
                .padding(.horizontal, 10)
                .padding(.top, 18)
            }

            VStack(alignment: .leading, spacing: 12) {
                SidebarButton(title: "History", symbol: "clock.arrow.circlepath", selected: false) { app.onShowHistory?() }
                VStack(alignment: .leading, spacing: 6) {
                    SectionLabel("Mode").padding(.horizontal, 4)
                    ModeList()
                }
                Hairline()
                UpdateBanner()
                statusRow
            }
            .padding(12)
        }
    }

    private func conversationRow(_ c: AppState.Conversation) -> some View {
        let on = app.conversationID == c.id && app.selectedTaskID == nil && !app.chat.isEmpty
        return HStack(spacing: 2) {
            Button { app.openConversation(c.id) } label: {
                HStack(spacing: 9) {
                    Image(systemName: "bubble.left").font(.system(size: 11)).foregroundStyle(Theme.text3).frame(width: 16)
                    Text(c.title).font(.system(size: 12.5)).foregroundStyle(Theme.text).lineLimit(1)
                    Spacer(minLength: 4)
                    Text(Text40.age(c.updated)).font(.system(size: 10.5)).foregroundStyle(Theme.text3)
                }
                .padding(.leading, 10)
                .frame(height: 30)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            ConversationTrash(id: c.id, title: c.title).padding(.trailing, 4)
        }
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(on ? Theme.raisedHover : .clear))
    }

    private func taskRow(_ t: TaskRecord) -> some View {
        HStack(spacing: 2) {
            Button { app.selectedTaskID = t.id } label: {
                HStack(spacing: 9) {
                    TaskGlyph(state: t.state)
                    Text(t.title).font(.system(size: 12.5)).foregroundStyle(Theme.text).lineLimit(1)
                    Spacer(minLength: 4)
                    Text(Text40.age(t.started)).font(.system(size: 10.5)).foregroundStyle(Theme.text3)
                }
                .padding(.leading, 10)
                .frame(height: 30)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            TaskTrash(task: t).padding(.trailing, 4)
        }
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
            .fill(app.selectedTaskID == t.id ? Theme.raisedHover : .clear))
    }
}

/// "Update available", above Settings, while a new version waits.
private struct UpdateBanner: View {
    @ObservedObject private var notice = UpdateNotice.shared
    @State private var hover = false

    var body: some View {
        if let version = notice.version {
            Button { Updates.updater?.checkForUpdates() } label: {
                HStack(spacing: 9) {
                    SettingIcon(symbol: "arrow.down", tint: Theme.brand)
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Update available").font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Theme.text)
                        Text("Palantiri \(version)").font(.system(size: 11)).foregroundStyle(Theme.text2).lineLimit(1)
                    }
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right").font(.system(size: 10, weight: .semibold)).foregroundStyle(Theme.text3)
                }
                .padding(.horizontal, 10).padding(.vertical, 9)
                .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(hover ? Theme.raisedHover : Theme.raised))
                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .onHover { hover = $0 }
            .accessibilityLabel("Update available: Palantiri \(version). Install")
        }
    }
}

private struct SidebarButton: View {
    let title: String
    let symbol: String
    let selected: Bool
    let action: () -> Void
    @State private var hover = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 9) {
                Image(systemName: symbol).font(.system(size: 12.5, weight: .medium)).frame(width: 16)
                Text(title).font(.system(size: 13, weight: .medium))
                Spacer()
            }
            .foregroundStyle(Theme.text)
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(selected ? Theme.raisedHover : hover ? Theme.raised : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
    }
}

/// The look, from a small pop-up menu: System (follows the Mac), Light or Dark.
private struct AppearanceToggle: View {
    @EnvironmentObject var app: AppState
    @State private var hover = false

    private var symbol: String {
        switch app.appearance {
        case "light": return "sun.max"
        case "system": return "circle.lefthalf.filled"
        default: return "moon"
        }
    }

    var body: some View {
        Menu {
            Picker("Appearance", selection: $app.appearance) {
                Label("System", systemImage: "circle.lefthalf.filled").tag("system")
                Label("Light", systemImage: "sun.max").tag("light")
                Label("Dark", systemImage: "moon").tag("dark")
            }
            .pickerStyle(.inline)
            .labelsHidden()
        } label: {
            Image(systemName: symbol)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(hover ? Theme.text : Theme.text2)
                .frame(width: 28, height: 28)
                .background(Circle().fill(hover ? Theme.raisedHover : .clear))
                .contentShape(Circle())
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .onHover { hover = $0 }
        .help("Appearance")
        .accessibilityLabel("Appearance")
    }
}

private struct ModeList: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        VStack(spacing: 1) {
            // Live has no Dry run: it always really acts.
            ForEach(Mode.allCases.filter { app.surface == .text || $0 != .dryRun }, id: \.self) { m in
                Button { withAnimation(Theme.spring) { app.mode = m } } label: {
                    HStack(spacing: 9) {
                        Image(systemName: m.symbol).font(.system(size: 11.5, weight: .medium)).frame(width: 16)
                            .foregroundStyle(app.mode == m ? Theme.brand : Theme.text2)
                        Text(m.title).font(.system(size: 12.5, weight: app.mode == m ? .semibold : .regular))
                            .foregroundStyle(app.mode == m ? Theme.text : Theme.text2)
                        Spacer()
                        if app.mode == m {
                            Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(Theme.brand)
                        }
                    }
                    .padding(.horizontal, 8)
                    .frame(height: 27)
                    .background(RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(app.mode == m ? Theme.raised : .clear))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(m.note)
                .accessibilityAddTraits(app.mode == m ? .isSelected : [])
            }
        }
    }
}

// MARK: - Stage

/// How much the stage's content grows with the window (1 at the default size).
private struct StageScaleKey: EnvironmentKey { static let defaultValue: CGFloat = 1 }
extension EnvironmentValues {
    var stageScale: CGFloat {
        get { self[StageScaleKey.self] }
        set { self[StageScaleKey.self] = newValue }
    }
}

private struct Stage: View {
    @EnvironmentObject var app: AppState
    /// The window's scale (MainView), shared with the sidebar.
    var scale: CGFloat = 1
    /// The sidebar's width as drawn: wide windows centre the content on the whole window.
    var sidebarWidth: CGFloat = Stage.sidebar

    /// The sidebar's width at the default size.
    static let sidebar: CGFloat = 250

    var body: some View {
        GeometryReader { geo in
            let w = geo.size.width
            let s = scale
            // Centre on the whole window once there is room (never over the sidebar).
            let k = min(max((w - 1000 * s) / (500 * s), 0), 1)
            ZStack {
                NightBackground(busy: app.label.isActive)
                StageContent()
                    .offset(x: -sidebarWidth / 2 * k)
            }
            .environment(\.stageScale, s)
        }
    }

}

private struct StageContent: View {
    @EnvironmentObject var app: AppState
    @Environment(\.stageScale) private var s

    var body: some View {
        ZStack(alignment: .bottom) {
            Color.clear
            if app.surface == .live {
                LiveStage()
                    .transition(.opacity)
            } else {
                if let task = app.selectedTask {
                    TaskFeed(task: task)
                        .transition(.opacity.combined(with: .move(edge: .bottom)))
                } else if !app.chat.isEmpty {
                    ChatView()
                        .transition(.opacity)
                } else {
                    Hero(suggestions: true)
                        .transition(.opacity)
                }
            }
            VStack(spacing: 10) {
                notices
                if app.surface == .live {
                    // Voice Live's captions only: typing on the Text page never shows here.
                    if app.liveOn && !app.liveTyping && !app.panelShown {
                        LiveCaption().transition(.opacity.combined(with: .move(edge: .bottom)))
                    }
                    LiveModelChip(scale: min(s, 1.35))
                } else {
                    AskBar(placeholder: "Type to Palantiri…", showsLive: false, toLive: true)
                        .frame(maxWidth: 660 * min(s, 1.35))
                }
                Text(app.modeNote)
                    .font(.system(size: 11 * min(s, 1.4))).foregroundStyle(Theme.text3)
                    .animation(Theme.quick, value: app.mode)
            }
            .padding(.horizontal, 32)
            .padding(.bottom, 22 * s)
        }
        .overlay(alignment: .top) {
            SurfacePicker()
                .padding(.top, 14 * min(s, 1.3))
        }
        .animation(Theme.spring, value: app.selectedTaskID)
        .animation(Theme.spring, value: app.liveOn)
        .animation(Theme.spring, value: app.surface)
    }

    private func permissionText(_ p: Permission) -> String {
        let more = app.missingPermissions.count > 1 ? " (and \(app.missingPermissions.count - 1) more)" : ""
        switch p {
        case .screenRecording: return "Turn on Screen Recording for Palantiri so it can see the screen\(more)."
        case .accessibility: return "Turn on Accessibility for Palantiri so it can click and type\(more)."
        case .inputMonitoring: return "Turn on Input Monitoring so Esc twice can stop Palantiri\(more)."
        case .microphone: return "Turn on the microphone for Palantiri to talk to it\(more)."
        }
    }

    @ViewBuilder private var notices: some View {
        if let missing = app.missingPermissions.first {
            NoticeStrip(symbol: "lock.shield", tint: Theme.warning, text: permissionText(missing)) {
                HStack(spacing: 8) {
                    if Permissions.needsRelaunch(missing) && Permissions.wasAsked(missing) {
                        Button("Reopen") { app.relaunch() }.buttonStyle(SecondaryButtonStyle(compact: true))
                            .help("Screen Recording and Input Monitoring apply after Palantiri reopens.")
                    }
                    Button("Open Settings") { openPermissionPane(missing) }
                        .buttonStyle(PrimaryButtonStyle(compact: true))
                }
            }
            .frame(maxWidth: 660)
        } else if app.detectingProviders {
            NoticeStrip(symbol: "magnifyingglass", tint: Theme.brand, text: "Looking for a model on this Mac…") {
                ProgressView().controlSize(.small)
            }
            .frame(maxWidth: 660)
        } else if let note = app.providerNote {
            NoticeStrip(symbol: "checkmark.circle", tint: Theme.success, text: note) {
                HStack(spacing: 8) {
                    Button("Change") { app.onShowSettings?(.models) }.buttonStyle(SecondaryButtonStyle(compact: true))
                    Button("OK") { app.providerNote = nil }.buttonStyle(PrimaryButtonStyle(compact: true))
                }
            }
            .frame(maxWidth: 660)
        } else if let offer = app.modelOffer {
            NoticeStrip(symbol: "exclamationmark.triangle", tint: Theme.warning, text: offer.reason) {
                Button(offer.title) {
                    if let p = offer.provider { app.chooseProvider(p) } else { app.onShowSettings?(.models) }
                }
                .buttonStyle(PrimaryButtonStyle(compact: true))
            }
            .frame(maxWidth: 660)
        } else if case .unreachable = app.status, let note = app.brainNote {
            NoticeStrip(symbol: "bolt.horizontal.circle", tint: Theme.danger, text: note) {
                Button("Retry", action: app.connect).buttonStyle(SecondaryButtonStyle(compact: true))
            }
            .frame(maxWidth: 660)
        } else if let note = app.shortcutNote {
            NoticeStrip(symbol: "keyboard", tint: Theme.warning, text: note) {
                Button("Change") { app.onShowSettings?(.shortcuts) }.buttonStyle(SecondaryButtonStyle(compact: true))
            }
            .frame(maxWidth: 660)
        }
    }
}

struct NoticeStrip<Action: View>: View {
    let symbol: String
    let tint: Color
    let text: String
    @ViewBuilder var action: Action

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: symbol).foregroundStyle(tint).font(.system(size: 12, weight: .semibold))
            Text(text).font(.system(size: 12)).foregroundStyle(Theme.text2).lineLimit(2).textSelection(.enabled)
            Spacer(minLength: 8)
            action
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.raised.opacity(0.9)))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
    }
}

/// Deletes a saved conversation (grey, red on hover).
private struct ConversationTrash: View {
    @EnvironmentObject var app: AppState
    let id: UUID
    let title: String
    @State private var hover = false

    var body: some View {
        Button { withAnimation(Theme.quick) { app.deleteConversation(id) } } label: {
            Image(systemName: "trash")
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(hover ? Theme.danger : Theme.text3)
                .frame(width: 22, height: 22)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .help("Delete this conversation")
        .accessibilityLabel("Delete conversation: \(title)")
    }
}

/// The Text page: the conversation with Live, newest at the bottom.
private struct ChatView: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(spacing: 10) {
                    ForEach(app.chat) { line in
                        HStack {
                            if line.user { Spacer(minLength: 80) }
                            Text(line.text)
                                .font(.system(size: 14))
                                .foregroundStyle(line.user ? Color.white : (line.note ? Theme.warning : Theme.text))
                                .textSelection(.enabled)
                                .padding(.horizontal, 14).padding(.vertical, 9)
                                .background(RoundedRectangle(cornerRadius: 16, style: .continuous)
                                    .fill(line.user ? Theme.brandDeep : Theme.raised))
                            if !line.user { Spacer(minLength: 80) }
                        }
                        .id(line.id)
                    }
                    if app.label.isActive && app.label != .listening {
                        HStack(spacing: 7) {
                            ProgressView().controlSize(.small)
                            Text(app.panelStatus).font(.system(size: 12)).foregroundStyle(Theme.text3)
                            Spacer()
                        }
                        .id("status")
                    }
                }
                .frame(maxWidth: 680)
                .padding(.horizontal, 32)
                .padding(.top, 70)
                .padding(.bottom, 130)
                .frame(maxWidth: .infinity)
            }
            .onChange(of: app.chat.count) {
                withAnimation(Theme.quick) { proxy.scrollTo(app.chat.last?.id, anchor: .bottom) }
            }
        }
    }
}

/// The Live | Text pill at the top of the window: a black capsule with a grey
/// capsule under the chosen side.
private struct SurfacePicker: View {
    @EnvironmentObject var app: AppState
    @Environment(\.stageScale) private var scale
    @Namespace private var pill

    var body: some View {
        HStack(spacing: 0) {
            item("Live", .live)
            item("Text", .text)
        }
        .padding(3)
        .background(Capsule().fill(Color(light: 0xE8E8EC, dark: 0x000000)))
        .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Page")
    }

    private func item(_ title: String, _ s: AppState.Surface) -> some View {
        let on = app.surface == s
        return Button {
            withAnimation(.spring(response: 0.32, dampingFraction: 0.86)) { app.surface = s }
        } label: {
            Text(title)
                .font(.system(size: 13 * min(scale, 1.35), weight: on ? .semibold : .medium))
                .foregroundStyle(on ? Theme.text : Theme.text2)
                .frame(width: 68 * min(scale, 1.35), height: 26 * min(scale, 1.35))
                .background {
                    if on {
                        Capsule().fill(Color(light: 0xFFFFFF, dark: 0x4A4A4A))
                            .shadow(color: .black.opacity(0.08), radius: 2, y: 1)
                            .matchedGeometryEffect(id: "pill", in: pill)
                    }
                }
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(on ? .isSelected : [])
    }
}

/// The Live page: the orb, the title and how to start talking. No chat box.
private struct LiveStage: View {
    @EnvironmentObject var app: AppState
    @Environment(\.stageScale) private var s

    var body: some View {
        VStack(spacing: 14 * s) {
            Spacer()
            Hero.orb(app, scale: s)
                .onTapGesture { app.toggleLive() }
                .help(app.liveOn ? "Stop Live" : "Start Live")
            HeroTitle(size: 84 * s)
            Text("You speak, it does.")
                .font(.system(size: 17 * s, weight: .regular))
                .foregroundStyle(Theme.text2)
            hint
                .padding(.top, 14 * s)
            Spacer()
            Spacer().frame(height: 90 * s)
        }
        .padding(.horizontal, 40)
    }

    private var hint: some View {
        HStack(spacing: 7) {
            let listening = app.liveOn && !app.liveTyping
            Text(listening ? "Listening. Press" : "Press")
            Keycap(text: app.talkCombo.display)
            Text(listening ? "to stop" : "to talk")
        }
        .font(.system(size: 13 * s))
        .foregroundStyle(Theme.text3)
        .animation(Theme.quick, value: app.liveOn)
    }
}

private struct Hero: View {
    @EnvironmentObject var app: AppState
    @Environment(\.stageScale) private var s
    var suggestions = false

    /// The logo: the live orb sits above the title and breathes with the mic
    /// level and with thinking or acting.
    static func orb(_ app: AppState, scale: CGFloat = 1) -> some View {
        OrbView(state: OrbState(level: app.uiOrb.level, activity: app.uiOrb.activity, glow: 0.7,
                                hue: app.uiOrb.hue), radius: 0.8)
            .frame(width: 168 * scale, height: 168 * scale)
            .padding(.bottom, -8 * scale)
            .accessibilityHidden(true)
    }

    var body: some View {
        VStack(spacing: 14 * s) {
            Spacer()
            Hero.orb(app, scale: s)
            HeroTitle(size: 84 * s)
            Text("You speak, it does.")
                .font(.system(size: 17 * s, weight: .regular))
                .foregroundStyle(Theme.text2)
            if suggestions {
                HStack(spacing: 8) {
                    SuggestionChip(text: "Open YouTube and play some music")
                    SuggestionChip(text: "Open Notes and start a new shopping list")
                }
                .padding(.top, 10)
            }
            Spacer()
            Spacer().frame(height: 120 * s)
        }
        .padding(.horizontal, 40)
    }
}

private struct SuggestionChip: View {
    @EnvironmentObject var app: AppState
    let text: String
    @State private var hover = false
    var body: some View {
        Button { app.typeToLive(text) } label: {
            Text(text)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(hover ? Theme.text : Theme.text2)
                .padding(.horizontal, 14)
                .frame(height: 30)
                .background(Capsule().fill(Theme.raised.opacity(hover ? 1 : 0.7)))
                .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
    }
}

private struct TaskFeed: View {
    @EnvironmentObject var app: AppState
    let task: TaskRecord

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .center, spacing: 12) {
                    OrbView(state: task.state == .active ? app.uiOrb : OrbState(glow: 0.5), radius: 0.9)
                        .frame(width: 34, height: 34)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(task.title).font(.system(size: 20, weight: .semibold)).foregroundStyle(Theme.text)
                            .textSelection(.enabled)
                        Text(meta).font(.system(size: 11.5)).foregroundStyle(Theme.text3)
                    }
                    Spacer()
                    if task.state == .active {
                        Button(action: app.stop) { Label("Stop", systemImage: "stop.fill") }
                            .buttonStyle(SecondaryButtonStyle(compact: true))
                            .accessibilityLabel("Stop task")
                    } else {
                        Button { app.replay(task) } label: { Label("Replay in Dry run", systemImage: "eye") }
                            .buttonStyle(SecondaryButtonStyle(compact: true))
                    }
                }
                if !task.steps.isEmpty {
                    Card(padding: 16) {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Steps").font(Theme.section).foregroundStyle(Theme.text2)
                            StepsTimeline(task: task, countdown: app.countdown)
                        }
                    }
                } else if task.state == .active {
                    Card(padding: 16) {
                        HStack(spacing: 10) {
                            ProgressView().controlSize(.small)
                            Text(app.label == .idle ? "Starting" : app.label.word).font(.system(size: 13)).foregroundStyle(Theme.text2)
                        }
                    }
                }
                if let a = task.answer {
                    AnswerCard(text: a, actions: app.answer == a)
                } else if app.answerIsProblem, let a = app.answer, task.id == app.tasks.first?.id {
                    AnswerCard(text: a, problem: true)
                }
                if !task.notes.isEmpty {
                    Text(task.notes.joined(separator: " ")).font(.system(size: 12)).foregroundStyle(Theme.text2)
                        .padding(.horizontal, 4)
                }
            }
            .frame(maxWidth: 640)
            .padding(.horizontal, 32)
            .padding(.top, 56)
            .padding(.bottom, 150)
            .frame(maxWidth: .infinity)
        }
        .scrollIndicators(.never)
    }

    private var meta: String {
        var parts = [task.mode.title]
        parts.append("\(task.steps.count) action\(task.steps.count == 1 ? "" : "s")")
        switch task.state {
        case .active: parts.insert("Running", at: 0)
        case .done: parts.append(Text40.duration(task.duration))
        case .stopped: parts.insert("Stopped", at: 0)
        case .queued: parts.insert("Queued", at: 0)
        }
        return parts.joined(separator: " · ")
    }
}
