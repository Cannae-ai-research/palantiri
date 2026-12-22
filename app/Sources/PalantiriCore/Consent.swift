import Foundation

// Disclosure and consent (spec 06 §24.2, spec 07 §12.2): who receives the
// screen, voice and app text, and whether the user has agreed to all of them.

public enum Disclosure {
    /// Company behind a provider id (vendor), or nil when nothing leaves the Mac.
    public static func company(forVendor vendor: String) -> String? {
        switch vendor.lowercased() {
        case "openrouter": return "OpenRouter"
        case "openai", "openai-chat", "openai-realtime", "realtime", "chatgpt", "codex": return "OpenAI"
        case "anthropic", "claude-code": return "Anthropic"
        case "pi": return "the provider Pi is signed in to"
        case "gemini", "gemini-live", "gemini-computer-use": return "Google"
        case "deepseek", "deepseek-anthropic": return "DeepSeek"
        case "dashscope", "qwen", "qwen-omni": return "Alibaba Cloud"
        case "azure", "foundry": return "Microsoft"
        case "bedrock", "bedrock-claude": return "Amazon Web Services"
        case "vercel": return "Vercel"
        default: return nil   // ollama, demo, fake, self-hosted servers
        }
    }

    /// Company behind a routed model id (prefix before "/"), e.g. "google/gemini" -> "Google".
    public static func routedCompany(model: String) -> String? {
        guard let slash = model.firstIndex(of: "/") else { return nil }
        switch model[..<slash].lowercased() {
        case "google": return "Google"
        case "openai": return "OpenAI"
        case "anthropic": return "Anthropic"
        case "meta-llama", "meta": return "Meta"
        case "mistralai", "mistral": return "Mistral"
        case "qwen": return "Alibaba Cloud"
        case "x-ai", "xai": return "xAI"
        case "deepseek": return "DeepSeek"
        case "moonshotai": return "Moonshot AI"
        case "z-ai": return "Z.ai"
        case "amazon": return "Amazon"
        case "microsoft": return "Microsoft"
        case "cohere": return "Cohere"
        default: return nil
        }
    }

    /// True for 127.0.0.0/8, ::1 and localhost hosts (or an unparsable URL).
    public static func isLoopback(_ urlString: String) -> Bool {
        guard let host = URL(string: urlString)?.host?.lowercased() else { return true }
        return host == "localhost" || host == "::1" || host == "[::1]" || host.hasPrefix("127.")
    }

    /// The planner recipient name for a provider and model.
    /// - Parameter serverURL: base URL for self-hosted vendors (ollama, openai-compatible, anthropic-compatible).
    public static func plannerRecipient(provider: String, model: String, serverURL: String? = nil) -> String? {
        let vendor = provider.lowercased()
        switch vendor {
        case "ollama", "openai-compatible", "anthropic-compatible", "lmstudio", "vllm":
            guard let url = serverURL, !isLoopback(url), let host = URL(string: url)?.host else { return nil }
            return vendor == "ollama" ? "the Ollama server at \(host)" : "the server at \(host)"
        case "openrouter", "vercel":
            let base = company(forVendor: vendor)!
            if let routed = routedCompany(model: model) { return "\(base) (\(routed) model)" }
            return base
        default:
            return company(forVendor: vendor)
        }
    }

    /// Everyone who receives data, de-duplicated, in order: the planner, the Live
    /// company (only while Live is on and voice is not local), and OpenAI when an
    /// OpenAI key is saved (speech-to-text and the safety check).
    public static func recipients(provider: String, model: String, serverURL: String? = nil,
                                  liveVendor: String? = nil, voiceLocal: Bool = false,
                                  openAIKeySaved: Bool) -> [String] {
        var out: [String] = []
        func add(_ s: String?) { if let s, !out.contains(s) { out.append(s) } }
        add(plannerRecipient(provider: provider, model: model, serverURL: serverURL))
        if let live = liveVendor, !voiceLocal { add(company(forVendor: live)) }
        if openAIKeySaved { add("OpenAI") }
        return out
    }

    /// "A", "A and B", "A, B and C".
    public static func list(_ items: [String]) -> String {
        switch items.count {
        case 0: return ""
        case 1: return items[0]
        default: return items.dropLast().joined(separator: ", ") + " and " + items.last!
        }
    }

    /// The disclosure sentence shown before anything is sent.
    public static func sentence(recipients: [String], voiceLocal: Bool, memoryOn: Bool = false) -> String {
        var s: String
        if recipients.isEmpty {
            s = "Palantiri reads your screen, voice and app text on this Mac only, and only while it is running."
        } else if voiceLocal {
            s = "While Palantiri runs, it sends your screen and app text to \(list(recipients)); your voice stays on this Mac."
        } else {
            s = "While Palantiri runs, it sends your screen, voice and app text to \(list(recipients))."
        }
        if memoryOn {
            s += recipients.isEmpty
                ? " Your saved memory stays on this Mac."
                : " Your saved memory is sent along with each request."
        }
        return s
    }
}

/// The set of companies the user accepted (nil before the first acceptance).
public struct Consent: Codable, Equatable, Sendable {
    public private(set) var accepted: Set<String>?

    public init(accepted: Set<String>? = nil) { self.accepted = accepted }

    /// Legacy migration: an old boolean "accepted" counts as accepting these recipients.
    public init(legacyAccepted: Bool, recipients: [String]) {
        accepted = legacyAccepted ? Set(recipients) : nil
    }

    /// Covered when accepted at least once and every recipient is in the set.
    public func covers(_ recipients: [String]) -> Bool {
        guard let accepted else { return false }
        return recipients.allSatisfy(accepted.contains)
    }

    /// Recipients not yet accepted.
    public func newRecipients(_ recipients: [String]) -> [String] {
        recipients.filter { !(accepted?.contains($0) ?? false) }
    }

    /// "New since you last agreed: X and Y.", only after a previous acceptance.
    public func newSinceLine(_ recipients: [String]) -> String? {
        guard accepted != nil else { return nil }
        let new = newRecipients(recipients)
        return new.isEmpty ? nil : "New since you last agreed: \(Disclosure.list(new))."
    }

    public mutating func accept(_ recipients: [String]) {
        accepted = (accepted ?? []).union(recipients)
    }

    /// The stored form: a sorted array (nil = never accepted).
    public var stored: [String]? { accepted.map { $0.sorted() } }
    public init(stored: [String]?) { accepted = stored.map(Set.init) }
}
