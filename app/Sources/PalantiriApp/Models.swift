import Foundation
import PalantiriCore
import SwiftUI

// UI-facing value types: connection status, companion states, tasks and steps,
// the provider catalogue, consent wording and small text helpers.

enum ConnectionStatus: Equatable {
    case off
    case connecting
    case connected
    case unreachable(String)

    var word: String {
        switch self {
        case .off: return "Not connected"
        case .connecting: return "Connecting"
        case .connected: return "Connected"
        case .unreachable: return "Not reachable"
        }
    }

    var tone: StatusPill.Tone {
        switch self {
        case .off: return .idle
        case .connecting: return .warn
        case .connected: return .good
        case .unreachable: return .bad
        }
    }

    var isConnected: Bool { self == .connected }
}

/// What the companion is doing. Brain labels map onto these.
enum CompanionState: String, CaseIterable {
    case idle, listening, thinking, working, waiting, paused, error, done

    init(label: String) {
        switch label.lowercased() {
        case "listening": self = .listening
        case "thinking": self = .thinking
        case "working": self = .working
        case "paused": self = .paused
        case "waiting for you": self = .waiting
        case "idle", "": self = .idle
        default: self = .working
        }
    }

    var word: String {
        switch self {
        case .idle: return ""
        case .listening: return "Listening"
        case .thinking: return "Thinking"
        case .working: return "Working"
        case .waiting: return "Waiting for you"
        case .paused: return "Paused"
        case .error: return "Error"
        case .done: return "Done"
        }
    }

    var tone: StatusPill.Tone {
        switch self {
        case .waiting, .paused: return .warn
        case .error: return .bad
        case .done: return .good
        case .idle: return .idle
        default: return .busy
        }
    }

    var color: Color { StatusPill.color(tone) }

    /// Busy enough to light the menu-bar dot.
    var isActive: Bool { self == .thinking || self == .working || self == .waiting }
}

// MARK: - Tasks

enum StepStatus: String, Codable {
    case done, active, waiting, todo, failed
}

struct TaskStep: Codable, Identifiable, Equatable {
    var cmdId: String
    var line: String
    var words: String
    var status: StepStatus
    var ok: Bool?
    var via: String?
    /// Six clocks in ms: see, send, think, act, app, check.
    var clocks: [Double] = Array(repeating: 0, count: 6)
    var waitedMs: Double = 0
    var started = Date()

    var id: String { cmdId }
    var totalMs: Double { clocks.reduce(0, +) }

    static let clockNames = ["See", "Send", "Think", "Act", "App", "Check"]
}

enum TaskState: String, Codable {
    case active, queued, done, stopped
}

struct TaskRecord: Codable, Identifiable, Equatable {
    var id = UUID()
    var runKey: String
    var title: String
    var state: TaskState
    var started: Date
    var ended: Date?
    var mode: Mode
    var notes: [String] = []
    var steps: [TaskStep] = []
    var answer: String?

    var duration: TimeInterval { (ended ?? Date()).timeIntervalSince(started) }
    var waitedMs: Double { steps.reduce(0) { $0 + $1.waitedMs } }
}

// MARK: - Providers (same family and key names as Basilisk)

struct ProviderField: Hashable {
    var env: String
    var label: String
    var secret: Bool = true
    var optional: Bool = false
    var help: String = ""
}

struct ProviderInfo: Identifiable, Hashable {
    var id: String
    var label: String
    var fields: [ProviderField]
    var defaultModel: String
    var local = false
    var needsKey = true
    var note = ""
    var keyURL: String?

    var keyFields: [ProviderField] { fields.filter(\.secret) }
    var plainFields: [ProviderField] { fields.filter { !$0.secret } }
    /// The main key account, if any.
    var keyAccount: String? { keyFields.first(where: { !$0.optional })?.env ?? keyFields.first?.env }
    var isDemo: Bool { id == "demo" }

    func spec(model: String) -> String {
        let m = model.trimmingCharacters(in: .whitespaces)
        let chosen = m.isEmpty ? defaultModel : m
        return chosen.isEmpty ? id : "\(id):\(chosen)"
    }
}

