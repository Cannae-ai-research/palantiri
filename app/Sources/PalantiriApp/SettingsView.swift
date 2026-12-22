import AppKit
import PalantiriClient
import PalantiriCore
import PalantiriOrb
import SwiftUI

struct SettingsView: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        HStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Color.clear.frame(height: 30)
                    ForEach(AppState.Pane.groups, id: \.0) { group, panes in
                        VStack(alignment: .leading, spacing: 1) {
                            Text(group.uppercased())
                                .font(.system(size: 10, weight: .semibold)).tracking(0.6)
                                .foregroundStyle(Theme.text3)
                                .padding(.leading, 10).padding(.bottom, 4)
                            ForEach(panes) { pane in sidebarItem(pane) }
                        }
                    }
                }
                .padding(.horizontal, 10)
                .padding(.bottom, 16)
            }
            .frame(width: 200)
            .background(Theme.black)
            Hairline(vertical: true)
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    if app.settingsPane != .about {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(app.settingsPane.title).font(.system(size: 26, weight: .bold)).foregroundStyle(Theme.text)
                            Text(app.settingsPane.blurb).font(.system(size: 13)).foregroundStyle(Theme.text2)
                        }
                        .padding(.top, 34)
                    }
                    pane
                }
                .padding(.horizontal, 28)
                .padding(.bottom, 28)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(Theme.black)
        }
        .frame(minWidth: 720, idealWidth: 720, maxWidth: .infinity, minHeight: 540, idealHeight: 540, maxHeight: .infinity)
        .ignoresSafeArea()
            }

    private func sidebarItem(_ pane: AppState.Pane) -> some View {
        let on = app.settingsPane == pane
        return Button { withAnimation(Theme.quick) { app.settingsPane = pane } } label: {
            HStack(spacing: 9) {
                Image(systemName: pane.symbol)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.white)
                    .frame(width: 22, height: 22)
                    .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(pane.tint))
                Text(pane.title).font(.system(size: 13, weight: on ? .semibold : .regular)).foregroundStyle(Theme.text)
                Spacer()
            }
            .padding(.horizontal, 8)
            .frame(height: 30)
            .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(on ? Theme.raisedHover : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    @ViewBuilder private var pane: some View {
        switch app.settingsPane {
        case .appearance: AppearancePane()
        case .general: GeneralPane()
        case .models: ModelsPane()
        case .voice: VoicePane()
        case .memory: MemoryPane()
        case .safety: SafetyPane()
        case .shortcuts: ShortcutsPane()
        case .updates: UpdatesPane()
        case .permissions: PermissionsPane()
        case .privacy: PrivacyPane()
        case .advanced: AdvancedPane()
        case .about: AboutPane()
        }
    }
}

// MARK: - General

private struct GeneralPane: View {
    @EnvironmentObject var app: AppState
    @State private var login = LoginItem.enabled
    @State private var loginNote: String?

    var body: some View {
        FormGroup(title: "How Palantiri acts") {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 11) {
                    SettingIcon(symbol: "bolt.fill", tint: Color(hex: 0x2E6BF0))
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Mode").font(.system(size: 13.5, weight: .medium)).foregroundStyle(Theme.text)
                        Text(app.modeNote).font(.system(size: 11.5)).foregroundStyle(Theme.text2)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                ModePicker()
            }
            .padding(.horizontal, 15).padding(.vertical, 12)
            .frame(maxWidth: .infinity, alignment: .leading)
            Hairline().padding(.leading, 50)
            ToggleRow(title: "Show Palantiri's cursor", subtitle: "Appears only while it acts.",
                      isOn: $app.showCompanion, symbol: "cursorarrow", tint: Color(hex: 0x6B6B76))
            FormRow(title: "Speed", subtitle: "How fast it moves while acting.", divider: false,
                    symbol: "gauge.with.dots.needle.50percent", tint: Color(hex: 0xE26A2C)) {
                Picker("", selection: $app.cursorSpeed) {
                    ForEach(ActionSpeed.allCases, id: \.self) { Text($0.title).tag($0.rawValue) }
                }
                .pickerStyle(.segmented).labelsHidden().frame(width: 240)
            }
        }
        FormGroup(title: "Startup", footer: loginNote) {
            ToggleRow(title: "Open at login", isOn: Binding(
                get: { login },
                set: { loginNote = LoginItem.set($0); login = LoginItem.enabled }
            ), symbol: "power", tint: Color(hex: 0x2E9C6A))
            FormRow(title: "Setup guide", subtitle: "Walk through first-run setup again.", divider: false,
                    symbol: "sparkles", tint: Color(hex: 0x8E5BE8)) {
                Button("Open") { app.onShowOnboarding?() }.buttonStyle(SecondaryButtonStyle(compact: true))
            }
        }
        .onAppear { login = LoginItem.enabled; loginNote = LoginItem.note }
    }
}

/// A small coloured icon tile, as rows use.
struct SettingIcon: View {
    var symbol: String
    var tint: Color
    var body: some View {
        Image(systemName: symbol)
            .font(.system(size: 11.5, weight: .semibold))
            .foregroundStyle(.white)
            .frame(width: 24, height: 24)
            .background(RoundedRectangle(cornerRadius: 6.5, style: .continuous).fill(tint))
    }
}

// MARK: - Appearance

