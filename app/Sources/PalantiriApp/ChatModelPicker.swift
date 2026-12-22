import AppKit
import PalantiriOrb
import SwiftUI

// The model picker in the ask bar: a chip with the provider's logo and the
// model, opening a two-column picker (providers on the left with their live
// status, that provider's models on the right) with a search field on top.
// Same layout as Basilisk's composer picker, drawn in Palantiri's own style.

// MARK: - Provider logos

/// The provider marks bundled in Resources/ProviderLogos (CC0 SVG logos).
enum ProviderLogos {
    /// Logo file for a provider id (several providers share a brand).
    static func key(_ id: String) -> String? {
        switch id {
        case "anthropic": return "anthropic"
        case "openai": return "openai"
        case "gemini", "gemini-computer-use": return "gemini"
        case "vercel": return "vercel"
        case "azure": return "azure"
        case "foundry": return "foundry"
        case "bedrock": return "bedrock"
        case "deepseek": return "deepseek"
        case "openrouter": return "openrouter"
        case "claude-code": return "claude-code"
        case "codex": return "codex"
        case "pi": return "pi"
        default: return nil
        }
    }

    /// One-colour marks (drawn in the text colour so they read on black).
    private static let mono: Set<String> = ["anthropic", "openai", "codex", "bedrock", "gemini", "vercel"]
    private static var cache: [String: NSImage] = [:]

    static func image(_ id: String) -> (NSImage, Bool)? {
        guard let key = key(id) else { return nil }
        let isMono = mono.contains(key)
        if let hit = cache[key] { return (hit, isMono) }
        let url = Bundle.main.resourceURL?.appendingPathComponent("ProviderLogos/\(key).svg")
            ?? URL(fileURLWithPath: "")
        let fallback = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Resources/ProviderLogos/\(key).svg")
        guard let img = NSImage(contentsOf: url) ?? NSImage(contentsOf: fallback) else { return nil }
        img.isTemplate = isMono
        cache[key] = img
        return (img, isMono)
    }
}

struct ProviderLogo: View {
    let id: String
    var size: CGFloat = 15

