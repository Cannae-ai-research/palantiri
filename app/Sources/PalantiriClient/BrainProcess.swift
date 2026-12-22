import Darwin
import Foundation
import PalantiriCore

/// Finds, launches and supervises the Python brain as a child process.
///
/// - The brain gets a fresh owner token (`PALANTIRI_OWNER_TOKEN`), API keys
///   from the Keychain (environment only: never arguments, files or the socket),
///   `PALANTIRI_EXIT_WITH_APP=1` and a stdin pipe the app keeps open, so the
///   brain exits when the app quits or dies.
/// - stdout and stderr go to `~/Library/Logs/Palantiri/brain.log` (0600).
/// - Only a brain this object started is ever stopped.
///
/// All completion callbacks run on the main thread.
public final class BrainProcess: @unchecked Sendable {
    public enum Outcome: Equatable, Sendable {
        /// Our brain is listening.
        case started
        /// Something else is listening (or the URL is not on this Mac).
        case alreadyRunning
        case failed(String)
    }

    public static let logURL: URL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Logs/Palantiri/brain.log")
    public static let recordURL: URL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/Palantiri/brain.json")

    public var startTimeout: TimeInterval = 25
    /// Called on main when our brain exits without being asked to (exit status).
    public var onUnexpectedExit: ((Int32) -> Void)?

    private let queue = DispatchQueue(label: "ai.cannae.palantiri.brain")
    private let lock = NSLock()
    private var process: Process?
    private var stdinPipe: Pipe?
    private var owner: (token: String, host: String, port: Int)?
    private var currentProvider: String?
    private var currentArgs: [String] = []
    private var currentFingerprint: String?
    private var stopping = false
    private var lastRequest: (url: URL, provider: String?, args: [String], keys: (() -> [String: String])?)?

    public init() {}

    /// Whether our child is running.
    public var isRunning: Bool {
        lock.lock(); defer { lock.unlock() }
        return process?.isRunning ?? false
    }

    /// Makes sure a brain is listening at `url`, starting ours if nothing is.
    /// - Parameters:
    ///   - provider: planner spec `vendor:model`, or nil for the brain's own config.
    ///   - extraArgs: extra `serve` flags (e.g. `BrainLaunch.voiceFlags`).
    ///   - keys: reads the keys to hand over; defaults to the Keychain accounts
    ///     for the provider. Never called for a brain we did not start.
    public func ensure(url: URL, provider: String?, extraArgs: [String] = [],
                       keys: (() -> [String: String])? = nil, done: @escaping (Outcome) -> Void) {
        guard let ep = BrainLaunch.localEndpoint(url) else {
            DispatchQueue.main.async { done(.alreadyRunning) }
            return
        }
        lock.lock(); lastRequest = (url, provider, extraArgs, keys); lock.unlock()
        let readKeys = keys ?? { Keychain.keys(for: BrainProviders.accountsForBrain(provider: BrainProcess.vendor(of: provider))) }
        queue.async {
            var keyValues: [String: String]?
            if self.isRunning {
                let k = readKeys()
                keyValues = k
                self.lock.lock()
                let changed = self.currentProvider != provider || self.currentArgs != extraArgs
                    || self.currentFingerprint != BrainLaunch.fingerprint(k)
                self.lock.unlock()
                if changed { self.stopNow() }
            }
            if BrainProcess.listening(host: ep.host, port: ep.port) {
                let outcome: Outcome = self.isRunning ? .started : .alreadyRunning
                DispatchQueue.main.async { done(outcome) }
                return
            }
            let outcome = self.start(host: ep.host, port: ep.port, provider: provider, args: extraArgs,
                                     keys: keyValues ?? readKeys())
            DispatchQueue.main.async { done(outcome) }
        }
    }

    /// Stops our brain and starts it again with the last settings.
    public func restart(done: @escaping (Outcome) -> Void) {
        lock.lock(); let req = lastRequest; lock.unlock()
        guard let req else { DispatchQueue.main.async { done(.failed("The brain was never started.")) }; return }
        queue.async {
            self.stopNow()
            DispatchQueue.main.async { self.ensure(url: req.url, provider: req.provider, extraArgs: req.args, keys: req.keys, done: done) }
        }
    }

    /// Stops our brain (synchronously). Safe to call at app termination.
    public func stop() { queue.sync { self.stopNow() } }

    /// The owner token for `url`, only when it points at the brain we started.
    public func ownerToken(for url: URL) -> String? { ownerConnection(for: url)?.token }

    /// Our brain's URL rewritten to the literal bound address (so "localhost"
    /// cannot reach another listener), with the owner token.
    public func ownerConnection(for url: URL) -> (url: URL, token: String)? {
        guard isRunning, let ep = BrainLaunch.localEndpoint(url) else { return nil }
        lock.lock(); let o = owner; lock.unlock()
        guard let o, o.host == ep.host, o.port == ep.port else { return nil }
        var c = URLComponents(url: url, resolvingAgainstBaseURL: false)
        c?.host = o.host.contains(":") ? "[\(o.host)]" : o.host
        c?.port = o.port
        guard let rewritten = c?.url else { return nil }
        return (rewritten, o.token)
    }

    /// The last bytes of the brain log, redacted.
    public static func logTail(bytes: Int = 4000, secrets: [String] = []) -> String {
        guard let h = try? FileHandle(forReadingFrom: logURL) else { return "" }
        defer { try? h.close() }
        let size = (try? h.seekToEnd()) ?? 0
        try? h.seek(toOffset: size > UInt64(bytes) ? size - UInt64(bytes) : 0)
        let data = (try? h.readToEnd()) ?? Data()
        return BrainLaunch.redact(String(decoding: data, as: UTF8.self), secrets: secrets)
    }

