import AppKit
import CoreGraphics
import Foundation
import ScreenCaptureKit

/// A split-second check that a click did something: a low-resolution look at
/// the window it lands in, or the area around the target (Palantiri's own windows and the mouse
/// pointer left out) before and after the click. Never stored or sent anywhere.
public final class ClickCheck: @unchecked Sendable {
    static let shared = ClickCheck()

    /// Side of the square looked at around the click, in points, and its sample size.
    static let span: CGFloat = 260
    static let side = 48
    /// Points per sample when a whole window is looked at, and its longest side in samples.
    static let step: CGFloat = 2.5
    static let longest: CGFloat = 640

    private let lock = NSLock()
    private var content: SCShareableContent?
    private var contentAt = Date.distantPast

    struct Look: Equatable {
        var luma: [UInt8]
        var focus: String
    }

    /// The window `area` (or else the area around `p`; global points, top-left origin); nil when it cannot look
    /// (no Screen Recording permission, or it took too long).
    func look(at p: CGPoint, in area: CGRect? = nil, focus: String, timeout: Double = 0.2) -> Look? {
        guard let (displays, own) = shareable(), let scDisplay = display(containing: p, in: displays) else { return nil }
        let b = CGDisplayBounds(scDisplay.displayID)
        var rect = CGRect(x: p.x - Self.span / 2 - b.minX, y: p.y - Self.span / 2 - b.minY, width: Self.span, height: Self.span)
        if let area { rect = area.offsetBy(dx: -b.minX, dy: -b.minY) }
        rect = rect.intersection(CGRect(origin: .zero, size: b.size))
        guard rect.width >= 8, rect.height >= 8 else { return nil }

        let filter = own.map { SCContentFilter(display: scDisplay, excludingApplications: [$0], exceptingWindows: []) }
            ?? SCContentFilter(display: scDisplay, excludingWindows: [])
        let config = SCStreamConfiguration()
        config.sourceRect = rect
        var w = Self.side, h = Self.side
        if area != nil {
            let k = min(1 / Self.step, Self.longest / max(rect.width, rect.height))
            w = max(8, Int(rect.width * k)); h = max(8, Int(rect.height * k))
        }
        config.width = w
        config.height = h
        config.showsCursor = false
        config.pixelFormat = kCVPixelFormatType_32BGRA

        let done = DispatchSemaphore(value: 0)
        let box = ImageBox()
        SCScreenshotManager.captureImage(contentFilter: filter, configuration: config) { image, _ in
            box.image = image
            done.signal()
        }
        guard done.wait(timeout: .now() + timeout) == .success, let image = box.image,
              let luma = Self.luma(image, w, h) else { return nil }
        return Look(luma: luma, focus: focus)
    }

    /// Fetch the display list ahead of the first click, so no click waits for it.
    public static func warm() {
        DispatchQueue.global(qos: .utility).async { _ = shared.shareable() }
    }

    /// Diagnostics: timings of looks at `p` (ms) and whether two looks in a row
    /// counted as a change (they should not on a still screen). No image is kept.
    public static func selfTest(at p: CGPoint) -> String {
        var lines: [String] = []
        var prev: Look?
        for i in 0..<4 {
            let t = Date()
            let l = shared.look(at: p, focus: "")
            let ms = Int(Date().timeIntervalSince(t) * 1000)
            let change = prev.flatMap { a in l.map { changed(a, $0) } }
            lines.append("look \(i + 1): \(l == nil ? "none" : "ok") \(ms) ms changed=\(change.map(String.init) ?? "-")")
            prev = l ?? prev
        }
        return lines.joined(separator: "\n")
    }

    /// Whether two looks differ enough to say the click did something.
    static func changed(_ a: Look, _ b: Look) -> Bool {
        if a.focus != b.focus { return true }
        guard a.luma.count == b.luma.count, !a.luma.isEmpty else { return true }
        var moved = 0
        for i in 0..<a.luma.count where abs(Int(a.luma[i]) - Int(b.luma[i])) > 18 { moved += 1 }
        return moved >= 12                            // half a percent of the small area, a tick mark in a window
    }

    private final class ImageBox: @unchecked Sendable { var image: CGImage? }

    private func shareable() -> ([SCDisplay], SCRunningApplication?)? {
        lock.lock()
        let fresh = content != nil && Date().timeIntervalSince(contentAt) < 90
        let cached = content
        lock.unlock()
        if fresh, let cached { return (cached.displays, cached.applications.first { $0.processID == getpid() }) }
        let done = DispatchSemaphore(value: 0)
        let box = ContentBox()
        SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: true) { c, _ in
            box.content = c
            done.signal()
        }
        guard done.wait(timeout: .now() + 0.4) == .success, let c = box.content else { return nil }
        lock.lock(); content = c; contentAt = Date(); lock.unlock()
        return (c.displays, c.applications.first { $0.processID == getpid() })
    }

    private final class ContentBox: @unchecked Sendable { var content: SCShareableContent? }

    private func display(containing p: CGPoint, in displays: [SCDisplay]) -> SCDisplay? {
        displays.first { CGDisplayBounds($0.displayID).contains(p) }
    }

    private static func luma(_ image: CGImage, _ w: Int, _ h: Int) -> [UInt8]? {
        var px = [UInt8](repeating: 0, count: w * h)
        guard let ctx = CGContext(data: &px, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                  space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue)
        else { return nil }
        ctx.interpolationQuality = .low
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        return px
    }
}
