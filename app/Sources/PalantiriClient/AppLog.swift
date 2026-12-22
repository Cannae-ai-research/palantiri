import Foundation
import PalantiriCore

/// A small diagnostic log for the app at ~/Library/Logs/Palantiri/app.log.
/// Never records keys, typed text or what the user said, only events.
public enum AppLog {
    private static let queue = DispatchQueue(label: "ai.cannae.palantiri.applog")
    private static let url: URL = {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Palantiri")
        let fm = FileManager.default
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try? fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: dir.path)
        let u = dir.appendingPathComponent("app.log")
        rotate(u, ifLargerThan: 5_000_000, keep: 3)
        if !fm.fileExists(atPath: u.path) { fm.createFile(atPath: u.path, contents: nil, attributes: [.posixPermissions: 0o600]) }
        try? fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: u.path)
        return u
    }()

    /// Moves `name.log` aside as `name.1.log` (see `LogRotation`).
    public static func rotate(_ log: URL, ifLargerThan limit: Int = 0, keep: Int) {
        LogRotation.rotate(log, ifLargerThan: limit, keep: keep)
    }

    public static func note(_ message: String) {
        let line = "\(ISO8601DateFormatter().string(from: Date())) \(message)\n"
        queue.async {
            if let h = try? FileHandle(forWritingTo: url) {
                h.seekToEndOfFile()
                h.write(line.data(using: .utf8)!)
                try? h.close()
            } else {
                try? line.data(using: .utf8)!.write(to: url)
            }
        }
    }
}
