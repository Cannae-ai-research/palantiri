import Foundation
import PalantiriCore

func runLogRotationTests() {
    test("logs are kept across launches, oldest dropped") {
        let fm = FileManager.default
        let dir = fm.temporaryDirectory.appendingPathComponent("logrot-\(UUID().uuidString)")
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: dir) }
        let log = dir.appendingPathComponent("brain.log")
        func read(_ name: String) -> String? { try? String(contentsOf: dir.appendingPathComponent(name), encoding: .utf8) }
        for run in 1...4 {
            LogRotation.rotate(log, keep: 2)
            try? "run \(run)".write(to: log, atomically: true, encoding: .utf8)
        }
        equal(read("brain.log"), "run 4")
        equal(read("brain.1.log"), "run 3")
        equal(read("brain.2.log"), "run 2")
        check(read("brain.3.log") == nil, "only two old runs are kept")
        // A small log is left alone when a size limit is given.
        LogRotation.rotate(log, ifLargerThan: 1_000, keep: 2)
        equal(read("brain.log"), "run 4")
        // Nothing to rotate: no error, nothing created.
        let none = dir.appendingPathComponent("app.log")
        LogRotation.rotate(none, keep: 3)
        check(!fm.fileExists(atPath: dir.appendingPathComponent("app.1.log").path))
    }
}
