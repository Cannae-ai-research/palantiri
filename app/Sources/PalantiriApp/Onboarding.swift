import AppKit
import PalantiriCore
import PalantiriOrb
import SwiftUI

struct OnboardingView: View {
    @EnvironmentObject var app: AppState
    var rerun = false
    /// Opens straight at a step (for `--preview onboarding-<step>`).
    var startAt: OnboardingStep?
    var done: () -> Void

    @State private var flow = OnboardingFlow()
    @State private var welcome = true
    @State private var forward = true
    @State private var granted: [PermissionKind: Bool] = [:]
    @State private var poll: Timer?

    private var facts: OnboardingFacts {
        OnboardingFacts(consentCovered: app.consentCovered, permissionsGranted: PermissionKind.allGranted)
    }

    var body: some View {
        ZStack {
            NightBackground()
            VStack(spacing: 0) {
                topBar.frame(height: 52).padding(.horizontal, 24)
                ZStack {
                    page
                        .id(welcome ? "welcome" : flow.step.key)
                        .transition(transition)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .clipped()
                Hairline()
                footer.padding(.horizontal, 24).frame(height: 62)
            }
        }
        .frame(minWidth: 720, idealWidth: 720, maxWidth: .infinity, minHeight: 700, idealHeight: 700, maxHeight: .infinity)
        .ignoresSafeArea()
                .onAppear {
            if let startAt {
                flow = OnboardingFlow.resume(savedKey: startAt.key, facts: facts)
                welcome = false
            } else if !rerun && !app.onboarded, let saved = app.onboardingStep {
                flow = OnboardingFlow.resume(savedKey: saved, facts: facts)
                welcome = false
            }
            refreshPermissions()
            poll = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in refreshPermissions() }
        }
        .onDisappear { poll?.invalidate() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            refreshPermissions()
        }
        .onChange(of: flow.step) { _, s in if !app.onboarded { app.onboardingStep = s.key } }
    }

    private var transition: AnyTransition {
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion { return .opacity }
        return .asymmetric(insertion: .move(edge: forward ? .trailing : .leading).combined(with: .opacity),
                           removal: .move(edge: forward ? .leading : .trailing).combined(with: .opacity))
    }

    private func refreshPermissions() {
        var g: [PermissionKind: Bool] = [:]
        for k in PermissionKind.allCases { g[k] = k.granted }
        if g != granted { granted = g }
    }

    // MARK: Chrome

    private var topBar: some View {
        HStack {
            Color.clear.frame(width: 60) // traffic lights
            Text("Palantiri").font(.system(size: 14, weight: .bold, design: .rounded)).foregroundStyle(Theme.silver)
            Spacer()
            if !welcome { progress }
        }
    }

    private var progress: some View {
        let tabs = ["Agent", "Permissions", "Voice"]
        let current = flow.step.tab
        return HStack(spacing: 2) {
            ForEach(1...3, id: \.self) { n in
                let doneTab = current.map { n < $0 } ?? true
                HStack(spacing: 5) {
                    if doneTab {
                        Image(systemName: "checkmark").font(.system(size: 9, weight: .bold))
                    } else {
                        Text("\(n)").font(.system(size: 10, weight: .bold))
                    }
                    Text(tabs[n - 1]).font(.system(size: 11, weight: .medium))
                }
                .foregroundStyle(current == n ? .white : doneTab ? Theme.text : Theme.text3)
                .padding(.horizontal, 10)
                .frame(height: 24)
                .background(Capsule().fill(current == n ? Theme.brandDeep : .clear))
            }
        }
        .padding(2)
        .background(Capsule().fill(Theme.raised))
        .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(current.map { "Step \($0) of 3: \(tabs[$0 - 1])" } ?? "All three steps done. Practice, optional.")
    }

