import Foundation
import PalantiriCore

func runShortcutTests() {
    test("shortcut parsing and display") {
        equal(Shortcut(combo: "control+space"), Shortcut.talkDefault)
        equal(Shortcut(combo: "rightcmd+shift+space"), Shortcut.openDefault)
        equal(Shortcut(combo: "cmd+a+b"), nil)
        equal(Shortcut(combo: "shift"), nil)
        equal(Shortcut.talkDefault.display, "⌃Space")
        equal(Shortcut.openDefault.display, "⇧⌘Space")
        equal(Shortcut.talkFallback.spoken, "Control and Shift and Space")
        equal(Shortcut(combo: "option+k")?.display, "⌥K")
        equal(Shortcut(keyCode: 105, modifiers: []).display, "F13")
        equal(Shortcut.talkDefault.carbonModifiers, 0x1000)
        equal(ShortcutModifiers(eventFlags: 0x120000), [.shift, .command])
    }
    test("conflict rules") {
        check(ShortcutRules.check(Shortcut(keyCode: 53, modifiers: []))!.isBlocking)
        check(ShortcutRules.check(Shortcut(combo: "shift+k")!)!.isBlocking)
        check(ShortcutRules.check(Shortcut(keyCode: 96, modifiers: [])) == nil, "F5 alone is fine")
        equal(ShortcutRules.check(Shortcut(combo: "cmd+space")!), .blocking("⌘Space is used by macOS for Spotlight."))
        check(ShortcutRules.check(Shortcut.openDefault, others: [Shortcut.openDefault])!.isBlocking)
        check(!(ShortcutRules.check(Shortcut.talkDefault)!.isBlocking))
        check(ShortcutRules.check(Shortcut.talkFallback) == nil)
    }
    test("input source hotkeys") {
        equal(InputSourceHotkeys.held(symbolicHotkeys: nil, keyboardSources: 1), [])
        equal(InputSourceHotkeys.held(symbolicHotkeys: nil, keyboardSources: 2), ShortcutRules.inputSourceDefaults)
        let custom: [String: Any] = [
            "60": ["enabled": false],
            "61": ["enabled": true, "value": ["parameters": [32, 49, 0x100000]]],
        ]
        equal(InputSourceHotkeys.held(symbolicHotkeys: custom, keyboardSources: 2), [Shortcut(combo: "cmd+space")!])
        equal(InputSourceHotkeys.talkDefault(held: ShortcutRules.inputSourceDefaults), Shortcut.talkFallback)
        equal(InputSourceHotkeys.keyboardSourceCount([["InputSourceKind": "Keyboard Layout"], ["InputSourceKind": "Non Keyboard Input Method"]]), 1)
    }
}
