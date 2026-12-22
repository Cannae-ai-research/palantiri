import Foundation

/// Names for the brain's natural voices (Kokoro ids such as `af_heart`).
/// The first letter is the accent, the second the voice's gender, then the name.
public enum NaturalVoices {
    public static let defaultVoice = "af_heart"

    /// Shown before the brain has said which voices it has.
    public static let known = [
        "af_heart", "af_bella", "af_nicole", "af_sarah", "af_sky", "am_michael", "am_fenrir", "am_puck",
        "bf_emma", "bf_isabella", "bm_george", "bm_fable",
    ]

    private static let accents: [Character: String] = [
        "a": "US", "b": "UK", "e": "Spanish", "f": "French", "h": "Hindi", "i": "Italian",
        "j": "Japanese", "p": "Brazil", "z": "Chinese",
    ]

    /// "af_heart" -> "Heart (US)". Unknown shapes are shown as they are.
    public static func label(_ id: String) -> String {
        let parts = id.split(separator: "_", maxSplits: 1)
        guard parts.count == 2, parts[0].count == 2, let first = parts[0].first, !parts[1].isEmpty else { return id }
        let name = parts[1].split(separator: "_").map { $0.prefix(1).uppercased() + $0.dropFirst() }.joined(separator: " ")
        guard let accent = accents[first] else { return name }
        return "\(name) (\(accent))"
    }

    /// Voices sorted for a picker: US, then UK, then the rest; by name within each.
    public static func sorted(_ ids: [String]) -> [String] {
        let order: [Character] = ["a", "b"]
        func rank(_ id: String) -> Int { id.first.flatMap { order.firstIndex(of: $0) } ?? order.count }
        return Array(Set(ids)).sorted { (rank($0), label($0)) < (rank($1), label($1)) }
    }
}