private struct AppearancePane: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        HStack(spacing: 14) {
            card("system", "System", sky: nil)
            card("light", "Light", sky: false)
            card("dark", "Dark", sky: true)
        }
        Text("System follows your Mac's light or dark setting. The orb looks the same in every look.")
            .font(.system(size: 11)).foregroundStyle(Theme.text3).padding(.horizontal, 6)
    }

    /// A tiny Palantiri window in that look; `sky` nil = half light, half dark.
    private func card(_ tag: String, _ title: String, sky dark: Bool?) -> some View {
        let on = app.appearance == tag
        return Button { withAnimation(Theme.quick) { app.appearance = tag } } label: {
            VStack(spacing: 9) {
                ZStack {
                    if let dark {
                        miniWindow(dark: dark)
                    } else {
                        miniWindow(dark: false)
                            .overlay(alignment: .trailing) {
                                miniWindow(dark: true).mask(alignment: .trailing) {
                                    Rectangle().frame(width: 66)
                                }
                            }
                    }
                }
                .frame(width: 132, height: 86)
                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(on ? Theme.brand : Theme.hairline, lineWidth: on ? 2.5 : 0.5))
                HStack(spacing: 5) {
                    Image(systemName: on ? "checkmark.circle.fill" : "circle")
                        .font(.system(size: 12)).foregroundStyle(on ? Theme.brand : Theme.text3)
                    Text(title).font(.system(size: 12.5, weight: on ? .semibold : .regular)).foregroundStyle(Theme.text)
                }
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(title) appearance")
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func miniWindow(dark: Bool) -> some View {
        let bg = dark ? Color.black : Color.white
        let ink = dark ? Color.white : Color.black
        return ZStack {
            bg
            // a few stars
            ForEach(0..<14, id: \.self) { i in
                Circle().fill(ink.opacity(0.5))
                    .frame(width: 1.6, height: 1.6)
                    .position(x: CGFloat((i * 37) % 128) + 2, y: CGFloat((i * 53) % 80) + 3)
            }
            HStack(spacing: 0) {
                Rectangle().fill(dark ? Color(white: 0.06) : Color(white: 0.95)).frame(width: 30)
                Spacer()
            }
            VStack(spacing: 5) {
                OrbView(state: OrbState(glow: 0.6), radius: 0.8).frame(width: 26, height: 26)
                RoundedRectangle(cornerRadius: 2).fill(ink.opacity(0.85)).frame(width: 42, height: 6)
                RoundedRectangle(cornerRadius: 2).fill(ink.opacity(0.3)).frame(width: 30, height: 3)
            }
            .offset(x: 14)
        }
    }
}

// MARK: - Updates

private struct UpdatesPane: View {
    private let canCheck = Updates.canCheck
    @State private var ready = false
    @State private var lastCheck: Date?
    @State private var autoCheck = false
    @State private var autoDownload = false

    private var version: String {
        let info = Bundle.main.infoDictionary
        let short = info?["CFBundleShortVersionString"] as? String ?? "0.1"
        return (info?["CFBundleVersion"] as? String).map { "\(short) (\($0))" } ?? short
    }

    var body: some View {
        FormGroup(title: "Version") {
            FormRow(title: "Palantiri", subtitle: "Version \(version)", symbol: "app.badge.checkmark", tint: Color(hex: 0x2E6BF0)) { EmptyView() }
            FormRow(title: "Check for updates",
                    subtitle: lastCheck.map { "Last checked \($0.formatted(date: .abbreviated, time: .shortened))." } ?? "Not checked yet.",
                    divider: false, symbol: "arrow.clockwise", tint: Color(hex: 0x2E9C6A)) {
                Button("Check Now") { Updates.updater?.checkForUpdates() }
                    .buttonStyle(SecondaryButtonStyle(compact: true))
                    .disabled(!ready)
            }
        }
        FormGroup(title: "Automatic updates", footer: "Every update is checked against Cannae ai's signature before it installs.") {
            ToggleRow(title: "Check automatically", subtitle: "Looks for a new version in the background.",
                      isOn: Binding(get: { autoCheck }, set: { Updates.updater?.automaticallyChecksForUpdates = $0; refresh() }),
                      symbol: "clock.arrow.circlepath", tint: Color(hex: 0x1E8FBF))
            ToggleRow(title: "Download automatically", subtitle: "Installs new versions when you quit Palantiri.",
                      isOn: Binding(get: { autoDownload }, set: { Updates.updater?.automaticallyDownloadsUpdates = $0; refresh() }),
                      divider: false, symbol: "arrow.down.circle", tint: Color(hex: 0x8E5BE8))
                .disabled(!autoCheck)
                .opacity(autoCheck ? 1 : 0.5)
        }
        .disabled(Updates.updater == nil)
        .onAppear { refresh() }
        .onReceive(canCheck) { ready = $0; refresh() }      // also fires when a check ends
    }

    private func refresh() {
        guard let updater = Updates.updater else { return }
        lastCheck = updater.lastUpdateCheckDate
        autoCheck = updater.automaticallyChecksForUpdates
        autoDownload = updater.automaticallyDownloadsUpdates
    }
}

// MARK: - Models

private struct ModelsPane: View {
    @EnvironmentObject var app: AppState
    private let statusTimer = Timer.publish(every: ProviderStatus.interval, on: .main, in: .common).autoconnect()

    var body: some View {
        // After a Live error, Live's own settings come first.
        if app.liveError != nil { LiveCredentials() }
        FormGroup(title: "Model", footer: app.providerInfo.note.isEmpty ? nil : app.providerInfo.note) {
            FormRow(title: "Provider", symbol: "server.rack", tint: Color(hex: 0x2E6BF0)) {
                Picker("", selection: Binding(get: { app.provider }, set: { app.chooseProvider($0) })) {
                    ForEach(Providers.all) { ProviderLabel(id: $0.id, label: $0.label).tag($0.id) }
                }
                .labelsHidden().frame(width: 240)
            }
            FormRow(title: "Model", subtitle: "From your account, or type any id.", divider: false,
                    symbol: "cpu", tint: Color(hex: 0x8E5BE8)) {
                ModelPicker()
            }
        }
        ProviderCredentials(provider: app.providerInfo)
            .onAppear { ProviderStatus.shared.refresh(credentials: app.savedCredentials()) }
            .onReceive(statusTimer) { _ in ProviderStatus.shared.refresh(credentials: app.savedCredentials()) }
            .onChange(of: app.keysVersion) { ProviderStatus.shared.refresh(credentials: app.savedCredentials(), force: true) }
        if app.liveError == nil { LiveCredentials() }
        FormGroup(title: "Connect", footer: app.providerNote) {
            FormRow(title: "Find what works", subtitle: "Tries your saved keys, Claude Code, Codex and Pi.",
                    symbol: "magnifyingglass", tint: Color(hex: 0x1E8FBF)) {
                Button(app.detectingProviders ? "Looking…" : "Find and Connect") {
                    app.detectProviders(thenConnect: true)
                }
                .buttonStyle(SecondaryButtonStyle(compact: true))
                .lineLimit(1).fixedSize()
                .disabled(app.detectingProviders)
            }
            ToggleRow(title: "Switch automatically",
                      subtitle: "If your model fails at launch, use one that works.",
                      isOn: $app.autoConnectProviders, divider: false, symbol: "arrow.triangle.2.circlepath", tint: Color(hex: 0x2E9C6A))
        }
        FormGroup(title: "Your keys",
                  footer: "Keys stay on this Mac, readable only by your account. They go only to the provider, never into logs.") {
            FormRow(title: "Sent to", subtitle: app.recipients.isEmpty ? "Nothing leaves this Mac." : Text40.list(app.recipients),
                    divider: false, symbol: "key.fill", tint: Color(hex: 0xE26A2C)) { EmptyView() }
        }
    }
}

/// Live's realtime model and where its credentials come from. Live reuses
/// what the person already saved (Microsoft Foundry, Azure OpenAI, then the
/// OpenAI key, in the brain's order), so nothing is entered twice. Without
/// any of them it asks for the OpenAI key once, or a realtime resource of its
/// own (PALANTIRI_LIVE_ENDPOINT and PALANTIRI_LIVE_API_KEY).
private struct LiveCredentials: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        let p = app.providerInfo
        FormGroup(title: "Live voice model") {
            if let error = app.liveError, !app.liveErrorIsMicrophone {
                Text(error).font(Theme.caption).foregroundStyle(Theme.warning)
                    .padding(.horizontal, 14).padding(.top, 10)
            }
            if AppState.realtimeProviders.contains(p.id) {
                FormRow(title: "Live model", subtitle: "Uses your \(p.label) credentials.", divider: false,
                        symbol: "waveform", tint: Color(hex: 0xE0457B)) {
                    LiveModelPicker()
                }
            } else {
                FormRow(title: "Not available with \(p.label)",
                        subtitle: "Live needs OpenAI, Azure OpenAI, Microsoft Foundry or Gemini.",
                        divider: false, symbol: "waveform.slash", tint: Color(hex: 0x6B6B76)) { EmptyView() }
            }
        }
    }
}