enum Providers {
    private static let anthropicKey = ProviderField(env: "ANTHROPIC_API_KEY", label: "Anthropic API key")
    private static let openAIKey = ProviderField(env: "OPENAI_API_KEY", label: "OpenAI API key")
    private static let deepSeekKey = ProviderField(env: "DEEPSEEK_API_KEY", label: "DeepSeek API key")
    private static let aws: [ProviderField] = [
        ProviderField(env: "AWS_ACCESS_KEY_ID", label: "Access key ID", optional: true,
                      help: "Or sign in with an AWS profile (aws configure)"),
        ProviderField(env: "AWS_SECRET_ACCESS_KEY", label: "Secret access key", optional: true),
        ProviderField(env: "AWS_REGION", label: "Region", secret: false, help: "e.g. us-east-1"),
    ]

    static let all: [ProviderInfo] = [
        // Cloud APIs
        ProviderInfo(id: "anthropic", label: "Anthropic", fields: [anthropicKey], defaultModel: "claude-haiku-5-5",
                     keyURL: "console.anthropic.com"),
        ProviderInfo(id: "openai", label: "OpenAI", fields: [openAIKey], defaultModel: "gpt-6.1-sol",
                     keyURL: "platform.openai.com/api-keys"),
        ProviderInfo(id: "gemini", label: "Google Gemini",
                     fields: [ProviderField(env: "GEMINI_API_KEY", label: "Google Gemini API key")],
                     defaultModel: "gemini-3.1-flash-lite", keyURL: "aistudio.google.com/apikey"),
        ProviderInfo(id: "openrouter", label: "OpenRouter",
                     fields: [ProviderField(env: "OPENROUTER_API_KEY", label: "OpenRouter API key")],
                     defaultModel: "google/gemini-3.1-flash-lite", keyURL: "openrouter.ai/keys"),
        ProviderInfo(id: "deepseek", label: "DeepSeek", fields: [deepSeekKey], defaultModel: "deepseek-chat",
                     keyURL: "platform.deepseek.com"),
        ProviderInfo(id: "vercel", label: "Vercel AI Gateway",
                     fields: [ProviderField(env: "AI_GATEWAY_API_KEY", label: "Vercel AI Gateway key")],
                     defaultModel: "anthropic/claude-haiku-5-5", keyURL: "vercel.com/ai-gateway"),
        // Cloud resources
        ProviderInfo(id: "azure", label: "Azure OpenAI", fields: [
            ProviderField(env: "AZURE_OPENAI_API_KEY", label: "Azure OpenAI API key", optional: true,
                          help: "Or sign in with Azure (az login)"),
            ProviderField(env: "AZURE_OPENAI_ENDPOINT", label: "Endpoint", secret: false,
                          help: "https://<resource>.openai.azure.com"),
        ], defaultModel: "my-deployment", needsKey: false),
        ProviderInfo(id: "foundry", label: "Microsoft Foundry", fields: [
            ProviderField(env: "FOUNDRY_API_KEY", label: "Microsoft Foundry API key"),
            ProviderField(env: "FOUNDRY_ENDPOINT", label: "Resource", secret: false,
                          help: "https://<resource>.services.ai.azure.com, or the resource name"),
        ], defaultModel: "my-deployment"),
        ProviderInfo(id: "bedrock", label: "AWS Bedrock", fields: aws,
                     defaultModel: "us.anthropic.claude-haiku-5-5", needsKey: false),
        // Agent tools
        ProviderInfo(id: "claude-code", label: "Claude Code", fields: [], defaultModel: "", needsKey: false,
                     note: "Uses your Claude Code sign-in. Leave the model empty for its default."),
        ProviderInfo(id: "codex", label: "Codex", fields: [], defaultModel: "", needsKey: false,
                     note: "Uses your Codex (ChatGPT) sign-in. Leave the model empty for its default."),
        ProviderInfo(id: "pi", label: "Pi", fields: [], defaultModel: "", needsKey: false,
                     note: "Uses the provider and model you set up in Pi."),
        // Plus
        ProviderInfo(id: "gemini-computer-use", label: "Gemini Computer Use",
                     fields: [ProviderField(env: "GEMINI_API_KEY", label: "Google Gemini API key")],
                     defaultModel: "gemini-3.5-flash-lite",
                     note: "Gemini's own computer-use model acts on the screen directly.",
                     keyURL: "aistudio.google.com/apikey"),
        ProviderInfo(id: "demo", label: "Demo", fields: [], defaultModel: "demo", local: true, needsKey: false,
                     note: "Scripted, no key. Plans a dry run and never acts."),
    ]