    private var footer: some View {
        HStack(spacing: 12) {
            if !welcome {
                Button { goBack { if flow.step == .agent { welcome = true } else { flow.back() } } } label: { Label("Back", systemImage: "chevron.left") }
                    .buttonStyle(SecondaryButtonStyle())
                    .keyboardShortcut(.cancelAction)
            }
            Spacer()
            if let note = footerNote { Text(note).font(Theme.caption).foregroundStyle(Theme.text3) }
            if !welcome && flow.canSkip {
                Button("Skip") { go { flow.skip(facts) } }.buttonStyle(LinkButtonStyle(color: Theme.text2))
                    .help("Keeps the defaults and goes on.")
            }
            Button(primaryTitle) { primary() }
                .buttonStyle(PrimaryButtonStyle())
                .keyboardShortcut(.defaultAction)
                .disabled(!primaryEnabled)
        }
    }

    private var primaryTitle: String {
        if welcome { return "Get Started" }
        switch flow.step {
        case .practice: return "Done"
        default: return "Continue"
        }
    }

    private var primaryEnabled: Bool {
        if welcome { return true }
        switch flow.step {
        case .practice: return flow.canFinish(facts)
        default: return true
        }
    }

    private var footerNote: String? {
        if welcome { return nil }
        switch flow.step {
        case .permissions: return "\(granted.values.filter { $0 }.count) of 3 allowed"
        default: return nil
        }
    }

    private func primary() {
        if welcome { go { welcome = false }; return }
        if flow.step == .practice {
            app.finishOnboarding()
            done()
            return
        }
        go { flow.next(facts) }
    }

    private func goBack(_ change: () -> Void) {
        forward = false
        withAnimation(Theme.spring) { change() }
    }

    private func go(_ change: () -> Void) {
        forward = true
        withAnimation(Theme.spring) { change() }
    }

    // MARK: Pages

    @ViewBuilder private var page: some View {
        if welcome {
            WelcomePage()
        } else {
            steps
        }
    }

    @ViewBuilder private var steps: some View {
        switch flow.step {
        case .agent: PageScroll(title: "Pick your agent", subtitle: "Use a provider you already have.") { AgentPage() }
        case .permissions:
            PageScroll(title: granted.values.allSatisfy { $0 } && granted.count == 3 ? "All allowed" : "Let Palantiri see, hear and act",
                       subtitle: granted.values.allSatisfy { $0 } && granted.count == 3 ? "Nothing more to do here."
                           : "Allowed ones fold away. Each button opens the right page of System Settings.") {
                PermissionsPage(granted: granted) { refreshPermissions() }
            }
        case .transcriber:
            PageScroll(title: "Speak to any model", subtitle: "An optional download that runs on this Mac.") { TranscriberPage() }
        case .voice: PageScroll(title: "Talk to it", subtitle: app.pushToTalk
                                    ? "Hold the keys, say what you want, let go. Answers always appear written."
                                    : "Open Live, say what you want, and it acts while you talk. Answers always appear written.") { VoicePage() }
        case .practice: PageScroll(title: "Try it safely", subtitle: "A practice app right here. Nothing on your Mac is touched.") {
            PracticePage(maySend: flow.maySend(facts))
        }
        }
    }
}

private struct PageScroll<Content: View>: View {
    let title: String
    let subtitle: String
    @ViewBuilder var content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(title).font(.system(size: 30, weight: .bold)).foregroundStyle(Theme.text)
                        .accessibilityAddTraits(.isHeader)
                    Text(subtitle).font(.system(size: 14)).foregroundStyle(Theme.text2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                content
            }
            .padding(.horizontal, 48)
            .padding(.top, 20)
            .padding(.bottom, 28)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollIndicators(.never)
    }
}

// MARK: Welcome

private struct WelcomePage: View {
    @State private var appear = false
    var body: some View {
        VStack(spacing: 18) {
            Spacer()
            ZStack {
                Circle().fill(Theme.brand.opacity(0.18)).frame(width: 300, height: 300).blur(radius: 60)
                OrbView(state: OrbState(level: 0, activity: 0.3, glow: 0.9), radius: 0.66)
                    .frame(width: 320, height: 320)
                    .padding(-45)
                    .accessibilityHidden(true)
            }
            .scaleEffect(appear ? 1 : 0.9)
            .opacity(appear ? 1 : 0)
            HeroTitle(size: 64)
            Text("You speak, it does.").font(.system(size: 17)).foregroundStyle(Theme.text2)
            Text("Palantiri watches your screen while it works and acts in your apps for you, through a safety gate you control.")
                .font(.system(size: 13)).foregroundStyle(Theme.text3).multilineTextAlignment(.center).frame(maxWidth: 420)
            Spacer()
        }
        .frame(maxWidth: .infinity)
        .onAppear { withAnimation(.spring(response: 0.9, dampingFraction: 0.8)) { appear = true } }
    }
}

