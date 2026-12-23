import Foundation

// Wire protocol v1 between the app and the brain (spec 01). Field names and
// string values are the interface and are reproduced exactly.

// MARK: - Constants

/// Product-wide constants shared with the brain.
public enum Palantiri {
    public static let version = "0.1.0"
    public static let clientName = "Palantiri.app/0.1"
    public static let platform = "macos"
    public static let defaultPort = 8765
    public static let sessionPath = "/v1/session"
    public static let defaultBrainURL = URL(string: "ws://127.0.0.1:8765/v1/session")!
    /// Value placed in `kCGEventSourceUserData` of every event Palantiri posts,
    /// so its own input tap can tell agent input from user input.
    /// Same value as PalantiriSystem's `SystemConstants.eventTag`.
    public static let eventTag: Int64 = 0x5041_4C54
    /// Capabilities advertised in `session.create`.
    public static let capabilities = ["ax.query", "ax.elements"]
    /// Audio format for push-to-talk (kind 2) packets.
    public static let audioSampleRate = 24_000
    /// UI hint only.
    public static let instantExamples = ["scroll down", "next tab", "zoom in", "open Safari", "again"]
}

// MARK: - JSONValue

/// A JSON value. Used for envelope `data` and for free-form payload parts.
public enum JSONValue: Codable, Equatable, Sendable {
    case null
    case bool(Bool)
    case number(Double)
    case string(String)
    case array([JSONValue])
    case object([String: JSONValue])

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let b = try? c.decode(Bool.self) { self = .bool(b) }
        else if let d = try? c.decode(Double.self) { self = .number(d) }
        else if let s = try? c.decode(String.self) { self = .string(s) }
        else if let a = try? c.decode([JSONValue].self) { self = .array(a) }
        else if let o = try? c.decode([String: JSONValue].self) { self = .object(o) }
        else { throw DecodingError.dataCorruptedError(in: c, debugDescription: "not JSON") }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .null: try c.encodeNil()
        case .bool(let b): try c.encode(b)
        case .number(let d):
            // Whole numbers go out without a fraction so ids and seqs stay integers.
            if d.isFinite, d == d.rounded(), abs(d) < 9.0e15 { try c.encode(Int64(d)) } else { try c.encode(d) }
        case .string(let s): try c.encode(s)
        case .array(let a): try c.encode(a)
        case .object(let o): try c.encode(o)
        }
    }

    public subscript(key: String) -> JSONValue? {
        if case .object(let o) = self { return o[key] }
        return nil
    }

    public var string: String? { if case .string(let s) = self { return s }; return nil }
    public var double: Double? { if case .number(let d) = self { return d }; return nil }
    public var int: Int? { double.flatMap { $0.isFinite ? Int(exactly: $0.rounded()) : nil } }
    public var bool: Bool? { if case .bool(let b) = self { return b }; return nil }
    public var array: [JSONValue]? { if case .array(let a) = self { return a }; return nil }
    public var object: [String: JSONValue]? { if case .object(let o) = self { return o }; return nil }

    /// Any Encodable as a JSONValue.
    public static func from<T: Encodable>(_ value: T) throws -> JSONValue {
        try JSONDecoder().decode(JSONValue.self, from: try Wire.encoder.encode(value))
    }

    /// Decodes this value into a Decodable type.
    public func decode<T: Decodable>(_ type: T.Type) throws -> T {
        try JSONDecoder().decode(T.self, from: try Wire.encoder.encode(self))
    }
}

// MARK: - Envelope

enum Wire {
    static let encoder: JSONEncoder = {
        let e = JSONEncoder()
        e.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        return e
    }()
}

/// One text frame: `{"type", "id", "session", "ts", "data"}`.
public struct Envelope: Codable, Equatable, Sendable {
    public var type: String
    public var id: String?
    public var session: String?
    public var ts: Double?
    public var data: JSONValue

    public init(type: String, id: String? = Envelope.newID(), session: String? = nil, ts: Double? = nil,
                data: JSONValue = .object([:])) {
        self.type = type; self.id = id; self.session = session; self.ts = ts; self.data = data
    }

    /// `"evt_"` + 20 lowercase hex chars.
    public static func newID() -> String {
        "evt_" + String(UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased().prefix(20))
    }

