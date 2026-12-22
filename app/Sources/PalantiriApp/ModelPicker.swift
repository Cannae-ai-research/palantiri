import Foundation
import PalantiriClient
import PalantiriCore
import SwiftUI

/// The models each provider offers, fetched by the brain (`palantiri models`)
/// with the user's saved credentials: live lists (Azure and Foundry
/// deployments, Ollama models, Pi's catalogue, the providers' model endpoints)
/// or Basilisk's suggestions. Cached per provider for the app's lifetime.
@MainActor
final class ModelCatalog: ObservableObject {
    static let shared = ModelCatalog()

    struct Entry: Codable {
        var provider: String
        var models: [String]
        var source: String
        var detail: String
    }

    @Published private(set) var lists: [String: Entry] = ModelCatalog.readSaved()
    @Published private(set) var loading: Set<String> = []

    /// The lists last fetched, kept on this Mac so pickers open with them at once
    /// (each is fetched again in the background).
    private static var savedURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Palantiri/model-lists.json")
    }

    private static func readSaved() -> [String: Entry] {
        guard let data = try? Data(contentsOf: savedURL),
              let lists = try? JSONDecoder().decode([String: Entry].self, from: data) else { return [:] }
        return lists
    }

    private func save() {
        guard let data = try? JSONEncoder().encode(lists) else { return }
        let url = Self.savedURL
        try? data.write(to: url, options: .atomic)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
    /// Called on the main thread when a provider's list arrives.
    var onLoaded: ((String, Entry) -> Void)?

    func load(_ provider: String, credentials: [String: String], force: Bool = false) {
        guard force || lists[provider] == nil, !loading.contains(provider) else { return }
        loading.insert(provider)
        guard let brain = BrainProcess.locate() else {
            loading.remove(provider)
            return
        }
        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: brain.executable)
            process.arguments = brain.prefix + ["-m", "palantiri", "models", "--provider", provider, "--json"]
            if let dir = brain.directory { process.currentDirectoryURL = URL(fileURLWithPath: dir) }
            var env = ProcessInfo.processInfo.environment
            for (k, v) in credentials where !v.isEmpty { env[k] = v }
            process.environment = env
            let out = Pipe()
            process.standardOutput = out
            process.standardError = FileHandle.nullDevice
            process.standardInput = FileHandle.nullDevice
            var entry: Entry?
            if (try? process.run()) != nil {
                let killer = DispatchWorkItem { if process.isRunning { process.terminate() } }
                DispatchQueue.global().asyncAfter(deadline: .now() + 30, execute: killer)
                let data = out.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                killer.cancel()
                entry = (try? JSONDecoder().decode([Entry].self, from: data))?.first
                // Only what the user's own credentials list (deployments, models on their key):
                // never a built-in suggestion list.
                if var e = entry, e.source != "live" { e.models = []; entry = e }
            }
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self.loading.remove(provider)
                    if let entry {
                        self.lists[provider] = entry
                        self.save()
                        self.onLoaded?(provider, entry)
                    }
                }
            }
        }
    }
}

/// A model menu filled from the provider's real models, with a Custom… entry
/// for anything not listed and a refresh button.
struct ModelPicker: View {
    @EnvironmentObject var app: AppState
    @ObservedObject private var catalog = ModelCatalog.shared
    @State private var custom = false
    var width: CGFloat = 240

    private var provider: String { app.provider }
    private var entry: ModelCatalog.Entry? { catalog.lists[provider] }
    private var isLoading: Bool { catalog.loading.contains(provider) }

    /// Listed models, with the current one first if it is not listed.
    private var options: [String] {
        var models = entry?.models ?? []
        if models.isEmpty, !app.providerInfo.defaultModel.isEmpty { models = [app.providerInfo.defaultModel] }
        if !app.model.isEmpty, !models.contains(app.model) { models.insert(app.model, at: 0) }
        return models
    }

    var body: some View {
        HStack(spacing: 6) {
            if custom {
                NightField(placeholder: "Model id", text: $app.model, mono: true, submitOnBlur: true) {
                    custom = false
                    app.brainSettingsChanged()
                }
            } else {
                Menu {
                    ForEach(options, id: \.self) { m in
                        Button { choose(m) } label: {
                            if m == app.model { Label(title(m), systemImage: "checkmark") } else { Text(title(m)) }
                        }
                    }
                    if !options.isEmpty { Divider() }
                    Button("Custom…") { custom = true }
                } label: {
                    HStack {
                        Text(title(app.model)).font(Theme.mono).lineLimit(1).truncationMode(.middle)
                        Spacer(minLength: 4)
                        if isLoading { ProgressView().controlSize(.mini) }
                    }
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.visible)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 10)
                .frame(height: 30)
                .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Theme.raised))
                .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
            }
            Button {
                catalog.load(provider, credentials: app.savedCredentials(), force: true)
            } label: {
                Image(systemName: "arrow.clockwise").font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Theme.text2)
                    .frame(width: 26, height: 26)
            }
            .buttonStyle(.plain)
            .help(entry?.source == "live" ? "Refresh the list from your account" : "Look for models again")
            .disabled(isLoading)
        }
        .frame(width: width)
        .onAppear { load() }
        .onDisappear { if custom { custom = false; app.brainSettingsChanged() } }
        .onChange(of: app.provider) { custom = false; load() }
        .onChange(of: app.keysVersion) { catalog.load(provider, credentials: app.savedCredentials(), force: true) }
        .onChange(of: entry?.models ?? []) { adoptFirstIfPlaceholder() }
    }

    private func title(_ model: String) -> String {
        if model.isEmpty { return entry == nil && isLoading ? "Loading…" : "Default" }
        return model
    }

    private func choose(_ model: String) {
        guard model != app.model else { return }
        app.model = model
        app.brainSettingsChanged()
    }

    private func load() {
        catalog.load(provider, credentials: app.savedCredentials())
    }

    /// A placeholder such as "my-deployment" is replaced by the first real
    /// deployment once the provider's live list arrives.
    private func adoptFirstIfPlaceholder() {
        guard let entry, entry.source == "live", let first = entry.models.first else { return }
        let placeholder = app.model.isEmpty ? !app.providerInfo.defaultModel.isEmpty
            : (app.model == app.providerInfo.defaultModel && !entry.models.contains(app.model))
        if placeholder { choose(first) }
    }
}
