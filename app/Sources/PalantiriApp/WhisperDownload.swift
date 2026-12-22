import Foundation
import PalantiriClient

/// Downloads Whisper Small (the local transcriber Live uses for models that cannot
/// hear audio) into Application Support, with progress. Nothing else downloads it.
@MainActor
final class WhisperDownload: NSObject, ObservableObject, URLSessionDownloadDelegate {
    static let shared = WhisperDownload()

    static let name = "Whisper Small"
    nonisolated static let bytes: Int64 = 481_307_592 + 1_300             // weights.npz + config.json
    static var sizeText: String { "\(bytes / 1_000_000) MB" }
    private static let base = "https://huggingface.co/mlx-community/whisper-small-mlx/resolve/main/"

    nonisolated static var folder: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Palantiri/Whisper/whisper-small")
    }
    nonisolated static var installed: Bool {
        let fm = FileManager.default
        return fm.fileExists(atPath: folder.appendingPathComponent("weights.npz").path)
            && fm.fileExists(atPath: folder.appendingPathComponent("config.json").path)
    }

    enum State: Equatable { case idle, downloading, done, failed(String) }
    @Published private(set) var state: State = WhisperDownload.installed ? .done : .idle
    @Published private(set) var progress: Double = 0           // 0...1
    @Published private(set) var received: Int64 = 0

    private var session: URLSession?
    private var task: URLSessionDownloadTask?

    func start() {
        guard state != .downloading else { return }
        if Self.installed { state = .done; return }
        state = .downloading; progress = 0; received = 0
        Task {
            do {
                // The small config first, then the weights with progress.
                let (cfg, r) = try await URLSession(configuration: .ephemeral).download(from: URL(string: Self.base + "config.json")!)
                guard (r as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
                try FileManager.default.createDirectory(at: Self.folder, withIntermediateDirectories: true)
                let cfgDest = Self.folder.appendingPathComponent("config.json.part")
                try? FileManager.default.removeItem(at: cfgDest)
                try FileManager.default.moveItem(at: cfg, to: cfgDest)
                let s = URLSession(configuration: .ephemeral, delegate: self, delegateQueue: nil)
                session = s
                let t = s.downloadTask(with: URL(string: Self.base + "weights.npz")!)
                task = t
                t.resume()
            } catch {
                fail(error)
            }
        }
    }

    func cancel() {
        task?.cancel(); task = nil
        session?.invalidateAndCancel(); session = nil
        try? FileManager.default.removeItem(at: Self.folder.appendingPathComponent("config.json.part"))
        state = .idle; progress = 0; received = 0
    }

    /// Settings › Voice: remove it to free the space.
    func remove() {
        cancel()
        try? FileManager.default.removeItem(at: Self.folder)
        state = .idle
    }

    private func fail(_ error: Error) {
        if (error as? URLError)?.code == .cancelled { return }
        state = .failed("Download failed. Check the connection and try again.")
        AppLog.note("whisper download failed: \(error.localizedDescription)")
    }

    nonisolated func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                                didWriteData _: Int64, totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        let total = totalBytesExpectedToWrite > 0 ? totalBytesExpectedToWrite : WhisperDownload.bytes
        Task { @MainActor in
            self.received = totalBytesWritten
            self.progress = min(1, Double(totalBytesWritten) / Double(total))
        }
    }

    nonisolated func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        // The file is gone once this returns: move it now.
        let fm = FileManager.default
        let ok = (downloadTask.response as? HTTPURLResponse)?.statusCode == 200
        let weights = WhisperDownload.folder.appendingPathComponent("weights.npz")
        var moved = false
        if ok {
            try? fm.removeItem(at: weights)
            moved = (try? fm.moveItem(at: location, to: weights)) != nil
            let part = WhisperDownload.folder.appendingPathComponent("config.json.part")
            let cfg = WhisperDownload.folder.appendingPathComponent("config.json")
            try? fm.removeItem(at: cfg)
            moved = moved && (try? fm.moveItem(at: part, to: cfg)) != nil
        }
        Task { @MainActor in
            if moved {
                self.progress = 1; self.state = .done
                AppLog.note("whisper small downloaded")
            } else {
                self.fail(URLError(.badServerResponse))
            }
            self.session?.finishTasksAndInvalidate(); self.session = nil; self.task = nil
        }
    }

    nonisolated func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let error else { return }
        Task { @MainActor in self.fail(error); self.session = nil; self.task = nil }
    }
}
