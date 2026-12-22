import AppKit
import PalantiriClient
import SwiftUI

/// Settings > Permissions: every macOS permission Palantiri uses, with its live
/// state, an Allow button while it is off, and a Revoke button that removes
/// Palantiri's entry from macOS.
struct PermissionsPane: View {
    @EnvironmentObject var app: AppState
    @State private var tick = 0
    @State private var revoked: Set<Permission> = []
    @State private var failure: String?
    private let timer = Timer.publish(every: 1, on: .main, in: .common).autoconnect()

    private let order: [Permission] = [.screenRecording, .accessibility, .inputMonitoring, .microphone]

    var body: some View {
        let _ = tick
        FormGroup(title: "Permissions", footer: footer) {
            ForEach(Array(order.enumerated()), id: \.element) { i, p in
                row(p, divider: i < order.count - 1)
            }
        }
        if !stillApplied.isEmpty {
            FormGroup(title: "Finish") {
                FormRow(title: "Reopen Palantiri to apply",
                        subtitle: "macOS keeps \(stillApplied.map(\.title).joined(separator: " and ")) for this run until Palantiri reopens.",
                        divider: false) {
                    Button("Reopen") { app.relaunch() }
                        .buttonStyle(PrimaryButtonStyle(compact: true))
                        .lineLimit(1).fixedSize()
                }
            }
        }
        if let failure {
            Text(failure).font(Theme.caption).foregroundStyle(Theme.danger).padding(.horizontal, 4)
        }
        Color.clear.frame(height: 0)
            .onReceive(timer) { _ in tick += 1; app.refreshPermissions() }
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                tick += 1
            }
    }

    private var footer: String {
        "Allow asks macOS (or opens the right list in System Settings). Revoke removes Palantiri from that list; "
            + "Palantiri asks again only when you press Allow."
    }

    /// Revoked here, but this process still holds the permission until it reopens.
    private var stillApplied: [Permission] {
        order.filter { revoked.contains($0) && Permissions.isGranted($0) && Permissions.needsRelaunch($0) }
    }

    @ViewBuilder private func row(_ p: Permission, divider: Bool) -> some View {
        let granted = Permissions.isGranted(p)
        FormRow(title: p.title, subtitle: purpose(p), divider: divider) {
            HStack(spacing: 10) {
                Image(systemName: granted ? "checkmark.circle.fill" : "xmark.circle.fill")
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(granted ? Theme.success : Theme.danger)
                    .accessibilityLabel(granted ? "Allowed" : "Not allowed")
                    .frame(width: 20)
                if !granted {
                    Button("Allow") { allow(p) }
                        .buttonStyle(PrimaryButtonStyle(compact: true))
                        .lineLimit(1).fixedSize()
                }
                Button("Revoke") { revoke(p) }
                    .buttonStyle(DangerButtonStyle())
                    .lineLimit(1).fixedSize()
                    .help("Remove Palantiri's \(p.title) permission from macOS")
            }
        }
    }

    private func purpose(_ p: Permission) -> String {
        switch p {
        case .screenRecording: return "Lets Palantiri see the screen to know where to act."
        case .accessibility: return "Lets Palantiri click, type and read buttons and fields."
        case .inputMonitoring: return "Lets Esc twice stop Palantiri, and pauses it when you take over."
        case .microphone: return "Lets you talk to Palantiri in Live mode."
        }
    }

    private func allow(_ p: Permission) {
        failure = nil
        revoked.remove(p)
        if !Permissions.wasAsked(p) || (p == .microphone && PermissionKind.micStatus == .notDetermined) {
            Permissions.request(p) { _ in tick += 1 }
        } else {
            openPermissionPane(p)
        }
    }

    private func revoke(_ p: Permission) {
        failure = nil
        let services: [String]
        switch p {
        case .screenRecording: services = ["ScreenCapture"]
        case .accessibility: services = ["Accessibility", "PostEvent"]
        case .inputMonitoring: services = ["ListenEvent"]
        case .microphone: services = ["Microphone"]
        }
        let bundle = Bundle.main.bundleIdentifier ?? "ai.cannae.palantiri"
        DispatchQueue.global(qos: .userInitiated).async {
            var ok = true
            for service in services {
                let task = Process()
                task.executableURL = URL(fileURLWithPath: "/usr/bin/tccutil")
                task.arguments = ["reset", service, bundle]
                task.standardOutput = FileHandle.nullDevice
                task.standardError = FileHandle.nullDevice
                do {
                    try task.run()
                    task.waitUntilExit()
                    ok = ok && task.terminationStatus == 0
                } catch {
                    ok = false
                }
            }
            DispatchQueue.main.async {
                if ok { revoked.insert(p) } else { failure = "macOS did not remove \(p.title). Turn it off in System Settings instead." }
                tick += 1
                app.refreshPermissions()
            }
        }
    }
}

/// A red outline button for actions that take something away.
struct DangerButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .semibold))
            .foregroundStyle(Theme.danger)
            .padding(.horizontal, 11)
            .padding(.vertical, 5)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Theme.danger.opacity(configuration.isPressed ? 0.22 : 0.10))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Theme.danger.opacity(0.45), lineWidth: 0.5)
            )
    }
}
