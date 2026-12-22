import AVFoundation
import AudioToolbox
import CoreAudio
import Foundation

/// The old name: the microphone now lives on the shared voice engine.
public typealias MicStreamer = VoiceIO

/// One AVAudioEngine for the microphone and Palantiri's voice.
///
/// Microphone: input converted to 24 kHz mono PCM16 little-endian, delivered in
/// 40 ms chunks (1920 bytes) with an RMS level. With echo cancellation on (Live
/// mode) the input node runs Apple's voice processing, so the voice played on
/// this engine is removed from what the microphone hears.
///
/// Voice out: PCM16 LE 24 kHz mono chunks (the brain's kind-3 `voice_out`)
/// scheduled on an AVAudioPlayerNode on the same engine.
///
/// The engine is built only when needed: playback alone never touches the
/// input node (no microphone, no prompt); opening the microphone rebuilds it
/// full duplex. Call every method on the main thread. `onChunk`, `onLevel`,
/// `onBuffer` and `onOutputLevel` run on the audio thread.
public final class VoiceIO {
    public static let sampleRate = 24_000.0
    /// 40 ms at 24 kHz (push to talk).
    public static let chunkSamples = 960
    /// Samples per microphone chunk for the current capture.
    public private(set) var chunkSamples = VoiceIO.chunkSamples

    /// Each complete chunk of PCM16 LE microphone bytes.
    public var onChunk: ((Data) -> Void)?
    /// Microphone level 0...1 (-50...0 dBFS mapped linearly) per input buffer.
    public var onLevel: ((Float) -> Void)?
    /// Raw input buffers in the device's own format (for on-device speech recognition).
    public var onBuffer: ((AVAudioPCMBuffer) -> Void)?
    /// Level 0...1 of the voice being played, while it plays.
    public var onOutputLevel: ((Float) -> Void)?
    /// Playback started (true) or ran out / was stopped (false). Main thread.
    public var onSpeakingChange: ((Bool) -> Void)?

    public private(set) var micRunning = false
    public private(set) var isSpeaking = false
    /// True while the microphone runs with voice processing (echo cancellation).
    public private(set) var echoCancelling = false