/// The realtime model Live uses, filled from `palantiri models --provider live`.
private struct LiveModelPicker: View {
    @EnvironmentObject var app: AppState
    var hasCredentials = true
    @ObservedObject private var catalog = ModelCatalog.shared
    @State private var custom = false
    private var entry: ModelCatalog.Entry? { catalog.lists["live"] }
    private var loading: Bool { catalog.loading.contains("live") }

    private var options: [String] {
        var models = entry?.models ?? []
        if !app.liveModel.isEmpty, !models.contains(app.liveModel) { models.insert(app.liveModel, at: 0) }
        return models
    }

    var body: some View {
        VStack(alignment: .trailing, spacing: 4) {
            HStack(spacing: 6) {
                if custom {
                    NightField(placeholder: "Deployment or model id", text: $app.liveModel, mono: true, submitOnBlur: true) {
                        custom = false
                        app.brainSettingsChanged()
                    }
                } else {
                    Menu {
                        ForEach(options, id: \.self) { m in
                            Button { choose(m) } label: { item(m, selected: m == app.liveModel) }
                        }
                        if !options.isEmpty { Divider() }
                        Button("Custom…") { custom = true }
                    } label: {
                        HStack {
                            Text(app.liveModel.isEmpty ? "None" : app.liveModel)
                                .font(Theme.mono).lineLimit(1).truncationMode(.middle)
                            Spacer(minLength: 4)
                            if loading { ProgressView().controlSize(.mini) }
                        }
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.visible)
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Theme.raised))
                    .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
                }
                Button { reload(force: true) } label: {
                    Image(systemName: "arrow.clockwise").font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Theme.text2).frame(width: 26, height: 26)
                }
                .buttonStyle(.plain)
                .help("Look for realtime models again")
                .disabled(loading)
            }
            .frame(width: 240)
            if hasCredentials, let entry, entry.models.isEmpty, !loading {
                Text("No realtime model found. On Azure, deploy gpt-realtime in Azure AI Foundry, then look again.")
                    .font(Theme.caption).foregroundStyle(Theme.warning)
                    .multilineTextAlignment(.trailing)
                    .frame(width: 240, alignment: .trailing)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .onAppear { reload(force: false) }
        .onDisappear { if custom { custom = false; app.brainSettingsChanged() } }
        .onChange(of: app.keysVersion) { reload(force: true) }
    }

    @ViewBuilder private func item(_ title: String, selected: Bool) -> some View {
        if selected { Label(title, systemImage: "checkmark") } else { Text(title) }
    }

    /// Lists with Live's own credentials (and the rest, for OpenAI or Azure fallbacks).
    private func reload(force: Bool) {
        catalog.load("live", credentials: app.liveListingEnv(), force: force)
    }

    private func choose(_ model: String) {
        guard model != app.liveModel else { return }
        app.liveModel = model
        app.brainSettingsChanged()
    }
}

/// Key and setting fields for one provider, with a key check.
struct ProviderCredentials: View {
    @EnvironmentObject var app: AppState
    let provider: ProviderInfo

    private var noKeyText: String {
        switch provider.id {
        case "demo": return "Demo runs on this Mac and never acts. It shows a plan and where it would act."
        case "claude-code": return "Uses your Claude Code sign-in. If it shows a red ×, open Terminal, run claude and sign in."
        case "codex": return "Uses your Codex (ChatGPT) sign-in. If it shows a red ×, open Terminal and run codex login."
        case "pi": return "Uses the provider you set up in Pi. If it shows a red ×, run pi and use /login, or pick a model Pi can reach."
        default: return "This provider needs no key."
        }
    }