    /// Live's realtime model setting (it uses the chosen provider's credentials;
    /// the endpoint and key fields remain only for older saved settings).
    static let live = ProviderInfo(id: "live", label: "Live", fields: [
        ProviderField(env: "PALANTIRI_LIVE_ENDPOINT", label: "Endpoint", secret: false, optional: true),
        ProviderField(env: "PALANTIRI_LIVE_API_KEY", label: "API key", optional: true),
    ], defaultModel: "gpt-realtime-2.1", needsKey: false)

    static func info(_ id: String) -> ProviderInfo {
        all.first { $0.id.caseInsensitiveCompare(id) == .orderedSame }
            ?? all.first { $0.label.caseInsensitiveCompare(id) == .orderedSame }
            ?? all[1]
    }

    /// Every secret account any provider uses, de-duplicated, in table order.
    static var keyAccounts: [String] {
        var seen = Set<String>(), out: [String] = []
        for p in all + [live] { for f in p.keyFields where seen.insert(f.env).inserted { out.append(f.env) } }
        return out
    }

    /// The company that receives the screen for a provider and model, or nil when it stays on this Mac.
    static func company(provider: ProviderInfo, model: String, endpoint: String?) -> String? {
        switch provider.id {
        case "anthropic": return "Anthropic"
        case "openai": return "OpenAI"
        case "azure": return "Microsoft Azure"
        case "foundry": return "Microsoft"
        case "bedrock": return "Amazon Web Services"
        case "deepseek": return "DeepSeek"
        case "gemini", "gemini-computer-use": return "Google"
        case "vercel":
            if let routed = routedCompany(model) { return "Vercel (\(routed) model)" }
            return "Vercel"
        case "claude-code": return "Anthropic (through Claude Code)"
        case "codex": return "OpenAI (through Codex)"
        case "pi": return "the provider Pi is signed in to"
        case "openrouter":
            if let routed = routedCompany(model) { return "OpenRouter (\(routed) model)" }
            return "OpenRouter"
        default: return nil
        }
    }

    static func routedCompany(_ model: String) -> String? {
        guard let slash = model.firstIndex(of: "/") else { return nil }
        let names: [String: String] = [
            "google": "Google", "openai": "OpenAI", "anthropic": "Anthropic", "meta-llama": "Meta", "meta": "Meta",
            "mistralai": "Mistral", "mistral": "Mistral", "qwen": "Alibaba Cloud", "x-ai": "xAI", "xai": "xAI",
            "deepseek": "DeepSeek", "moonshotai": "Moonshot AI", "z-ai": "Z.ai", "amazon": "Amazon",
            "microsoft": "Microsoft", "cohere": "Cohere",
        ]
        return names[String(model[..<slash]).lowercased()]
    }

    static func isLoopback(_ host: String) -> Bool {
        host == "localhost" || host == "::1" || host.hasPrefix("127.")
    }
}

// MARK: - Text helpers

enum Text40 {
    /// Fits a notice into `limit` characters on whole words.
    static func fit(_ text: String, _ limit: Int = 40) -> String {
        let clean = text.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        if clean.count <= limit { return clean }
        var out = ""
        for word in clean.split(separator: " ") {
            let next = out.isEmpty ? String(word) : out + " " + word
            if next.count >= limit { break }
            out = next
        }
        if out.isEmpty { return String(clean.prefix(limit - 1)) + "…" }
        while let last = out.last, ",;:-".contains(last) { out.removeLast() }
        return out + "…"
    }

