import AppKit
import Combine
import SwiftUI

/// The menu-bar item: a tiny orb glyph (template; an accent dot while active).
/// Left click opens or closes the Live bar on that screen (out of the notch, or
/// floating at the top of a screen without one); right click shows a short menu.
final class MenuBarController: NSObject {
    private let app: AppState
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private var cancellables = Set<AnyCancellable>()

    init(app: AppState) {
        self.app = app
        super.init()
        if let button = item.button {
            button.target = self
            button.action = #selector(clicked)
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
            button.setAccessibilityLabel("Palantiri")
        }
        refresh()
        app.objectWillChange
            .receive(on: DispatchQueue.main)
            .sink { [weak self] in DispatchQueue.main.async { self?.refresh() } }
            .store(in: &cancellables)
    }

    // MARK: Indicator

    /// The icon alone, never text beside it.
    func refresh() {
        guard let button = item.button else { return }
        let active = app.isActive
        button.image = Self.icon(active: active)
        item.length = NSStatusItem.squareLength
        button.title = ""
        button.imagePosition = .imageOnly
        button.toolTip = "Palantiri: click to open Live"
        button.setAccessibilityLabel(app.label == .idle ? "Palantiri" : "Palantiri, \(app.label.word)")
    }

    static func icon(active: Bool) -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let image = NSImage(size: size, flipped: false) { _ in
            let ink = active ? NSColor.labelColor : NSColor.black
            let ring = NSBezierPath(ovalIn: NSRect(x: 2.5, y: 2.5, width: 13, height: 13))
            ring.lineWidth = 1.5
            ink.setStroke()
            ring.stroke()
            // A swirl inside the sphere, echoing the orb's flowing lines.
            let swirl = NSBezierPath()
            swirl.move(to: NSPoint(x: 5.2, y: 10.6))
            swirl.curve(to: NSPoint(x: 12.6, y: 9.4), controlPoint1: NSPoint(x: 7.5, y: 13.4),
                        controlPoint2: NSPoint(x: 11.2, y: 12.6))
            swirl.curve(to: NSPoint(x: 8.6, y: 6.4), controlPoint1: NSPoint(x: 13.4, y: 7.2),
                        controlPoint2: NSPoint(x: 10.6, y: 5.6))
            swirl.lineWidth = 1.1
            swirl.lineCapStyle = .round
            swirl.stroke()
            ink.setFill()
            NSBezierPath(ovalIn: NSRect(x: 8.1, y: 8.4, width: 2.2, height: 2.2)).fill()
            if active {
                NSColor(srgbRed: 0.41, green: 0.61, blue: 1, alpha: 1).setFill()
                NSBezierPath(ovalIn: NSRect(x: 12, y: 1, width: 6, height: 6)).fill()
            }
            return true
        }
        image.isTemplate = !active
        return image
    }

    // MARK: Clicks

    @objc private func clicked() {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true {
            showMenu()
        } else {
            app.toggleLiveBar()
        }
    }

    private func showMenu() {
        let menu = NSMenu()
        menu.addItem(withTitle: "Open Palantiri", action: #selector(openMain), keyEquivalent: "").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Settings…", action: #selector(openSettings), keyEquivalent: ",").target = self
        if let check = Updates.menuItem() { menu.addItem(check) }
        menu.addItem(withTitle: "Quit Palantiri", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
        item.button?.performClick(nil)
        item.menu = nil
    }

    @objc private func openMain() { app.onShowMain?() }
    @objc private func openSettings() { app.onShowSettings?(nil) }
}