    var body: some View {
        if provider.fields.isEmpty {
            FormGroup(title: "Credentials") {
                FormRow(title: "No key needed", subtitle: noKeyText, divider: false) { EmptyView() }
            }
        } else {
            FormGroup(title: "Credentials") {
                ForEach(Array(provider.fields.enumerated()), id: \.element) { i, f in
                    if f.secret {
                        KeyEntryRow(provider: provider, field: f, divider: i < provider.fields.count - 1)
                    } else {
                        PlainSettingRow(field: f, divider: i < provider.fields.count - 1)
                    }
                }
            }
        }
    }
}

private struct PlainSettingRow: View {
    @EnvironmentObject var app: AppState
    let field: ProviderField
    var divider: Bool
    var placeholder: String?
    @State private var value = ""
    @State private var dirty = false

    var body: some View {
        FormRow(title: field.label, subtitle: field.help.isEmpty ? nil : field.help, divider: divider, stacked: true) {
            NightField(placeholder: placeholder ?? (field.optional ? "Optional" : "Required"), text: $value, mono: true,
                       submitOnBlur: true) {
                apply()
            }
            .frame(maxWidth: .infinity)
        }
        .onAppear { value = app.defaults.string(forKey: "env.\(field.env)") ?? "" }
        // Saved as typed, so nothing is lost when the user clicks away; the
        // brain restarts once, on Return or when the pane closes.
        .onChange(of: value) {
            app.defaults.set(value.trimmingCharacters(in: .whitespaces), forKey: "env.\(field.env)")
            dirty = true
        }
        .onDisappear { apply() }
    }

    private func apply() {
        guard dirty else { return }
        dirty = false
        app.brainSettingsChanged()
    }
}

struct KeyEntryRow: View {
    @EnvironmentObject var app: AppState
    let provider: ProviderInfo
    let field: ProviderField
    var divider = true
    /// Saving a key while on the Demo model switches to the key's provider.
    var choosesProvider = true
    @State private var draft = ""
    @State private var replacing = false
    @State private var checking = false
    @State private var verdict: KeyCheck.Verdict?
    @State private var unverified = false
    @State private var saveFailed = false

    var body: some View {
        let saved = app.hasKey(field.env)
        VStack(alignment: .leading, spacing: 0) {
            FormRow(title: field.label, subtitle: subtitle(saved: saved), divider: false, stacked: true) {
                if saved && !replacing {
                    HStack(spacing: 8) {
                        // A live check that the provider answers beats a key-only check.
                        let connected = ProviderStatus.shared.isConnected(provider.id)
                        Label(connected ? "Saved · connected" : (unverified ? "Saved, not verified" : "Saved"),
                              systemImage: "checkmark.seal")
                            .font(Theme.caption).foregroundStyle(connected || !unverified ? Theme.success : Theme.warning)
                        Button("Replace") { replacing = true; draft = "" }.buttonStyle(SecondaryButtonStyle(compact: true))
                    }
                } else {
                    HStack(spacing: 8) {
                        NightField(placeholder: "Paste the key", text: $draft, secure: true, onSubmit: check)
                            .frame(maxWidth: .infinity)
                        Button(checking ? "Checking" : "Check and Save", action: check)
                            .buttonStyle(PrimaryButtonStyle(compact: true))
                            .lineLimit(1)
                            .fixedSize()
                            .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty || checking)
                    }
                }
            }
            if let verdict, !verdict.save {
                HStack(spacing: 8) {
                    Text(verdict.message).font(Theme.caption).foregroundStyle(Theme.danger)
                    Button("Save without checking") { save(unverified: true) }.buttonStyle(LinkButtonStyle())
                }
                .padding(.horizontal, 14).padding(.bottom, 8)
            }
            if saveFailed {
                Text("Could not save the key. Try again.").font(Theme.caption).foregroundStyle(Theme.danger)
                    .padding(.horizontal, 14).padding(.bottom, 8)
            }
            if divider { Hairline().padding(.leading, 14) }
        }
        .onChange(of: provider.id) { draft = ""; verdict = nil; replacing = false }
    }

    private func subtitle(saved: Bool) -> String? {
        var parts: [String] = []
        if !field.help.isEmpty { parts.append(field.help) }
        if let url = provider.keyURL, !saved { parts.append("Get one at \(url).") }
        parts.append("Kept privately on this Mac.")
        return parts.joined(separator: " ")
    }

    private func check() {
        let key = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty, !checking else { return }
        checking = true
        verdict = nil
        let providerID = provider.id
        KeyCheck.run(provider: provider, key: key) { v in
            checking = false
            guard providerID == provider.id, key == draft.trimmingCharacters(in: .whitespacesAndNewlines) else { return }
            verdict = v
            if v.save { save(unverified: !v.checked) }
        }
    }

    private func save(unverified: Bool) {
        if KeyStore.save(draft, account: field.env) {
            saveFailed = false
            self.unverified = unverified
            draft = ""
            replacing = false
            verdict = nil
            app.keysVersion += 1
            if choosesProvider, app.providerInfo.isDemo, let owner = Providers.all.first(where: { $0.keyAccount == field.env }) {
                app.chooseProvider(owner.id)
            } else {
                app.brainSettingsChanged()
            }
        } else {
            saveFailed = true
        }
    }
}

/// One free request to the provider to see whether a key works. No screenshot.
enum KeyCheck {
    struct Verdict { var message: String; var save: Bool; var checked: Bool }