    /// JSON text with sorted keys and unescaped slashes. Non-finite numbers are refused.
    public func encoded() throws -> String {
        String(decoding: try Wire.encoder.encode(self), as: UTF8.self)
    }

    /// Decodes a text frame. Fails when `type` is missing or `data` is not an object.
    public static func decode(_ text: String) throws -> Envelope {
        let env = try JSONDecoder().decode(Envelope.self, from: Data(text.utf8))
        guard env.data.object != nil else { throw WireError.badEnvelope("data is not an object") }
        return env
    }
}

public enum WireError: Error, Equatable {
    case badEnvelope(String)
    case tooShort
    case unknownKind(UInt8)
}

// MARK: - Binary media

public enum MediaKind: UInt8, Sendable {
    case frame = 1      // JPEG, client -> brain
    case audio = 2      // PCM16 LE 24 kHz mono, client -> brain
    case voice = 3      // PCM16 LE 24 kHz mono, brain -> client (Live)
}

/// The 13-byte big-endian header of a binary packet: kind u8, ts f64, seq u32.
public struct MediaHeader: Equatable, Sendable {
    public static let size = 13
    public var kind: MediaKind
    public var ts: Double
    public var seq: UInt32

    public init(kind: MediaKind, ts: Double, seq: UInt32) {
        self.kind = kind; self.ts = ts; self.seq = seq
    }

    /// Header bytes followed by `payload`.
    public func packet(_ payload: Data) -> Data {
        var out = Data(capacity: MediaHeader.size + payload.count)
        out.append(kind.rawValue)
        var bits = ts.bitPattern.bigEndian
        withUnsafeBytes(of: &bits) { out.append(contentsOf: $0) }
        var s = seq.bigEndian
        withUnsafeBytes(of: &s) { out.append(contentsOf: $0) }
        out.append(payload)
        return out
    }

    /// Splits a packet into header and payload.
    public static func parse(_ data: Data) throws -> (MediaHeader, Data) {
        guard data.count >= size else { throw WireError.tooShort }
        let b = [UInt8](data.prefix(size))
        guard let kind = MediaKind(rawValue: b[0]) else { throw WireError.unknownKind(b[0]) }
        var tsBits: UInt64 = 0
        for i in 1...8 { tsBits = (tsBits << 8) | UInt64(b[i]) }
        var seq: UInt32 = 0
        for i in 9...12 { seq = (seq << 8) | UInt32(b[i]) }
        return (MediaHeader(kind: kind, ts: Double(bitPattern: tsBits), seq: seq),
                Data(data.dropFirst(size)))
    }
}

// MARK: - Shared payload pieces

public struct WirePoint: Codable, Equatable, Sendable {
    public var x: Double
    public var y: Double
    public init(x: Double, y: Double) { self.x = x; self.y = y }
    /// Rounded to whole points, as sent in `client.state` and `input.audio.end`.
    public var rounded: WirePoint { WirePoint(x: x.rounded(), y: y.rounded()) }
}

/// Status labels the brain sends in `computer.label.updated`.
public enum BrainLabel: String, Sendable, CaseIterable {
    case listening = "Listening"
    case thinking = "Thinking"
    case working = "Working"
    case paused = "Paused"
    case waiting = "Waiting for you"
    case idle = "Idle"

    /// Unknown labels are treated as Working.
    public init(wire: String) { self = BrainLabel(rawValue: wire) ?? .working }
}

// MARK: - Brain -> client payloads

public struct SessionCreated: Decodable, Equatable, Sendable {
    public var session: String
    public var brain: String?
    public var provider: String?
    public var decider: String?
    public var voiceLocal: Bool?
    public var ownerProof: String?
    /// True when the brain speaks replies itself (kind-3 `voice_out` audio).
    public var voiceOut: Bool?
    /// Voices the brain can speak with (`[{id, label}]`; bare strings are accepted too).
    public var voices: [VoiceOption]?
    /// The brain's current voice id and whether it speaks replies.
    public var voice: String?
    public var speak: Bool?
    enum CodingKeys: String, CodingKey {
        case session, brain, provider, decider, voices, voice, speak
        case voiceLocal = "voice_local"
        case ownerProof = "owner_proof"
        case voiceOut = "voice_out"
    }
}

