import AppKit
import PalantiriClient
import SwiftUI

/// Which model providers are connected right now: each provider with saved
/// credentials (or an installed agent CLI, or a local Ollama) is probed with a
/// one-word request by `palantiri detect`; a provider that answered is
/// connected. Providers without credentials are not connected. The Demo model
/// runs on this Mac, so it always is.
@MainActor
final class ProviderStatus: ObservableObject {
    static let shared = ProviderStatus()

    /// Probe results by provider id (true = answered).
    @Published private(set) var answered: [String: Bool] = [:]
    @Published private(set) var details: [String: String] = [:]
    @Published private(set) var checking = false
    @Published private(set) var checkedAt: Date?

    /// Refresh at most this often on its own (each probe is a tiny request).
    static let interval: TimeInterval = 120

    func isConnected(_ id: String) -> Bool {
        if id == "demo" { return true }
        // Until the check answers, a provider with its key (and settings) saved counts as
        // connected, so pickers show its models at once. The check can still say otherwise.
        return answered[id] ?? Self.credentialsSaved(id)
    }

    /// The provider's required keys and settings are saved on this Mac (agent tools: unknown).
    static func credentialsSaved(_ id: String) -> Bool {
        let p = Providers.info(id)
        guard p.id == id, !p.fields.isEmpty else { return false }
        for f in p.fields where !f.optional {
            if f.secret {
                if !KeyPresence.shared.has(f.env) { return false }
            } else if (UserDefaults.standard.string(forKey: "env.\(f.env)") ?? "").trimmingCharacters(in: .whitespaces).isEmpty {
                return false
            }
        }
        return p.fields.contains { $0.secret && KeyPresence.shared.has($0.env) }
    }

    /// Known not to work: the check said so, or nothing is checking and it never answered.
    /// While a first check is still running, the answer is not known yet.
    func isDisconnected(_ id: String) -> Bool {
        if id == "demo" { return false }
        if let ok = answered[id] { return !ok }
        return !checking
    }

    /// Why a provider is not connected, for tooltips.
    func reason(_ id: String) -> String {
        if isConnected(id) { return "Connected" }
        if let d = details[id], !d.isEmpty { return d }
        if checking && answered[id] == nil { return "Checking…" }
        return "Not connected: add its key or sign in"
    }

    /// Probes now, unless a check ran recently (pass `force` after a change).
    func refresh(credentials: [String: String], force: Bool = false) {
        guard !checking else { return }
        if !force, let at = checkedAt, Date().timeIntervalSince(at) < Self.interval { return }
        checking = true
        ProviderDetector.run(keys: credentials) { [weak self] found in
            MainActor.assumeIsolated { self?.record(found) }
        }
    }

    /// Records results from any detection run (also the launch-time one).
    func record(_ found: [ProviderDetector.Found]) {
        var answered: [String: Bool] = [:]
        var details: [String: String] = [:]
        for f in found {
            answered[f.id] = f.works
            details[f.id] = f.works ? "" : f.detail
        }
        self.answered = answered
        self.details = details
        checking = false
        checkedAt = Date()
    }

    // MARK: Marks

    /// A coloured symbol image that keeps its colour inside menus (which
    /// otherwise draw symbols as monochrome templates).
    static func mark(_ connected: Bool, size: CGFloat = 13) -> NSImage {
        let name = connected ? "checkmark.circle.fill" : "xmark.circle.fill"
        let color: NSColor = connected ? .systemGreen : .systemRed
        let config = NSImage.SymbolConfiguration(pointSize: size, weight: .semibold)
            .applying(NSImage.SymbolConfiguration(paletteColors: [.white, color]))
        let image = NSImage(systemSymbolName: name, accessibilityDescription: connected ? "Connected" : "Not connected")?
            .withSymbolConfiguration(config) ?? NSImage()
        image.isTemplate = false
        return image
    }
}

/// A provider's name with its live connected mark, for menus and rows.
struct ProviderLabel: View {
    @ObservedObject private var status = ProviderStatus.shared
    let id: String
    let label: String

    var body: some View {
        Label {
            Text(label)
        } icon: {
            Image(nsImage: ProviderStatus.mark(status.isConnected(id)))
        }
    }
}

/// The mark alone, with a tooltip saying why.
struct ProviderMark: View {
    @ObservedObject private var status = ProviderStatus.shared
    let id: String

    var body: some View {
        Group {
            if status.checking && status.answered[id] == nil && id != "demo" {
                ProgressView().controlSize(.mini)
            } else {
                Image(nsImage: ProviderStatus.mark(status.isConnected(id), size: 15))
            }
        }
        .frame(width: 18, height: 18)
        .help(status.reason(id))
    }
}