// MARK: Agent

private struct AgentPage: View {
    @EnvironmentObject var app: AppState

    /// Probes providers when this page first draws (cached for two minutes).
    private var refreshStatusOnce: Void {
        DispatchQueue.main.async { ProviderStatus.shared.refresh(credentials: app.savedCredentials()) }
    }
    private let featured = ["claude-code", "codex", "anthropic", "openai", "gemini", "openrouter"]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 140), spacing: 8)], spacing: 8) {
                let _ = refreshStatusOnce
                ForEach(featured, id: \.self) { id in
                    ProviderTile(info: Providers.info(id), selected: app.provider == id) { app.chooseProvider(id) }
                }
                Menu {
                    ForEach(Providers.all.filter { !featured.contains($0.id) && !$0.isDemo }) { p in
                        Button { app.chooseProvider(p.id) } label: { ProviderLabel(id: p.id, label: p.label) }
                    }
                } label: {
                    Text(featured.contains(app.provider) || app.providerInfo.isDemo ? "More…" : app.providerInfo.label)
                }
                .menuStyle(.borderlessButton)
                .padding(.horizontal, 12)
                .frame(maxWidth: .infinity, minHeight: 44, maxHeight: 44, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(!featured.contains(app.provider) && !app.providerInfo.isDemo ? Theme.raisedHover : Theme.raised))
                .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
            }
            ProviderCredentials(provider: app.providerInfo)
            FormGroup {
                FormRow(title: "Model", divider: false) {
                    ModelPicker()
                }
            }
            Text(app.recipients.isEmpty ? "Data stays on this Mac" : "Data goes to \(Text40.list(app.recipients))")
                .font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
        }
    }
}

private struct ProviderTile: View {
    let info: ProviderInfo
    let selected: Bool
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                ProviderMark(id: info.id)
                Text(info.label).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.text)
                Spacer()
            }
            .padding(.horizontal, 12)
            .frame(height: 44)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(selected ? Theme.raisedHover : Theme.raised))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(selected ? Theme.brand.opacity(0.6) : Theme.hairline, lineWidth: selected ? 1 : 0.5))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

// MARK: Share

struct DisclosureBlock: View {
    @EnvironmentObject var app: AppState
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 14) {
                RoundedRectangle(cornerRadius: 2).fill(Theme.brand).frame(width: 3)
                Text(app.disclosureText).font(.system(size: 16, weight: .medium)).foregroundStyle(Theme.text)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
            .padding(16)
            .background(RoundedRectangle(cornerRadius: Theme.radius, style: .continuous).fill(Theme.panel))
            .overlay(RoundedRectangle(cornerRadius: Theme.radius, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
            if let new = app.disclosureNewLine {
                Text(new).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.warning)
            }
            Picker("", selection: $app.captureMode) {
                Text("Whole screen").tag(CaptureScope.screen)
                Text("Private mode: one app").tag(CaptureScope.app)
            }
            .pickerStyle(.segmented).labelsHidden().frame(width: 300)
            if app.captureMode == .app {
                HStack { Text("App to share").font(Theme.body).foregroundStyle(Theme.text); PrivateAppPicker() }
                Text(app.indicatorSentence + ".").font(Theme.caption).foregroundStyle(Theme.text2)
            } else {
                Text("Private mode sends only the windows of one app you pick. Turn it on here or later in Settings › Privacy.")
                    .font(Theme.caption).foregroundStyle(Theme.text3)
            }
        }
    }
}

private struct SharePage: View {
    @EnvironmentObject var app: AppState
    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            RecipientArt(names: app.recipients, privateApp: app.captureMode == .app ? (app.sharedApp ?? "one app") : nil)
                .frame(height: 120)
            DisclosureBlock()
        }
    }
}

