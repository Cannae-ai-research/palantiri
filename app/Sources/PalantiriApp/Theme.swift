import AppKit
import SwiftUI

/// Palantiri's look. The identity is night: a near-black canvas with a faint
/// drifting starfield, silver type, hairline borders and the pearl orb as the
/// only source of colour. Cannae ai's blue is the accent.
enum Theme {
    // Surfaces: night in dark appearance, day (white with dark stars) in light.
    static let black = Color(light: 0xFFFFFF, dark: 0x000000)
    static let panel = Color(light: 0xF6F6F8, dark: 0x111114)
    static let raised = Color(light: 0xF3F3F5, dark: 0x161618)
    static let raisedHover = Color(light: 0xE9E9ED, dark: 0x1D1D20)
    static let hairline = Color(light: 0xD8D8DE, dark: 0x2A2A2E)
    static let hairlineSoft = Color(light: 0xE6E6EA, dark: 0x1E1E22)
    /// Always black (the notch panel must match the camera notch).
    static let night = Color(hex: 0x000000)
    /// The starfield's stars: white on night, black on day.
    static let star = Color(light: 0x000000, dark: 0xFFFFFF)
    /// The glow behind the big title.
    static let titleGlow = Color(light: 0x000000, dark: 0xFFFFFF)

    // Text
    static let text = Color(light: 0x111114, dark: 0xF2F2F5)
    static let text2 = Color(light: 0x5A5A62, dark: 0x9C9CA4)
    static let text3 = Color(light: 0x9A9AA3, dark: 0x62626A)

    // Brand
    static let brand = Color(light: 0x1D4ED8, dark: 0x689CFF)
    static let brandDeep = Color(hex: 0x1D4ED8)
    static let brandSoft = Color(light: 0xE5EFFF, dark: 0x112248)
    static let danger = Color(light: 0xDC2626, dark: 0xF87171)
    static let success = Color(light: 0x15803D, dark: 0x4ADE80)
    static let warning = Color(light: 0xB45309, dark: 0xFBBF24)

    // Older names, mapped onto the night palette.
    static let ink = text
    static let muted = text2
    static let line = hairline
    static let surface = raised
    static let canvas = black

    // Shape
    static let radius: CGFloat = 14
    static let radiusSmall: CGFloat = 10
    static let radiusLarge: CGFloat = 20

    // Type
    static func display(_ size: CGFloat, weight: Font.Weight = .semibold) -> Font {
        .system(size: size, weight: weight, design: .default)
    }

    static let hero = Font.system(size: 84, weight: .heavy, design: .rounded)
    static let title = Font.system(size: 22, weight: .semibold)
    static let headline = Font.system(size: 13, weight: .semibold)
    static let body = Font.system(size: 13)
    static let caption = Font.system(size: 11)
    static let section = Font.system(size: 11, weight: .semibold)
    static let mono = Font.system(size: 12, design: .monospaced)

    /// Silver-white gradient for big titles (graphite in light appearance).
    static let silver = LinearGradient(
        colors: [Color(light: 0x2A2A31, dark: 0xFFFFFF), Color(light: 0x16161A, dark: 0xD9D9E0),
                 Color(light: 0x55555F, dark: 0x9C9CA8)],
        startPoint: .top, endPoint: .bottom
    )

    // Motion
    static let spring = Animation.spring(response: 0.38, dampingFraction: 0.86)
    static let quick = Animation.easeOut(duration: 0.16)
}

extension Color {
    init(hex: UInt32, alpha: Double = 1) {
        self.init(
            .sRGB,
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255,
            opacity: alpha
        )
    }

    /// A colour that follows the system appearance.
    init(light: UInt32, dark: UInt32) {
        self.init(nsColor: NSColor(name: nil) { appearance in
            let match = appearance.bestMatch(from: [.darkAqua, .vibrantDark, .aqua, .vibrantLight])
            let hex = (match == .darkAqua || match == .vibrantDark) ? dark : light
            return NSColor(
                srgbRed: CGFloat((hex >> 16) & 0xFF) / 255,
                green: CGFloat((hex >> 8) & 0xFF) / 255,
                blue: CGFloat(hex & 0xFF) / 255,
                alpha: 1
            )
        })
    }
}

/// A card: a quiet raised surface with a hairline border.
struct Card<Content: View>: View {
    var padding: CGFloat = 14
    var fill: Color = Theme.raised.opacity(0.72)
    @ViewBuilder var content: Content

    var body: some View {
        content
            .padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Theme.radius, style: .continuous).fill(fill)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Theme.radius, style: .continuous)
                    .strokeBorder(Theme.hairline, lineWidth: 0.5)
            )
    }
}

/// The primary button: brand fill, white label, continuous corners.
struct PrimaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled
    var compact = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: compact ? 12 : 13, weight: .semibold))
            .foregroundStyle(.white.opacity(isEnabled ? 1 : 0.6))
            .padding(.horizontal, compact ? 12 : 16)
            .padding(.vertical, compact ? 5 : 8)
            .background(
                RoundedRectangle(cornerRadius: Theme.radiusSmall, style: .continuous)
                    .fill(Theme.brandDeep.opacity(isEnabled ? (configuration.isPressed ? 0.8 : 1) : 0.35))
            )
            .overlay(
                RoundedRectangle(cornerRadius: Theme.radiusSmall, style: .continuous)
                    .strokeBorder(.white.opacity(0.12), lineWidth: 0.5)
            )
            .scaleEffect(configuration.isPressed ? 0.98 : 1)
            .animation(Theme.quick, value: configuration.isPressed)
    }
}

/// The secondary button: dark raised fill, hairline outline.
struct SecondaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled
    var compact = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: compact ? 12 : 13, weight: .medium))
            .foregroundStyle(Theme.text.opacity(isEnabled ? 1 : 0.4))
            .padding(.horizontal, compact ? 10 : 14)
            .padding(.vertical, compact ? 4 : 7)
            .background(
                RoundedRectangle(cornerRadius: Theme.radiusSmall, style: .continuous)
                    .fill(configuration.isPressed ? Theme.raisedHover : Theme.raised)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Theme.radiusSmall, style: .continuous)
                    .strokeBorder(Theme.hairline, lineWidth: 0.5)
            )
    }
}

/// A text link in the accent colour.
struct LinkButtonStyle: ButtonStyle {
    var color: Color = Theme.brand
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(color.opacity(configuration.isPressed ? 0.6 : 1))
            .contentShape(Rectangle())
    }
}

/// A status dot with a label.
struct StatusPill: View {
    enum Tone { case good, busy, warn, bad, idle }
    let text: String
    let tone: Tone

    var color: Color { StatusPill.color(tone) }

    static func color(_ tone: Tone) -> Color {
        switch tone {
        case .good: return Theme.success
        case .busy: return Theme.brand
        case .warn: return Theme.warning
        case .bad: return Theme.danger
        case .idle: return Theme.text3
        }
    }

    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text(text).font(Theme.caption.weight(.medium)).foregroundStyle(Theme.text2)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(Capsule().fill(color.opacity(0.12)))
        .overlay(Capsule().strokeBorder(color.opacity(0.18), lineWidth: 0.5))
        .accessibilityElement(children: .combine)
    }
}