    private var engine: AVAudioEngine?
    private var player: AVAudioPlayerNode?
    private var duplex = false
    private var micDevice: String?
    private var micEcho = false
    private var converter: AVAudioConverter?
    private var pending = Data()
    private let lock = NSLock()
    private let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: VoiceIO.sampleRate,
                                          channels: 1, interleaved: true)!
    private let playFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: VoiceIO.sampleRate,
                                           channels: 1, interleaved: false)!
    private var queued = 0
    private var generation = 0
    private var idleWork: DispatchWorkItem?
    private var configObserver: NSObjectProtocol?

    public init() {}

    deinit {
        if let configObserver { NotificationCenter.default.removeObserver(configObserver) }
        engine?.stop()
    }

    // MARK: Microphone

    /// Starts capturing. `deviceUID` picks a specific input (a vanished device keeps
    /// the default). `echoCancellation` turns on voice processing on the input node.
    /// Speech already playing is cut (the engine is rebuilt full duplex).
    /// `chunkMs` sets the packet length (40 ms for push to talk, ~100 ms for Live).
    public func start(deviceUID: String? = nil, echoCancellation: Bool = false, chunkMs: Int = 40) throws {
        guard !micRunning else { return }
        chunkSamples = max(240, Int(VoiceIO.sampleRate) * chunkMs / 1000)
        stopPlayback()
        tearDown()
        let engine = AVAudioEngine()
        let input = engine.inputNode
        if let uid = deviceUID, let id = VoiceIO.deviceID(forUID: uid), let unit = input.audioUnit {
            var dev = id
            AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                 &dev, UInt32(MemoryLayout<AudioDeviceID>.size))
        }
        var echo = false
        if echoCancellation {
            do {
                // Voice processing spans input and output; touching the output
                // side first avoids a failed initialisation on some setups.
                _ = engine.mainMixerNode
                _ = engine.outputNode
                try input.setVoiceProcessingEnabled(true)
                echo = true
                // Keep other apps' audio at its normal volume while Live listens.
                input.voiceProcessingOtherAudioDuckingConfiguration =
                    AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
            } catch {
                AppLog.note("audio: voice processing unavailable (\(error.localizedDescription))")
            }
        }
        let inFormat = input.outputFormat(forBus: 0)
        guard inFormat.sampleRate > 0, inFormat.channelCount > 0 else { throw MicError.noInput }
        guard let conv = AVAudioConverter(from: inFormat, to: outFormat) else { throw MicError.noConverter }
        // Multi-channel "discrete in order" inputs (and voice-processed inputs, whose
        // extra channels are references) can downmix to silence; take channel 0.
        if inFormat.channelCount > 1, echo || inFormat.channelLayout.map({
            $0.layoutTag == (kAudioChannelLayoutTag_DiscreteInOrder | AudioChannelLayoutTag(inFormat.channelCount))
        }) == true {
            conv.channelMap = [0]
        }
        converter = conv
        lock.lock(); pending = Data(); lock.unlock()

        input.installTap(onBus: 0, bufferSize: 1024, format: inFormat) { [weak self] buffer, _ in
            self?.handle(buffer)
        }
        let player = attachPlayer(to: engine)
        do {
            engine.prepare()
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)   // a leftover tap throws on the next install
            player.removeTap(onBus: 0)
            if echo {
                // Echo cancellation will not start on this audio setup: run
                // without it rather than not at all (the app then pauses the
                // mic while Palantiri speaks, so it never hears itself).
                AppLog.note("audio: echo cancellation failed to start (\((error as NSError).code)); starting without it")
                engine.stop()
                try? input.setVoiceProcessingEnabled(false)
                try start(deviceUID: deviceUID, echoCancellation: false, chunkMs: chunkMs)
                micEcho = echoCancellation
                return
            }
            throw error
        }
        player.play()
        self.engine = engine
        self.player = player
        duplex = true
        micRunning = true
        echoCancelling = echo
        micDevice = deviceUID
        micEcho = echoCancellation
        observeConfiguration(engine)
        AppLog.note("audio: mic on echo=\(echo) format=\(Int(inFormat.sampleRate))Hz/\(inFormat.channelCount)ch")
    }

    /// Stops the microphone and flushes the partial tail as a final (shorter) chunk.
    /// Speech still playing finishes first; then the engine is released.
    public func stop() {
        guard micRunning else { return }
        engine?.inputNode.removeTap(onBus: 0)
        micRunning = false
        echoCancelling = false
        lock.lock()
        let tail = pending
        pending = Data()
        lock.unlock()
        if !tail.isEmpty { onChunk?(tail) }
        if !isSpeaking { tearDown() }
    }

    private func handle(_ buffer: AVAudioPCMBuffer) {
        onLevel?(VoiceIO.level(buffer))
        onBuffer?(buffer)
        guard let conv = converter else { return }
        let ratio = VoiceIO.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: capacity) else { return }
        var fed = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard err == nil, out.frameLength > 0, let ch = out.int16ChannelData else { return }
        let bytes = Data(bytes: ch[0], count: Int(out.frameLength) * 2)   // native = little endian on Apple silicon/Intel
        let chunkBytes = chunkSamples * 2
        lock.lock()
        pending.append(bytes)
        var chunks: [Data] = []
        while pending.count >= chunkBytes {
            chunks.append(pending.prefix(chunkBytes))
            pending.removeFirst(chunkBytes)
        }
        lock.unlock()
        for c in chunks { onChunk?(Data(c)) }
    }

    // MARK: Voice out

    /// Queues one chunk of PCM16 LE 24 kHz mono speech.
    public func play(_ pcm16: Data) {
        let samples = pcm16.count / 2
        guard samples > 0 else { return }
        guard let player = ensurePlayer(),
              let buf = AVAudioPCMBuffer(pcmFormat: playFormat, frameCapacity: AVAudioFrameCount(samples)),
              let out = buf.floatChannelData?[0] else { return }
        buf.frameLength = AVAudioFrameCount(samples)
        pcm16.withUnsafeBytes { raw in
            for i in 0..<samples {
                let v = Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))
                out[i] = Float(v) / 32768
            }
        }
        idleWork?.cancel()
        let g = generation
        queued += 1
        setSpeaking(true)
        player.scheduleBuffer(buf, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            DispatchQueue.main.async { self?.played(g) }
        }
        if !player.isPlaying { player.play() }
    }

    /// Stops speaking at once and drops everything queued.
    public func stopPlayback() {
        generation += 1
        let wasQueued = queued > 0
        queued = 0
        if wasQueued { player?.stop() }
        setSpeaking(false)
        if !micRunning { scheduleIdleTearDown() }
    }

    private func played(_ g: Int) {
        guard g == generation, queued > 0 else { return }
        queued -= 1
        guard queued == 0 else { return }
        setSpeaking(false)
        if !micRunning { scheduleIdleTearDown() }
    }

    private func setSpeaking(_ on: Bool) {
        guard on != isSpeaking else { return }
        isSpeaking = on
        if !on { onOutputLevel?(0) }
        onSpeakingChange?(on)
    }

    /// The running player, building an output-only engine when there is none.
    private func ensurePlayer() -> AVAudioPlayerNode? {
        if let engine, engine.isRunning, let player { return player }
        if micRunning { return nil }   // the full-duplex engine stopped; the config observer rebuilds it
        tearDown()
        let engine = AVAudioEngine()
        let player = attachPlayer(to: engine)
        do {
            engine.prepare()
            try engine.start()
        } catch {
            player.removeTap(onBus: 0)
            AppLog.note("audio: output failed (\(error.localizedDescription))")
            return nil
        }
        self.engine = engine
        self.player = player
        duplex = false
        observeConfiguration(engine)
        return player
    }

    private func attachPlayer(to engine: AVAudioEngine) -> AVAudioPlayerNode {
        let player = AVAudioPlayerNode()
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: playFormat)
        player.installTap(onBus: 0, bufferSize: 1024, format: playFormat) { [weak self] buffer, _ in
            guard let self, self.isSpeaking else { return }
            self.onOutputLevel?(VoiceIO.level(buffer))
        }
        return player
    }

    /// An output-only engine idle for a few seconds is released.
    private func scheduleIdleTearDown() {
        idleWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.micRunning, !self.isSpeaking else { return }
            self.tearDown()
        }
        idleWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + (duplex ? 0.1 : 5), execute: work)
    }

    private func tearDown() {
        idleWork?.cancel(); idleWork = nil
        if let configObserver { NotificationCenter.default.removeObserver(configObserver) }
        configObserver = nil
        guard let engine else { return }
        generation += 1
        queued = 0
        player?.removeTap(onBus: 0)
        player?.stop()
        if micRunning { engine.inputNode.removeTap(onBus: 0) }
        engine.stop()
        self.engine = nil
        player = nil
        duplex = false
        setSpeaking(false)
    }

    /// A device change stops the engine: rebuild it (the microphone reopens, speech is dropped).
    private func observeConfiguration(_ engine: AVAudioEngine) {
        if let configObserver { NotificationCenter.default.removeObserver(configObserver) }
        configObserver = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine,
                                                                queue: .main) { [weak self] _ in
            guard let self, self.engine === engine else { return }
            AppLog.note("audio: configuration changed")
            let reopen = self.micRunning
            self.micRunning = false
            self.tearDown()
            if reopen {
                try? self.start(deviceUID: self.micDevice, echoCancellation: self.micEcho,
                                chunkMs: self.chunkSamples * 1000 / Int(VoiceIO.sampleRate))
            }
        }
    }

    /// RMS of the first channel mapped from -50...0 dBFS to 0...1.
    static func level(_ buffer: AVAudioPCMBuffer) -> Float {
        guard let data = buffer.floatChannelData, buffer.frameLength > 0 else { return 0 }
        let n = Int(buffer.frameLength)
        var sum: Float = 0
        for i in 0..<n { let v = data[0][i]; sum += v * v }
        let rms = (sum / Float(n)).squareRoot()
        guard rms > 0 else { return 0 }
        let db = 20 * log10(rms)
        return min(max((db + 50) / 50, 0), 1)
    }

    public enum MicError: Error, LocalizedError {
        case noInput, noConverter
        public var errorDescription: String? { "Microphone unavailable" }
    }

    // MARK: Devices (listing never opens the mic)

    public struct InputDevice: Hashable, Sendable {
        public var id: AudioDeviceID
        public var uid: String
        public var name: String
    }

    /// Audio devices with input channels.
    public static func inputDevices() -> [InputDevice] {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDevices,
                                              mScope: kAudioObjectPropertyScopeGlobal,
                                              mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size) == noErr else { return [] }
        var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &ids) == noErr else { return [] }
        return ids.compactMap { id in
            guard inputChannels(id) > 0, let uid = string(id, kAudioDevicePropertyDeviceUID),
                  let name = string(id, kAudioObjectPropertyName) else { return nil }
            return InputDevice(id: id, uid: uid, name: name)
        }
    }

    public static func deviceID(forUID uid: String) -> AudioDeviceID? {
        inputDevices().first { $0.uid == uid }?.id
    }

    private static func inputChannels(_ id: AudioDeviceID) -> Int {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreamConfiguration,
                                              mScope: kAudioDevicePropertyScopeInput, mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size) == noErr, size > 0 else { return 0 }
        let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, raw) == noErr else { return 0 }
        let list = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
        return list.reduce(0) { $0 + Int($1.mNumberChannels) }
    }

    private static func string(_ id: AudioDeviceID, _ selector: AudioObjectPropertySelector) -> String? {
        var addr = AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                              mElement: kAudioObjectPropertyElementMain)
        var value: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &value) == noErr, let v = value else { return nil }
        return v.takeRetainedValue() as String
    }
}
