import Foundation

// Shared value types used across PalantiriCore, PalantiriClient and the app.
// Wire names follow the brain protocol (spec 01) exactly.

public enum Mode: String, CaseIterable, Codable, Sendable {

    case dryRun = "dry-run"
    /// Does it right in front of you: the app comes forward, real clicks and keys,
    /// and your pointer goes straight back.
    case action
    /// Does it out of sight: works in the app's own window, even behind yours,
    /// never taking your screen, pointer or keyboard.
    case background
    case guide

    /// Whether this mode may post input to apps at all.
    public var postsInput: Bool { self == .action || self == .background }

    public var title: String {
        switch self {
        case .dryRun: return "Dry run"
        case .action: return "Action"
        case .background: return "Background"
        case .guide: return "Guide"
        }
    }

    public var blurb: String {
        switch self {
        case .dryRun: return "Plans every step and shows it. Clicks nothing."
        case .action: return "Does it right in front of you."
        case .background: return "Does it out of sight while you keep working."
        case .guide: return "Explains and points. You do the clicking."
        }
    }
}

public enum CaptureScope: String, Codable, Sendable {
    case screen
    case app
}

/// One display as sent in `session.create`.
public struct DisplayInfo: Codable, Equatable, Sendable {
    public var id: UInt32
    public var widthPt: Double
    public var heightPt: Double
    public var scale: Double
    public var origin: [Double]   // [x, y] global points, Y down, main display at 0,0

    public init(id: UInt32, widthPt: Double, heightPt: Double, scale: Double, origin: [Double]) {
        self.id = id
        self.widthPt = widthPt
        self.heightPt = heightPt
        self.scale = scale
        self.origin = origin
    }

    enum CodingKeys: String, CodingKey {
        case id, scale, origin
        case widthPt = "width_pt"
        case heightPt = "height_pt"
    }
}

/// A captured screen frame, ready to send.
public struct CapturedFrame: Sendable {
    public var jpeg: Data
    public var width: Int            // frame pixels (what the model sees)
    public var height: Int
    public var seq: UInt32
    public var captured: Double      // client session clock, seconds
    public var display: UInt32
    public var scale: Double         // frame pixels per point
    public var region: CGRectCodable // global points the frame covers
    public var changedRect: [Int]?   // [x, y, w, h] in frame px; [] = nothing meaningful changed
    public var windows: Int?

    public init(jpeg: Data, width: Int, height: Int, seq: UInt32, captured: Double, display: UInt32,
                scale: Double, region: CGRectCodable, changedRect: [Int]? = nil, windows: Int? = nil) {
        self.jpeg = jpeg
        self.width = width
        self.height = height
        self.seq = seq
        self.captured = captured
        self.display = display
        self.scale = scale
        self.region = region
        self.changedRect = changedRect
        self.windows = windows
    }

    /// Frame pixel -> global point (centre of the pixel), clamped to the frame.
    public func globalPoint(x: Int, y: Int) -> (x: Double, y: Double) {
        let cx = Double(min(max(x, 0), max(width - 1, 0))) + 0.5
        let cy = Double(min(max(y, 0), max(height - 1, 0))) + 0.5
        return (region.x + cx * region.width / Double(max(width, 1)),
                region.y + cy * region.height / Double(max(height, 1)))
    }

    /// Global point -> frame pixel, or nil when outside the frame.
    public func framePixel(x: Double, y: Double) -> (x: Int, y: Int)? {
        let lx = x - region.x, ly = y - region.y
        guard lx >= 0, ly >= 0, lx < region.width, ly < region.height else { return nil }
        return (Int(lx * Double(width) / region.width), Int(ly * Double(height) / region.height))
    }
}

/// A rect that is Sendable and Codable without CoreGraphics.
public struct CGRectCodable: Codable, Equatable, Sendable {
    public var x: Double
    public var y: Double
    public var width: Double
    public var height: Double
    public init(x: Double, y: Double, width: Double, height: Double) {
        self.x = x; self.y = y; self.width = width; self.height = height
    }
    public var array: [Double] { [x, y, width, height] }
}

/// `computer.commands` item.
public struct WireCommand: Codable, Equatable, Sendable {
    public struct Target: Codable, Equatable, Sendable {
        public var x: Int
        public var y: Int
        public var display: UInt32?
    }
    public struct ElementRef: Codable, Equatable, Sendable {
        public var table: String
        public var n: Int
    }
    public struct ImagePayload: Codable, Equatable, Sendable {
        public var png: String
        public var width: Int?
        public var height: Int?
    }

