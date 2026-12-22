import AppKit
import CoreImage
import CoreMedia
import CoreVideo
import Foundation
import ImageIO
import PalantiriCore
import ScreenCaptureKit
import UniformTypeIdentifiers

/// Capture settings (spec 06 section 12.1).
public struct CaptureOptions: Sendable {
    public var maxFPS: Double = 4
    public var maxEdge: Int = 1280
    public var jpegQuality: Double = 0.7
    /// A frame is sent at least this often even when nothing changed.
    public var heartbeat: Double = 1.0
    /// Include Palantiri's own windows in screen captures (off by default).
    public var includeOwnWindows = false
    /// Private mode: how long to wait for the target to show a window.
    public var targetWait: Double = 5
    /// Private mode: crop the frame to the target's windows.
    public var cropToTarget = true
    /// Long-edge cap when one frame spans several displays, so text on each
    /// screen stays readable.
    public var multiMaxEdge: Int = 2048
    public init() {}
}

/// Change gate over a luma grid of the frame (spec 06 section 12.4).
/// A frame counts as changed when any grid point moved by more than
/// `pointThreshold` from the baseline; the baseline only moves when a change
/// is reported, so slow drift accumulates. `score` is the mean absolute
/// difference, for logging.
public struct FrameGate: Sendable {
    public static let cols = 256
    public static let rows = 160
    public var pointThreshold = 6
    private var baseline: [UInt8]?

    public init() {}

    public mutating func reset() { baseline = nil }

    /// Returns the changed rect `[x, y, w, h]` in frame pixels, or nil when unchanged.
    public mutating func feed(_ grid: [UInt8], width: Int, height: Int) -> (rect: [Int]?, score: Double) {
        guard let base = baseline, base.count == grid.count else {
            baseline = grid
            return ([0, 0, width, height], 255)
        }
        var minC = Int.max, minR = Int.max, maxC = -1, maxR = -1
        var total = 0
        for r in 0..<Self.rows {
            for c in 0..<Self.cols {
                let i = r * Self.cols + c
                let d = abs(Int(grid[i]) - Int(base[i]))
                total += d
                if d > pointThreshold {
                    minC = min(minC, c); maxC = max(maxC, c); minR = min(minR, r); maxR = max(maxR, r)
                }
            }
        }
        let score = Double(total) / Double(grid.count)
        guard maxC >= 0 else { return (nil, score) }
        baseline = grid
        let cw = Double(width) / Double(Self.cols), ch = Double(height) / Double(Self.rows)
        let x0 = Int((Double(minC) * cw).rounded(.down)), y0 = Int((Double(minR) * ch).rounded(.down))
        let x1 = min(width, Int((Double(maxC + 1) * cw).rounded(.up))), y1 = min(height, Int((Double(maxR + 1) * ch).rounded(.up)))
        return ([x0, y0, max(1, x1 - x0), max(1, y1 - y0)], score)
    }

    /// Samples the luma grid from a locked BGRA buffer.
    public static func sample(base: UnsafeRawPointer, width: Int, height: Int, bytesPerRow: Int) -> [UInt8] {
        var out = [UInt8](repeating: 0, count: cols * rows)
        let px = base.assumingMemoryBound(to: UInt8.self)
        for r in 0..<rows {
            let y = min(height - 1, Int((Double(r) + 0.5) * Double(height) / Double(rows)))
            for c in 0..<cols {
                let x = min(width - 1, Int((Double(c) + 0.5) * Double(width) / Double(cols)))
                let p = px + y * bytesPerRow + x * 4
                let b: Int = Int(p[0]) * 29
                let g: Int = Int(p[1]) * 150
                let rr: Int = Int(p[2]) * 77
                out[r * cols + c] = UInt8(truncatingIfNeeded: (b + g + rr) >> 8)
            }
        }
        return out
    }
}

