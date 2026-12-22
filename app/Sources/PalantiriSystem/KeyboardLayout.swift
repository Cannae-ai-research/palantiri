import Carbon
import CoreGraphics
import Foundation

/// A key code plus the modifier flags needed to produce a character.
public struct KeyStroke: Equatable, Sendable {
    public var code: CGKeyCode
    public var flags: UInt64
    public init(code: CGKeyCode, flags: UInt64) { self.code = code; self.flags = flags }
}

/// Maps characters to key strokes for the user's current keyboard layout
/// (spec 06 section 17). Virtual key codes are physical positions: on AZERTY
/// code 0 types "q", so `press cmd+a` must look the character up here.
///
/// Text Input Source calls must run on the main thread; the table is built
/// there and read from any thread under a lock.
public final class KeyboardLayout: @unchecked Sendable {
    public static let shared = KeyboardLayout()

    private let lock = NSLock()
    private var table: [Character: KeyStroke] = [:]
    private var layoutID: String?
    private var warmed = false
    private var observer: NSObjectProtocol?

    private init() {
        observer = DistributedNotificationCenter.default().addObserver(
            forName: NSNotification.Name(kTISNotifySelectedKeyboardInputSourceChanged as String),
            object: nil, queue: .main
        ) { [weak self] _ in self?.refresh() }
        if Thread.isMainThread { refresh() }
    }

    /// Builds the table now (call on session start). Safe from any thread.
    public func warmUp() {
        if Thread.isMainThread { refresh() } else { DispatchQueue.main.sync { self.refresh() } }
    }

    /// Stroke for a single character in the current layout, or nil.
    public func stroke(for ch: Character) -> KeyStroke? {
        lock.lock()
        let ready = warmed
        lock.unlock()
        if !ready { warmUp() }
        lock.lock(); defer { lock.unlock() }
        return table[Character(ch.lowercased())]
    }

    /// Resolves a canonical key name: single characters go through the layout,
    /// named keys use their fixed code with no extra flags.
    public func resolveStroke(_ key: String) -> KeyStroke? {
        // Never fall back to ANSI positions for characters: that types the
        // wrong key on other layouts.
        if key.count == 1, let ch = key.first { return stroke(for: ch) }
        guard let code = KeyNames.code(key) else { return nil }
        return KeyStroke(code: code, flags: 0)
    }

    // MARK: building (main thread)

    private func refresh() {
        dispatchPrecondition(condition: .onQueue(.main))
        guard let src = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue() else {
            lock.lock(); table = [:]; layoutID = nil; warmed = true; lock.unlock()
            return
        }
        let id = Self.stringProperty(src, kTISPropertyInputSourceID)
        lock.lock()
        let same = id == layoutID && !table.isEmpty
        lock.unlock()
        if same { return }
        var built = Self.buildTable(src)
        if let ascii = TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue() {
            for (ch, s) in Self.buildTable(ascii) where built[ch] == nil { built[ch] = s }
        }
        lock.lock()
        table = built
        layoutID = id
        warmed = true
        lock.unlock()
    }

    private static func stringProperty(_ src: TISInputSource, _ key: CFString) -> String? {
        guard let p = TISGetInputSourceProperty(src, key) else { return nil }
        return Unmanaged<CFString>.fromOpaque(p).takeUnretainedValue() as String
    }

    private static func buildTable(_ src: TISInputSource) -> [Character: KeyStroke] {
        guard let p = TISGetInputSourceProperty(src, kTISPropertyUnicodeKeyLayoutData) else { return [:] }
        let data = Unmanaged<CFData>.fromOpaque(p).takeUnretainedValue() as Data
        var out: [Character: KeyStroke] = [:]
        let kbdType = UInt32(LMGetKbdType())
        // Carbon modifier state is (modifiers >> 8): shift 0x02, option 0x08.
        let layers: [(carbon: UInt32, flags: UInt64)] = [(0, 0), (0x02, 0x20000), (0x08, 0x80000), (0x0A, 0xA0000)]
        let main: [UInt16] = Array(0...50) + [93, 94]
        let aux: [UInt16] = Array(65...127)
        data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress?.assumingMemoryBound(to: UCKeyboardLayout.self) else { return }
            for codes in [main, aux] {
                for layer in layers {
                    for code in codes {
                        var dead: UInt32 = 0
                        var chars = [UniChar](repeating: 0, count: 4)
                        var len = 0
                        let status = UCKeyTranslate(base, code, UInt16(kUCKeyActionDown), layer.carbon, kbdType,
                                                    OptionBits(kUCKeyTranslateNoDeadKeysBit), &dead, 4, &len, &chars)
                        guard status == noErr, len == 1, chars[0] >= 0x20, chars[0] != 0x7F else { continue }
                        guard let scalar = Unicode.Scalar(chars[0]) else { continue }
                        let ch = Character(String(Character(scalar)).lowercased())
                        if out[ch] == nil { out[ch] = KeyStroke(code: CGKeyCode(code), flags: layer.flags) }
                    }
                }
            }
        }
        return out
    }
}
