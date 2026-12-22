import AppKit
import Combine
import Sparkle

/// Updates through Sparkle. The feed (SUFeedURL) and the public key that every
/// update must be signed with (SUPublicEDKey) are in Info.plist; an update whose
/// signature does not match is refused. Sparkle asks the user once whether to
/// check automatically; no system profile is ever sent (SUEnableSystemProfiling).
enum Updates {
    private static var controller: SPUStandardUpdaterController?

    /// Starts the updater, only for a real Palantiri.app (not previews or bare builds).
    static func start() {
        guard controller == nil, Bundle.main.bundleURL.pathExtension == "app",
              Bundle.main.object(forInfoDictionaryKey: "SUPublicEDKey") != nil else { return }
        controller = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: nil, userDriverDelegate: UpdateNotice.shared)
    }

    /// For Settings › Updates; nil when the updater is not running.
    static var updater: SPUUpdater? { controller?.updater }

    /// Whether a check can start now, as it changes.
    static var canCheck: AnyPublisher<Bool, Never> {
        guard let updater else { return Just(false).eraseToAnyPublisher() }
        return updater.publisher(for: \.canCheckForUpdates).receive(on: DispatchQueue.main).eraseToAnyPublisher()
    }

    /// "Check for Updates…", or nil when the updater is not running.
    static func menuItem() -> NSMenuItem? {
        guard let controller else { return nil }
        let item = NSMenuItem(title: "Check for Updates…",
                              action: #selector(SPUStandardUpdaterController.checkForUpdates(_:)), keyEquivalent: "")
        item.target = controller
        return item
    }
}

/// An update found in the background shows as a notification in the sidebar, above
/// Settings, never as a window over the user's work. Clicking it opens Sparkle's
/// install window; updates the user asks for ("Check Now") open that window directly.
final class UpdateNotice: NSObject, ObservableObject, SPUStandardUserDriverDelegate {
    static let shared = UpdateNotice()
    /// The new version waiting, e.g. "0.2.0"; nil when there is none.
    @Published var version: String?

    var supportsGentleScheduledUpdateReminders: Bool { true }

    func standardUserDriverShouldHandleShowingScheduledUpdate(_ update: SUAppcastItem, andInImmediateFocus immediateFocus: Bool) -> Bool {
        false
    }

    func standardUserDriverWillHandleShowingUpdate(_ handleShowingUpdate: Bool, forUpdate update: SUAppcastItem, state: SPUUserUpdateState) {
        if !handleShowingUpdate { version = update.displayVersionString }
    }

    /// Installed, skipped or put off: Sparkle reminds again at a later check.
    func standardUserDriverWillFinishUpdateSession() { version = nil }
}