    /// The brain command for this Mac, or nil when it is not installed.
    public static func locate() -> BrainCommand? {
        let env = ProcessInfo.processInfo.environment
        var recorded: [String: String]?
        if let data = try? Data(contentsOf: recordURL),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            recorded = obj.compactMapValues { $0 as? String }
        }
        var guesses: [String] = []
        if let repo = env["PALANTIRI_REPO"] { guesses.append(repo) }
        if let exe = Bundle.main.executablePath { guesses += BrainLocator.ancestors(of: exe) }
        guesses += BrainLocator.ancestors(of: FileManager.default.currentDirectoryPath + "/x", limit: 4)
        return BrainLocator.locate(environment: env, recorded: recorded, repoGuesses: guesses,
                                   home: FileManager.default.homeDirectoryForCurrentUser.path,
                                   bundled: BrainLocator.bundledPython(resources: Bundle.main.resourcePath),
                                   exists: { FileManager.default.isExecutableFile(atPath: $0) || FileManager.default.fileExists(atPath: $0) })
    }

    /// True when a TCP connect to host:port succeeds (IPv4; ::1 maps to 127.0.0.1).
    public static func listening(host: String, port: Int, timeout: TimeInterval = 0.3) -> Bool {
        let h = host == "::1" ? "127.0.0.1" : host
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        guard inet_pton(AF_INET, h, &addr.sin_addr) == 1 else { return false }
        let r = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        if r == 0 { return true }
        guard errno == EINPROGRESS else { return false }
        var pfd = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
        guard poll(&pfd, 1, Int32(timeout * 1000)) == 1 else { return false }
        var err: Int32 = 0
        var len = socklen_t(MemoryLayout<Int32>.size)
        getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &len)
        return err == 0
    }

    static func vendor(of spec: String?) -> String? {
        guard let spec, let colon = spec.firstIndex(of: ":") else { return spec }
        return String(spec[..<colon])
    }

    // MARK: - Private (brain queue)

    private func start(host: String, port: Int, provider: String?, args: [String], keys: [String: String]) -> Outcome {
        guard let cmd = BrainProcess.locate() else { return .failed(BrainLocator.notInstalledMessage) }
        let token = OwnerProof.newToken()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: cmd.executable)
        p.arguments = cmd.serveArguments(host: host, port: port, provider: provider, extra: args)
        p.environment = BrainLaunch.childEnvironment(base: ProcessInfo.processInfo.environment, keys: keys, ownerToken: token)
        if let dir = cmd.directory { p.currentDirectoryURL = URL(fileURLWithPath: dir) }

        let fm = FileManager.default
        let logDir = BrainProcess.logURL.deletingLastPathComponent()
        try? fm.createDirectory(at: logDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try? fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: logDir.path)
        // The last runs stay readable as brain.1.log … brain.5.log.
        AppLog.rotate(BrainProcess.logURL, keep: 5)
        let started = "\(ISO8601DateFormatter().string(from: Date())) palantiri: brain starting\n"
        fm.createFile(atPath: BrainProcess.logURL.path, contents: started.data(using: .utf8), attributes: [.posixPermissions: 0o600])
        guard let log = try? FileHandle(forWritingTo: BrainProcess.logURL) else { return .failed("Could not open the brain log.") }
        log.seekToEndOfFile()
        p.standardOutput = log
        p.standardError = log
        let stdin = Pipe()
        p.standardInput = stdin
        p.terminationHandler = { [weak self] proc in
            try? log.close()
            guard let self else { return }
            self.lock.lock()
            let expected = self.stopping || self.process !== proc
            if !expected { self.process = nil; self.owner = nil }
            self.lock.unlock()
            if !expected {
                let status = proc.terminationStatus
                DispatchQueue.main.async { self.onUnexpectedExit?(status) }
            }
        }
        do { try p.run() } catch {
            return .failed("Could not start the brain: \(error.localizedDescription)")
        }
        lock.lock()
        process = p
        stdinPipe = stdin
        owner = (token, host, port)
        currentProvider = provider
        currentArgs = args
        currentFingerprint = BrainLaunch.fingerprint(keys)
        stopping = false
        lock.unlock()

        let deadline = Date().addingTimeInterval(startTimeout)
        while Date() < deadline {
            if BrainProcess.listening(host: host, port: port) { return .started }
            if !p.isRunning { break }
            Thread.sleep(forTimeInterval: 0.2)
        }
        Thread.sleep(forTimeInterval: 0.1)   // let the log flush
        let tail = BrainProcess.logTail(secrets: Array(keys.values) + [token])
        stopNow()
        return .failed(BrainLaunch.explainFailure(logTail: tail, port: port))
    }

    /// SIGTERM, wait up to 3 s, then SIGKILL; close stdin; forget the owner.
    private func stopNow() {
        lock.lock()
        let p = process
        stopping = true
        lock.unlock()
        if let p, p.isRunning {
            p.terminate()
            let deadline = Date().addingTimeInterval(3)
            while p.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
            if p.isRunning { kill(p.processIdentifier, SIGKILL) }
        }
        lock.lock()
        try? stdinPipe?.fileHandleForWriting.close()
        stdinPipe = nil
        process = nil
        owner = nil
        currentProvider = nil
        currentArgs = []
        currentFingerprint = nil
        stopping = false
        lock.unlock()
    }
}