    static func run(provider: ProviderInfo, key: String, done: @escaping (Verdict) -> Void) {
        var request: URLRequest
        switch provider.id {
        case "openai", "openai-chat":
            request = URLRequest(url: URL(string: "https://api.openai.com/v1/models")!)
            request.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        case "anthropic":
            request = URLRequest(url: URL(string: "https://api.anthropic.com/v1/models")!)
            request.setValue(key, forHTTPHeaderField: "x-api-key")
            request.setValue("2023-06-01", forHTTPHeaderField: "anthropic-version")
        case "openrouter":
            request = URLRequest(url: URL(string: "https://openrouter.ai/api/v1/key")!)
            request.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        case "deepseek", "deepseek-anthropic":
            request = URLRequest(url: URL(string: "https://api.deepseek.com/models")!)
            request.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        default:
            done(Verdict(message: "Saved. Palantiri cannot check this provider's key from here.", save: true, checked: false))
            return
        }
        request.timeoutInterval = 12
        URLSession(configuration: .ephemeral).dataTask(with: request) { _, response, error in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            let v: Verdict
            if error != nil || code == 0 {
                v = Verdict(message: "Could not reach \(provider.label) to check the key.", save: false, checked: false)
            } else if code == 401 || code == 403 {
                v = Verdict(message: "\(provider.label) refused this key.", save: false, checked: true)
            } else if (200..<300).contains(code) {
                v = Verdict(message: "The key works.", save: true, checked: true)
            } else {
                v = Verdict(message: "\(provider.label) answered HTTP \(code).", save: false, checked: true)
            }
            DispatchQueue.main.async { done(v) }
        }.resume()
    }
}

// MARK: - Voice

private struct VoicePane: View {
    @EnvironmentObject var app: AppState
    @State private var devices: [AudioDevices.Device] = []
    private let languages: [(String, String)] = [
        ("", "Detect automatically"), ("en", "English"), ("es", "Spanish"), ("fr", "French"), ("de", "German"),
        ("pt", "Portuguese (Brazil)"), ("ar", "Arabic"), ("hi", "Hindi"), ("zh", "Chinese"), ("ja", "Japanese"),
        ("ko", "Korean"), ("ru", "Russian"),
    ]

    var body: some View {
        FormGroup(title: "Talking", footer: liveFooter) {
            ToggleRow(title: "Talk back", subtitle: "Answer out loud. Off: written replies only.",
                      isOn: $app.voiceOn, symbol: "speaker.wave.2.fill", tint: Color(hex: 0xE0457B))
            ToggleRow(title: "Push to talk", subtitle: "Hold \(app.talkCombo.display) to talk instead of opening Live.",
                      isOn: $app.pushToTalk, symbol: "hand.tap.fill", tint: Color(hex: 0xE26A2C))
            ToggleRow(title: "Start in Live", subtitle: "Open Live when Palantiri opens.",
                      isOn: $app.liveAtStart, divider: false, symbol: "play.circle.fill", tint: Color(hex: 0x2E9C6A))
        }
        FormGroup(title: "Listening",
                  footer: "The microphone is on only while Live listens or you hold push to talk.") {
            FormRow(title: "Microphone", divider: false, symbol: "mic.fill", tint: Color(hex: 0xD9443A)) {
                Picker("", selection: Binding(get: { app.microphoneUID ?? "" },
                                              set: { app.microphoneUID = $0.isEmpty ? nil : $0 })) {
                    Text("System default").tag("")
                    ForEach(devices, id: \.uid) { Text($0.name).tag($0.uid) }
                    if let uid = app.microphoneUID, !devices.contains(where: { $0.uid == uid }) {
                        Text("Not connected (system default)").tag(uid)
                    }
                }
                .labelsHidden().frame(width: 240)
            }
        }
        .onAppear { devices = AudioDevices.inputs() }
        LocalTranscriberGroup()
        if app.pushToTalk { speechToText }
    }

    @ViewBuilder private var speechToText: some View {
        FormGroup(title: "Push to talk",
                  footer: app.speechOnDevice
                    ? "Your voice is turned into text on this Mac with Apple's on-device recognizer: no key, and audio never leaves the Mac. Only the words go to the model."
                    : "Your voice goes to the brain's speech service (OpenAI by default, which needs an OpenAI key).") {
            ToggleRow(title: "Recognize speech on this Mac", 
                      subtitle: OnDeviceTranscriber.recognizer(languageCode: app.voiceLanguage) == nil
                        ? "Not available on this Mac for this language; the brain's speech service is used."
                        : "Recommended. Works offline, with no key.",
                      isOn: $app.speechOnDevice, symbol: "lock.shield.fill", tint: Color(hex: 0x2E9C6A))
            FormRow(title: "Language", divider: false, symbol: "globe", tint: Color(hex: 0x2E6BF0)) {
                Picker("", selection: Binding(get: { app.voiceLanguage },
                                              set: { app.voiceLanguage = $0; app.brainSettingsChanged() })) {
                    ForEach(languages, id: \.0) { Text($0.1).tag($0.0) }
                }
                .labelsHidden().frame(width: 240)
            }
        }
    }

    /// The brain's voices (or the realtime ones before it has said), always including the chosen one.
    private var naturalVoices: [VoiceOption] {
        var list = app.brainVoices.isEmpty ? RealtimeVoices.known.map { VoiceOption(id: $0) } : app.brainVoices
        if !list.contains(where: { $0.id == app.naturalVoice }) { list.insert(VoiceOption(id: app.naturalVoice), at: 0) }
        return list
    }

    private var liveFooter: String {
        "\(app.talkCombo.display) opens Live. Talk over Palantiri to interrupt it; press Esc twice to stop."
    }
}

/// Settings › Voice: download or remove Whisper Small.
private struct LocalTranscriberGroup: View {
    @ObservedObject var dl = WhisperDownload.shared
    var body: some View {
        FormGroup(title: "Local transcription",
                  footer: "Lets you speak to models that have no audio input. Models that hear you themselves, like GPT Live and GPT Realtime, do not use it.") {
            FormRow(title: "\(WhisperDownload.name) · \(WhisperDownload.sizeText)", divider: false,
                    symbol: "waveform", tint: Color(hex: 0x2E6BF0)) {
                HStack(spacing: 8) {
                    if dl.state == .downloading {
                        ProgressView(value: dl.progress).progressViewStyle(.linear).frame(width: 120)
                        Text("\(Int(dl.progress * 100))%").font(.system(size: 11.5).monospacedDigit()).foregroundStyle(Theme.text3)
                        Button("Cancel") { dl.cancel() }.buttonStyle(SecondaryButtonStyle(compact: true))
                    } else if dl.state == .done {
                        Label("Downloaded", systemImage: "checkmark.circle.fill").font(.system(size: 12)).foregroundStyle(Theme.success)
                        Button("Remove") { dl.remove() }.buttonStyle(SecondaryButtonStyle(compact: true))
                    } else {
                        Button(dl.state == .idle ? "Download" : "Try Again") { dl.start() }
                            .buttonStyle(PrimaryButtonStyle(compact: true))
                    }
                }
            }
        }
    }
}