/// One of the brain's voices: `{"id": "af_heart", "label": "Heart (US)"}` or `"af_heart"`.
public struct VoiceOption: Decodable, Equatable, Hashable, Sendable {
    public var id: String
    public var label: String
    public init(id: String, label: String = "") { self.id = id; self.label = label }
    enum CodingKeys: String, CodingKey { case id, label }
    public init(from decoder: Decoder) throws {
        if let s = try? decoder.singleValueContainer().decode(String.self) { id = s; label = ""; return }
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
    }
}

/// Reads an id that may be a string or an integer on the wire.
private func flexibleID<K: CodingKey>(_ c: KeyedDecodingContainer<K>, _ key: K) throws -> String {
    if let s = try? c.decode(String.self, forKey: key) { return s }
    if let i = try? c.decode(Int64.self, forKey: key) { return String(i) }
    throw DecodingError.dataCorruptedError(forKey: key, in: c, debugDescription: "id")
}

/// `voice.started`: an utterance begins; its kind-3 audio follows.
public struct VoiceStarted: Decodable, Equatable, Sendable {
    public var id: String
    public var text: String
    public init(id: String, text: String) { self.id = id; self.text = text }
    enum CodingKeys: String, CodingKey { case id, text }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try flexibleID(c, .id)
        text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
    }
}

/// `voice.finished`: the last chunk of an utterance was sent (or it was cut short).
public struct VoiceFinished: Decodable, Equatable, Sendable {
    public var id: String
    public var interrupted: Bool
    public init(id: String, interrupted: Bool) { self.id = id; self.interrupted = interrupted }
    enum CodingKeys: String, CodingKey { case id, interrupted }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try flexibleID(c, .id)
        interrupted = (try? c.decodeIfPresent(Bool.self, forKey: .interrupted)) ?? false
    }
}

public struct LabelUpdate: Decodable, Equatable, Sendable {
    public var label: String
    public var detail: String?
    public var kind: BrainLabel { BrainLabel(wire: label) }
}

public struct CommandBatch: Decodable, Equatable, Sendable {
    public var cmds: [WireCommand]
    public var turn: String?
    public var frameSeq: Int?
    enum CodingKeys: String, CodingKey {
        case cmds, turn
        case frameSeq = "frame_seq"
    }
}

/// `computer.safety.started` / `computer.safety.finished`.
public struct SafetyEvent: Decodable, Equatable, Sendable {
    public var cmdId: String
    public var risk: Double?
    public var outcome: String?
    public var reason: String?
    public var target: WireCommand.Target?
    public var frameSeq: Int?
    public var withdrawn: Bool?
    enum CodingKeys: String, CodingKey {
        case risk, outcome, reason, target, withdrawn
        case cmdId = "cmd_id"
        case frameSeq = "frame_seq"
    }
}

public struct ConfirmRequest: Decodable, Equatable, Sendable {
    public var confirmId: String
    public var cmdId: String?
    public var summary: String
    public var countdownS: Double
    enum CodingKeys: String, CodingKey {
        case summary
        case confirmId = "confirm_id"
        case cmdId = "cmd_id"
        case countdownS = "countdown_s"
    }
}

public struct InkDraw: Decodable, Equatable, Sendable {
    public struct Params: Decodable, Equatable, Sendable {
        public var x: Double?
        public var y: Double?
        public var w: Double?
        public var h: Double?
        public var r: Double?
        public var text: String?
    }
    public var shape: String
    public var params: Params
    public var color: String?
    public var ttlMs: Int?
    enum CodingKeys: String, CodingKey {
        case shape, params, color
        case ttlMs = "ttl_ms"
    }
}

/// `task.updated`. `task_id` may be an integer or a string on the wire; `notes`
/// may be an array or a single string.
public struct TaskUpdate: Decodable, Equatable, Sendable {
    public var taskId: String
    public var state: String
    public var title: String
    public var notes: [String]
    public var origin: String?

    public init(taskId: String, state: String, title: String = "", notes: [String] = [], origin: String? = nil) {
        self.taskId = taskId; self.state = state; self.title = title; self.notes = notes; self.origin = origin
    }

