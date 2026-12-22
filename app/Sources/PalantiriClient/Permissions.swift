import AppKit
import ApplicationServices
import AVFoundation
import CoreGraphics

/// The macOS permissions Palantiri needs: check (never prompts), request, and
/// open the matching System Settings pane.
public enum Permission: String, CaseIterable, Sendable {
    case screenRecording
    case accessibility
    case inputMonitoring
    case microphone

    public var title: String {
        switch self {
        case .screenRecording: return "Screen Recording"
        case .accessibility: return "Accessibility"
        case .inputMonitoring: return "Input Monitoring"
        case .microphone: return "Microphone"
        }
    }

    /// Settings pane anchor under `com.apple.preference.security`.
    public var pane: String {
        switch self {
        case .screenRecording: return "Privacy_ScreenCapture"
        case .accessibility: return "Privacy_Accessibility"
        case .inputMonitoring: return "Privacy_ListenEvent"
        case .microphone: return "Privacy_Microphone"
        }
    }
}

public enum Permissions {
    /// Whether the permission is granted. Never shows a prompt.
    public static func isGranted(_ p: Permission) -> Bool {
        switch p {
        case .screenRecording: return CGPreflightScreenCaptureAccess()
        case .accessibility: return AXIsProcessTrusted()
        case .inputMonitoring: return CGPreflightListenEventAccess()
        case .microphone: return AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        }
    }

    /// Event posting (needed by background and drive modes; granted with Accessibility).
    public static var canPostEvents: Bool { CGPreflightPostEventAccess() }

    /// Accessibility, Screen Recording and Microphone: what onboarding requires.
    public static var allGranted: Bool {
        isGranted(.accessibility) && isGranted(.screenRecording) && isGranted(.microphone)
    }

    public static func status() -> [Permission: Bool] {
        Dictionary(uniqueKeysWithValues: Permission.allCases.map { ($0, isGranted($0)) })
    }

    /// Asks macOS for the permission (shows the system prompt where one exists).
    /// `done` runs on the main thread with the new state.
    public static func request(_ p: Permission, done: ((Bool) -> Void)? = nil) {
        markAsked(p)
        switch p {
        case .screenRecording:
            let ok = CGRequestScreenCaptureAccess()
            DispatchQueue.main.async { done?(ok) }
        case .accessibility:
            let opts = ["AXTrustedCheckOptionPrompt": true] as CFDictionary
            let ok = AXIsProcessTrustedWithOptions(opts)
            DispatchQueue.main.async { done?(ok) }
        case .inputMonitoring:
            let ok = CGRequestListenEventAccess()
            DispatchQueue.main.async { done?(ok) }
        case .microphone:
            AVCaptureDevice.requestAccess(for: .audio) { ok in DispatchQueue.main.async { done?(ok) } }
        }
    }

    // MARK: Ask once

    private static let askedKey = "palantiri.askedPermissions"

    /// Whether Palantiri has ever asked macOS for this permission.
    public static func wasAsked(_ p: Permission) -> Bool {
        (UserDefaults.standard.stringArray(forKey: askedKey) ?? []).contains(p.rawValue)
    }

    static func markAsked(_ p: Permission) {
        var asked = Set(UserDefaults.standard.stringArray(forKey: askedKey) ?? [])
        if asked.insert(p.rawValue).inserted { UserDefaults.standard.set(asked.sorted(), forKey: askedKey) }
    }

    /// Asks, one after another, for every permission that is missing and was
    /// never asked for. Permissions that are granted, or that the user already
    /// answered, are left alone: this never nags.
    public static func askMissingOnce(_ wanted: [Permission], done: (() -> Void)? = nil) {
        let todo = wanted.filter { !isGranted($0) && !wasAsked($0) }
        func next(_ i: Int) {
            guard i < todo.count else { done?(); return }
            request(todo[i]) { _ in
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { next(i + 1) }
            }
        }
        next(0)
    }

    /// Screen Recording and Input Monitoring apply only after a relaunch.
    public static func needsRelaunch(_ p: Permission) -> Bool {
        p == .screenRecording || p == .inputMonitoring
    }

    /// Microphone: asks once when never asked, otherwise opens Settings.
    public static func resolveMicrophone(done: ((Bool) -> Void)? = nil) {
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            request(.microphone, done: done)
        } else {
            openSettings(.microphone)
            done?(isGranted(.microphone))
        }
    }

    /// Opens System Settings at the permission's pane. When the app has never
    /// asked, asks first, because macOS lists an app only after it asked.
    public static func openSettings(_ p: Permission) {
        markAsked(p)
        if !isGranted(p) {
            switch p {
            case .screenRecording: _ = CGRequestScreenCaptureAccess()
            case .inputMonitoring: _ = CGRequestListenEventAccess()
            case .accessibility: _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": false] as CFDictionary)
            case .microphone: break
            }
        }
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(p.pane)") {
            NSWorkspace.shared.open(url)
        }
    }
}