// MARK: - Safety

private struct SafetyPane: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        FormGroup(title: "Asking first") {
            ToggleRow(title: "Ask before risky steps", subtitle: "Sending, deleting, paying or typing a password.",
                      isOn: $app.confirmRisky, symbol: "hand.raised.fill", tint: Color(hex: 0xE26A2C))
            FormRow(title: "Answer within", subtitle: "If you don't answer in time, it doesn't happen.",
                    divider: false, symbol: "timer", tint: Color(hex: 0x2E6BF0)) {
                Stepper("\(app.countdown) s", value: $app.countdown, in: 1...10).font(Theme.body).fixedSize()
            }
        }
        FormGroup(title: "Stopping") {
            FormRow(title: "Stop everything", subtitle: "Always works.", symbol: "stop.fill", tint: Color(hex: 0xD9443A)) {
                HStack(spacing: 4) { Keycap(text: "Esc"); Keycap(text: "Esc") }
            }
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 11) {
                    SettingIcon(symbol: "computermouse.fill", tint: Color(hex: 0x6B6B76))
                    Text("Your mouse takes over").font(.system(size: 13.5, weight: .medium)).foregroundStyle(Theme.text)
                }
                Picker("", selection: $app.pointerTolerance) {
                    Text("Sensitive").tag("sensitive"); Text("Standard").tag("standard"); Text("Assistive").tag("assistive")
                }
                .pickerStyle(.segmented).labelsHidden()
                Text(toleranceNote + " (Dry run)").font(.system(size: 11.5)).foregroundStyle(Theme.text2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.horizontal, 15).padding(.vertical, 12)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var toleranceNote: String {
        switch app.pointerTolerance {
        case "sensitive": return "The smallest move of yours stops it."
        case "assistive": return "For gamepad, head and assistive pointers: drift is ignored, a deliberate move still stops it."
        default: return "A short move of yours stops it."
        }
    }
}

// MARK: - Shortcuts

private struct ShortcutsPane: View {
    @EnvironmentObject var app: AppState

    var body: some View {
        FormGroup(title: "Keys", footer: "Shortcuts macOS already uses can't be picked.") {
            FormRow(title: app.pushToTalk ? "Push to talk (hold)" : "Open Live", symbol: "waveform", tint: Color(hex: 0xE0457B)) {
                ShortcutRecorder(value: Binding(get: { app.talkCombo }, set: { if let v = $0 { app.talkCombo = v } }),
                                 others: [app.stopCombo, app.openCombo].compactMap { $0 }, clearable: false)
            }
            FormRow(title: "Open Palantiri", subtitle: app.openShortcutNote, symbol: "macwindow", tint: Color(hex: 0x2E6BF0)) {
                ShortcutRecorder(value: $app.openCombo, others: [app.talkCombo, app.stopCombo].compactMap { $0 }, clearable: true)
            }
            FormRow(title: "Stop everything", subtitle: "Always on.", symbol: "stop.fill", tint: Color(hex: 0xD9443A)) {
                HStack(spacing: 4) { Keycap(text: "Esc"); Keycap(text: "Esc") }
            }
            FormRow(title: "Also stop with", symbol: "stop.circle", tint: Color(hex: 0xE26A2C)) {
                ShortcutRecorder(value: $app.stopCombo, others: [app.talkCombo, app.openCombo].compactMap { $0 }, clearable: true)
            }
            FormRow(title: "Confirm / cancel", divider: false, symbol: "return", tint: Color(hex: 0x6B6B76)) {
                HStack(spacing: 4) { Keycap(text: "Return"); Keycap(text: "Esc") }
            }
        }
        if let note = app.shortcutNote {
            Text(note).font(Theme.caption).foregroundStyle(Theme.danger)
        }
        if app.talkCombo != .controlSpace {
            Button("Restore ⌃Space") { app.talkCombo = .controlSpace }.buttonStyle(LinkButtonStyle())
        }
    }
}

struct ShortcutRecorder: View {
    @Binding var value: KeyCombo?
    var others: [KeyCombo]
    var clearable: Bool
    @State private var recording = false
    @State private var monitor: Any?
    @State private var problem: String?

    var body: some View {
        VStack(alignment: .trailing, spacing: 4) {
            HStack(spacing: 6) {
                Text(recording ? "Press keys" : value?.display ?? "None")
                    .font(.system(size: 12, weight: .medium, design: .rounded))
                    .foregroundStyle(recording ? Theme.brand : Theme.text)
                    .padding(.horizontal, 10)
                    .frame(minWidth: 86, minHeight: 24)
                    .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Theme.raised))
                    .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .strokeBorder(recording ? Theme.brand : Theme.hairline, lineWidth: recording ? 1 : 0.5))
                Button(recording ? "Cancel" : "Change") { recording ? stopRecording() : startRecording() }
                    .buttonStyle(SecondaryButtonStyle(compact: true))
                if clearable && value != nil && !recording {
                    Button("Remove") { value = nil }.buttonStyle(LinkButtonStyle(color: Theme.text3))
                }
            }
            if let p = problem ?? value?.warning {
                Text(p).font(Theme.caption).foregroundStyle(problem != nil ? Theme.danger : Theme.warning)
            }
        }
        .onDisappear(perform: stopRecording)
    }

    private func startRecording() {
        problem = nil
        recording = true
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            let combo = KeyCombo(event: event)
            if combo.keyCode == 53 && !combo.hasRealModifier && !combo.shift { stopRecording(); return nil }
            if let p = combo.problem(others: others) {
                problem = p
            } else {
                problem = nil
                value = combo
                stopRecording()
            }
            return nil
        }
    }

    private func stopRecording() {
        recording = false
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
    }
}

// MARK: - Privacy

struct PrivateAppPicker: View {
    @EnvironmentObject var app: AppState