    enum CodingKeys: String, CodingKey {
        case state, title, notes, origin
        case taskId = "task_id"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let s = try? c.decode(String.self, forKey: .taskId) { taskId = s }
        else if let i = try? c.decode(Int64.self, forKey: .taskId) { taskId = String(i) }
        else { throw DecodingError.dataCorruptedError(forKey: .taskId, in: c, debugDescription: "task_id") }
        state = try c.decode(String.self, forKey: .state)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        if let a = try? c.decodeIfPresent([String].self, forKey: .notes) { notes = a }
        else if let s = try? c.decodeIfPresent(String.self, forKey: .notes) { notes = [s] }
        else { notes = [] }
        origin = try? c.decodeIfPresent(String.self, forKey: .origin)
    }
}

/// `clock.report`: per-command timings in milliseconds.
public struct ClockReport: Decodable, Equatable, Sendable {
    public var cmdId: String
    public var obs: Double?
    public var net: Double?
    public var inf: Double?
    public var line: Double?
    public var disp: Double?
    public var app: Double?
    public var fb: Double?
    enum CodingKeys: String, CodingKey {
        case obs, net, inf, line, disp, app, fb
        case cmdId = "cmd_id"
    }
}

public struct BrainError: Decodable, Equatable, Sendable {
    public var code: String
    public var message: String
}

public struct AXQuery: Decodable, Equatable, Sendable {
    public var queryId: String
    public var app: String?
    /// Texts just typed: answer with whether the focused field holds them, not with a table.
    public var typed: [String]?
    enum CodingKeys: String, CodingKey {
        case app, typed
        case queryId = "query_id"
    }
}

/// What the focused text field holds after typing, read back from the app itself.
public struct TypedCheck: Encodable, Equatable, Sendable {
    public var holds: [Bool]
    public var text: String          // the end of what the field holds
    public init(holds: [Bool], text: String) { self.holds = holds; self.text = text }

    /// Compares letters and digits only: apps restyle quotes, dashes, spaces and capitals as one types.
    public init(typed: [String], value: String) {
        func plain(_ s: String) -> String {
            let folded = s.lowercased()
            let words = String(folded.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) })
            return words.isEmpty ? folded.filter { !$0.isWhitespace } : words
        }
        let all = plain(value)
        holds = typed.map { t in
            let p = plain(t)
            return p.isEmpty || all.contains(p) || value.lowercased().contains(p)
        }
        text = String(value.suffix(300))
    }
}

public struct LiveState: Decodable, Equatable, Sendable {
    public var on: Bool
    public var provider: String?
    public var speak: Bool?
    public var fps: Double?
    public var error: String?
}

public struct LiveTranscript: Decodable, Equatable, Sendable {
    public var role: String
    public var text: String
    public var final: Bool?
}

public struct LiveActivity: Decodable, Equatable, Sendable {
    public var who: String
    public var active: Bool
    public var interrupted: Bool?
}

/// Every brain -> client event, decoded.
public enum BrainEvent: Equatable, Sendable {
    case sessionCreated(SessionCreated)
    case label(LabelUpdate)
    case commands(CommandBatch)
    case safetyStarted(SafetyEvent)
    case safetyFinished(SafetyEvent)
    case confirmRequest(ConfirmRequest)
    case ink(InkDraw)
    case say(String)
    case taskUpdated(TaskUpdate)
    case clock(ClockReport)
    case error(BrainError)
    case axQuery(AXQuery)
    case liveState(LiveState)
    case liveTranscript(LiveTranscript)
    case liveActivity(LiveActivity)
    case voiceStarted(VoiceStarted)
    case voiceFinished(VoiceFinished)
    /// An event type this client does not know, or a known one whose payload did not decode.
    case unknown(type: String, data: JSONValue)

