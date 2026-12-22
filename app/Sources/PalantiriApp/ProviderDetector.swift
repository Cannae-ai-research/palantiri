import Foundation
import PalantiriClient
import PalantiriCore

/// Finds model providers that work on this Mac by running `palantiri detect`
/// with the brain's own Python: saved keys, the Claude Code, Codex and Pi CLIs,
/// and a local Ollama vision model are each probed with a one-word request.
enum ProviderDetector {
    struct Found: Decodable, Equatable {
        var id: String
        var label: String
        var model: String
        var spec: String
        var works: Bool
        var detail: String
        var ms: Int?
    }

    /// Runs detection off the main thread and calls `done` on the main thread.
    /// `keys` are Keychain values handed to the probe's environment only.
    static func run(keys: [String: String], timeout: TimeInterval = 45, done: @escaping ([Found]) -> Void) {
        guard let brain = BrainProcess.locate() else {
            DispatchQueue.main.async { done([]) }
            return
        }
        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: brain.executable)
            process.arguments = brain.prefix + ["-m", "palantiri", "detect", "--json"]
            if let dir = brain.directory { process.currentDirectoryURL = URL(fileURLWithPath: dir) }
            var env = ProcessInfo.processInfo.environment
            for (k, v) in keys where !v.isEmpty { env[k] = v }
            env["PYTHONUNBUFFERED"] = "1"
            process.environment = env
            let out = Pipe()
            process.standardOutput = out
            process.standardError = FileHandle.nullDevice
            process.standardInput = FileHandle.nullDevice
            var found: [Found] = []
            do {
                try process.run()
                let killer = DispatchWorkItem { if process.isRunning { process.terminate() } }
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
                let data = out.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                killer.cancel()
                found = (try? JSONDecoder().decode([Found].self, from: data)) ?? []
            } catch {
                found = []
            }
            DispatchQueue.main.async { done(found) }
        }
    }
}
