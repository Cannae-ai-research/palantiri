import CryptoKit
import Foundation

// Pure logic for finding, configuring and launching the Python brain
// (spec 06 §8). The process supervisor lives in PalantiriClient.BrainProcess.

/// One setting a provider needs; `env` is both the environment variable and
/// the Keychain account name.
public struct ProviderSetting: Hashable, Sendable {
    public var env: String
    public var label: String
    public var secret: Bool
    public var optional: Bool
    public var help: String
    public init(_ env: String, _ label: String, secret: Bool = true, optional: Bool = false, help: String = "") {
        self.env = env; self.label = label; self.secret = secret; self.optional = optional; self.help = help
    }
}

/// A planner provider the brain supports (mirrors brain `models/catalog.py`).
public struct BrainProvider: Hashable, Sendable, Identifiable {
    public var id: String
    public var label: String
    public var settings: [ProviderSetting]
    public var exampleModel: String
    public var local: Bool
    public var needsKey: Bool
    public init(id: String, label: String, settings: [ProviderSetting], exampleModel: String,
                local: Bool = false, needsKey: Bool = true) {
        self.id = id; self.label = label; self.settings = settings; self.exampleModel = exampleModel
        self.local = local; self.needsKey = needsKey
    }
}

public enum BrainProviders {
    static let anthropic = ProviderSetting("ANTHROPIC_API_KEY", "Anthropic API key")
    static let openai = ProviderSetting("OPENAI_API_KEY", "OpenAI API key")
    static let deepseek = ProviderSetting("DEEPSEEK_API_KEY", "DeepSeek API key")
    static let aws = [
        ProviderSetting("AWS_ACCESS_KEY_ID", "AWS access key id", optional: true, help: "Or sign in with an AWS profile (aws configure)"),
        ProviderSetting("AWS_SECRET_ACCESS_KEY", "AWS secret access key", optional: true),
        ProviderSetting("AWS_REGION", "AWS region", secret: false, help: "e.g. us-east-1"),
    ]

    public static let all: [BrainProvider] = [
        BrainProvider(id: "anthropic", label: "Anthropic", settings: [anthropic], exampleModel: "claude-haiku-5-5"),
        BrainProvider(id: "openai", label: "OpenAI", settings: [openai], exampleModel: "gpt-6.1-sol"),
        BrainProvider(id: "gemini", label: "Google Gemini", settings: [ProviderSetting("GEMINI_API_KEY", "Google Gemini API key")],
                      exampleModel: "gemini-3.1-flash-lite"),
        BrainProvider(id: "openrouter", label: "OpenRouter", settings: [ProviderSetting("OPENROUTER_API_KEY", "OpenRouter API key")],
                      exampleModel: "google/gemini-3.1-flash-lite"),
        BrainProvider(id: "deepseek", label: "DeepSeek", settings: [deepseek], exampleModel: "deepseek-chat"),
        BrainProvider(id: "vercel", label: "Vercel AI Gateway", settings: [ProviderSetting("AI_GATEWAY_API_KEY", "Vercel AI Gateway key")],
                      exampleModel: "anthropic/claude-haiku-5-5"),
        BrainProvider(id: "azure", label: "Azure OpenAI", settings: [
            ProviderSetting("AZURE_OPENAI_API_KEY", "Azure OpenAI API key", optional: true, help: "Or sign in with Azure (az login)"),
            ProviderSetting("AZURE_OPENAI_ENDPOINT", "Azure OpenAI endpoint", secret: false, help: "https://<resource>.openai.azure.com"),
        ], exampleModel: "my-deployment", needsKey: false),
        BrainProvider(id: "foundry", label: "Microsoft Foundry", settings: [
            ProviderSetting("FOUNDRY_API_KEY", "Microsoft Foundry API key"),
            ProviderSetting("FOUNDRY_ENDPOINT", "Microsoft Foundry resource", secret: false,
                            help: "https://<resource>.services.ai.azure.com, or just the resource name"),
        ], exampleModel: "my-deployment"),
        BrainProvider(id: "bedrock", label: "AWS Bedrock", settings: aws, exampleModel: "us.anthropic.claude-haiku-5-5", needsKey: false),
        BrainProvider(id: "claude-code", label: "Claude Code", settings: [], exampleModel: "", needsKey: false),
        BrainProvider(id: "codex", label: "Codex", settings: [], exampleModel: "", needsKey: false),
        BrainProvider(id: "pi", label: "Pi", settings: [], exampleModel: "", needsKey: false),
        BrainProvider(id: "gemini-computer-use", label: "Gemini Computer Use",
                      settings: [ProviderSetting("GEMINI_API_KEY", "Google Gemini API key")], exampleModel: "gemini-3.5-flash-lite"),
        BrainProvider(id: "demo", label: "Demo (scripted, no key)", settings: [], exampleModel: "demo", local: true, needsKey: false),
    ]