    /// Decodes an envelope. Never throws: unreadable payloads become `.unknown`.
    public init(_ env: Envelope) {
        let d = env.data
        func p<T: Decodable>(_ t: T.Type) -> T? { try? d.decode(t) }
        let event: BrainEvent?
        switch env.type {
        case "session.created": event = p(SessionCreated.self).map(BrainEvent.sessionCreated)
        case "computer.label.updated": event = p(LabelUpdate.self).map(BrainEvent.label)
        case "computer.commands": event = p(CommandBatch.self).map(BrainEvent.commands)
        case "computer.safety.started": event = p(SafetyEvent.self).map(BrainEvent.safetyStarted)
        case "computer.safety.finished": event = p(SafetyEvent.self).map(BrainEvent.safetyFinished)
        case "confirm.request": event = p(ConfirmRequest.self).map(BrainEvent.confirmRequest)
        case "ink.draw": event = p(InkDraw.self).map(BrainEvent.ink)
        case "say": event = d["text"]?.string.map(BrainEvent.say)
        case "task.updated": event = p(TaskUpdate.self).map(BrainEvent.taskUpdated)
        case "clock.report": event = p(ClockReport.self).map(BrainEvent.clock)
        case "error": event = p(BrainError.self).map(BrainEvent.error)
        case "ax.query": event = p(AXQuery.self).map(BrainEvent.axQuery)
        case "live.state": event = p(LiveState.self).map(BrainEvent.liveState)
        case "live.transcript": event = p(LiveTranscript.self).map(BrainEvent.liveTranscript)
        case "live.activity": event = p(LiveActivity.self).map(BrainEvent.liveActivity)
        case "voice.started": event = p(VoiceStarted.self).map(BrainEvent.voiceStarted)
        case "voice.finished": event = p(VoiceFinished.self).map(BrainEvent.voiceFinished)
        default: event = nil
        }
        self = event ?? .unknown(type: env.type, data: d)
    }
}

// MARK: - Client -> brain payloads

/// `session.create` payload.
public struct SessionCreate: Encodable, Equatable, Sendable {
    public var client: String = Palantiri.clientName
    public var displays: [DisplayInfo]
    public var modes: [Mode]
    public var mode: Mode
    public var inputBackend: String
    public var targetApp: String?
    public var capture: CaptureScope
    /// Omitted when true; `false` only when the user turned confirmations off.
    public var confirmations: Bool?
    public var capabilities: [String]
    public var platform: String = Palantiri.platform
    public var ownerNonce: String?
    public var ownerProof: String?
    /// Speak replies (voice out); omitted when nil.
    public var speak: Bool?
    /// Voice name for spoken replies (e.g. `af_heart`); omitted when nil.
    public var voice: String?
    /// Speaking speed 0.5...2; omitted when nil.
    public var speed: Double?

    /// Builds the payload with the spec's derived fields (modes, input backend, confirmations).
    public init(mode: Mode, displays: [DisplayInfo], targetApp: String?, capture: CaptureScope,
                confirmations: Bool, capabilities: [String] = Palantiri.capabilities,
                ownerNonce: String? = nil, ownerProof: String? = nil, speak: Bool? = nil, voice: String? = nil, speed: Double? = nil) {
        self.displays = displays
        self.mode = mode
        self.modes = mode == .dryRun ? [.dryRun] : [.dryRun, mode]
        switch mode {
        case .dryRun, .guide: inputBackend = "none"
        case .action: inputBackend = "hid"
        case .background: inputBackend = "ax+pid"
        }
        self.targetApp = targetApp
        self.capture = capture
        self.confirmations = confirmations ? nil : false
        self.capabilities = capabilities
        self.ownerNonce = ownerNonce
        self.ownerProof = ownerProof
        self.speak = speak
        self.voice = voice
        self.speed = speed.map { (min(max($0, 0.5), 2) * 100).rounded() / 100 }
    }

    enum CodingKeys: String, CodingKey {
        case client, displays, modes, mode, capture, confirmations, capabilities, platform, speak, voice, speed
        case inputBackend = "input_backend"
        case targetApp = "target_app"
        case ownerNonce = "owner_nonce"
        case ownerProof = "owner_proof"
    }
}

/// `client.state` payload.
public struct ClientState: Encodable, Equatable, Sendable {
    public var held: [String]
    public var pointer: WirePoint
    public var frontmostApp: String?
    /// Global-point rect [x, y, w, h] of the front app's top window: which screen the user works on.
    public var frontWindow: [Double]?
    public var axFocus: AXFocusReport?
    public var framesHeld: String?
    public var framesHeldSince: Double?

    public init(held: [String], pointer: WirePoint, frontmostApp: String? = nil, axFocus: AXFocusReport? = nil,
                framesHeld: String? = nil, framesHeldSince: Double? = nil) {
        self.held = held; self.pointer = pointer.rounded; self.frontmostApp = frontmostApp; self.axFocus = axFocus
        self.framesHeld = framesHeld; self.framesHeldSince = framesHeldSince
    }