/// Display geometry helpers (spec 06 section 5).
public enum DisplayGeometry {
    /// Active displays, main first.
    public static func displays() -> [DisplayInfo] {
        var count: UInt32 = 0
        guard CGGetActiveDisplayList(0, nil, &count) == .success, count > 0 else { return [] }
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
        guard CGGetActiveDisplayList(count, &ids, &count) == .success else { return [] }
        let main = CGMainDisplayID()
        let ordered = ids.prefix(Int(count)).sorted { a, b in a == main && b != main }
        return ordered.map(info)
    }

    public static func info(_ id: CGDirectDisplayID) -> DisplayInfo {
        let b = CGDisplayBounds(id)
        return DisplayInfo(id: id, widthPt: Double(b.width), heightPt: Double(b.height), scale: scale(id),
                           origin: [Double(b.minX), Double(b.minY)])
    }

    public static func scale(_ id: CGDirectDisplayID) -> Double {
        let b = CGDisplayBounds(id)
        guard let mode = CGDisplayCopyDisplayMode(id), b.width > 0 else { return 1 }
        let s = Double(mode.pixelWidth) / Double(b.width)
        return s > 0 ? s : 1
    }

    /// Frame pixels for an area: points x scale, long edge capped at `maxEdge`.
    public static func frameSize(widthPt: Double, heightPt: Double, scale: Double, maxEdge: Int = 1280) -> (Int, Int) {
        var w = widthPt * scale, h = heightPt * scale
        let long = max(w, h)
        if long > Double(maxEdge) { let s = Double(maxEdge) / long; w *= s; h *= s }
        return (max(1, Int(w.rounded())), max(1, Int(h.rounded())))
    }

    public static func display(containing p: CGPoint) -> CGDirectDisplayID? {
        var id: CGDirectDisplayID = 0
        var n: UInt32 = 0
        guard CGGetDisplaysWithPoint(p, 1, &id, &n) == .success, n > 0 else { return nil }
        return id
    }

    /// Bounding box of windows (>= 8x8), grown by `pad`, snapped outward and
    /// clipped to the display; nil when empty or under 16x16.
    public static func cropRegion(_ windows: [CGRect], display: CGRect, pad: CGFloat = 8) -> CGRect? {
        let usable = windows.filter { $0.width >= 8 && $0.height >= 8 }
        guard var u = usable.first else { return nil }
        for r in usable.dropFirst() { u = u.union(r) }
        u = u.insetBy(dx: -pad, dy: -pad)
        u = CGRect(x: floor(u.minX), y: floor(u.minY), width: 0, height: 0)
            .union(CGRect(x: ceil(u.maxX), y: ceil(u.maxY), width: 0, height: 0))
        let c = u.intersection(display)
        guard !c.isNull, c.width >= 16, c.height >= 16 else { return nil }
        return c
    }
}

