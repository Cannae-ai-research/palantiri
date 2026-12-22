import AppKit
import PalantiriClient
import SwiftUI

/// When Palantiri opens a privacy list in System Settings (Input Monitoring,
/// Screen Recording, Accessibility) and is not granted yet, a small tile with
/// the Palantiri app appears next to the cursor. Dragging it into the list adds
/// Palantiri there, which macOS needs for apps it does not list on its own.
/// The tile goes away by itself once the permission is granted.
@MainActor
final class PermissionDragHelper {
    static let shared = PermissionDragHelper()

    private var panel: NSPanel?
    var windowNumber: Int? { panel?.windowNumber }
    private var watch: Timer?
    private var permission: Permission?
    private var shownAt = Date()

    /// Shows the tile for `p`, unless it is already granted.
    func show(for p: Permission, force: Bool = false) {
        guard force || !Permissions.isGranted(p), p != .microphone else { return }
        permission = p
        shownAt = Date()
        let panel = self.panel ?? makePanel()
        self.panel = panel
        (panel.contentView as? NSHostingView<DragTile>)?.rootView = DragTile(permission: p) { [weak self] in
            self?.hide()
        }
        place(panel)
        panel.alphaValue = 0
        panel.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { $0.duration = 0.2; panel.animator().alphaValue = 1 }
        watch?.invalidate()
        if force { return }
        watch = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.check() }
        }
    }

    func hide() {
        watch?.invalidate()
        watch = nil
        guard let panel else { return }
        NSAnimationContext.runAnimationGroup({ $0.duration = 0.2; panel.animator().alphaValue = 0 }) {
            MainActor.assumeIsolated { panel.orderOut(nil) }
        }
    }

    private func check() {
        guard let p = permission else { hide(); return }
        // Granted (Accessibility updates live), or left alone for 3 minutes.
        if Permissions.isGranted(p) || Date().timeIntervalSince(shownAt) > 180 { hide() }
    }

    /// Next to the cursor, kept on the cursor's screen.
    private func place(_ panel: NSPanel) {
        let mouse = NSEvent.mouseLocation
        let size = panel.frame.size
        var origin = NSPoint(x: mouse.x + 18, y: mouse.y - size.height - 18)
        if let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }) {
            let f = screen.visibleFrame
            origin.x = min(max(origin.x, f.minX + 8), f.maxX - size.width - 8)
            origin.y = min(max(origin.y, f.minY + 8), f.maxY - size.height - 8)
        }
        panel.setFrameOrigin(origin)
    }

    private func makePanel() -> NSPanel {
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 330, height: 76),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]
        panel.contentView = NSHostingView(rootView: DragTile(permission: .inputMonitoring) {})
        return panel
    }
}

/// The tile: app icon you can drag, a one-line instruction and a close button.
struct DragTile: View {
    let permission: Permission
    let close: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            AppIconDragSource()
                .frame(width: 46, height: 46)
                .help("Drag Palantiri into the list")
            VStack(alignment: .leading, spacing: 2) {
                Text("Drag Palantiri into the list")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                    .fixedSize()
                Text("to turn on \(permission.title)")
                    .font(.system(size: 11))
                    .foregroundStyle(Color(white: 0.65))
                    .lineLimit(1)
                    .fixedSize()
            }
            Spacer(minLength: 0)
            Button(action: close) {
                Image(systemName: "xmark")
                    .font(.system(size: 9, weight: .bold))
                    .foregroundStyle(Color(white: 0.7))
                    .frame(width: 18, height: 18)
                    .background(Circle().fill(Color.white.opacity(0.08)))
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 14)
        .frame(width: 330, height: 76)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Color(white: 0.07).opacity(0.96))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(Color.white.opacity(0.12), lineWidth: 0.5)
        )
    }
}

/// The Palantiri app icon as a drag source carrying the app bundle's file URL,
/// which System Settings' privacy lists accept.
struct AppIconDragSource: NSViewRepresentable {
    func makeNSView(context: Context) -> DragIconView { DragIconView() }
    func updateNSView(_ view: DragIconView, context: Context) {}
}

final class DragIconView: NSView, NSDraggingSource {
    private let icon: NSImage = Bundle.main.bundlePath.hasSuffix(".app")
        ? NSWorkspace.shared.icon(forFile: Bundle.main.bundlePath)
        : (NSImage(named: NSImage.applicationIconName) ?? NSWorkspace.shared.icon(forFile: Bundle.main.bundlePath))

    override var intrinsicContentSize: NSSize { NSSize(width: 46, height: 46) }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .openHand) }

    override func draw(_ dirtyRect: NSRect) {
        icon.draw(in: bounds, from: .zero, operation: .sourceOver, fraction: 1)
    }

    override func mouseDown(with event: NSEvent) {
        let url = Bundle.main.bundleURL as NSURL
        let item = NSDraggingItem(pasteboardWriter: url)
        item.setDraggingFrame(bounds, contents: icon)
        beginDraggingSession(with: [item], event: event, source: self)
    }

    func draggingSession(_ session: NSDraggingSession,
                         sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
        context == .outsideApplication ? [.copy, .link, .generic] : []
    }
}

/// Opens the permission's pane in System Settings and, when Palantiri is not
/// granted yet, shows the drag tile next to the cursor.
@MainActor
func openPermissionPane(_ p: Permission) {
    Permissions.openSettings(p)
    // Give System Settings a moment to come forward, then float the tile above it.
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
        MainActor.assumeIsolated { PermissionDragHelper.shared.show(for: p) }
    }
}
