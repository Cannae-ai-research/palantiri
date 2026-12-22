// Renders the Palantiri app icon and orb previews from the same shader the
// app uses at run time.
//
//   palantiri-icon iconset <dir>      writes AppIcon.iconset PNGs
//   palantiri-icon orb <file> [size]  orb on navy, for checking the look
//   palantiri-icon png <file> [size]  orb on transparent

import AppKit
import CoreGraphics
import Foundation
import ImageIO
import PalantiriOrb
import UniformTypeIdentifiers

func writePNG(_ image: CGImage, to path: String) throws {
    let url = URL(fileURLWithPath: path)
    guard let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil) else {
        throw NSError(domain: "icon", code: 1)
    }
    CGImageDestinationAddImage(dest, image, nil)
    if !CGImageDestinationFinalize(dest) { throw NSError(domain: "icon", code: 2) }
}

func context(_ size: Int) -> CGContext {
    CGContext(
        data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0,
        space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    )!
}

/// The macOS squircle, approximated with a continuous-corner rounded rect.
func squircle(in rect: CGRect) -> CGPath {
    let radius = rect.width * 0.2237
    return CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
}

func icon(size: Int, renderer: OrbRenderer) -> CGImage {
    let s = CGFloat(size)
    let ctx = context(size)
    // Apple's grid: the tile is 824/1024 of the canvas, centred.
    let tile = CGRect(x: s * 100 / 1024, y: s * 100 / 1024, width: s * 824 / 1024, height: s * 824 / 1024)
    let path = squircle(in: tile)

    // Drop shadow under the tile.
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.012), blur: s * 0.03,
                  color: CGColor(gray: 0, alpha: 0.35))
    ctx.addPath(path)
    ctx.setFillColor(CGColor(gray: 0.93, alpha: 1))
    ctx.fillPath()
    ctx.restoreGState()

    // Brushed pearl tile: light, cool, with a gentle top highlight.
    ctx.saveGState()
    ctx.addPath(path)
    ctx.clip()
    let tileColors = [
        CGColor(srgbRed: 0.985, green: 0.985, blue: 0.995, alpha: 1),
        CGColor(srgbRed: 0.90, green: 0.905, blue: 0.925, alpha: 1),
        CGColor(srgbRed: 0.80, green: 0.81, blue: 0.84, alpha: 1),
    ] as CFArray
    let tileGradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB)!, colors: tileColors,
                                  locations: [0, 0.55, 1])!
    ctx.drawLinearGradient(tileGradient, start: CGPoint(x: tile.midX, y: tile.maxY),
                           end: CGPoint(x: tile.midX, y: tile.minY), options: [])

    // Recessed well the orb sits in.
    let orbDiameter = tile.width * 0.80
    let orbRect = CGRect(x: tile.midX - orbDiameter / 2, y: tile.midY - orbDiameter / 2,
                         width: orbDiameter, height: orbDiameter)
    let well = orbRect.insetBy(dx: -tile.width * 0.018, dy: -tile.width * 0.018)
    ctx.saveGState()
    ctx.addEllipse(in: well)
    ctx.clip()
    let wellColors = [
        CGColor(srgbRed: 0.62, green: 0.64, blue: 0.70, alpha: 1),
        CGColor(srgbRed: 0.97, green: 0.97, blue: 0.99, alpha: 1),
    ] as CFArray
    let wellGradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB)!, colors: wellColors,
                                  locations: [0, 1])!
    ctx.drawLinearGradient(wellGradient, start: CGPoint(x: well.midX, y: well.maxY),
                           end: CGPoint(x: well.midX, y: well.minY), options: [])
    ctx.restoreGState()

    // The orb, with a soft shadow beneath it.
    let px = Int(orbDiameter.rounded())
    if let orb = renderer.image(size: max(px, 16), time: 4.0, state: OrbState(glow: 0), radius: 1.0) {
        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.006), blur: s * 0.02,
                      color: CGColor(srgbRed: 0.1, green: 0.12, blue: 0.25, alpha: 0.45))
        ctx.draw(orb, in: orbRect)
        ctx.restoreGState()
    }

    // A thin bright bevel along the tile edge.
    ctx.addPath(path)
    ctx.setStrokeColor(CGColor(gray: 1, alpha: 0.7))
    ctx.setLineWidth(max(1, s * 0.004))
    ctx.strokePath()
    ctx.restoreGState()
    return ctx.makeImage()!
}

func orbPreview(size: Int, renderer: OrbRenderer, background: Bool) -> CGImage {
    let ctx = context(size)
    if background {
        ctx.setFillColor(CGColor(srgbRed: 0.09, green: 0.14, blue: 0.27, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: size, height: size))
    }
    if let orb = renderer.image(size: size, time: 4.0, state: OrbState(glow: background ? 0.5 : 0), radius: 0.9) {
        ctx.draw(orb, in: CGRect(x: 0, y: 0, width: size, height: size))
    }
    return ctx.makeImage()!
}

let args = CommandLine.arguments
guard args.count >= 3 else {
    FileHandle.standardError.write("usage: palantiri-icon iconset <dir> | orb <file> [size] | png <file> [size]\n".data(using: .utf8)!)
    exit(2)
}
do {
    let renderer = try OrbRenderer()
    switch args[1] {
    case "iconset":
        let dir = args[2]
        try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        for base in [16, 32, 128, 256, 512] {
            try writePNG(icon(size: base, renderer: renderer), to: "\(dir)/icon_\(base)x\(base).png")
            try writePNG(icon(size: base * 2, renderer: renderer), to: "\(dir)/icon_\(base)x\(base)@2x.png")
        }
    case "orb", "png":
        let size = args.count > 3 ? Int(args[3]) ?? 512 : 512
        try writePNG(orbPreview(size: size, renderer: renderer, background: args[1] == "orb"), to: args[2])
    case "tile":
        let size = args.count > 3 ? Int(args[3]) ?? 1024 : 1024
        try writePNG(icon(size: size, renderer: renderer), to: args[2])
    default:
        exit(2)
    }
} catch {
    FileHandle.standardError.write("palantiri-icon: \(error)\n".data(using: .utf8)!)
    exit(1)
}
