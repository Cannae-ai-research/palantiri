import Foundation
import PalantiriCore

// A tiny self-contained test runner (XCTest is unavailable with the Command Line Tools).

var failures = 0
var checks = 0
var currentTest = ""

func check(_ ok: @autoclosure () -> Bool, _ message: @autoclosure () -> String = "", file: String = #fileID, line: Int = #line) {
    checks += 1
    if !ok() {
        failures += 1
        print("  FAIL [\(currentTest)] \(file):\(line) \(message())")
    }
}

func equal<T: Equatable>(_ a: T, _ b: T, file: String = #fileID, line: Int = #line) {
    check(a == b, "\(a) != \(b)", file: file, line: line)
}

func test(_ name: String, _ body: () throws -> Void) {
    currentTest = name
    do { try body() } catch { failures += 1; print("  FAIL [\(name)] threw \(error)") }
}

let start = Date()
runProtocolTests()
runOwnerTests()
runCommandTests()
runOnboardingTests()
runConsentTests()
runShortcutTests()
runLaunchTests()
runLogRotationTests()
let ms = Int(Date().timeIntervalSince(start) * 1000)
if failures == 0 {
    print("OK: \(checks) checks passed in \(ms) ms")
    exit(0)
} else {
    print("FAILED: \(failures) of \(checks) checks")
    exit(1)
}
