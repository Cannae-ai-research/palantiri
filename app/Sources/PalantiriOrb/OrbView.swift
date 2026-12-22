import AppKit
import MetalKit
import QuartzCore
import SwiftUI

/// The live orb. Eases toward `state` so loudness and mode changes read as
/// breathing rather than flicker. Drops to 15 fps when idle to save power.
public struct OrbView: NSViewRepresentable {
    public var state: OrbState
    public var radius: Float

    public init(state: OrbState, radius: Float = 0.9) {
        self.state = state
        self.radius = radius
    }

    public func makeNSView(context: Context) -> OrbMTKView {
        let view = OrbMTKView()
        view.target = state
        view.radius = radius
        return view
    }

    public func updateNSView(_ view: OrbMTKView, context: Context) {
        view.target = state
        view.radius = radius
    }
}

public final class OrbMTKView: MTKView, MTKViewDelegate {
    var target = OrbState.idle { didSet { updateFrameRate() } }
    var radius: Float = 0.9
    private var current = OrbState.idle
    private let start = CACurrentMediaTime()
    private var last = CACurrentMediaTime()
    private var clock: Float = 4.0

    public init() {
        let renderer = OrbRenderer.shared
        super.init(frame: .zero, device: renderer?.device)
        colorPixelFormat = .bgra8Unorm
        clearColor = MTLClearColor(red: 0, green: 0, blue: 0, alpha: 0)
        layer?.isOpaque = false
        framebufferOnly = true
        preferredFramesPerSecond = 30
        delegate = self
    }

    @available(*, unavailable)
    required init(coder: NSCoder) { fatalError("not used") }

    public override var isOpaque: Bool { false }

    private func updateFrameRate() {
        let busy = target.activity > 0.05 || target.level > 0.02
        preferredFramesPerSecond = busy ? 60 : 30
        isPaused = window == nil
    }

    public override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        updateFrameRate()
    }

    public func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

    public func draw(in view: MTKView) {
        guard let renderer = OrbRenderer.shared,
              let pass = currentRenderPassDescriptor,
              let drawable = currentDrawable,
              let buffer = renderer.queue.makeCommandBuffer(),
              let encoder = buffer.makeRenderCommandEncoder(descriptor: pass) else { return }
        let now = CACurrentMediaTime()
        let dt = Float(min(now - last, 0.1))
        last = now
        // The field moves faster while thinking or acting.
        clock += dt * (1.0 + 0.8 * current.activity)
        let k = 1 - exp(-dt * 6)
        let kLevel = 1 - exp(-dt * (target.level > current.level ? 18 : 5))
        current.level += (target.level - current.level) * kLevel
        current.activity += (target.activity - current.activity) * k
        current.glow += (target.glow - current.glow) * k
        current.hue += (target.hue - current.hue) * k
        renderer.encode(into: encoder, time: clock, state: current, radius: radius)
        encoder.endEncoding()
        buffer.present(drawable)
        buffer.commit()
        _ = start
    }
}

/// A still orb for places that should not animate (menus, small badges).
public struct OrbImage: View {
    let size: CGFloat
    public init(size: CGFloat) { self.size = size }
    public var body: some View {
        if let cg = OrbRenderer.shared?.image(size: Int(size * 2), state: OrbState(glow: 0), radius: 1.0) {
            Image(decorative: cg, scale: 2)
                .resizable()
                .frame(width: size, height: size)
        } else {
            Circle().fill(.secondary).frame(width: size, height: size)
        }
    }
}