/// ScreenCaptureKit capture at up to 4 fps, JPEG frames with a change gate,
/// password-field masking and Private mode (one app, fail closed).
/// Implements `FrameSource`.
public final class ScreenCapture: NSObject, FrameSource, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    public var onFrame: ((CapturedFrame) -> Void)?
    /// A hold reason after 2 s of held frames (nil when frames resume), and when it began.
    public var onHold: ((String?, Double) -> Void)?
    /// Capture errors after start (e.g. the target app exited).
    public var onError: ((String) -> Void)?
    /// Log lines (never contain field values).
    public var log: ((String) -> Void)?
    public var options: CaptureOptions
    /// Last sent seq; a restarted capturer continues from here.
    public var seq: UInt32 {
        get { lock.lock(); defer { lock.unlock() }; return _seq }
        set { lock.lock(); _seq = newValue; lock.unlock() }
    }
    public var latest: CapturedFrame? { lock.lock(); defer { lock.unlock() }; return _latest }

    private let clock: SessionClock
    private let mask: SecureFieldMask
    private let queue = DispatchQueue(label: "palantiri.capture", qos: .userInitiated)
    private let ci = CIContext(options: [.cacheIntermediates: false])
    private let lock = NSLock()
    private var _seq: UInt32 = 0
    private var _latest: CapturedFrame?
    private var stopped = true
    private var streams: [SCStream] = []
    /// How `start` was last called, to restart when displays change.
    private var lastStart: (display: CGDirectDisplayID?, pid: pid_t?)?
    private var screensObserver: NSObjectProtocol?
    private var restarting = false

    /// Every connected display in one frame: where each display's stream
    /// lands in the frame (pixels, top-left origin) and its newest image.
    private struct Multi {
        var slots: [ObjectIdentifier: (display: CGDirectDisplayID, rect: CGRect)] = [:]
        var images: [CGDirectDisplayID: CGImage] = [:]
    }
    private var multi: Multi?

    // Capture-queue state.
    private var gate = FrameGate()
    private var displayID: CGDirectDisplayID = 0
    private var displayBounds: CGRect = .zero
    private var displayScale: Double = 1
    private var area: CGRect = .zero
    private var frameW = 0, frameH = 0
    private var target: ProcessIdentity?
    private var lastSent: Double = -.infinity
    private var lastImage: CGImage?
    private var lastRefresh: Double = 0
    private var switchPending = false
    private var switchHostTime: UInt64 = 0
    private var holdSince: Double?
    private var reportedHold: String?
    private var loggedHold: String?

    public init(clock: SessionClock, mask: SecureFieldMask = SecureFieldMask(), options: CaptureOptions = CaptureOptions()) {
        self.clock = clock
        self.mask = mask
        self.options = options
        super.init()
        // A monitor plugged in, removed or rearranged: capture again with the
        // new layout, so every screen is always seen. Nothing to set up.
        screensObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.displaysChanged() }
    }

    deinit {
        if let screensObserver { NotificationCenter.default.removeObserver(screensObserver) }
    }

    private func displaysChanged() {
        guard !isStopped, !restarting, let last = lastStart else { return }
        restarting = true
        log?("displays changed; restarting capture")
        stopStreams()
        Task { [weak self] in
            guard let self else { return }
            try? await Task.sleep(nanoseconds: 500_000_000)   // let the new layout settle
            defer { self.restarting = false }
            do {
                try await self.start(display: last.display, targetPID: last.pid)
            } catch {
                self.onError?("capture stopped: \(error.localizedDescription)")
            }
        }
    }

    public func displays() -> [DisplayInfo] { DisplayGeometry.displays() }

    static func error(_ code: Int, _ msg: String) -> NSError {
        NSError(domain: "Palantiri", code: code, userInfo: [NSLocalizedDescriptionKey: msg])
    }

    // MARK: start / stop

    public func start(display: CGDirectDisplayID?, targetPID: pid_t?) async throws {
        setStopped(false)
        lastStart = (display, targetPID)
        var content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        if targetPID == nil, content.displays.count > 1 {
            try await startAllDisplays(content)
            return
        }

        var targetApp: SCRunningApplication?
        if let pid = targetPID {
            let deadline = ProcessInfo.processInfo.systemUptime + options.targetWait
            while true {
                if let app = content.applications.first(where: { $0.processID == pid }), !WindowList.appWindows(pid).isEmpty {
                    targetApp = app
                    break
                }
                if ProcessInfo.processInfo.systemUptime >= deadline { break }
                try await Task.sleep(nanoseconds: 250_000_000)
                if isStopped { throw Self.error(3, "capture stopped") }
                content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            }
            if isStopped { throw Self.error(3, "capture stopped") }
            guard targetApp != nil else {
                let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "\(pid)"
                throw Self.error(2, "target app '\(name)' has no capturable window; not capturing anything else")
            }
        }
        if isStopped { throw Self.error(3, "capture stopped") }

        // Which display.
        var did = display ?? CGMainDisplayID()
        var windows: [CGRect] = []
        if let pid = targetPID {
            windows = WindowList.appWindows(pid).map(\.bounds)
            guard let first = windows.first, let d = DisplayGeometry.display(containing: CGPoint(x: first.midX, y: first.midY)) else {
                throw Self.error(1, "no display to capture")
            }
            did = d
        }
        guard let scDisplay = content.displays.first(where: { $0.displayID == did }) else {
            throw Self.error(1, "no display to capture")
        }

        let filter: SCContentFilter
        var identity: ProcessIdentity?
        let bounds = CGDisplayBounds(did)
        var area = bounds
        if let app = targetApp, let pid = targetPID {
            guard let id = ProcessIdentity(pid: pid) else { throw Self.error(2, "target app exited") }
            identity = id
            filter = SCContentFilter(display: scDisplay, including: [app], exceptingWindows: [])
            if options.cropToTarget, let crop = DisplayGeometry.cropRegion(windows.filter { $0.intersects(bounds) }, display: bounds) {
                area = crop
            }
        } else if !options.includeOwnWindows, let own = content.applications.first(where: { $0.processID == getpid() }) {
            filter = SCContentFilter(display: scDisplay, excludingApplications: [own], exceptingWindows: [])
        } else {
            filter = SCContentFilter(display: scDisplay, excludingWindows: [])
        }

        let scale = DisplayGeometry.scale(did)
        let config = makeConfig(area: area, bounds: bounds, scale: scale)
        let s = SCStream(filter: filter, configuration: config, delegate: self)
        try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)

        queue.sync {
            self.displayID = did
            self.displayBounds = bounds
            self.displayScale = scale
            self.area = area
            (self.frameW, self.frameH) = DisplayGeometry.frameSize(widthPt: Double(area.width), heightPt: Double(area.height),
                                                                   scale: scale, maxEdge: options.maxEdge)
            self.target = identity
            self.multi = nil
            self.gate.reset()
            self.lastSent = -.infinity
            self.lastImage = nil
            self.switchPending = false
            self.holdSince = nil
            self.reportedHold = nil
        }
        guard adoptStream(s) else { throw Self.error(3, "capture stopped") }
        try await s.startCapture()
        if isStopped { try? await s.stopCapture(); throw Self.error(3, "capture stopped") }
    }

    private var isStopped: Bool { lock.lock(); defer { lock.unlock() }; return stopped }

    private func setStopped(_ v: Bool) { lock.lock(); stopped = v; lock.unlock() }

    /// Keeps the stream unless stop() came first.
    private func adoptStream(_ s: SCStream) -> Bool {
        lock.lock(); defer { lock.unlock() }
        if stopped { return false }
        streams.append(s)
        return true
    }

    /// Every connected display at once, composed into one frame laid out like
    /// the user's display arrangement (global points scaled to frame pixels).
    private func startAllDisplays(_ content: SCShareableContent) async throws {
        let mainID = CGMainDisplayID()
        let displays = content.displays.sorted { ($0.displayID == mainID ? 0 : 1, $0.displayID) < ($1.displayID == mainID ? 0 : 1, $1.displayID) }
        let union = displays.map { CGDisplayBounds($0.displayID) }.reduce(CGRect.null) { $0.union($1) }
        guard !union.isNull, union.width > 0, union.height > 0 else { throw Self.error(1, "no display to capture") }
        let scale = displays.map { DisplayGeometry.scale($0.displayID) }.max() ?? 1
        let (fw, fh) = DisplayGeometry.frameSize(widthPt: Double(union.width), heightPt: Double(union.height),
                                                 scale: scale, maxEdge: options.multiMaxEdge)
        let k = CGFloat(fw) / union.width
        let own = options.includeOwnWindows ? nil : content.applications.first { $0.processID == getpid() }

        var state = Multi()
        var made: [SCStream] = []
        for d in displays {
            let b = CGDisplayBounds(d.displayID)
            let filter = own.map { SCContentFilter(display: d, excludingApplications: [$0], exceptingWindows: []) }
                ?? SCContentFilter(display: d, excludingWindows: [])
            let c = SCStreamConfiguration()
            c.width = max(16, Int((b.width * k).rounded()))
            c.height = max(16, Int((b.height * k).rounded()))
            c.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, options.maxFPS.rounded())))
            c.pixelFormat = kCVPixelFormatType_32BGRA
            c.showsCursor = true
            c.queueDepth = 3
            let s = SCStream(filter: filter, configuration: c, delegate: self)
            try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
            let rect = CGRect(x: ((b.minX - union.minX) * k).rounded(), y: ((b.minY - union.minY) * k).rounded(),
                              width: CGFloat(c.width), height: CGFloat(c.height))
            state.slots[ObjectIdentifier(s)] = (d.displayID, rect)
            made.append(s)
        }
        queue.sync {
            self.displayID = mainID
            self.displayBounds = union
            self.displayScale = scale
            self.area = union
            self.frameW = fw
            self.frameH = fh
            self.target = nil
            self.multi = state
            self.gate.reset()
            self.lastSent = -.infinity
            self.lastImage = nil
            self.switchPending = false
            self.holdSince = nil
            self.reportedHold = nil
        }
        for s in made {
            guard adoptStream(s) else { throw Self.error(3, "capture stopped") }
            try await s.startCapture()
        }
        if isStopped { stopStreams(); throw Self.error(3, "capture stopped") }
        log?("capturing \(made.count) displays as one \(fw)x\(fh) frame")
    }

    private func stopStreams() {
        lock.lock()
        let all = streams
        streams = []
        lock.unlock()
        for s in all { s.stopCapture { _ in } }
    }

    private func makeConfig(area: CGRect, bounds: CGRect, scale: Double) -> SCStreamConfiguration {
        let c = SCStreamConfiguration()
        let (w, h) = DisplayGeometry.frameSize(widthPt: Double(area.width), heightPt: Double(area.height), scale: scale, maxEdge: options.maxEdge)
        c.width = w
        c.height = h
        if area != bounds {
            c.sourceRect = CGRect(x: area.minX - bounds.minX, y: area.minY - bounds.minY, width: area.width, height: area.height)
        }
        c.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, options.maxFPS.rounded())))
        c.pixelFormat = kCVPixelFormatType_32BGRA
        c.showsCursor = true
        c.queueDepth = 3
        return c
    }

    public func stop() {
        lock.lock()
        stopped = true
        lastStart = nil
        lock.unlock()
        stopStreams()
    }

    public func stream(_ stream: SCStream, didStopWithError error: Error) {
        guard !isStopped else { return }
        log?("capture stream stopped: \((error as NSError).domain) \((error as NSError).code)")
        onError?("capture stopped: \(error.localizedDescription)")
    }

    // MARK: samples (capture queue)

    public func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, !isStopped, CMSampleBufferIsValid(sb) else { return }
        let info = (CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first
        let displayTime = (info?[.displayTime] as? UInt64) ?? mach_absolute_time()
        let captured = sessionTime(machTime: displayTime)
        if multi != nil {
            multiSample(stream, sb, info: info, captured: captured)
            return
        }

        if target != nil { refreshRegion(stream) }
        if switchPending || displayTime < switchHostTime { return }

        if let raw = info?[.status] as? Int, let status = SCFrameStatus(rawValue: raw), status != .complete {
            if status == .idle, captured - lastSent >= options.heartbeat, let img = lastImage {
                emit(image: img, changed: [], captured: captured)
            }
            return
        }
        guard let pb = CMSampleBufferGetImageBuffer(sb) else { return }
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb)
        guard w == frameW, h == frameH else { return }

        CVPixelBufferLockBaseAddress(pb, .readOnly)
        guard let base = CVPixelBufferGetBaseAddress(pb) else { CVPixelBufferUnlockBaseAddress(pb, .readOnly); return }
        let grid = FrameGate.sample(base: base, width: w, height: h, bytesPerRow: CVPixelBufferGetBytesPerRow(pb))
        CVPixelBufferUnlockBaseAddress(pb, .readOnly)

        let (rect, _) = gate.feed(grid, width: w, height: h)
        let heartbeatDue = captured - lastSent >= options.heartbeat
        guard rect != nil || heartbeatDue else { return }
        guard let img = ci.createCGImage(CIImage(cvPixelBuffer: pb), from: CGRect(x: 0, y: 0, width: w, height: h)) else { return }
        lastImage = img
        emit(image: img, changed: rect ?? [], captured: captured)
    }

    /// One display's sample in multi-display mode: keep its newest image, then
    /// compose every display into the frame and gate it like a single screen.
    private func multiSample(_ stream: SCStream, _ sb: CMSampleBuffer, info: [SCStreamFrameInfo: Any]?, captured: Double) {
        guard var state = multi, let slot = state.slots[ObjectIdentifier(stream)] else { return }
        if let raw = info?[.status] as? Int, let status = SCFrameStatus(rawValue: raw), status != .complete {
            if status == .idle, captured - lastSent >= options.heartbeat, let img = lastImage {
                emit(image: img, changed: [], captured: captured)
            }
            return
        }
        guard let pb = CMSampleBufferGetImageBuffer(sb) else { return }
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb)
        guard let img = ci.createCGImage(CIImage(cvPixelBuffer: pb), from: CGRect(x: 0, y: 0, width: w, height: h)) else { return }
        state.images[slot.display] = img
        multi = state

        guard let ctx = CGContext(data: nil, width: frameW, height: frameH, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
        else { return }
        ctx.setFillColor(CGColor(gray: 0, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: frameW, height: frameH))
        for (_, s) in state.slots {
            guard let part = state.images[s.display] else { continue }
            // Frame rects are top-left origin; Core Graphics draws bottom-up.
            ctx.draw(part, in: CGRect(x: s.rect.minX, y: CGFloat(frameH) - s.rect.maxY, width: s.rect.width, height: s.rect.height))
        }
        guard let data = ctx.data else { return }
        let grid = FrameGate.sample(base: data, width: frameW, height: frameH, bytesPerRow: ctx.bytesPerRow)
        let (rect, _) = gate.feed(grid, width: frameW, height: frameH)
        let heartbeatDue = captured - lastSent >= options.heartbeat
        guard rect != nil || heartbeatDue, let composite = ctx.makeImage() else { return }
        lastImage = composite
        emit(image: composite, changed: rect ?? [], captured: captured)
    }

    /// Display (mach) time -> session clock.
    private func sessionTime(machTime: UInt64) -> Double {
        var tb = mach_timebase_info_data_t()
        mach_timebase_info(&tb)
        let now = mach_absolute_time()
        let ageTicks = now > machTime ? now - machTime : 0
        let age = Double(ageTicks) * Double(tb.numer) / Double(tb.denom) / 1e9
        return max(0, clock.now() - age)
    }

    /// Private mode: follow the target's windows, at most once per second.
    private func refreshRegion(_ stream: SCStream) {
        guard options.cropToTarget, !switchPending, let t = target else { return }
        let now = clock.now()
        guard now - lastRefresh >= 1 else { return }
        lastRefresh = now
        let wins = WindowList.appWindows(t.pid).map(\.bounds).filter { $0.intersects(displayBounds) }
        guard let crop = DisplayGeometry.cropRegion(wins, display: displayBounds), crop != area else { return }
        switchPending = true
        let cfg = makeConfig(area: crop, bounds: displayBounds, scale: displayScale)
        stream.updateConfiguration(cfg) { [weak self] err in
            guard let self else { return }
            self.queue.async {
                self.switchPending = false
                guard err == nil else { return }
                self.area = crop
                (self.frameW, self.frameH) = DisplayGeometry.frameSize(widthPt: Double(crop.width), heightPt: Double(crop.height),
                                                                       scale: self.displayScale, maxEdge: self.options.maxEdge)
                self.switchHostTime = mach_absolute_time()
                self.gate.reset()
                self.lastImage = nil
            }
        }
    }

    /// Global-point rect -> frame-pixel rect (top-left origin), clipped; nil when outside.
    private func toFrame(_ r: CGRect, grow: CGFloat = 0) -> CGRect? {
        guard r.origin.x.isFinite, r.origin.y.isFinite, r.width > 0, r.height > 0 else { return nil }
        let sx = CGFloat(frameW) / area.width, sy = CGFloat(frameH) / area.height
        var f = CGRect(x: (r.minX - area.minX) * sx, y: (r.minY - area.minY) * sy, width: r.width * sx, height: r.height * sy)
        f = f.insetBy(dx: -grow, dy: -grow).integral.intersection(CGRect(x: 0, y: 0, width: frameW, height: frameH))
        return f.isNull || f.isEmpty ? nil : f
    }

    private func emit(image: CGImage, changed: [Int], captured: Double) {
        let verdict: SecureFieldMask.Verdict
        var keep: [CGRect]?   // Private mode: only these frame rects are shown
        var windowCount: Int?
        if let t = target {
            guard t.stillAlive else {
                stop()
                onError?("capture stopped: the target app exited")
                return
            }
            verdict = mask.verdict(.app(t.pid))
            let wins = WindowList.appWindows(t.pid)
            keep = wins.compactMap { toFrame($0.bounds) }
            windowCount = wins.count
            if keep?.isEmpty ?? true { return }
        } else {
            verdict = mask.verdict(.screen(front: AppLookup.frontmostPID()))
        }

        let fields: [CGRect]
        switch verdict {
        case let .hold(reason):
            noteHold(reason.rawValue, at: captured)
            return
        case let .mask(rects):
            fields = rects
        }

        guard let jpeg = render(image, keep: keep, black: fields.compactMap { toFrame($0, grow: 2) }) else { return }
        if let t = target, !t.stillAlive {
            stop()
            onError?("capture stopped: the target app exited")
            return
        }
        noteResume()

        let now = clock.now()
        lastSent = now
        lock.lock()
        _seq &+= 1
        let frame = CapturedFrame(jpeg: jpeg, width: frameW, height: frameH, seq: _seq, captured: captured,
                                  display: displayID, scale: Double(frameW) / Double(area.width),
                                  region: CGRectCodable(x: Double(area.minX), y: Double(area.minY),
                                                        width: Double(area.width), height: Double(area.height)),
                                  changedRect: changed, windows: windowCount)
        _latest = frame
        let stoppedNow = stopped
        lock.unlock()
        if !stoppedNow { onFrame?(frame) }
    }

    /// Draws the frame with everything outside `keep` and every `black` rect
    /// filled black, then encodes JPEG. Rects are frame pixels, top-left origin.
    private func render(_ image: CGImage, keep: [CGRect]?, black: [CGRect]) -> Data? {
        let w = frameW, h = frameH
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue) else { return nil }
        func flip(_ r: CGRect) -> CGRect { CGRect(x: r.minX, y: CGFloat(h) - r.maxY, width: r.width, height: r.height) }
        let full = CGRect(x: 0, y: 0, width: w, height: h)
        ctx.setFillColor(CGColor(gray: 0, alpha: 1))
        if let keep {
            ctx.fill(full)
            for r in keep {
                ctx.saveGState()
                ctx.clip(to: flip(r))
                ctx.draw(image, in: full)
                ctx.restoreGState()
            }
        } else {
            ctx.draw(image, in: full)
        }
        for r in black { ctx.fill(flip(r)) }
        guard let out = ctx.makeImage() else { return nil }
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, out, [kCGImageDestinationLossyCompressionQuality: options.jpegQuality] as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return data as Data
    }

    private func noteHold(_ reason: String, at t: Double) {
        if holdSince == nil { holdSince = t }
        if loggedHold != reason { loggedHold = reason; log?(reason) }
        if let since = holdSince, t - since >= 2, reportedHold != reason {
            reportedHold = reason
            onHold?(reason, since)
        }
    }

    private func noteResume() {
        if reportedHold != nil { onHold?(nil, clock.now()) }
        if holdSince != nil { log?("frames resumed") }
        holdSince = nil
        reportedHold = nil
        loggedHold = nil
    }
}