    /// Equality used for de-duplication: the pointer coarsened to a 50-point grid.
    public func sameReport(as other: ClientState) -> Bool {
        var a = self, b = other
        a.pointer = WirePoint(x: (a.pointer.x / 50).rounded(.down), y: (a.pointer.y / 50).rounded(.down))
        b.pointer = WirePoint(x: (b.pointer.x / 50).rounded(.down), y: (b.pointer.y / 50).rounded(.down))
        return a == b
    }

    enum CodingKeys: String, CodingKey {
        case held, pointer
        case frontmostApp = "frontmost_app"
        case frontWindow = "front_window"
        case axFocus = "ax_focus"
        case framesHeld = "frames_held"
        case framesHeldSince = "frames_held_since"
    }
}

/// `media.frame.meta`, sent right after each JPEG packet.
public struct FrameMeta: Encodable, Equatable, Sendable {
    public var seq: UInt32
    public var width: Int
    public var height: Int
    public var display: UInt32
    public var scale: Double
    public var changedRect: [Int]?
    public var region: [Double]?
    public var windows: Int?
    public var captured: Double

    /// Meta for a frame; `captured` is clamped to at most `ts` (the packet time).
    public init(frame: CapturedFrame, ts: Double, cropped: Bool) {
        seq = frame.seq; width = frame.width; height = frame.height; display = frame.display
        scale = frame.scale; changedRect = frame.changedRect
        region = cropped ? frame.region.array : nil
        windows = frame.windows
        captured = min(frame.captured, ts)
    }

    enum CodingKeys: String, CodingKey {
        case seq, width, height, display, scale, region, windows, captured
        case changedRect = "changed_rect"
    }
}

public enum NackScope: String, Codable, Sendable {
    case userInput = "user-input"
    case escape
    case permission
}

/// One outgoing event: a type and its payload.
public struct ClientEvent: Equatable, Sendable {
    public var type: String
    public var data: JSONValue

    public init(type: String, data: JSONValue) { self.type = type; self.data = data }

    /// Wraps the event in an envelope.
    public func envelope(session: String?, ts: Double) -> Envelope {
        Envelope(type: type, session: session, ts: ts, data: data)
    }

    private static func make<T: Encodable>(_ type: String, _ payload: T) -> ClientEvent {
        ClientEvent(type: type, data: (try? JSONValue.from(payload)) ?? .object([:]))
    }

    private static func obj(_ type: String, _ fields: [String: JSONValue]) -> ClientEvent {
        ClientEvent(type: type, data: .object(fields))
    }

    public static func sessionCreate(_ p: SessionCreate) -> ClientEvent { make("session.create", p) }

    public static func textAppend(_ text: String, replay: Bool = false, pointer: WirePoint? = nil) -> ClientEvent {
        var f: [String: JSONValue] = ["text": .string(text)]
        if replay { f["replay"] = .bool(true) }
        if let pointer { f["pointer"] = .object(["x": .number(pointer.x), "y": .number(pointer.y)]) }
        return obj("input.text.append", f)
    }

    public static func audioEnd(pointer: WirePoint?) -> ClientEvent {
        guard let p = pointer?.rounded else { return obj("input.audio.end", [:]) }
        return obj("input.audio.end", ["pointer": .object(["x": .number(p.x), "y": .number(p.y)])])
    }

    public static func commandResults(_ results: [CommandResult]) -> ClientEvent {
        struct P: Encodable { var results: [CommandResult] }
        return make("computer.command.results", P(results: results))
    }

    public static func inputNack(scope: NackScope, cmdIds: [String], released: [String]) -> ClientEvent {
        obj("computer.input.nack", ["scope": .string(scope.rawValue),
                                    "cmd_ids": .array(cmdIds.map(JSONValue.string)),
                                    "released": .array(released.map(JSONValue.string))])
    }

    /// `task.activate`, `task.dismiss` or `task.finish`. Numeric ids go out as integers.
    public static func task(_ action: TaskAction, id: String) -> ClientEvent {
        let v: JSONValue = Int64(id).map { .number(Double($0)) } ?? .string(id)
        return obj(action.rawValue, ["task_id": v])
    }

    public enum TaskAction: String, Sendable {
        case activate = "task.activate"
        case dismiss = "task.dismiss"
        case finish = "task.finish"
    }

    public static func confirmReply(id: String, approved: Bool) -> ClientEvent {
        obj("confirm.reply", ["confirm_id": .string(id), "approved": .bool(approved)])
    }

    public static func clientState(_ s: ClientState) -> ClientEvent { make("client.state", s) }