/// Decorative: this Mac on the left, a dotted line, the recipients on the right.
private struct RecipientArt: View {
    let names: [String]
    let privateApp: String?
    var body: some View {
        HStack(spacing: 14) {
            VStack(spacing: 6) {
                Image(systemName: privateApp == nil ? "macbook" : "macwindow").font(.system(size: 34, weight: .light))
                    .foregroundStyle(Theme.text)
                Text(privateApp ?? "Your screen").font(Theme.caption).foregroundStyle(Theme.text2)
            }
            .frame(width: 110)
            Line().stroke(Theme.brand.opacity(0.6), style: StrokeStyle(lineWidth: 1.2, dash: [3, 5])).frame(height: 1)
            VStack(alignment: .leading, spacing: 6) {
                if names.isEmpty {
                    Label("Stays on this Mac", systemImage: "lock.fill").font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.success)
                }
                ForEach(names, id: \.self) { n in
                    Label(n, systemImage: "building.2").font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.text)
                }
            }
            .frame(minWidth: 160, alignment: .leading)
        }
        .padding(.horizontal, 20)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(RoundedRectangle(cornerRadius: Theme.radiusLarge, style: .continuous).fill(Theme.panel.opacity(0.7)))
        .overlay(RoundedRectangle(cornerRadius: Theme.radiusLarge, style: .continuous).strokeBorder(Theme.hairlineSoft, lineWidth: 0.5))
        .accessibilityHidden(true)
    }
}

private struct Line: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path(); p.move(to: CGPoint(x: 0, y: rect.midY)); p.addLine(to: CGPoint(x: rect.maxX, y: rect.midY)); return p
    }
}

// MARK: Permissions

private struct PermissionsPage: View {
    let granted: [PermissionKind: Bool]
    let refresh: () -> Void
    @State private var requesting = false

    var body: some View {
        let order: [PermissionKind] = [.accessibility, .screen, .microphone]
        let firstMissing = order.first { granted[$0] != true }
        VStack(alignment: .leading, spacing: 10) {
            ForEach(order) { kind in
                let isGranted = granted[kind] == true
                let isCurrent = kind == firstMissing
                PermissionRow(kind: kind, granted: isGranted, current: isCurrent, requesting: requesting) {
                    if kind == .microphone { requesting = true }
                    kind.open { requesting = false; refresh() }
                }
            }
            if granted.values.filter({ $0 }).count < 3 {
                Text("Not now? Continue, and turn them on later in Settings › Permissions. If macOS asks to quit and reopen, setup comes back here.")
                    .font(Theme.caption).foregroundStyle(Theme.text3).padding(.top, 6)
            }
        }
        .animation(Theme.spring, value: granted)
    }
}

private struct PermissionRow: View {
    let kind: PermissionKind
    let granted: Bool
    let current: Bool
    let requesting: Bool
    let action: () -> Void

    var body: some View {
        HStack(alignment: granted ? .center : .top, spacing: 14) {
            Image(systemName: kind.symbol)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(granted ? Theme.success : current ? Theme.brand : Theme.text2)
                .frame(width: 34, height: 34)
                .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Theme.raisedHover))
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(kind.title).font(.system(size: 14, weight: .semibold)).foregroundStyle(Theme.text)
                    Text(granted ? "Allowed" : current ? "Next" : "Not yet")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(granted ? Theme.success : current ? Theme.brand : Theme.text3)
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(Capsule().fill((granted ? Theme.success : current ? Theme.brand : Theme.text3).opacity(0.14)))
                }
                if !granted {
                    Text(kind.purpose).font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                    if kind == .microphone && PermissionKind.micStatus == .denied {
                        Text("Turn on Palantiri in Privacy & Security > Microphone.").font(Theme.caption).foregroundStyle(Theme.warning)
                    } else if kind == .microphone && PermissionKind.micStatus == .restricted {
                        Text("Your Mac restricts microphone access.").font(Theme.caption).foregroundStyle(Theme.warning)
                    }
                }
            }
            Spacer()
            if !granted {
                let title = kind == .microphone && PermissionKind.micStatus == .notDetermined ? "Allow" : "Open Settings"
                if current {
                    Button(title, action: action).buttonStyle(PrimaryButtonStyle(compact: true)).disabled(requesting && kind == .microphone)
                } else {
                    Button(title, action: action).buttonStyle(SecondaryButtonStyle(compact: true)).disabled(requesting && kind == .microphone)
                }
            }
        }
        .padding(granted ? 12 : 16)
        .background(RoundedRectangle(cornerRadius: Theme.radius, style: .continuous).fill(Theme.panel))
        .overlay(RoundedRectangle(cornerRadius: Theme.radius, style: .continuous)
            .strokeBorder(current ? Theme.brand.opacity(0.55) : Theme.hairlineSoft, lineWidth: current ? 1 : 0.5))
    }
}