    var body: some View {
        Group {
            if let (img, mono) = ProviderLogos.image(id) {
                Image(nsImage: img)
                    .resizable()
                    .renderingMode(mono ? .template : .original)
                    .aspectRatio(contentMode: .fit)
                    .foregroundStyle(Theme.text)
            } else if id == "demo" {
                OrbImage(size: size)
            } else {
                Image(systemName: "cpu").resizable().aspectRatio(contentMode: .fit).foregroundStyle(Theme.text2)
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

// MARK: - Chip

/// The ask bar's model chip: logo + model, opens the picker above the bar.
/// Live's model pill: only realtime (voice) models of the provider Live runs on.
struct LiveModelChip: View {
    @EnvironmentObject var app: AppState
    var scale: CGFloat = 1

    /// The model name, shortened in the middle past 40 characters.
    @ObservedObject private var status = ProviderStatus.shared

    private var label: String {
        if app.missingKey || status.isDisconnected(app.provider) { return "Not connected" }
        // A Live model of another provider (gpt-realtime under DeepSeek) is not this provider's.
        let chat = ModelPickerPopover.chatLive.contains(app.provider)
        let mine = chat ? app.liveModel.hasPrefix("\(app.provider):")
                        : !ModelPickerPopover.chatLive.contains(where: { app.liveModel.hasPrefix("\($0):") })
        if app.liveModel.isEmpty || !mine { return "Not connected" }
        let m = ModelPickerPopover.liveName(app.liveModel)
        guard m.count > 40 else { return m }
        return String(m.prefix(24)) + "…" + String(m.suffix(14))
    }
    @ObservedObject private var catalog = ModelCatalog.shared
    @State private var open = false
    @State private var browsed: String?
    @State private var hover = false

    var body: some View {
        Button {
            open.toggle()
            if open { catalog.load("live", credentials: app.liveListingEnv(), force: true) }
        } label: {
            HStack(spacing: 6 * scale) {
                ProviderLogo(id: app.provider, size: 14 * scale)
                // The pill hugs the name: short names make a short pill, the
                // arrow sits right after the name, very long ones are shortened.
                HStack(spacing: 3 * scale) {
                    Text(label)
                        .font(.system(size: 12 * scale, weight: .medium))
                        .foregroundStyle(Theme.text2)
                        .lineLimit(1)
                        .fixedSize()
                    Image(systemName: "chevron.up")
                        .font(.system(size: 8 * scale, weight: .bold))
                        .foregroundStyle(Theme.text3)
                }
            }
            .padding(.horizontal, 10 * scale)
            .frame(height: 28 * scale)
            .background(Capsule().fill(hover || open ? Theme.raisedHover : Color.clear))
            .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .help("Live model: \(app.liveModel)")
        .accessibilityLabel("Live model: \(app.liveModel)")
        // Closing the picker keeps the provider clicked last, at once (like any other picker).
        .onChange(of: open) { _, isOpen in
            if !isOpen, let id = browsed, id != app.provider { app.chooseProvider(id) }
            if !isOpen { browsed = nil }
        }
        .popover(isPresented: $open, arrowEdge: .top) {
            ModelPickerPopover(live: true, browsed: $browsed) { open = false }
                .environmentObject(app)
        }
    }
}

private struct LiveModelList: View {
    @EnvironmentObject var app: AppState
    @ObservedObject private var catalog = ModelCatalog.shared
    @ObservedObject private var status = ProviderStatus.shared
    var done: () -> Void

    private var models: [String] {
        guard app.providerSupportsLive else { return [] }
        var m = catalog.lists["live"]?.models ?? []
        // Keep the current choice visible (a realtime model, or one that hears audio).
        if !app.liveModel.isEmpty, !m.contains(app.liveModel) { m.insert(app.liveModel, at: 0) }
        return m
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                ProviderLogo(id: app.provider, size: 16)
                Text("Live models").font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                Spacer()
                Text(app.providerInfo.label).font(.system(size: 11)).foregroundStyle(Theme.text3)
            }
            .padding(.horizontal, 12).padding(.vertical, 10)
            Hairline()
            if status.isDisconnected(app.provider) {
                // Nothing to pick until a provider works: never show a saved model that cannot run.
                note("\(app.providerInfo.label) isn't connected. Add its key in Settings › Models.")
                Button("Open Settings › Models") { done(); app.onShowSettings?(.models) }
                    .buttonStyle(SecondaryButtonStyle(compact: true))
                    .padding([.horizontal, .bottom], 12)
            } else if !app.providerSupportsLive {
                note("Live runs on OpenAI, Azure OpenAI, Microsoft Foundry or Google Gemini. "
                     + "Pick one of those as your provider on the Text page.")
            } else if catalog.loading.contains("live") && models.isEmpty {
                HStack { ProgressView().controlSize(.small); Text("Finding live models…").font(Theme.caption)
                    .foregroundStyle(Theme.text2) }
                    .padding(12)
            } else if models.isEmpty {
                note("No live (realtime) models on \(app.providerInfo.label) yet. Deploy one, such as "
                     + "gpt-realtime, then open this again.")
            } else {
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(models, id: \.self) { m in
                            Button { pick(m) } label: {
                                HStack {
                                    Text(m).font(.system(size: 12.5, design: .monospaced)).foregroundStyle(Theme.text)
                                    Spacer()
                                    if m == app.liveModel {
                                        Image(systemName: "checkmark").font(.system(size: 11, weight: .bold))
                                            .foregroundStyle(Theme.brand)
                                    }
                                }
                                .padding(.horizontal, 10).frame(height: 30)
                                .background(RoundedRectangle(cornerRadius: 7, style: .continuous)
                                    .fill(m == app.liveModel ? Theme.raisedHover : .clear))
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(6)
                }
                .frame(maxHeight: 260)
            }
        }
        .frame(width: 300)
        .background(Theme.raised)
    }

    private func note(_ text: String) -> some View {
        Text(text).font(Theme.caption).foregroundStyle(Theme.text2)
            .fixedSize(horizontal: false, vertical: true)
            .padding(12)
    }

    private func pick(_ m: String) {
        done()
        guard m != app.liveModel else { return }
        app.liveModel = m
        app.brainSettingsChanged()
    }
}

struct ModelChip: View {
    @EnvironmentObject var app: AppState
    @State private var open = false
    @State private var browsed: String?
    @State private var hover = false

    private var label: String {
        let p = app.providerInfo
        let m = app.model.trimmingCharacters(in: .whitespaces)
        if p.isDemo { return "Demo" }
        if m.isEmpty { return p.label }
        return m
    }

    /// The label, shortened in the middle past 32 characters.
    private var short: String {
        let m = label
        guard m.count > 32 else { return m }
        return String(m.prefix(19)) + "…" + String(m.suffix(12))
    }

    var body: some View {
        Button { open.toggle() } label: {
            HStack(spacing: 6) {
                ProviderLogo(id: app.provider, size: 14)
                // Hugs the name, the arrow right after it (long names shortened).
                HStack(spacing: 3) {
                    Text(short)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Theme.text2)
                        .lineLimit(1)
                        .fixedSize()
                    Image(systemName: "chevron.up")
                        .font(.system(size: 8, weight: .bold))
                        .foregroundStyle(Theme.text3)
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 28)
            .background(Capsule().fill(hover || open ? Theme.raisedHover : Color.clear))
            .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .help("Model: \(app.providerInfo.label)\(app.model.isEmpty ? "" : " · \(app.model)")")
        .accessibilityLabel("Model: \(app.providerInfo.label) \(app.model)")
        // Closing the picker keeps the provider clicked last, at once (like any other picker).
        .onChange(of: open) { _, isOpen in
            if !isOpen, let id = browsed, id != app.provider { app.chooseProvider(id) }
            if !isOpen { browsed = nil }
        }
        .popover(isPresented: $open, arrowEdge: .top) {
            ModelPickerPopover(browsed: $browsed) { open = false }
                .environmentObject(app)
        }
    }
}

// MARK: - Picker

struct ModelPickerPopover: View {
    @EnvironmentObject var app: AppState
    @ObservedObject private var catalog = ModelCatalog.shared
    @ObservedObject private var status = ProviderStatus.shared
    /// Live's picker: the providers Live runs on, each with its Live models.
    var live = false
    /// The provider clicked last, for the pill to keep when the picker closes.
    var browsed: Binding<String?> = .constant(nil)
    let close: () -> Void
    @State private var query = ""
    @State private var active: String?
    @FocusState private var searchFocused: Bool

    private static let groups: [(title: String, ids: [String])] = [
        ("Cloud APIs", ["anthropic", "openai", "gemini", "openrouter", "deepseek", "vercel"]),
        ("Cloud resources", ["azure", "foundry", "bedrock"]),
        ("Agent tools", ["claude-code", "codex", "pi"]),
    ]

    /// Providers with Live models of their own (realtime, or chat models listed for Live).
    static let liveVendors: Set<String> = ["openai", "gemini", "azure", "foundry"]
    /// Providers whose chat models run in Live turn by turn (the user's words written down).
    static let chatLive: Set<String> = ["anthropic", "openrouter", "deepseek", "vercel", "bedrock"]
    /// Live's picker lists only providers that run Live; the Text picker lists them all.
    private var shownGroups: [(title: String, ids: [String])] {
        guard live else { return Self.groups }
        return Self.groups.map { g in (g.title, g.ids.filter { Self.liveVendors.contains($0) || Self.chatLive.contains($0) }) }
            .filter { !$0.ids.isEmpty }
    }

    /// A group's providers, connected first (catalogue order within each half).
    private func providers(_ ids: [String]) -> [ProviderInfo] {
        let list = ids.map { Providers.info($0) }
        return list.filter { status.isConnected($0.id) } + list.filter { !status.isConnected($0.id) }
    }
    private var shownID: String {
        if let active { return active }
        // Live's picker opens on OpenAI when the chosen provider does not run Live.
        if live, !Self.liveVendors.contains(app.provider), !Self.chatLive.contains(app.provider) { return "openai" }
        return app.provider
    }
    private var shown: ProviderInfo { Providers.info(shownID) }
    private var needle: String { query.trimmingCharacters(in: .whitespaces).lowercased() }

    var body: some View {
        VStack(spacing: 0) {
            search
            Hairline()
            HStack(spacing: 0) {
                rail.frame(width: 220)
                Rectangle().fill(Theme.hairline).frame(width: 0.5)
                list.frame(maxWidth: .infinity)
            }
        }
        .frame(width: 560, height: 400)
        .background(Theme.panel)
        .onAppear {
            searchFocused = true
            if live { catalog.load("live", credentials: app.liveListingEnv(), force: true) }
            let creds = app.savedCredentials()
            ProviderStatus.shared.refresh(credentials: creds)
            catalog.load(app.provider, credentials: creds)
            for p in Providers.all where status.isConnected(p.id) { catalog.load(p.id, credentials: creds) }
        }
        .onChange(of: active) { if let id = active { catalog.load(id, credentials: app.savedCredentials()) } }
    }

    // MARK: Search

    private var search: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass").font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text3)
            TextField("", text: $query, prompt: Text("Search models, or type provider:model").foregroundColor(Theme.text3))
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .foregroundStyle(Theme.text)
                .focused($searchFocused)
                .onSubmit(useTyped)
        }
        .padding(.horizontal, 14)
        .frame(height: 42)
    }

    // MARK: Rail

    private var rail: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 1) {
                ForEach(shownGroups, id: \.title) { group in
                    railTitle(group.title)
                    ForEach(providers(group.ids)) { railRow($0) }
                }
            }
            .padding(8)
        }
    }

