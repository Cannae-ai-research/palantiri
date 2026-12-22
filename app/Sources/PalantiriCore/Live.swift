import Foundation

/// The realtime model's voices (OpenAI `gpt-realtime`), shown before the brain
/// lists its own in `session.created.voices`.
public enum RealtimeVoices {
    public static let defaultVoice = "marin"
    public static let known = ["marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse"]

    /// "marin" -> "Marin"; Kokoro-shaped ids ("af_heart") keep their accent label.
    public static func label(_ id: String) -> String {
        if id.contains("_") { return NaturalVoices.label(id) }
        return id.prefix(1).uppercased() + id.dropFirst()
    }

    /// The default first, then the rest by name.
    public static func sorted(_ ids: [String]) -> [String] {
        Array(Set(ids)).sorted { a, b in
            if (a == defaultVoice) != (b == defaultVoice) { return a == defaultVoice }
            return label(a) < label(b)
        }
    }
}

/// Live captions arrive as running text or as deltas, depending on the
/// brain and on whether talk-back is on. `merge` accepts either.
public enum LiveText {
    /// - Parameters:
    ///   - current: what is shown now.
    ///   - incoming: the event's text.
    ///   - final: the event closes this turn (its text is the whole turn).
    ///   - fresh: the shown text belongs to a finished turn, so this one starts over.
    public static func merge(current: String, incoming: String, final: Bool, fresh: Bool) -> String {
        if final { return incoming.isEmpty && !fresh ? current : incoming }
        if fresh || current.isEmpty { return incoming }
        // Running text: each event repeats what came before (the brain sends
        // the whole utterance so far, and may revise earlier words).
        if incoming.hasPrefix(current) { return incoming }
        return current + incoming
    }
}

/// Where the floating Live panel sits: under the menu bar, at one of three
/// top anchors of the screen it is on.
public enum PanelAnchor: String, CaseIterable, Sendable {
    case left, center, right

    /// The nearest anchor for a panel whose horizontal middle is `midX`
    /// on a screen spanning `minX...maxX`.
    public static func nearest(midX: Double, minX: Double, maxX: Double) -> PanelAnchor {
        let third = (maxX - minX) / 3
        if midX < minX + third { return .left }
        if midX > maxX - third { return .right }
        return .center
    }

    /// The panel's origin (bottom-left, Cocoa coordinates) at this anchor.
    /// `visible` is the screen's visible frame (below the menu bar).
    public func origin(width: Double, height: Double, visibleMinX: Double, visibleMaxX: Double,
                       visibleMaxY: Double, margin: Double = 10) -> (x: Double, y: Double) {
        let x: Double
        switch self {
        case .left: x = visibleMinX + margin
        case .center: x = ((visibleMinX + visibleMaxX) / 2 - width / 2).rounded()
        case .right: x = visibleMaxX - width - margin
        }
        return (x, visibleMaxY - margin - height)
    }
}

/// Action speed for the agent cursor, stored as the existing pointer-speed setting.
public enum ActionSpeed: String, CaseIterable, Sendable {
    case deliberate = "slow", balanced = "normal", fast = "fast"

    public var title: String {
        switch self {
        case .deliberate: return "Deliberate"
        case .balanced: return "Balanced"
        case .fast: return "Fast"
        }
    }
}
