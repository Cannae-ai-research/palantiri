import CoreGraphics
import Foundation

// The seams between the session (S1) and the system layer (S2). The session
// depends only on these protocols, so either side can be tested alone.

public protocol FrameSource: AnyObject {
    /// Called on a background queue for every frame worth sending (changed, or heartbeat).
    var onFrame: ((CapturedFrame) -> Void)? { get set }
    /// Full display (targetPID nil) or Private mode bound to one app (fails closed).
    func start(display: CGDirectDisplayID?, targetPID: pid_t?) async throws
    func stop()
    var latest: CapturedFrame? { get }
    /// Displays in `session.create` order (the capture display first).
    func displays() -> [DisplayInfo]
}

public protocol CommandExecutor: AnyObject {
    /// Runs one line in order. Never posts input in dry-run or guide.
    func execute(_ cmd: WireCommand, mode: Mode, frame: CapturedFrame?, table: ElementTablePayload?) async -> CommandResult
    /// Lets go of every key and button this executor pressed.
    func releaseAll()
    /// Keys and buttons currently held down by Palantiri (wire names: cmd, shift, mouse_left, ...).
    var held: [String] { get }
}

public protocol ElementReader: AnyObject {
    /// A numbered table for the app that receives input, in frame pixels, or nil.
    func table(for frame: CapturedFrame, targetPID: pid_t?) async -> ElementTablePayload?
    /// The focused element of the target (or frontmost) app; never its value.
    func focus(targetPID: pid_t?) -> AXFocusReport?
    /// Which of `typed` the focused text field really holds now, and how its text ends;
    /// nil when no readable text field has focus (a password field never is).
    func check(typed: [String], targetPID: pid_t?) async -> TypedCheck?
    /// Whether a secure (password) field is focused and visible; frames are held while true.
    func secureFieldFocused(targetPID: pid_t?) -> Bool
}

public protocol InputWatcher: AnyObject {
    /// The user moved the mouse or typed while Palantiri was acting.
    var onTakeover: (() -> Void)? { get set }
    /// Esc pressed twice within 1 s: stop everything.
    var onEscapeTwice: (() -> Void)? { get set }
    /// Set while Palantiri posts its own events, so they are not taken as takeover.
    var acting: Bool { get set }
    func start()
    func stop()
}