    private func railTitle(_ text: String) -> some View {
        Text(text.uppercased())
            .font(.system(size: 10, weight: .semibold))
            .tracking(0.6)
            .foregroundStyle(Theme.text3)
            .padding(.horizontal, 8)
            .padding(.top, 10)
            .padding(.bottom, 4)
    }

    private func railRow(_ p: ProviderInfo) -> some View {
        let isShown = needle.isEmpty && shownID == p.id
        let isCurrent = app.provider == p.id
        let ok = status.isConnected(p.id)
        return Button { active = p.id; browsed.wrappedValue = p.id; query = "" } label: {
            HStack(spacing: 8) {
                Circle().fill(ok ? Theme.success : Theme.text3.opacity(0.5)).frame(width: 6, height: 6)
                ProviderLogo(id: p.id, size: 15)
                Text(Self.shortLabel(p))
                    .font(.system(size: 12.5, weight: isCurrent ? .semibold : .regular))
                    .foregroundStyle(ok ? Theme.text : Theme.text2)
                    .lineLimit(1)
                Spacer(minLength: 0)
                if isCurrent {
                    Image(systemName: "checkmark").font(.system(size: 9, weight: .bold)).foregroundStyle(Theme.brand)
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 30)
            .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(isShown ? Theme.raisedHover : Color.clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(status.reason(p.id))
    }

    /// Rail names short enough for the column.
    static func shortLabel(_ p: ProviderInfo) -> String {
        switch p.id {
        case "gemini-computer-use": return "Gemini Computer Use"
        case "demo": return "Demo"
        default: return p.label
        }
    }

    // MARK: Models

    private var list: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 1) {
                if needle.isEmpty {
                    header(shown)
                    let models = models(for: shown)
                    if catalog.loading.contains(live ? "live" : shown.id) && models.isEmpty {
                        HStack { ProgressView().controlSize(.small); Text("Loading models…").font(Theme.caption).foregroundStyle(Theme.text3) }
                            .padding(10)
                    } else if models.isEmpty && live {
                        Text(status.isConnected(shown.id) ? "No Live models on \(shown.label)."
                             : "Add this provider's key in Settings › Models to see its Live models.")
                            .font(Theme.caption).foregroundStyle(Theme.text3).padding(10)
                    } else if models.isEmpty {
                        Text(status.isConnected(shown.id) ? "No models listed. Type one in the search field."
                             : "Add this provider's key in Settings › Models to see its models.")
                            .font(Theme.caption).foregroundStyle(Theme.text3).padding(10)
                    }
                    ForEach(models, id: \.self) { m in modelRow(shown, m) }
                    if !status.isConnected(shown.id) && !shown.isDemo {
                        Button("Open Settings › Models") { close(); app.onShowSettings?(.models) }
                            .buttonStyle(SecondaryButtonStyle(compact: true))
                            .padding(10)
                    }
                } else {
                    let hits = searchHits()
                    if !hits.contains(where: { "\($0.0.id):\($0.1)" == typedSpec.spec }) {
                        Button(action: useTyped) {
                            HStack(spacing: 6) {
                                Text("Use").foregroundStyle(Theme.text2)
                                Text(typedSpec.spec).font(Theme.mono).foregroundStyle(Theme.text)
                                Spacer(minLength: 0)
                            }
                            .font(.system(size: 12.5))
                            .padding(.horizontal, 10).frame(height: 32)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                    ForEach(hits, id: \.2) { p, m, _ in modelRow(p, m, showProvider: true) }
                }
            }
            .padding(8)
        }
    }

    private func header(_ p: ProviderInfo) -> some View {
        HStack(spacing: 8) {
            ProviderLogo(id: p.id, size: 16)
            Text(p.label).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
            Spacer(minLength: 0)
            let ok = status.isConnected(p.id)
            Text(ok ? "Ready" : (status.checking ? "Checking…" : "Not connected"))
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(ok ? Theme.success : Theme.text3)
                .padding(.horizontal, 7).padding(.vertical, 2)
                .background(Capsule().fill((ok ? Theme.success : Theme.text3).opacity(0.12)))
        }
        .padding(.horizontal, 10)
        .padding(.top, 4)
        .padding(.bottom, 8)
    }

    private func modelRow(_ p: ProviderInfo, _ m: String, showProvider: Bool = false) -> some View {
        let selected = live ? (app.provider == p.id && app.liveModel == Self.liveID(p.id, m))
                            : (app.provider == p.id && app.model == m)
        return Button { pick(p.id, m) } label: {
            HStack(spacing: 6) {
                if showProvider {
                    ProviderLogo(id: p.id, size: 13)
                    Text(p.label + " ·").font(.system(size: 12)).foregroundStyle(Theme.text3)
                }
                Text(m.isEmpty ? "\(p.label) default model" : m)
                    .font(m.isEmpty ? .system(size: 12.5) : Theme.mono)
                    .foregroundStyle(status.isConnected(p.id) || p.isDemo ? Theme.text : Theme.text2)
                    .lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 0)
                if selected {
                    Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(Theme.brand)
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(selected ? Theme.brand.opacity(0.14) : Color.clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    // MARK: Data

    private func models(for p: ProviderInfo) -> [String] {
        if live && Self.liveVendors.contains(p.id) { return liveModels(for: p) }
        if live && !Self.chatLive.contains(p.id) { return [] }
        if live && !status.isConnected(p.id) { return [] }
        if p.isDemo { return ["demo"] }
        guard status.isConnected(p.id) else { return [] }
        let list = catalog.lists[p.id]?.models ?? []
        // Agent tools list nothing: they run their own default model.
        if list.isEmpty, !p.needsKey, p.fields.isEmpty { return [""] }
        return list
    }

    /// The Live model id: "anthropic:claude-…" for a chat provider run turn by turn, else the name.
    static func liveID(_ provider: String, _ model: String) -> String {
        chatLive.contains(provider) ? "\(provider):\(model)" : model
    }

    /// A Live model id as shown: without the provider in front.
    static func liveName(_ id: String) -> String {
        let parts = id.split(separator: ":", maxSplits: 1)
        if parts.count == 2, chatLive.contains(String(parts[0])) { return String(parts[1]) }
        return id
    }

    /// Live models for a provider: the Live list when the cloud it comes from is that
    /// provider's. The current Live model stays visible, but only while its provider works.
    private func liveModels(for p: ProviderInfo) -> [String] {
        // A provider that is not connected has nothing to pick: never a saved or fallback name.
        guard status.isConnected(p.id) else { return [] }
        let entry = catalog.lists["live"]
        let vendor = entry?.detail ?? ""
        let owns: Bool
        switch p.id {
        case "azure", "foundry": owns = vendor == "azure"
        case "openai": owns = vendor == "openai"
        case "gemini", "gemini-computer-use": owns = vendor == "gemini"
        default: owns = false
        }
        var seen = Set<String>()
        var list = owns ? (entry?.models ?? []).filter { seen.insert($0).inserted } : []
        if p.id == app.provider, status.isConnected(p.id), !app.liveModel.isEmpty, !list.contains(app.liveModel) {
            list.insert(app.liveModel, at: 0)
        }
        return list
    }

    /// Matches across every provider whose models are loaded.
    private func searchHits() -> [(ProviderInfo, String, String)] {
        var out: [(ProviderInfo, String, String)] = []
        let shownIDs = Set(shownGroups.flatMap(\.ids))
        for p in Providers.all where shownIDs.contains(p.id) {
            let matchesProvider = p.label.lowercased().contains(needle) || p.id.contains(needle)
            for m in models(for: p) where matchesProvider || m.lowercased().contains(needle) {
                out.append((p, m, "\(p.id):\(m)"))
            }
        }
        return Array(out.prefix(60))
    }

    /// What Return in the search field picks: `provider:model`, or a model of
    /// the provider being shown.
    private var typedSpec: (provider: String, model: String, spec: String) {
        let q = query.trimmingCharacters(in: .whitespaces)
        if let colon = q.firstIndex(of: ":") {
            let pid = String(q[..<colon]).lowercased()
            if Providers.all.contains(where: { $0.id == pid }) {
                let m = String(q[q.index(after: colon)...])
                return (pid, m, "\(pid):\(m)")
            }
        }
        return (shownID, q, "\(shownID):\(q)")
    }

    private func useTyped() {
        let t = typedSpec
        guard !query.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        pick(t.provider, t.model)
    }

    private func pick(_ provider: String, _ model: String) {
        if live {
            // Live follows the provider: picking a Live model switches to its provider too.
            if provider != app.provider { app.chooseProvider(provider) }
            if Self.chatLive.contains(provider), app.model != model { app.model = model }
            let id = Self.liveID(provider, model)
            if app.liveModel != id { app.liveModel = id }
            app.brainSettingsChanged()
            close()
            return
        }
        if provider != app.provider { app.chooseProvider(provider) }
        if app.model != model { app.model = model }
        app.brainSettingsChanged()
        close()
    }
}