// MARK: Voice

private struct VoicePage: View {
    @EnvironmentObject var app: AppState
    var body: some View {
        let ptt = app.pushToTalk
        VStack(alignment: .leading, spacing: 22) {
            HStack(spacing: 10) {
                Text(ptt ? "Hold" : "Press").font(.system(size: 20, weight: .semibold)).foregroundStyle(Theme.text)
                HStack(spacing: 6) {
                    ForEach(app.talkCombo.modifierSymbols + [app.talkCombo.keyName], id: \.self) { KeyCap(label: $0) }
                }
                Text(ptt ? "to talk, in any app." : "to talk live, in any app.")
                    .font(.system(size: 20, weight: .semibold)).foregroundStyle(Theme.text)
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(ptt ? "Hold" : "Press") \(app.talkCombo.spoken) to talk, in any app. Change it in Settings › Shortcuts.")
            if !app.providerSupportsLive {
                Label("Live talks through a realtime model, so it needs OpenAI, Azure OpenAI or Microsoft Foundry as your provider. Typed requests work with any provider.",
                      systemImage: "waveform")
                    .font(Theme.caption).foregroundStyle(Theme.text2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            FormGroup {
                ToggleRow(title: "Talk back", subtitle: "Palantiri answers out loud. Answers are always written too.",
                          isOn: $app.voiceOn, divider: false)
            }
        }
    }
}

// MARK: Transcriber

/// Optional download of Whisper Small, with a progress bar once it starts.
struct TranscriberPage: View {
    @ObservedObject var dl = WhisperDownload.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            Text("Download a local transcription model so you can speak to models that have no audio input. Models that hear you themselves, like GPT Live and GPT Realtime, will not use it.")
                .font(.system(size: 14)).foregroundStyle(Theme.text2)
                .fixedSize(horizontal: false, vertical: true)
            FormGroup {
                VStack(alignment: .leading, spacing: 12) {
                    HStack(spacing: 12) {
                        Image(systemName: "waveform").font(.system(size: 16, weight: .medium))
                            .foregroundStyle(Theme.brand).frame(width: 28)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(WhisperDownload.name).font(.system(size: 13.5, weight: .semibold)).foregroundStyle(Theme.text)
                            Text("\(WhisperDownload.sizeText) · runs on this Mac, nothing is sent")
                                .font(Theme.caption).foregroundStyle(Theme.text3)
                        }
                        Spacer()
                        action
                    }
                    if dl.state == .downloading {
                        VStack(alignment: .leading, spacing: 6) {
                            ProgressView(value: dl.progress).progressViewStyle(.linear).tint(Theme.brand)
                            Text("\(dl.received / 1_000_000) of \(WhisperDownload.bytes / 1_000_000) MB · \(Int(dl.progress * 100))%")
                                .font(.system(size: 11.5).monospacedDigit()).foregroundStyle(Theme.text3)
                        }
                        .transition(.opacity.combined(with: .move(edge: .top)))
                    }
                    if case .failed(let why) = dl.state {
                        Text(why).font(Theme.caption).foregroundStyle(Theme.warning)
                    }
                }
                .padding(14)
                .animation(Theme.quick, value: dl.state)
            }
            Text("You can download or remove it later in Settings › Voice.")
                .font(Theme.caption).foregroundStyle(Theme.text3)
        }
    }

