import CoreGraphics
import Foundation
import Metal

/// What the orb is doing. The view eases between values so changes look calm.
public struct OrbState: Equatable, Sendable {
    public var level: Float      // 0...1 microphone loudness
    public var activity: Float   // 0 idle, 1 thinking, 2 acting
    public var glow: Float       // halo strength
    public var hue: Float        // -1 cool ... 1 warm

    public init(level: Float = 0, activity: Float = 0, glow: Float = 0.6, hue: Float = 0) {
        self.level = level
        self.activity = activity
        self.glow = glow
        self.hue = hue
    }

    public static let idle = OrbState()
}

struct OrbParams {
    var time: Float
    var level: Float
    var activity: Float
    var glow: Float
    var radius: Float
    var hue: Float
    var pad: SIMD2<Float> = .zero
}

/// Owns the Metal pipeline. One per process is enough.
public final class OrbRenderer: @unchecked Sendable {
    public let device: MTLDevice
    let queue: MTLCommandQueue
    let pipeline: MTLRenderPipelineState

    public static let shared: OrbRenderer? = try? OrbRenderer()

    public init() throws {
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else {
            throw OrbError.noMetal
        }
        let library = try device.makeLibrary(source: OrbShader.source, options: nil)
        let desc = MTLRenderPipelineDescriptor()
        desc.vertexFunction = library.makeFunction(name: "orb_vertex")
        desc.fragmentFunction = library.makeFunction(name: "orb_fragment")
        let attachment = desc.colorAttachments[0]!
        attachment.pixelFormat = .bgra8Unorm
        attachment.isBlendingEnabled = true
        attachment.rgbBlendOperation = .add
        attachment.alphaBlendOperation = .add
        attachment.sourceRGBBlendFactor = .one
        attachment.sourceAlphaBlendFactor = .one
        attachment.destinationRGBBlendFactor = .oneMinusSourceAlpha
        attachment.destinationAlphaBlendFactor = .oneMinusSourceAlpha
        self.device = device
        self.queue = queue
        self.pipeline = try device.makeRenderPipelineState(descriptor: desc)
    }

    func encode(into encoder: MTLRenderCommandEncoder, time: Float, state: OrbState, radius: Float) {
        var params = OrbParams(
            time: time, level: state.level, activity: state.activity,
            glow: state.glow, radius: radius, hue: state.hue
        )
        encoder.setRenderPipelineState(pipeline)
        encoder.setFragmentBytes(&params, length: MemoryLayout<OrbParams>.stride, index: 0)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
    }

    /// Renders one still frame with a transparent background.
    public func image(size: Int, time: Float = 4.0, state: OrbState = .idle, radius: Float = 0.94) -> CGImage? {
        let desc = MTLTextureDescriptor.texture2DDescriptor(
            pixelFormat: .bgra8Unorm, width: size, height: size, mipmapped: false
        )
        desc.usage = [.renderTarget, .shaderRead]
        desc.storageMode = .shared
        guard let texture = device.makeTexture(descriptor: desc),
              let buffer = queue.makeCommandBuffer() else { return nil }
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = texture
        pass.colorAttachments[0].loadAction = .clear
        pass.colorAttachments[0].clearColor = MTLClearColor(red: 0, green: 0, blue: 0, alpha: 0)
        pass.colorAttachments[0].storeAction = .store
        guard let encoder = buffer.makeRenderCommandEncoder(descriptor: pass) else { return nil }
        encode(into: encoder, time: time, state: state, radius: radius)
        encoder.endEncoding()
        buffer.commit()
        buffer.waitUntilCompleted()

        let rowBytes = size * 4
        var bytes = [UInt8](repeating: 0, count: rowBytes * size)
        texture.getBytes(&bytes, bytesPerRow: rowBytes, from: MTLRegionMake2D(0, 0, size, size), mipmapLevel: 0)
        let info = CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
        guard let provider = CGDataProvider(data: Data(bytes) as CFData) else { return nil }
        return CGImage(
            width: size, height: size, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: rowBytes,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGBitmapInfo(rawValue: info),
            provider: provider, decode: nil, shouldInterpolate: true, intent: .defaultIntent
        )
    }
}

public enum OrbError: Error {
    case noMetal
}