    public static func frameMeta(_ m: FrameMeta) -> ClientEvent { make("media.frame.meta", m) }

    public static func axResult(queryId: String, app: String?, elements: [AXElementRow],
                                windows: [[Int]]? = nil, frame: [Int]?, typed: TypedCheck? = nil) -> ClientEvent {
        struct P: Encodable {
            var query_id: String
            var app: String?
            var elements: [AXElementRow]
            var windows: [[Int]]?
            var frame: [Int]?
            var typed: TypedCheck?
        }
        return make("ax.result", P(query_id: queryId, app: app, elements: elements, windows: windows, frame: frame,
                                   typed: typed))
    }

    public static func axElements(_ table: ElementTablePayload) -> ClientEvent { make("ax.elements", table) }

    /// `input.typing`: the user pressed a key (Live ignores sharp sounds around it:
    /// a keystroke is never a finger snap).
    public static func inputTyping() -> ClientEvent { obj("input.typing", [:]) }

    /// `live.say`: text typed into Live (it joins the live conversation).
    public static func liveSay(_ text: String) -> ClientEvent {
        obj("live.say", ["text": .string(TextLimits.truncate(text, scalars: 4000))])
    }

    /// `memory.set`, truncated to 2000 Unicode scalars ("" clears).
    public static func memorySet(_ text: String) -> ClientEvent {
        obj("memory.set", ["text": .string(TextLimits.truncate(text, scalars: 2000))])
    }

    public static func answerInsert(_ text: String) -> ClientEvent {
        obj("answer.insert", ["text": .string(text)])
    }

    public static func drawEvent(kind: String, ids: [String] = [], byUser: Bool = true) -> ClientEvent {
        var f: [String: JSONValue] = ["kind": .string(kind), "by": .string(byUser ? "user" : "client")]
        if !ids.isEmpty { f["ids"] = .array(ids.prefix(32).map(JSONValue.string)) }
        return obj("draw.event", f)
    }

    /// `voice.set`: change spoken replies without reconnecting. Nil fields are omitted;
    /// speed is clamped to 0.5...2.
    public static func voiceSet(speak: Bool? = nil, voice: String? = nil, speed: Double? = nil) -> ClientEvent {
        var f: [String: JSONValue] = [:]
        if let speak { f["speak"] = .bool(speak) }
        if let voice, !voice.isEmpty { f["voice"] = .string(voice) }
        if let speed, speed.isFinite { f["speed"] = .number((min(max(speed, 0.5), 2) * 100).rounded() / 100) }
        return obj("voice.set", f)
    }

    /// `voice.stop`: stop speaking now.
    public static func voiceStop() -> ClientEvent { obj("voice.stop", [:]) }

    public static func liveStart(provider: String? = nil, speak: Bool, model: String? = nil) -> ClientEvent {
        var f: [String: JSONValue] = ["speak": .bool(speak)]
        if let provider { f["provider"] = .string(provider) }
        if let model { f["model"] = .string(model) }        // typed on the Text page: its model answers
        return obj("live.start", f)
    }

    public static func liveStop() -> ClientEvent { obj("live.stop", [:]) }
}

// MARK: - Small pure helpers

public enum TextLimits {
    /// The first `scalars` Unicode scalars of `text`.
    public static func truncate(_ text: String, scalars: Int) -> String {
        guard text.unicodeScalars.count > scalars else { return text }
        var v = String.UnicodeScalarView()
        v.append(contentsOf: text.unicodeScalars.prefix(scalars))
        return String(v)
    }
}

/// Answer text made safe to insert into a field (spec 06, 11.9): one line,
/// no control or format characters, at most 2000 scalars; nil when empty.
public enum AnswerText {
    public static func forInsert(_ text: String) -> String? {
        let words = text.components(separatedBy: .whitespacesAndNewlines).compactMap { word -> String? in
            var v = String.UnicodeScalarView()
            for s in word.unicodeScalars {
                switch s.properties.generalCategory {
                case .control, .format: continue
                default: v.append(s)
                }
            }
            return v.isEmpty ? nil : String(v)
        }
        let joined = TextLimits.truncate(words.joined(separator: " "), scalars: 2000)
        return joined.isEmpty ? nil : joined
    }
}