    var apps: [String] {
        let running = NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular && $0.bundleIdentifier != Bundle.main.bundleIdentifier }
            .compactMap(\.localizedName)
        var all = Set(running)
        if !app.privateApp.isEmpty { all.insert(app.privateApp) }
        return all.sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }
    }

    var body: some View {
        Picker("", selection: $app.privateApp) {
            Text("Pick an app").tag("")
            ForEach(apps, id: \.self) { Text($0).tag($0) }
        }
        .labelsHidden()
        .frame(width: 220)
    }
}

/// What Palantiri remembers between sessions: the notes the user asked it to keep
/// (the brain writes them; this page lists and deletes them).
private struct MemoryPane: View {
    @State private var items: [MemoryStore.Item] = []
    @State private var shortcuts: [SoundShortcuts.Item] = []
    @State private var confirmClear = false

    var body: some View {
        Group { content }
            .onAppear(perform: reload)
    }

    @ViewBuilder private var content: some View {
        FormGroup(title: "Sound shortcuts", footer: "In Live, say “every time I snap three times, open YouTube”.") {
            if shortcuts.isEmpty {
                FormRow(title: "None yet", subtitle: "Snaps or claps, 2 to 6 in a row.", divider: false) { EmptyView() }
            } else {
                ForEach(Array(shortcuts.enumerated()), id: \.element.id) { i, sc in
                    FormRow(title: sc.action, subtitle: sc.pattern, divider: i < shortcuts.count - 1) {
                        Button {
                            SoundShortcuts.remove(sc)
                            reload()
                        } label: {
                            Image(systemName: "trash").font(.system(size: 12)).foregroundStyle(Theme.danger)
                                .frame(width: 26, height: 26).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help("Delete this shortcut")
                        .accessibilityLabel("Delete shortcut: \(sc.pattern)")
                    }
                }
            }
        }
        FormGroup(title: "Remembered", footer: "Say “remember that…” or “from now on…”. Notes stay on this Mac.") {
            if items.isEmpty {
                FormRow(title: "Nothing yet", subtitle: "Try: “Remember that I like YouTube at 1.5x speed.”",
                        divider: false) { EmptyView() }
            } else {
                ForEach(Array(items.enumerated()), id: \.element.id) { i, item in
                    FormRow(title: item.text, subtitle: item.createdText, divider: i < items.count - 1, stacked: false) {
                        Button {
                            MemoryStore.forget(id: item.id)
                            reload()
                        } label: {
                            Image(systemName: "trash").font(.system(size: 12)).foregroundStyle(Theme.danger)
                                .frame(width: 26, height: 26).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help("Forget this")
                        .accessibilityLabel("Forget: \(item.text)")
                    }
                }
            }
        }
        if !items.isEmpty {
            HStack {
                Spacer()
                Button("Forget everything") { confirmClear = true }
                    .buttonStyle(SecondaryButtonStyle(compact: true))
            }
            .confirmationDialog("Forget everything Palantiri remembers?", isPresented: $confirmClear) {
                Button("Forget everything", role: .destructive) { MemoryStore.clear(); reload() }
            } message: {
                Text("This deletes every saved note. It cannot be undone.")
            }
        }
    }

    private func reload() {
        items = MemoryStore.items()
        shortcuts = SoundShortcuts.items()
    }
}

/// Reads and edits the brain's sound shortcuts (sounds.json next to memory.json).
enum SoundShortcuts {
    struct Item: Identifiable, Equatable {
        let sound: String
        let count: Int
        let action: String
        var id: String { "\(sound)\(count)" }
        var pattern: String {
            let what = sound == "clap" ? (count == 1 ? "clap" : "claps") : (count == 1 ? "snap" : "finger snaps")
            return "\(count) \(what)"
        }
    }

    static var url: URL {
        if let o = ProcessInfo.processInfo.environment["PALANTIRI_SOUNDS_FILE"], !o.isEmpty {
            return URL(fileURLWithPath: (o as NSString).expandingTildeInPath)
        }
        return MemoryStore.url.deletingLastPathComponent().appendingPathComponent("sounds.json")
    }

    private static func rows() -> [[String: Any]] {
        guard let data = try? Data(contentsOf: url),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [] }
        return (obj["shortcuts"] as? [[String: Any]]) ?? []
    }

    static func items() -> [Item] {
        rows().compactMap { r in
            guard let s = r["sound"] as? String, let n = r["count"] as? Int, let a = r["action"] as? String,
                  !a.isEmpty else { return nil }
            return Item(sound: s, count: n, action: a)
        }
    }

    static func remove(_ item: Item) {
        let kept = rows().filter { !(($0["sound"] as? String) == item.sound && ($0["count"] as? Int) == item.count) }
        guard let data = try? JSONSerialization.data(withJSONObject: ["version": 1, "shortcuts": kept],
                                                     options: [.prettyPrinted]) else { return }
        let tmp = url.deletingLastPathComponent().appendingPathComponent(".sounds-\(UUID().uuidString).json")
        do {
            try data.write(to: tmp)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: tmp.path)
            _ = try FileManager.default.replaceItemAt(url, withItemAt: tmp)
        } catch {
            try? FileManager.default.removeItem(at: tmp)
        }
    }
}

/// Reads and edits the brain's memory file (same Mac, same user).
enum MemoryStore {
    struct Item: Identifiable, Equatable {
        let id: String
        let text: String
        let created: Double
        var createdText: String {
            created > 0 ? "Saved " + Date(timeIntervalSince1970: created).formatted(date: .abbreviated, time: .omitted) : ""
        }
    }

    static var url: URL {
        if let o = ProcessInfo.processInfo.environment["PALANTIRI_MEMORY_FILE"], !o.isEmpty {
            return URL(fileURLWithPath: (o as NSString).expandingTildeInPath)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Palantiri/memory.json")
    }

    static func items() -> [Item] {
        guard let data = try? Data(contentsOf: url),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = obj["items"] as? [[String: Any]] else { return [] }
        return rows.compactMap { r in
            guard let id = r["id"] as? String, let text = r["text"] as? String, !text.isEmpty else { return nil }
            return Item(id: id, text: text, created: (r["created"] as? Double) ?? 0)
        }
    }

    static func forget(id: String) { write(rawRows().filter { ($0["id"] as? String) != id }) }
    static func clear() { write([]) }

    private static func rawRows() -> [[String: Any]] {
        guard let data = try? Data(contentsOf: url),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [] }
        return (obj["items"] as? [[String: Any]]) ?? []
    }

