import Foundation
import PalantiriCore

func runOnboardingTests() {
    let none = OnboardingFacts(consentCovered: false, permissionsGranted: false)
    let consent = OnboardingFacts(consentCovered: true, permissionsGranted: false)
    let all = OnboardingFacts(consentCovered: true, permissionsGranted: true)

    test("onboarding gates") {
        var f = OnboardingFlow()
        check(!f.canGoBack); check(f.canSkip)
        equal(f.skipTarget, .permissions)
        check(!f.maySend(none))
        check(f.next(none)); equal(f.step, .permissions)
        check(!f.canSkip)
        check(f.maySend(none))
        check(f.canFinish(none))
        check(f.next(none)); equal(f.step, .voice)
        check(f.next(none)); equal(f.step, .transcriber)
        check(f.canSkip)
        check(f.back()); equal(f.step, .voice)
        equal(f.skipTarget, .practice)
        check(f.skip(none)); equal(f.step, .practice)
        check(f.canContinue(none))
        check(f.next(none)); check(f.finished)
        check(!f.canGoBack)
    }

    test("granted permissions are skipped and resume works") {
        var f = OnboardingFlow()
        f.next(all)
        equal(f.step, .voice); check(f.seen.contains(.permissions))
        check(f.back()); equal(f.step, .permissions)
        check(f.back()); equal(f.step, .agent)
        equal(OnboardingFlow.resume(savedKey: "voice", facts: consent).step, .voice)
        equal(OnboardingFlow.resume(savedKey: "permissions", facts: consent).step, .permissions)
        equal(OnboardingFlow.resume(savedKey: "share", facts: consent).step, .agent)
        equal(OnboardingFlow.resume(savedKey: "bogus", facts: consent).step, .agent)
        equal(OnboardingStep.permissions.position, "Step 2 of 3")
        equal(OnboardingStep.transcriber.position, "Step 3 of 3")
        equal(OnboardingFlow.resume(savedKey: "transcriber", facts: consent).step, .transcriber)
        equal(OnboardingStep.voice.position, "Step 3 of 3")
        equal(OnboardingStep.practice.position, "Practice, optional")
        equal(PermissionRowState.rows([true, false, false]), [.done, .current, .waiting])
    }
}