    /// Every Keychain account the app may store, in a stable order.
    public static let keyAccounts: [String] = {
        var seen: [String] = []
        for p in all { for s in p.settings where !seen.contains(s.env) { seen.append(s.env) } }
        return seen
    }()

    /// Case-insensitive lookup; unknown ids give nil.
    public static func provider(_ id: String) -> BrainProvider? {
        all.first { $0.id.caseInsensitiveCompare(id) == .orderedSame }
    }

    /// `provider:model`, with an empty model replaced by the provider's example model.
    public static func spec(provider id: String, model: String) -> String {
        let p = provider(id)
        let m = model.trimmingCharacters(in: .whitespacesAndNewlines)
        let chosen = m.isEmpty ? (p?.exampleModel ?? "") : m
        let pid = p?.id ?? id.lowercased()
        return chosen.isEmpty ? pid : "\(pid):\(chosen)"
    }

    /// Keychain accounts handed to the brain for this provider: its own settings,
    /// then OPENAI_API_KEY (speech-to-text and the safety checker). An unknown or
    /// nil provider (brain config decides) gets every account.
    public static func accountsForBrain(provider id: String?) -> [String] {
        guard let id, let p = provider(id) else { return keyAccounts }
        var out = p.settings.map(\.env)
        if !out.contains("OPENAI_API_KEY") { out.append("OPENAI_API_KEY") }
        return out
    }
}

public enum BrainLaunch {
    /// The mode a session really runs in: the demo provider only plans (guide
    /// stays guide).
    public static func effectiveMode(_ requested: Mode, provider: String?) -> Mode {
        if provider?.lowercased() == "demo" { return requested == .guide ? .guide : .dryRun }
        return requested
    }