    private static func write(_ rows: [[String: Any]]) {
        guard let data = try? JSONSerialization.data(withJSONObject: ["version": 1, "items": rows],
                                                     options: [.prettyPrinted]) else { return }
        let dir = url.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true,
                                                 attributes: [.posixPermissions: 0o700])
        let tmp = dir.appendingPathComponent(".memory-\(UUID().uuidString).json")
        do {
            try data.write(to: tmp)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: tmp.path)
            _ = try FileManager.default.replaceItemAt(url, withItemAt: tmp)
        } catch {
            try? FileManager.default.removeItem(at: tmp)
        }
    }
}

private struct PrivacyPane: View {
    @EnvironmentObject var app: AppState
    @State private var refresh = 0

    var body: some View {
        FormGroup(title: "What leaves your Mac", footer: explanation) {
            FormRow(title: "Share", symbol: "rectangle.on.rectangle", tint: Color(hex: 0x2E6BF0)) {
                Picker("", selection: $app.captureMode) {
                    Text("Whole screen").tag(CaptureScope.screen)
                    Text("Private mode: one app").tag(CaptureScope.app)
                }
                .pickerStyle(.segmented).labelsHidden().frame(width: 260)
            }
            if app.captureMode == .app {
                FormRow(title: "App to share", symbol: "app.fill", tint: Color(hex: 0x8E5BE8)) { PrivateAppPicker() }
            }
            FormRow(title: app.indicatorSentence + ".", divider: false) { EmptyView() }
        }
        FormGroup(title: "What the model sees") {
            ToggleRow(title: "Let the model see Palantiri", subtitle: "Off: Palantiri's own windows are left out.",
                      isOn: $app.letModelSeeApp, divider: false, symbol: "eye.fill", tint: Color(hex: 0x1E8FBF))
        }
        FormGroup(title: "Permissions") {
            FormRow(title: "macOS permissions", subtitle: "See, allow or revoke.", divider: false,
                    symbol: "checkmark.shield.fill", tint: Color(hex: 0x2E9C6A)) {
                Button("Open") { app.onShowSettings?(.permissions) }
                    .buttonStyle(SecondaryButtonStyle(compact: true)).lineLimit(1).fixedSize()
            }
        }
        FormGroup(title: "Consent") {
            FormRow(title: "You agreed to send to", 
                    subtitle: app.consent.map { $0.isEmpty ? "Nothing leaves this Mac." : Text40.list($0) } ?? "Not agreed yet.",
                    divider: false, symbol: "doc.text.fill", tint: Color(hex: 0xE26A2C)) {
                Button("Review") { app.onShowConsent?() }.buttonStyle(SecondaryButtonStyle(compact: true))
            }
        }
    }

    private var explanation: String {
        app.captureMode == .screen
            ? "Palantiri sees your screen while it works, plus your voice."
            : "Palantiri sees and acts in that one app only."
    }
}

// MARK: - Advanced

private struct AdvancedPane: View {
    @EnvironmentObject var app: AppState
    @State private var url = ""
    @State private var confirmClear = false

    var body: some View {
        FormGroup(title: "Brain", footer: app.brainNote) {
            FormRow(title: "Address", symbol: "brain", tint: Color(hex: 0x8E5BE8)) {
                HStack(spacing: 8) {
                    StatusPill(text: app.status.word, tone: app.status.tone)
                    NightField(placeholder: AppState.defaultBrainURL, text: $url, mono: true) { commit(reconnect: true) }
                        .frame(width: 250)
                    if case .unreachable = app.status {
                        Button("Retry", action: app.connect).buttonStyle(SecondaryButtonStyle(compact: true))
                    }
                }
            }
            ToggleRow(title: "Start it automatically", subtitle: "If nothing answers, start one on this Mac.",
                      isOn: $app.autoStartBrain, divider: false, symbol: "play.fill", tint: Color(hex: 0x2E9C6A))
        }
        .onAppear { url = app.brainURL }
        .onDisappear { commit(reconnect: false) }
        FormGroup(title: "History") {
            FormRow(title: "Task history", subtitle: "\(app.tasks.count) tasks on this Mac (newest 200).", divider: false,
                    symbol: "clock.arrow.circlepath", tint: Color(hex: 0x6B6B76)) {
                Button("Clear History") { confirmClear = true }
                    .buttonStyle(SecondaryButtonStyle(compact: true))
                    .disabled(app.tasks.isEmpty)
                    .confirmationDialog("Clear all task history?", isPresented: $confirmClear) {
                        Button("Clear History", role: .destructive, action: app.clearHistory)
                    } message: {
                        Text("This removes every task kept on this Mac. It cannot be undone.")
                    }
            }
        }
    }

    /// Saves the brain address as typed (empty means the default). Return
    /// reconnects even when it is unchanged; leaving the pane only applies a change.
    private func commit(reconnect: Bool) {
        let typed = url.trimmingCharacters(in: .whitespaces)
        let next = typed.isEmpty ? AppState.defaultBrainURL : typed
        let changed = next != app.brainURL
        if changed { app.brainURL = next }
        if changed || reconnect { app.connect() }
    }
}

// MARK: - About

private struct AboutPane: View {
    var body: some View {
        VStack(spacing: 14) {
            OrbView(state: OrbState(glow: 0.8), radius: 0.66).frame(width: 160, height: 160).padding(-20)
            HeroTitle(size: 38)
            Text("You speak, it does.").font(.system(size: 14)).foregroundStyle(Theme.text2)
            Text("Version \(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.1"). Open source and model-agnostic, by Cannae ai.")
                .font(Theme.caption).foregroundStyle(Theme.text3)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 20)
    }
}
