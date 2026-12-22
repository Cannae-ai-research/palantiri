import Foundation

/// Palantiri's saved keys, kept in a private file the way Basilisk keeps them:
/// `~/Library/Application Support/Palantiri/credentials.json`, readable only by
/// the user (folder 0700, file 0600), written atomically.
///
/// Not the login Keychain on purpose: macOS ties Keychain access to the exact
/// build of an app, so every update would ask for the Mac password again.
/// The account is the provider's environment variable name, e.g.
/// `ANTHROPIC_API_KEY`. Values only ever go to Palantiri's own brain process
/// (in its environment); the UI never shows them.
public enum Keychain {
    private static let lock = NSLock()

    static var fileURL: URL {
        if let override = ProcessInfo.processInfo.environment["PALANTIRI_CREDENTIALS_FILE"], !override.isEmpty {
            return URL(fileURLWithPath: override)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Palantiri/credentials.json")
    }

    private static func load() -> [String: String] {
        guard let data = try? Data(contentsOf: fileURL),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: String] else { return [:] }
        return obj
    }

    private static func store(_ values: [String: String]) -> Bool {
        let url = fileURL
        let dir = url.deletingLastPathComponent()
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: dir.path)
            let data = try JSONSerialization.data(withJSONObject: values, options: [.prettyPrinted, .sortedKeys])
            let tmp = dir.appendingPathComponent(".credentials.\(UUID().uuidString).tmp")
            guard fm.createFile(atPath: tmp.path, contents: data, attributes: [.posixPermissions: 0o600]) else { return false }
            if fm.fileExists(atPath: url.path) {
                _ = try fm.replaceItemAt(url, withItemAt: tmp)
            } else {
                try fm.moveItem(at: tmp, to: url)
            }
            try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
            return true
        } catch {
            return false
        }
    }

    /// Saves a value. True on success.
    @discardableResult
    public static func save(_ value: String, for account: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        var values = load()
        values[account] = value
        let ok = store(values)
        KeyPresence.shared.invalidate()
        return ok
    }

    public static func read(_ account: String) -> String? {
        lock.lock(); defer { lock.unlock() }
        return load()[account]
    }

    public static func has(_ account: String) -> Bool {
        !(read(account) ?? "").isEmpty
    }

    @discardableResult
    public static func delete(_ account: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        var values = load()
        guard values.removeValue(forKey: account) != nil else { return true }
        let ok = store(values)
        KeyPresence.shared.invalidate()
        return ok
    }

    /// Non-empty values for the given accounts.
    public static func keys(for accounts: [String]) -> [String: String] {
        lock.lock(); defer { lock.unlock() }
        let values = load()
        var out: [String: String] = [:]
        for a in accounts { if let v = values[a], !v.isEmpty { out[a] = v } }
        return out
    }
}

/// `Keychain.has` cached for 5 s, since UI redraws ask repeatedly.
public final class KeyPresence: @unchecked Sendable {
    public static let shared = KeyPresence()
    private let lock = NSLock()
    private var cache: [String: (Bool, Date)] = [:]

    public func has(_ account: String) -> Bool {
        lock.lock()
        if let (v, t) = cache[account], Date().timeIntervalSince(t) < 5 { lock.unlock(); return v }
        lock.unlock()
        let v = Keychain.has(account)
        lock.lock(); cache[account] = (v, Date()); lock.unlock()
        return v
    }

    public func invalidate() { lock.lock(); cache.removeAll(); lock.unlock() }
}