    /// The brain's environment: inherited minus any owner token, plus non-empty
    /// keys, the fresh owner token, the key names, and the exit-with-app flags.
    /// An empty key never blanks an inherited variable.
    public static func childEnvironment(base: [String: String], keys: [String: String], ownerToken: String?) -> [String: String] {
        var env = base
        env.removeValue(forKey: OwnerProof.environmentVariable)
        var given: [String] = []
        for (name, value) in keys where !value.isEmpty {
            env[name] = value
            given.append(name)
        }
        if let ownerToken { env[OwnerProof.environmentVariable] = ownerToken }
        env["PALANTIRI_APP_KEYS"] = given.sorted().joined(separator: ",")
        env["PALANTIRI_EXIT_WITH_APP"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        return env
    }

    /// In-memory fingerprint of the keys (to notice changes); never persisted.
    public static func fingerprint(_ keys: [String: String]) -> String {
        var h = SHA256()
        for (k, v) in keys.filter({ !$0.value.isEmpty }).sorted(by: { $0.key < $1.key }) {
            h.update(data: Data("\(k)\u{0}\(v)\u{0}".utf8))
        }
        return h.finalize().map { String(format: "%02x", $0) }.joined()
    }

    /// Removes secrets from text shown in the UI or logs.
    public static func redact(_ text: String, secrets: [String] = []) -> String {
        var s = text
        for secret in secrets where secret.count >= 8 { s = s.replacingOccurrences(of: secret, with: "[redacted]") }
        let rules: [(String, String)] = [
            (#"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}"#, "$1 [redacted]"),
            (#"sk-[A-Za-z0-9_-]{8,}"#, "[redacted]"),
            (#"AIza[A-Za-z0-9_-]{30,}"#, "[redacted]"),
            (#"(?i)([?&](?:key|api_key|api-key|access_token|token)=)[^&\s]+"#, "$1[redacted]"),
        ]
        for (pattern, template) in rules {
            s = s.replacingOccurrences(of: pattern, with: template, options: .regularExpression)
        }
        return s
    }

    /// A plain explanation of why the brain did not start, from the (redacted) log tail.
    public static func explainFailure(logTail: String, port: Int, bundled: Bool = false) -> String {
        let t = logTail
        func has(_ needles: String...) -> Bool { needles.contains { t.contains($0) } }
        if bundled && has("No module named", "ModuleNotFoundError", "Library not loaded", "code signature") {
            return "The built-in brain is damaged. Download Palantiri again."
        }
        if has("No module named", "ModuleNotFoundError") {
            return "The brain's Python setup is incomplete. Run: cd brain && uv venv && uv pip install -e ."
        }
        if has("already in use", "Address already in use", "Errno 48") {
            return "Port \(port) is taken by another program."
        }
        if has("must be private") {
            return "~/.palantiri is shared with other users. Run: chmod 700 ~/.palantiri"
        }
        if has("requires a different Python", "SyntaxError") {
            return "The brain needs Python 3.11 or newer."
        }
        if let last = t.split(whereSeparator: \.isNewline).map({ $0.trimmingCharacters(in: .whitespaces) })
            .last(where: { !$0.isEmpty }) {
            return "The brain stopped: \(last.prefix(160))"
        }
        return "The brain did not start. See ~/Library/Logs/Palantiri/brain.log"
    }

    /// A valid brain URL from user text: ws/wss, a host, no fragment, port 1...65535.
    public static func sessionURL(_ text: String) -> URL? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let c = URLComponents(string: t), let scheme = c.scheme?.lowercased(), scheme == "ws" || scheme == "wss",
              let host = c.host, !host.isEmpty, c.fragment == nil else { return nil }
        if let port = c.port, !(1...65535).contains(port) { return nil }
        return c.url
    }

    /// Host and port when the URL points at this Mac (localhost becomes 127.0.0.1).
    public static func localEndpoint(_ url: URL) -> (host: String, port: Int)? {
        guard let raw = url.host?.lowercased() else { return nil }
        let host = raw.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        guard host == "127.0.0.1" || host == "localhost" || host == "::1" else { return nil }
        return (host == "localhost" ? "127.0.0.1" : host, url.port ?? Palantiri.defaultPort)
    }

    /// Speech flags for `serve` (only known values, so a stored value cannot inject a flag).
    public static let speechModels = ["parakeet:v3", "canary:180m-flash", "whisper:small", "whisper:turbo"]
    public static let speechLanguages = ["en", "es", "fr", "de", "pt", "ar", "hi", "zh", "ja", "ko", "ru"]

    public static func voiceFlags(localModel: String?, whisperLocal: Bool, language: String?) -> [String] {
        var out: [String] = []
        if let m = localModel, speechModels.contains(m) { out += ["--stt", m] }
        else if whisperLocal { out += ["--stt", "whisper-local"] }
        if let l = language, speechLanguages.contains(l) { out += ["--stt-language", l] }
        return out
    }
}

/// How to run the brain's Python.
public struct BrainCommand: Equatable, Sendable {
    public var executable: String
    /// Arguments that come before `-m palantiri ...`.
    public var prefix: [String]
    /// Working directory (the brain project), if known.
    public var directory: String?
    public var source: Source

    public enum Source: String, Sendable { case environment, bundled, recorded, venv, uv }

    public init(executable: String, prefix: [String] = [], directory: String? = nil, source: Source) {
        self.executable = executable; self.prefix = prefix; self.directory = directory; self.source = source
    }

    /// Full argument list for `palantiri serve`.
    public func serveArguments(host: String = "127.0.0.1", port: Int, provider: String?, extra: [String] = []) -> [String] {
        var args = prefix + ["-m", "palantiri", "serve", "--host", host, "--port", String(port)]
        if let provider, !provider.isEmpty { args += ["--provider", provider] }
        return args + extra
    }
}

public enum BrainLocator {
    /// Inside the app: Python, its libraries and the brain, all in
    /// `Contents/Resources/brain/python` (nothing outside the app is needed).
    public static func bundledPython(resources: String?) -> String? {
        resources.map { $0 + "/brain/python/bin/python3.13" }
    }

    /// Finds the brain, in order: `PALANTIRI_BRAIN_PYTHON`; the brain inside the app;
    /// the python recorded
    /// in `brain.json` (`{"python", "root"}`); the repo venv `<repo>/brain/.venv/bin/python`;
    /// else `uv run` in the brain project.
    /// - Parameters:
    ///   - recorded: the parsed `brain.json`, if any.
    ///   - repoGuesses: candidate repository roots (e.g. inferred from the app's location).
    ///   - exists: file-existence predicate (injected for tests).
    public static func locate(environment: [String: String], recorded: [String: String]?, repoGuesses: [String],
                              home: String, bundled: String? = nil, exists: (String) -> Bool) -> BrainCommand? {
        if let py = environment["PALANTIRI_BRAIN_PYTHON"], !py.isEmpty, exists(py) {
            return BrainCommand(executable: py, directory: brainDirectory(recorded?["root"], exists: exists), source: .environment)
        }
        // The app's own brain: -E ignores the Mac's PYTHON* settings, -s the user's
        // site-packages, -B keeps Python from writing into the signed app.
        if let py = bundled, exists(py) {
            return BrainCommand(executable: py, prefix: ["-E", "-s", "-B"], directory: nil, source: .bundled)
        }
        var dirs: [String] = []
        for root in [recorded?["root"]].compactMap({ $0 }) + repoGuesses {
            if let d = brainDirectory(root, exists: exists), !dirs.contains(d) { dirs.append(d) }
        }
        if let py = recorded?["python"], !py.isEmpty, exists(py) {
            return BrainCommand(executable: py, directory: dirs.first, source: .recorded)
        }
        for d in dirs {
            let py = d + "/.venv/bin/python"
            if exists(py) { return BrainCommand(executable: py, directory: d, source: .venv) }
        }
        let uvs = [home + "/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv", home + "/.cargo/bin/uv"]
        if let d = dirs.first, let uv = uvs.first(where: exists) {
            return BrainCommand(executable: uv, prefix: ["run", "--quiet", "--project", d, "python"], directory: d, source: .uv)
        }
        return nil
    }

    /// The brain project folder for a root: `<root>/brain` or `<root>` itself,
    /// whichever holds `pyproject.toml`.
    public static func brainDirectory(_ root: String?, exists: (String) -> Bool) -> String? {
        guard var r = root, !r.isEmpty else { return nil }
        while r.count > 1 && r.hasSuffix("/") { r.removeLast() }
        if exists(r + "/brain/pyproject.toml") { return r + "/brain" }
        if exists(r + "/pyproject.toml") { return r }
        return nil
    }

    /// Repository roots implied by an executable path: every ancestor folder.
    public static func ancestors(of path: String, limit: Int = 8) -> [String] {
        var out: [String] = []
        var url = URL(fileURLWithPath: path).deletingLastPathComponent()
        for _ in 0..<limit {
            out.append(url.path)
            let parent = url.deletingLastPathComponent()
            if parent.path == url.path { break }
            url = parent
        }
        return out
    }

    public static let notInstalledMessage =
        "Palantiri could not find its brain. Set it up with: cd brain && uv venv && uv pip install -e ."
}
