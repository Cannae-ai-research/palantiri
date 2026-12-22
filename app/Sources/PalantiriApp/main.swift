import AppKit
import PalantiriClient
import PalantiriCore
import PalantiriSystem
import SwiftUI

/// Palantiri: a regular Dock app with a main window, plus a menu-bar item and
/// the on-screen companion.
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var app: AppState!
    private let companion = CompanionController()
    private var menuBar: MenuBarController!
    private var livePanel: LivePanelController!
    private var windows: [String: NSWindow] = [:]
    private let preview = CommandLine.arguments.contains("--preview")

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Diagnostics: `open Palantiri.app --args --permission-report FILE`
        // writes what macOS reports to this app (not to a terminal) and quits.
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--permission-report"), i + 1 < args.count {
            var lines: [String] = []
            for p in Permission.allCases { lines.append("\(p.rawValue)=\(Permissions.isGranted(p))") }
            lines.append("postEvents=\(Permissions.canPostEvents)")
            lines.append("bundle=\(Bundle.main.bundleIdentifier ?? "?") path=\(Bundle.main.bundlePath)")
            try? (lines.joined(separator: "\n") + "\n").write(toFile: args[i + 1], atomically: true, encoding: .utf8)
            exit(0)
        }
        // Diagnostics: `--clickcheck-test FILE` times the click check (no click, no image kept).
        if let i = args.firstIndex(of: "--clickcheck-test"), i + 1 < args.count {
            let out = args[i + 1]
            DispatchQueue.global().async {
                let report = ClickCheck.selfTest(at: CGPoint(x: 400, y: 400))
                try? (report + "\n").write(toFile: out, atomically: true, encoding: .utf8)
                exit(0)
            }
            return
        }
        // Diagnostics: `--elements-report FILE` reads the front app's controls once and
        // writes how many of each kind it found (no names, no image), then quits.
        if let i = args.firstIndex(of: "--elements-report"), i + 1 < args.count {
            let out = args[i + 1]
            let cap = ScreenCapture(clock: SessionClock())
            let reader = AXElementReader()
            var done = false
            cap.onFrame = { f in
                guard !done else { return }
                done = true
                Task {
                    _ = await reader.table(for: f, targetPID: nil)     // first read switches page contents on
                    try? await Task.sleep(nanoseconds: 1_500_000_000)
                    let t0 = Date()
                    let table = await reader.table(for: f, targetPID: nil)
                    let ms = Int(Date().timeIntervalSince(t0) * 1000)
                    var kinds: [String: Int] = [:]
                    for r in table?.elements ?? [] { kinds[r.role, default: 0] += 1 }
                    let front = NSWorkspace.shared.frontmostApplication?.localizedName ?? "?"
                    let lines = ["trusted=\(AXIsProcessTrusted()) front=\(front) elements=\(table?.elements?.count ?? 0) read_ms=\(ms)"]
                        + kinds.sorted { $0.value > $1.value }.prefix(8).map { "\($0.key)=\($0.value)" }
                    try? (lines.joined(separator: "\n") + "\n").write(toFile: out, atomically: true, encoding: .utf8)
                    cap.stop()
                    exit(0)
                }
            }
            Task { try? await cap.start(display: nil, targetPID: nil) }
            return
        }
        // Diagnostics: `--capture-report FILE` captures for a few seconds and
        // writes only the frame geometry (no images), then quits.
        if let i = args.firstIndex(of: "--capture-report"), i + 1 < args.count {
            let out = args[i + 1]
            let cap = ScreenCapture(clock: SessionClock())
            var lines: [String] = ["displays=\(NSScreen.screens.count)"]
            cap.log = { lines.append("log: \($0)") }
            cap.onFrame = { f in
                lines.append("frame \(f.width)x\(f.height) region=\(f.region.array) jpegBytes=\(f.jpeg.count)")
            }
            Task {
                do { try await cap.start(display: nil, targetPID: nil) } catch { lines.append("error: \(error)") }
                try? await Task.sleep(nanoseconds: 3_000_000_000)
                cap.stop()
                try? (lines.prefix(8).joined(separator: "\n") + "\n").write(toFile: out, atomically: true, encoding: .utf8)
                exit(0)
            }
            return
        }
        // Dark, Light or the Mac's own (Settings › General); `--preview … light` for screenshots.
        let look = CommandLine.arguments.contains("light") ? "light"
            : CommandLine.arguments.contains("dark") ? "dark"
            : (UserDefaults.standard.string(forKey: "appearance") ?? "dark")
        AppState.applyAppearance(look)
        let defaults = preview ? UserDefaults(suiteName: "ai.palantiri.app.preview")! : .standard
        if preview {
            defaults.removePersistentDomain(forName: "ai.palantiri.app.preview")
            // Sample keys only: `--preview … key:OPENAI_API_KEY` marks that key saved.
            KeyStore.memory = [:]
            for arg in args where arg.hasPrefix("key:") { KeyStore.memory?[String(arg.dropFirst(4))] = "sk-preview" }
        }
        app = AppState(defaults: defaults, companion: companion, quiet: preview)
        if !preview { Updates.start() }
        installMainMenu()
        menuBar = MenuBarController(app: app)
        livePanel = LivePanelController(app: app, defaults: defaults)
        companion.attach(livePanel.panel)
        companion.start()
        companion.setVisible(app.showCompanion)
        // Diagnostics: `--cursor-test FILE` flies Palantiri's own cursor once and
        // writes whether it shows over time (no screen capture), then quits.
        if let i = CommandLine.arguments.firstIndex(of: "--cursor-test"), i + 1 < CommandLine.arguments.count {
            let out = CommandLine.arguments[i + 1], m = companion.model
            var lines: [String] = []
            func note(_ what: String) { lines.append(String(format: "%@ presence=%.2f tip=%.0f,%.0f", what, m.presence, m.tip.x, m.tip.y)) }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { note("idle") }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) {
                m.set(.working)
                m.fly(to: CGPoint(x: 700, y: 500)) { note("landed") }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.6) { note("flying") }
            DispatchQueue.main.asyncAfter(deadline: .now() + 3.2) { m.set(.done); note("done") }
            DispatchQueue.main.asyncAfter(deadline: .now() + 7.0) {
                note("4s after done")
                try? (lines.joined(separator: "\n") + "\n").write(toFile: out, atomically: true, encoding: .utf8)
                exit(0)
            }
        }
        wire()
        app.registerShortcuts()

        if preview {
            Preview.seed(app)
            companion.visibleToCapture = true
            showMain()
            for name in CommandLine.arguments.drop(while: { $0 != "--preview" }).dropFirst() {
                switch name {
                case "live": app.surface = .live
                case "unpause":
                    // `--preview livepanel-paused unpause`: watch the pill grow back into the bar.
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) {
                        print("unpause"); fflush(stdout)
                        self.app.paused = false
                    }
                case "reopen":
                    // `--preview livepanel reopen`: close and reopen the panel, to watch its animation.
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) { self.livePanel.hide() }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) {
                        print("reopen"); fflush(stdout)
                        self.livePanel.show(focus: false)
                    }
                case "big":
                    // `--preview … big`: the main window at the screen's size, for screenshots.
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
                        if let w = NSApp.windows.first(where: { $0.frameAutosaveName == "PalantiriMain" }),
                           let screen = w.screen ?? NSScreen.main {
                            w.setFrame(screen.visibleFrame, display: true)
                        }
                    }
                case "update-check":
                    // `--preview update-check`: look for an update as the background check does.
                    Updates.start()
                    Updates.updater?.checkForUpdatesInBackground()
                case "text": app.surface = .text
                case "chat":
                    app.surface = .text
                    app.chat = [.init(user: true, text: "open youtube"),
                                .init(user: false, text: "YouTube's open."),
                                .init(user: true, text: "search for the GPT 6.3 Astra release video"),
                                .init(user: false, text: "Here are the results. Want me to play the first one?")]
                case "settings": showSettings(nil)
                case "memory": showSettings(.memory)
                case "onboarding": showOnboarding(rerun: true)
                case "history": showHistory()
                case "consent": showConsent()
                case "modelpicker":
                    _ = window("modelpicker", size: NSSize(width: 560, height: 400)) {
                        AnyView(ModelPickerPopover {}.environmentObject(self.app))
                    }
                case "dragtile":
                    PermissionDragHelper.shared.show(for: .inputMonitoring, force: true)
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
                        if let n = PermissionDragHelper.shared.windowNumber { print("window dragtile \(n)"); fflush(stdout) }
                    }
                case "livepanel", "livepanel-error", "livepanel-typing", "livepanel-paused":
                    Preview.live(app, variant: name)
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.9) {
                        print("window livepanel \(self.livePanel.windowNumber)"); fflush(stdout)
                    }
                case "run": DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.app.ask("Open Notes and start a shopping list") }
                default:
                    if name.hasPrefix("key:") || name == "tall" { continue }
                    if name.hasPrefix("onboarding-"), let step = OnboardingStep(key: String(name.dropFirst("onboarding-".count))) {
                        showOnboarding(rerun: true, startAt: step)
                    } else if let pane = AppState.Pane(rawValue: name) { showSettings(pane) }
                }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
                guard let self else { return }
                for (name, w) in self.windows where w.isVisible { print("window \(name) \(w.windowNumber)") }
                fflush(stdout)
            }
            return
        }
        if !app.onboarded {
            showOnboarding(rerun: false)
        } else {
            showMain()
            app.askMissingPermissionsOnce()
            app.connect()
            // Live status marks and a usable chat model from the start.
            let state = app!
            ModelCatalog.shared.onLoaded = { provider, entry in
                state.reconcileChatModel(provider: provider, models: entry.models)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
                let creds = state.savedCredentials()
                // Fresh lists in the background (the saved ones show meanwhile): the chosen
                // provider, Live's, and every provider with its key saved.
                ModelCatalog.shared.load(state.provider, credentials: creds, force: true)
                ModelCatalog.shared.load("live", credentials: state.liveListingEnv(), force: true)
                for p in Providers.all where p.id != state.provider && ProviderStatus.credentialsSaved(p.id) {
                    ModelCatalog.shared.load(p.id, credentials: creds, force: true)
                }
                ProviderStatus.shared.refresh(credentials: creds, force: true)
            }
            // Diagnostics: `--live-test` opens the Live panel once connected.
            if CommandLine.arguments.contains("--live-test") {
                DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self] in
                    AppLog.note("live-test: opening the panel")
                    self?.app.openPanel(voice: true)
                }
            }
            // Diagnostics: `--listen-test SECONDS` listens once, then stops.
            if let i = CommandLine.arguments.firstIndex(of: "--listen-test"), i + 1 < CommandLine.arguments.count,
               let secs = Double(CommandLine.arguments[i + 1]) {
                let wait = CommandLine.arguments.firstIndex(of: "--listen-after")
                    .flatMap { $0 + 1 < CommandLine.arguments.count ? Double(CommandLine.arguments[$0 + 1]) : nil } ?? 2
                DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in
                    self?.app.startListening()
                    DispatchQueue.main.asyncAfter(deadline: .now() + secs) { self?.app.stopListening() }
                }
            }
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !app.onboarded { showOnboarding(rerun: false) } else { showMain() }
        return false
    }

    func applicationWillTerminate(_ notification: Notification) {
        app.disconnect()
        if !preview { LiveLink.brain.stop() }
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        // The user may have just granted a permission in System Settings.
        if !preview, app.onboarded { app.refreshPermissions() }
    }

    private func wire() {
        app.onShowConsent = { [weak self] in
            guard let self, self.windows["onboarding"]?.isVisible != true else { return }
            self.showConsent()
        }
        app.onShowOnboarding = { [weak self] in
            self?.windows["settings"]?.close()
            self?.showOnboarding(rerun: true)
        }
        app.onShowSettings = { [weak self] pane in self?.showSettings(pane) }
        app.onShowHistory = { [weak self] in self?.showHistory() }
        app.onShowMain = { [weak self] in self?.showMain() }
        app.onShowPanel = { [weak self] focus in self?.livePanel.show(focus: focus) }
        app.onHidePanel = { [weak self] in self?.livePanel.hide() }
        app.onShortcutsChanged = { [weak self] in
            self?.app.registerShortcuts()
            self?.menuBar.refresh()
        }
    }

    // MARK: Windows

    private func window(_ name: String, size: NSSize, resizable: Bool = false, make: () -> AnyView) -> NSWindow {
        if let w = windows[name] {
            NSApp.activate(ignoringOtherApps: true)
            w.makeKeyAndOrderFront(nil)
            return w
        }
        var style: NSWindow.StyleMask = [.titled, .closable, .miniaturizable, .fullSizeContentView]
        if resizable { style.insert(.resizable) }
        let w = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: style, backing: .buffered, defer: false)
        w.titlebarAppearsTransparent = true
        w.titleVisibility = .hidden
        w.isReleasedWhenClosed = false
        w.backgroundColor = NSColor(Theme.black)
        w.isMovableByWindowBackground = true
        w.contentView = NSHostingView(rootView: make())
        w.setContentSize(size)
        w.center()
        w.delegate = self
        windows[name] = w
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
        return w
    }

    func showMain() {
        let w = window("main", size: NSSize(width: 1080, height: 720), resizable: true) {
            AnyView(MainView().environmentObject(app))
        }
        w.title = "Palantiri"
        w.minSize = NSSize(width: 860, height: 580)
        w.setFrameAutosaveName("PalantiriMain")
    }

    func showSettings(_ pane: AppState.Pane?) {
        if let pane { app.settingsPane = pane }
        // `--preview … tall` shows a whole pane at once, for screenshots.
        let tall = preview && CommandLine.arguments.contains("tall")
        window("settings", size: NSSize(width: 720, height: tall ? 1240 : 540)) { AnyView(SettingsView().environmentObject(app)) }.title = "Settings"
    }

    func showHistory() {
        window("history", size: NSSize(width: 820, height: 540)) { AnyView(HistoryView().environmentObject(app)) }.title = "History"
    }

    func showOnboarding(rerun: Bool, startAt: OnboardingStep? = nil) {
        if rerun, let old = windows.removeValue(forKey: "onboarding") { old.close() }
        window("onboarding", size: NSSize(width: 720, height: 700)) {
            AnyView(OnboardingView(rerun: rerun, startAt: startAt) { [weak self] in
                guard let self else { return }
                self.windows.removeValue(forKey: "onboarding")?.close()
                self.showMain()
                if !self.preview { self.app.connect() }
            }.environmentObject(app))
        }.title = "Welcome to Palantiri"
    }

    func showConsent() {
        window("consent", size: NSSize(width: 520, height: 330)) {
            AnyView(ConsentView { [weak self] in self?.windows["consent"]?.close() }.environmentObject(app))
        }.title = "What Palantiri sends"
    }

    // MARK: Menu

    private func installMainMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "Palantiri")
        appMenu.addItem(withTitle: "About Palantiri", action: #selector(showAbout), keyEquivalent: "").target = self
        if let check = Updates.menuItem() { appMenu.addItem(check) }
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Settings…", action: #selector(openSettings), keyEquivalent: ",").target = self
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Palantiri", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "Quit Palantiri", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        main.addItem(appItem)

        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        main.addItem(editItem)

        let taskItem = NSMenuItem()
        let task = NSMenu(title: "Task")
        task.addItem(withTitle: "New Task", action: #selector(newTask), keyEquivalent: "n").target = self
        task.addItem(withTitle: "Stop", action: #selector(stopTask), keyEquivalent: ".").target = self
        task.addItem(withTitle: "History", action: #selector(openHistory), keyEquivalent: "y").target = self
        taskItem.submenu = task
        main.addItem(taskItem)

        let windowItem = NSMenuItem()
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(withTitle: "Palantiri", action: #selector(openMain), keyEquivalent: "0").target = self
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowItem.submenu = windowMenu
        main.addItem(windowItem)
        NSApp.windowsMenu = windowMenu
        NSApp.mainMenu = main
    }

    @objc private func showAbout() { showSettings(.about) }
    @objc private func openSettings() { showSettings(nil) }
    @objc private func openHistory() { showHistory() }
    @objc private func openMain() { showMain() }
    @objc private func newTask() { showMain(); app.newTask() }
    @objc private func stopTask() { app.stop() }
}

/// Sample data for `--preview` (isolated defaults, no history file, no hotkeys).
enum Preview {
    /// The Live panel with sample captions; never opens the microphone.
    static func live(_ app: AppState, variant: String) {
        app.panelShown = true
        switch variant {
        case "livepanel-error":
            app.panelVoice = false
            app.liveError = "Your Azure OpenAI resource has no realtime model. Deploy gpt-realtime in Azure AI Foundry, then pick it in Settings › Models."
        case "livepanel-typing":
            app.panelVoice = true
            app.liveOn = true
            app.panelTyping = true
        case "livepanel-paused":
            app.panelVoice = true
            app.paused = true
        default:
            app.panelVoice = true
            app.liveOn = true
            app.micLevel = 0.35
            app.label = .working
            app.labelDetail = "Opening Notes"
            app.liveHeard = "Open Notes and start a shopping list with eggs and milk"
            app.liveReply = "On it. Opening Notes and starting your shopping list."
        }
        app.onShowPanel?(!app.panelVoice)
    }

    static func seed(_ app: AppState) {
        app.onboarded = true
        app.provider = "anthropic"
        app.model = "claude-haiku-5-5"
        app.consent = ["Anthropic"]
        let now = Date()
        func step(_ id: String, _ line: String, _ ms: [Double], waited: Double = 0) -> TaskStep {
            TaskStep(cmdId: id, line: line, words: Text40.words(for: line), status: .done, ok: true, via: "ax-press",
                     clocks: ms, waitedMs: waited)
        }
        app.tasks = [
            TaskRecord(runKey: "p/3", title: "Reply to Maya that Thursday works", state: .done,
                       started: now.addingTimeInterval(-240), ended: now.addingTimeInterval(-226), mode: .background,
                       steps: [step("a1", "open \"Mail\"", [40, 10, 620, 30, 180, 40]),
                               step("a2", "click 402 188", [38, 12, 540, 24, 60, 45]),
                               step("a3", "type \"Thursday works for me!\"", [35, 11, 480, 90, 40, 30]),
                               step("a4", "press cmd shift d", [36, 12, 400, 3020, 80, 50], waited: 2900)],
                       answer: "Sent your reply to Maya: “Thursday works for me!”"),
            TaskRecord(runKey: "p/2", title: "Scroll down", state: .done, started: now.addingTimeInterval(-3600 * 3),
                       ended: now.addingTimeInterval(-3600 * 3 + 0.4), mode: .dryRun,
                       steps: [step("b1", "scroll down 5", [0, 4, 0, 12, 30, 0])]),
            TaskRecord(runKey: "p/1", title: "Find the cheapest flight to Lisbon in May", state: .stopped,
                       started: now.addingTimeInterval(-86400 * 1.2), ended: now.addingTimeInterval(-86400 * 1.2 + 41),
                       mode: .guide, notes: ["You stopped it."],
                       steps: [step("c1", "open \"Safari\"", [40, 10, 700, 30, 400, 40]),
                               step("c2", "point 612 340 \"Search flights\"", [38, 12, 820, 20, 20, 30])]),
        ]
    }
}

let application = NSApplication.shared
let delegate = AppDelegate()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
