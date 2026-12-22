import Foundation

public enum LogRotation {
    /// Keeps older logs instead of losing them: `name.log` becomes `name.1.log`,
    /// `name.1.log` becomes `name.2.log`, and so on; the oldest past `keep` is deleted.
    /// With `ifLargerThan`, only a log at least that big is moved aside.
    public static func rotate(_ log: URL, ifLargerThan limit: Int = 0, keep: Int) {
        let fm = FileManager.default
        guard let size = (try? fm.attributesOfItem(atPath: log.path))?[.size] as? Int, size > 0, size >= limit else { return }
        let base = log.deletingPathExtension().lastPathComponent, dir = log.deletingLastPathComponent()
        func numbered(_ n: Int) -> URL { dir.appendingPathComponent("\(base).\(n).log") }
        try? fm.removeItem(at: numbered(keep))
        if keep > 1 {
            for n in stride(from: keep - 1, through: 1, by: -1) where fm.fileExists(atPath: numbered(n).path) {
                try? fm.moveItem(at: numbered(n), to: numbered(n + 1))
            }
        }
        try? fm.moveItem(at: log, to: numbered(1))
    }
}