    @ViewBuilder private var action: some View {
        switch dl.state {
        case .idle:
            Button("Download") { dl.start() }.buttonStyle(PrimaryButtonStyle(compact: true))
        case .downloading:
            Button("Cancel") { dl.cancel() }.buttonStyle(SecondaryButtonStyle(compact: true))
        case .done:
            Label("Downloaded", systemImage: "checkmark.circle.fill")
                .font(.system(size: 12.5, weight: .medium)).foregroundStyle(Theme.success)
        case .failed:
            Button("Try Again") { dl.start() }.buttonStyle(PrimaryButtonStyle(compact: true))
        }
    }
}

/// One keyboard key, drawn like a Mac keycap: soft face, hairline edge, thin bottom lip.
private struct KeyCap: View {
    let label: String
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 7, style: .continuous)
        let dark = scheme == .dark
        Text(label)
            .font(.system(size: label.count == 1 ? 17 : 15, weight: .medium))
            .foregroundStyle(Theme.text)
            .padding(.horizontal, label.count == 1 ? 0 : 12)
            .frame(minWidth: 38, minHeight: 36)
            .background(
                shape.fill(LinearGradient(colors: dark ? [Color(hex: 0x2A2A2E), Color(hex: 0x1E1E22)]
                                                       : [Color.white, Color(hex: 0xF1F1F4)],
                                          startPoint: .top, endPoint: .bottom))
            )
            .overlay(shape.strokeBorder(dark ? Color.white.opacity(0.10) : Color.black.opacity(0.12), lineWidth: 0.5))
            .background(shape.fill(dark ? Color.black.opacity(0.6) : Color.black.opacity(0.10)).offset(y: 1.5))
            .shadow(color: .black.opacity(dark ? 0.35 : 0.06), radius: 2, y: 1)
    }
}

// MARK: Practice

private struct PracticePage: View {
    @EnvironmentObject var app: AppState
    let maySend: Bool
    @State private var phase = 0
    @State private var running = false
    @State private var token = 0
    @State private var login = LoginItem.enabled