/// How long a confirmation pill waits: the smaller of the brain's countdown and
/// the user's limit. A nonsense limit means 10 s; a nonsense request means the limit.
public enum ConfirmTiming {
    public static func wait(requested: Double, limit: Double) -> Double {
        let cap = (limit.isFinite && limit > 0) ? limit : 10
        guard requested.isFinite, requested > 0 else { return cap }
        return min(requested, cap)
    }
}

/// Bounded set of cmd_ids already run this session (FIFO eviction).
public struct SeenCommands: Sendable {
    public let capacity: Int
    private var order: [String] = []
    private var set: Set<String> = []
    public private(set) var repeats = 0

    public init(capacity: Int = 512) { self.capacity = capacity }

    /// True the first time an id is seen.
    public mutating func take(_ id: String) -> Bool {
        if set.contains(id) { repeats += 1; return false }
        set.insert(id); order.append(id)
        if order.count > capacity { set.remove(order.removeFirst()) }
        return true
    }

    public mutating func clear() { order.removeAll(); set.removeAll(); repeats = 0 }
}

/// Recent frames for the stale-target check (spec 06, 7.6).
public struct FrameHistory: Sendable {
    struct Entry: Sendable { var seq: Int; var ts: Double; var changedRect: [Int]? }
    public let capacity: Int
    public let staleMs: Double
    private var entries: [Entry] = []

    public init(capacity: Int = 64, staleMs: Double = 1500) { self.capacity = capacity; self.staleMs = staleMs }

    public mutating func record(seq: Int, ts: Double, changedRect: [Int]?) {
        entries.append(Entry(seq: seq, ts: ts, changedRect: changedRect))
        if entries.count > capacity { entries.removeFirst(entries.count - capacity) }
    }

    /// Whether the screen may have changed under `point` since frame `seq` was taken.
    public func isStale(seq: Int?, now: Double, point: (x: Int, y: Int)? = nil, radius: Int = 48) -> Bool {
        guard let seq, let i = entries.firstIndex(where: { $0.seq == seq }) else { return false }
        if (now - entries[i].ts) * 1000 < staleMs { return false }
        let later = entries[(i + 1)...]
        if later.isEmpty { return false }
        guard let point else { return true }
        for e in later {
            guard let r = e.changedRect else { return true }
            if r.isEmpty { continue }
            if r.count != 4 { return true }
            let bx0 = point.x - radius, by0 = point.y - radius, bx1 = point.x + radius, by1 = point.y + radius
            if r[0] < bx1 && r[0] + r[2] > bx0 && r[1] < by1 && r[1] + r[3] > by0 { return true }
        }
        return false
    }

    public mutating func clear() { entries.removeAll() }
}

/// The last few element tables sent, by id ("e1", "e2", ...).
public struct ElementTableStore: Sendable {
    public let capacity: Int
    private var tables: [ElementTablePayload] = []
    private var counter = 0

    public init(capacity: Int = 8) { self.capacity = capacity }

    public var latest: ElementTablePayload? { tables.last }

    /// Stores a table under a fresh id and returns it with that id.
    public mutating func store(_ table: ElementTablePayload) -> ElementTablePayload {
        counter += 1
        var t = table
        t.table = "e\(counter)"
        t.unchanged = nil
        tables.append(t)
        if tables.count > capacity { tables.removeFirst(tables.count - capacity) }
        return t
    }

    public func table(_ id: String) -> ElementTablePayload? { tables.last { $0.table == id } }

    /// True when `table` lists the same elements for the same frame size as the latest.
    public func isUnchanged(_ table: ElementTablePayload) -> Bool {
        guard let last = tables.last else { return false }
        return last.frame == table.frame && (last.elements ?? []) == (table.elements ?? [])
    }

    public mutating func clear() { tables.removeAll() }
}

/// Reconnect delays after a lost link: 0.5, 1, 2, 4, 8 s (5 tries).
public struct ReconnectPolicy: Sendable {
    public static let delays: [Double] = [0.5, 1, 2, 4, 8]
    public private(set) var attempt = 0
    public init() {}

    /// The next delay, or nil when every try is used up (the counter then resets).
    public mutating func nextDelay() -> Double? {
        guard attempt < Self.delays.count else { attempt = 0; return nil }
        defer { attempt += 1 }
        return Self.delays[attempt]
    }

    public mutating func reset() { attempt = 0 }
    public var tries: Int { Self.delays.count }
}