    /// Short notice for a brain error.
    static func notice(code: String, message: String) -> String {
        let trimmed = message.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty && trimmed.count <= 40 { return trimmed }
        if code == "audio" && trimmed.hasPrefix("No key for") { return "Speech to text needs a key" }
        switch code {
        case "timeout": return "Took too long, so it stopped"
        case "stuck": return "Stuck on the same step"
        case "max_turns": return "Ran out of steps"
        case "unverified": return "Done, but could not confirm it"
        case "instant": return "That command did not run"
        case "insert": return "Insert did not run"
        case "agent_acting": return "Another agent is acting"
        case "acting_lock": return "Could not create the acting lock"
        case "audio", "audio_busy", "audio_empty": return "Could not hear that"
        case "capture_start": return "Screen capture stopped"
        default: break
        }
        let m = trimmed.lowercased()
        if m.contains("401") || m.contains("403") || m.contains("api key") || m.contains("unauthorized") {
            return "The model refused the key"
        }
        if m.contains("429") || m.contains("quota") || m.contains("rate limit") { return "The model is busy or out of quota" }
        if m.contains("timed out") || m.contains("timeout") { return "The model took too long" }
        if m.contains("connect") || m.contains("network") || m.contains("offline") { return "Could not reach the model" }
        return "That did not work"
    }

    /// "4.2 s", "42 s", "3 min", "2 h".
    static func duration(_ seconds: TimeInterval) -> String {
        if seconds < 10 { return String(format: "%.1f s", max(seconds, 0)) }
        if seconds < 60 { return "\(Int(seconds)) s" }
        if seconds < 3600 { return "\(Int(seconds / 60)) min" }
        return "\(Int(seconds / 3600)) h"
    }

    static func elapsed(_ seconds: TimeInterval) -> String {
        let s = max(Int(seconds), 0)
        return String(format: "%d:%02d", s / 60, s % 60)
    }

    static func age(_ date: Date, now: Date = Date()) -> String {
        let s = now.timeIntervalSince(date)
        if s < 60 { return "now" }
        if s < 3600 { return "\(Int(s / 60)) m" }
        if s < 86400 { return "\(Int(s / 3600)) h" }
        // A weekday only within the last week; older dates say which day.
        if s < 6 * 86400 { return date.formatted(.dateTime.weekday(.abbreviated)) }
        return date.formatted(.dateTime.day().month(.abbreviated))
    }

    /// "A", "A and B", "A, B and C".
    static func list(_ items: [String]) -> String {
        switch items.count {
        case 0: return ""
        case 1: return items[0]
        default: return items.dropLast().joined(separator: ", ") + " and " + items.last!
        }
    }

    /// Plain words for one command line.
    static func words(for line: String) -> String {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        let parts = trimmed.split(separator: " ", maxSplits: 1).map(String.init)
        guard let verb = parts.first?.lowercased() else { return trimmed }
        let rest = parts.count > 1 ? parts[1] : ""
        func quoted() -> String? {
            guard let a = rest.firstIndex(of: "\""), let b = rest.lastIndex(of: "\""), a < b else { return nil }
            return String(rest[rest.index(after: a)..<b])
        }
        switch verb {
        case "type": return "Typed \"\(quoted() ?? rest)\""
        case "click": return "Clicked"
        case "double", "doubleclick": return "Double-clicked"
        case "press", "key", "keys":
            if rest.hasPrefix("#") || rest.hasPrefix("e") && rest.dropFirst().allSatisfy(\.isNumber) { return "Pressed" }
            return "Pressed \(rest.replacingOccurrences(of: " ", with: "+"))"
        case "scroll": return "Scrolled"
        case "drag": return "Dragged"
        case "move": return "Moved"
        case "wait": return "Waited \(rest.split(separator: " ").first ?? "") ms"
        case "say": return "Said \"\(quoted() ?? rest)\""
        case "done": return quoted() ?? "Done"
        case "inspect": return "Looked closer"
        case "focus": return "Focused"
        case "open": return "Opened \(quoted() ?? rest)"
        case "point": return quoted().map { "Pointed at \"\($0)\"" } ?? "Pointed"
        case "clear": return "Cleared the drawings"
        case "draw", "circle", "arrow", "highlight": return "Drew on the screen"
        default: return trimmed
        }
    }
}

/// Mode presentation used by every picker.
extension Mode {
    var symbol: String {
        switch self {
        case .dryRun: return "eye"
        case .action: return "bolt"
        case .background: return "square.stack.3d.up"
        case .guide: return "hand.point.up.left"
        }
    }

    var note: String {
        switch self {
        case .dryRun: return "Shows what it would do. Nothing is clicked."
        case .action: return "Does it right in front of you, then hands your pointer straight back."
        case .background: return "Does it out of sight in the app's own window while you keep working."
        case .guide: return "Explains and points. You do the clicking; it never acts."
        }
    }
}