    public var cmdId: String
    public var line: String
    public var seq: Int?
    public var frameSeq: Int?
    public var mode: Mode?
    public var target: Target?
    public var element: ElementRef?
    public var axOnly: Bool?
    public var image: ImagePayload?

    public init(cmdId: String, line: String, seq: Int? = nil, frameSeq: Int? = nil, mode: Mode? = nil,
                target: Target? = nil, element: ElementRef? = nil, axOnly: Bool? = nil, image: ImagePayload? = nil) {
        self.cmdId = cmdId; self.line = line; self.seq = seq; self.frameSeq = frameSeq; self.mode = mode
        self.target = target; self.element = element; self.axOnly = axOnly; self.image = image
    }

    enum CodingKeys: String, CodingKey {
        case line, seq, mode, target, element, image
        case cmdId = "cmd_id"
        case frameSeq = "frame_seq"
        case axOnly = "ax_only"
    }
}

/// `computer.command.results` item.
public struct CommandResult: Codable, Equatable, Sendable {
    public var cmdId: String
    public var ok: Bool
    public var at: Double            // client session clock when posted
    public var error: String?
    public var observed: Observed?

    public struct Observed: Codable, Equatable, Sendable {
        public var via: String?      // ax-press, ax-focus, ax-insert, ax-value, ax-confirm, pid-events, hid-events, dry-run, noop, overlay
        public var planned: [String]?
        public var openedApp: String?
        public init(via: String? = nil, planned: [String]? = nil, openedApp: String? = nil) {
            self.via = via; self.planned = planned; self.openedApp = openedApp
        }
        enum CodingKeys: String, CodingKey {
            case via, planned
            case openedApp = "opened_app"
        }
    }

    public init(cmdId: String, ok: Bool, at: Double, error: String? = nil, observed: Observed? = nil) {
        self.cmdId = cmdId; self.ok = ok; self.at = at; self.error = error; self.observed = observed
    }

    public static func refused(_ cmdId: String, at: Double, _ error: String) -> CommandResult {
        CommandResult(cmdId: cmdId, ok: false, at: at, error: error)
    }

    enum CodingKeys: String, CodingKey {
        case ok, at, error, observed
        case cmdId = "cmd_id"
    }
}

/// One accessibility element row (frame pixels). Secure fields are never listed.
public struct AXElementRow: Codable, Equatable, Sendable {
    public var n: Int?
    public var role: String
    public var x: Int
    public var y: Int
    public var w: Int
    public var h: Int
    public var title: String?
    public var label: String?
    public var placeholder: String?
    public var id: String?
    public var value: String?
    public var help: String?
    public var enabled: Bool?
    public var ancestor: String?
    public var dialog: String?
    public var layer: String?        // menu | popover | sheet | dialog

    public init(n: Int? = nil, role: String, x: Int, y: Int, w: Int, h: Int) {
        self.n = n; self.role = role; self.x = x; self.y = y; self.w = w; self.h = h
    }

    public var name: String {
        for s in [title, label, placeholder, help, id] { if let s, !s.isEmpty { return s } }
        return ""
    }
}

/// `ax.elements` payload.
public struct ElementTablePayload: Codable, Equatable, Sendable {
    public var table: String
    public var frameSeq: Int
    public var frame: [Int]          // [w, h]
    public var elements: [AXElementRow]?
    public var truncated: Bool?
    public var unchanged: Bool?

    public init(table: String, frameSeq: Int, frame: [Int], elements: [AXElementRow]? = nil,
                truncated: Bool? = nil, unchanged: Bool? = nil) {
        self.table = table; self.frameSeq = frameSeq; self.frame = frame; self.elements = elements
        self.truncated = truncated; self.unchanged = unchanged
    }

    enum CodingKeys: String, CodingKey {
        case table, frame, elements, truncated, unchanged
        case frameSeq = "frame_seq"
    }
}

/// `client.state.ax_focus`. Never carries a value.
public struct AXFocusReport: Codable, Equatable, Sendable {
    public var role: String
    public var title: String
    public var context: String?
    public var afterCmd: String?
    public init(role: String, title: String, context: String? = nil, afterCmd: String? = nil) {
        self.role = role; self.title = title; self.context = context; self.afterCmd = afterCmd
    }
    enum CodingKeys: String, CodingKey {
        case role, title, context
        case afterCmd = "after_cmd"
    }
}

/// A monotonic session clock shared by capture, executor and session.
public final class SessionClock: @unchecked Sendable {
    private let start = ProcessInfo.processInfo.systemUptime
    public init() {}
    public func now() -> Double { ProcessInfo.processInfo.systemUptime - start }
}
