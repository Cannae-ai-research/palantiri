import AppKit
import CoreGraphics
import Darwin
import Foundation

/// One on-screen window from the window server, front to back.
public struct WindowRow: Equatable, Sendable {
    public var number: CGWindowID
    public var pid: pid_t
    public var owner: String
    public var layer: Int
    public var bounds: CGRect      // global points, Y down
    public var alpha: Double
}

/// Window-server queries shared by capture, AX and the executor.
public enum WindowList {
    /// On-screen windows, front to back, desktop elements excluded.
    public static func onScreen() -> [WindowRow] {
        let opts: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        guard let list = CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]] else { return [] }
        return list.compactMap { d in
            guard let num = d[kCGWindowNumber as String] as? Int,
                  let pid = d[kCGWindowOwnerPID as String] as? Int,
                  let bd = d[kCGWindowBounds as String] as? NSDictionary,
                  let rect = CGRect(dictionaryRepresentation: bd) else { return nil }
            return WindowRow(number: CGWindowID(num), pid: pid_t(pid),
                             owner: d[kCGWindowOwnerName as String] as? String ?? "",
                             layer: d[kCGWindowLayer as String] as? Int ?? 0,
                             bounds: rect, alpha: d[kCGWindowAlpha as String] as? Double ?? 1)
        }
    }

    /// Normal (layer 0, visible, at least 8x8) windows of one process, front to back.
    public static func appWindows(_ pid: pid_t) -> [WindowRow] {
        onScreen().filter { $0.pid == pid && $0.layer == 0 && $0.alpha > 0 && $0.bounds.width >= 8 && $0.bounds.height >= 8 }
    }

    /// The pid owning the front-most normal window at a point, excluding `excluding`.
    public static func pidAt(_ p: CGPoint, excluding: pid_t = getpid()) -> pid_t? {
        onScreen().first { $0.layer == 0 && $0.alpha > 0 && $0.bounds.contains(p) && $0.pid != excluding }?.pid
    }

    /// The pid owning the front-most normal window of any other app.
    public static func topPID(excluding: pid_t = getpid()) -> pid_t? {
        onScreen().first { $0.layer == 0 && $0.alpha > 0 && $0.bounds.width >= 80 && $0.bounds.height >= 80
            && $0.pid != excluding }?.pid
    }

    /// Window of `pid` under the point, else its front-most normal window.
    public static func windowNumber(of pid: pid_t, at p: CGPoint?) -> CGWindowID? {
        let wins = appWindows(pid)
        if let p, let w = wins.first(where: { $0.bounds.contains(p) }) { return w.number }
        return wins.first?.number
    }
}

/// A process identity that survives pid reuse: pid plus kernel start time.
public struct ProcessIdentity: Equatable, Sendable {
    public var pid: pid_t
    public var startSec: Int
    public var startUsec: Int

    public init?(pid: pid_t) {
        var info = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.stride
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]
        guard sysctl(&mib, 4, &info, &size, nil, 0) == 0, size > 0 else { return nil }
        let tv = info.kp_proc.p_un.__p_starttime
        guard tv.tv_sec != 0 else { return nil }
        self.pid = pid
        startSec = Int(tv.tv_sec)
        startUsec = Int(tv.tv_usec)
    }

    /// The same process is still running under that pid.
    public var stillAlive: Bool { ProcessIdentity(pid: pid) == self }
}

/// Running-application lookups (spec 06 section 14.2).
public enum AppLookup {
    /// Case-insensitive: bundle id, then localized name, then executable name.
    /// A numeric string is taken as a pid.
    public static func find(_ nameOrBundle: String) -> NSRunningApplication? {
        if let pid = Int32(nameOrBundle), let app = NSRunningApplication(processIdentifier: pid) { return app }
        let q = nameOrBundle.lowercased()
        let apps = NSWorkspace.shared.runningApplications
        if let a = apps.first(where: { $0.bundleIdentifier?.lowercased() == q }) { return a }
        if let a = apps.first(where: { $0.localizedName?.lowercased() == q }) { return a }
        return apps.first { $0.executableURL?.lastPathComponent.lowercased() == q }
    }

    /// Frontmost app's pid, unless it is Palantiri itself.
    public static func frontmostPID() -> pid_t? {
        guard let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier, pid != getpid() else { return nil }
        return pid
    }
}