    private let name = "Ada Lovelace"
    private var captions: [String] {
        ["Watch it search a practice app.", "You said: search the directory for \(name).", "Clicking the search field",
         "Typing \(name)", "Pressing Search", "Done. Your pointer never moved."]
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            stage.frame(height: 170)
            HStack(spacing: 12) {
                Button(phase == 0 ? "Show Me" : "Run Again", action: play)
                    .buttonStyle(SecondaryButtonStyle()).disabled(running)
                Text(captions[phase]).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.text2)
                    .animation(Theme.quick, value: phase)
            }
            HStack(spacing: 10) {
                Button(app.missingKey ? "Or try “scroll down” on your screen" : "Or try a dry run on your own screen") {
                    app.missingKey ? app.runInstantDemo() : app.runDemo()
                }
                .buttonStyle(LinkButtonStyle())
                .disabled(!maySend || { if case .running = app.demo { return true }; return false }())
                if let line = app.demoLine { Text(line).font(Theme.caption).foregroundStyle(Theme.text2) }
            }
            VStack(alignment: .leading, spacing: 8) {
                SectionLabel("Mode")
                Picker("", selection: $app.mode) {
                    Text("Action: does it for you").tag(Mode.action)
                    Text("Background: out of sight").tag(Mode.background)
                    Text("Guide: points, you click").tag(Mode.guide)
                }
                .pickerStyle(.segmented).labelsHidden().fixedSize()
            }
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    Keycap(text: "Esc"); Keycap(text: "Esc")
                    Text("Press Esc twice to stop everything, any time.").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                }
                Label(app.confirmRisky ? "It asks first before sends, deletes, purchases, payments and passwords."
                                       : "Asking first is off. Turn it on in Settings › Safety.",
                      systemImage: "hand.raised")
                    .font(.system(size: 12.5)).foregroundStyle(Theme.text2)
            }
            FormGroup {
                ToggleRow(title: "Open Palantiri at login", subtitle: LoginItem.note, isOn: Binding(
                    get: { login }, set: { _ = LoginItem.set($0); login = LoginItem.enabled }), divider: false)
            }
            if let open = app.workingOpenShortcut {
                HStack(spacing: 6) {
                    Keycap(text: open.display)
                    Text("opens Palantiri from any app, even when its menu-bar icon is hidden.").font(Theme.caption).foregroundStyle(Theme.text2)
                }
            } else {
                Text("Open Palantiri any time from its menu-bar icon, or open the app again from Finder.")
                    .font(Theme.caption).foregroundStyle(Theme.text2)
            }
        }
        .onDisappear { token += 1 }
    }

    private func play() {
        token += 1
        let t = token
        running = true
        phase = 1
        let step = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0.7 : 1.1
        for i in 2...5 {
            DispatchQueue.main.asyncAfter(deadline: .now() + step * Double(i - 1)) {
                guard t == token else { return }
                withAnimation(Theme.spring) { phase = i }
                NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                                     userInfo: [.announcement: captions[i]])
                if i == 5 {
                    running = false
                    if app.voiceOn { app.testVoice() }
                }
            }
        }
    }

    private var stage: some View {
        GeometryReader { geo in
            let field = CGPoint(x: geo.size.width * 0.42, y: 78)
            let button = CGPoint(x: geo.size.width * 0.76, y: 78)
            let rest = CGPoint(x: geo.size.width * 0.6, y: 130)
            let orbAt = phase == 2 || phase == 3 ? field : phase == 4 ? button : rest
            ZStack(alignment: .topLeading) {
                // mock app window
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 6) {
                        ForEach([0xFF5F57, 0xFEBC2E, 0x28C840], id: \.self) { Circle().fill(Color(hex: UInt32($0))).frame(width: 8, height: 8) }
                        Spacer()
                        Text("Directory").font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.text2)
                        Spacer()
                    }
                    .padding(.horizontal, 10).frame(height: 26)
                    Hairline()
                    HStack(spacing: 8) {
                        HStack {
                            Image(systemName: "magnifyingglass").font(.system(size: 11)).foregroundStyle(Theme.text3)
                            Text(phase >= 3 ? name : "Search people").font(.system(size: 12))
                                .foregroundStyle(phase >= 3 ? Theme.text : Theme.text3)
                            Spacer()
                        }
                        .padding(.horizontal, 10).frame(height: 28)
                        .background(RoundedRectangle(cornerRadius: 7).fill(Theme.raised))
                        .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(phase == 2 || phase == 3 ? Theme.brand : Theme.hairline, lineWidth: phase == 2 || phase == 3 ? 1 : 0.5))
                        Text("Search").font(.system(size: 12, weight: .semibold)).foregroundStyle(.white)
                            .padding(.horizontal, 12).frame(height: 28)
                            .background(RoundedRectangle(cornerRadius: 7).fill(Theme.brandDeep.opacity(phase == 4 ? 0.7 : 1)))
                    }
                    .padding(14)
                    if phase >= 5 {
                        Text("1 result: \(name), Analytical Engine team").font(.system(size: 11.5)).foregroundStyle(Theme.text2)
                            .padding(.horizontal, 14).transition(.opacity)
                    }
                    Spacer()
                }
                .frame(width: geo.size.width * 0.78)
                .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.panel))
                .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
                .padding(.leading, geo.size.width * 0.04)
                // The companion's pointer, as it looks on screen (the orb is the logo, never a cursor).
                CompanionPointer(tint: Theme.brand, size: 30)
                    .position(orbAt)
                    .animation(.spring(response: 0.7, dampingFraction: 0.75), value: phase)
            }
        }
        .accessibilityHidden(true)
    }
}

// MARK: - Consent window

struct ConsentView: View {
    @EnvironmentObject var app: AppState
    var done: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                OrbImage(size: 34)
                Text("Before Palantiri starts").font(.system(size: 20, weight: .bold)).foregroundStyle(Theme.text)
            }
            DisclosureBlock()
            HStack {
                Spacer()
                Button("Not Now", action: done).buttonStyle(SecondaryButtonStyle()).keyboardShortcut(.cancelAction)
                Button("I Understand") { app.acceptDisclosure(); done() }
                    .buttonStyle(PrimaryButtonStyle())
                    .keyboardShortcut(.defaultAction)
                    .disabled(app.captureMode == .app && app.sharedApp == nil)
            }
        }
        .padding(24)
        .padding(.top, 14)
        .frame(width: 520)
        .background(NightBackground(stars: false))
            }
}
