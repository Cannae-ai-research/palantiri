import Foundation

// First-run onboarding as a pure state machine (spec 06 §24.1, spec 07 §5.1).

public enum OnboardingStep: Int, CaseIterable, Comparable, Sendable {
    case agent, permissions, voice, transcriber, practice

    public static func < (a: Self, b: Self) -> Bool { a.rawValue < b.rawValue }

    /// Key persisted in user defaults (`onboardingStep`).
    public var key: String {
        switch self {
        case .agent: return "agent"
        case .permissions: return "permissions"
        case .voice: return "voice"
        case .transcriber: return "transcriber"
        case .practice: return "practice"
        }
    }

    public init?(key: String) {
        guard let s = Self.allCases.first(where: { $0.key == key }) else { return nil }
        self = s
    }

    /// Tab number 1...3, or nil for practice ("Practice, optional").
    public var tab: Int? {
        switch self {
        case .agent: return 1
        case .permissions: return 2
        case .voice, .transcriber: return 3
        case .practice: return nil
        }
    }

    /// "Step k of 3", or "Practice, optional".
    public var position: String { tab.map { "Step \($0) of 3" } ?? "Practice, optional" }

    /// Gates must be passed by Continue; Skip never passes one.
    public var isGate: Bool { self == .permissions }
}

/// What the flow reads fresh on every move.
public struct OnboardingFacts: Equatable, Sendable {
    /// Accepted consent covers every current recipient.
    public var consentCovered: Bool
    /// Accessibility, Screen Recording and Microphone are all granted.
    public var permissionsGranted: Bool
    public init(consentCovered: Bool, permissionsGranted: Bool) {
        self.consentCovered = consentCovered; self.permissionsGranted = permissionsGranted
    }
}

public struct OnboardingFlow: Equatable, Sendable {
    public private(set) var step: OnboardingStep = .agent
    public private(set) var seen: Set<OnboardingStep> = [.agent]
    public private(set) var finished = false

    public init() {}

    public var canGoBack: Bool { step != .agent && !finished }
    public var canSkip: Bool { (step == .agent || step == .voice || step == .transcriber) && !finished }

    public func canContinue(_ f: OnboardingFacts) -> Bool {
        switch step {
        case .practice: return canFinish(f)
        default: return true
        }
    }

    public func canEnter(_ s: OnboardingStep, _ f: OnboardingFacts) -> Bool {
        true
    }

    /// Whether anything may leave the Mac yet.
    public func maySend(_ f: OnboardingFacts) -> Bool {
        step > .agent
    }

    public func canFinish(_ f: OnboardingFacts) -> Bool {
        seen.contains(.permissions)
    }

    /// Continue. Returns false when refused.
    @discardableResult
    public mutating func next(_ f: OnboardingFacts) -> Bool {
        guard !finished, canContinue(f) else { return false }
        guard let nextStep = OnboardingStep(rawValue: step.rawValue + 1) else {
            finished = true
            return true
        }
        guard canEnter(nextStep, f) else { return false }
        if nextStep == .permissions && f.permissionsGranted {
            seen.insert(.permissions)
            move(to: .voice)
        } else {
            move(to: nextStep)
        }
        return true
    }

    @discardableResult
    public mutating func back() -> Bool {
        guard canGoBack, let prev = OnboardingStep(rawValue: step.rawValue - 1) else { return false }
        step = prev
        return true
    }

    /// The next gate after the current step, else practice.
    public var skipTarget: OnboardingStep {
        OnboardingStep.allCases.first { $0 > step && $0.isGate } ?? .practice
    }

    @discardableResult
    public mutating func skip(_ f: OnboardingFacts) -> Bool {
        guard canSkip else { return false }
        let target = skipTarget
        guard canEnter(target, f) else { return false }
        move(to: target)
        return true
    }

    /// A fresh flow advanced with `next` until it reaches `savedKey` or is refused.
    public static func resume(savedKey: String?, facts: OnboardingFacts) -> OnboardingFlow {
        var flow = OnboardingFlow()
        guard let key = savedKey, let target = OnboardingStep(key: key) else { return flow }
        while flow.step < target, !flow.finished {
            if !flow.next(facts) { break }
        }
        return flow
    }

    private mutating func move(to s: OnboardingStep) {
        step = s
        seen.insert(s)
    }
}

/// Row state on the permissions page: granted rows are done, the first missing
/// one is current, the rest wait.
public enum PermissionRowState: Sendable, Equatable {
    case done, current, waiting

    public static func rows(_ granted: [Bool]) -> [PermissionRowState] {
        var foundCurrent = false
        return granted.map { g in
            if g { return .done }
            if !foundCurrent { foundCurrent = true; return .current }
            return .waiting
        }
    }
}
