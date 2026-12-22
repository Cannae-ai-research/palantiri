import Foundation
import PalantiriCore

func runCommandTests() {
    func p(_ s: String, _ w: Int? = 1280, _ h: Int? = 831) -> ParseOutcome? { CommandParser.parse(s, width: w, height: h) }
    func c(_ s: String) -> ParsedCommand? { p(s)?.command }

    test("keys") {
        equal(KeyTable.canonical("Enter"), "return")
        equal(KeyTable.canonical("⌘"), "cmd")
        equal(KeyTable.code("return"), 36); equal(KeyTable.code("escape"), 53); equal(KeyTable.code("+"), 24)
        equal(KeyTable.parseChord("cmd + shift + t"), ["cmd", "shift", "t"])
        equal(KeyTable.parseChord("cmd++"), ["cmd", "+"])
        equal(KeyTable.parseChord("+"), nil)
        equal(KeyTable.parseChord("cmd+bogus"), nil)
        equal(KeyTable.parseChord("cmd+"), nil)
        equal(KeyTable.flag("rightshift"), 0x20000)
    }

    test("acting verbs") {
        equal(c("click 10 20"), .click(x: 10, y: 20, button: .left, count: 1))
        equal(c("click 10, 20 right x2"), .click(x: 10, y: 20, button: .right, count: 2))
        equal(c("rightclick 10 20"), .click(x: 10, y: 20, button: .right, count: 1))
        equal(c("click(10, 20)"), .click(x: 10, y: 20, button: .left, count: 1))
        equal(c("- `click 10.5 20`"), .click(x: 10, y: 20, button: .left, count: 1))
        equal(c("1. double 3 4"), .double(x: 3, y: 4))
        equal(c("dblclick 3 4"), .double(x: 3, y: 4))
        equal(c("drag 1 2 3 4"), .drag(x1: 1, y1: 2, x2: 3, y2: 4))
        equal(c("scroll 5 5 0 120"), .scroll(x: 5, y: 5, dx: 0, dy: 120))
        equal(c("type \u{201C}hi there\u{201D}"), .type("hi there"))
        equal(c(#"type "a\nb \"q\"""#), .type("a\nb \"q\""))
        equal(c("write: 'x'"), .type("x"))
        equal(c("press cmd+t"), .press(["cmd", "t"]))
        equal(c("key return"), .press(["return"]))
        equal(c("hold shift"), .holdKey("shift"))
        equal(c("release all"), .releaseAll)
        equal(c("hold mouse"), .holdMouse(.left))
        equal(c("hold mouse right"), .holdMouse(.right))
        equal(c("release mouse"), .releaseMouse)
        equal(c("wait 500"), .wait(ms: 500))
        equal(c("sleep 10000"), .wait(ms: 10000))
        equal(c("inspect 0 0 100 50"), .inspect(x: 0, y: 0, w: 100, h: 50))
        equal(c("copy 0 0 8 8"), .copy(x: 0, y: 0, w: 8, h: 8))
        equal(c("open \"Safari\""), .open("Safari"))
        equal(c("say \"hi\""), .say("hi"))
        equal(c("done"), .done("done"))
        equal(c("finish \"all set\""), .done("all set"))
        equal(c("task add \"buy milk\""), .taskAdd("buy milk"))
        equal(c("task done 3"), .taskDone("3"))
        equal(c("task activate \"12\""), .taskActivate("12"))
        equal(c("point 5 6 \"here  it is\""), .pointAt(x: 5, y: 6, label: "here it is"))
    }

    test("element verbs") {
        equal(c("press #12"), .elementPress(12))
        equal(c("click #3"), .elementPress(3))
        equal(c("type #7 \"Jev\""), .elementType(7, "Jev"))
        equal(c("focus #2"), .elementFocus(2))
        equal(c("point #4"), .elementPoint(4, label: nil))
        equal(p("rightclick #3"), .rejected("press #N takes no options; use coordinates for right or multiple clicks"))
        equal(p("press #1234567"), .rejected("unknown key in '#1234567'"))
        equal(c("press #12")?.element, 12)
        check(c("press #12")?.isMutating == true)
    }

    test("rejections and prose") {
        equal(p("click 2000 10"), .rejected("point 2000,10 outside screenshot"))
        check(p("click 2000 10", nil, nil)?.command != nil, "no frame size: only non-negative")
        equal(p("click 1 2 sideways"), .rejected("unknown click option"))
        equal(p("type \"open"), .rejected("unterminated quoted string"))
        equal(p("press cmd+bogus"), .rejected("unknown key in 'cmd+bogus'"))
        equal(p("task frob 1"), .rejected("task needs add|activate|done"))
        equal(p("wait 10001"), .rejected("wait needs 0-10000 ms"))
        equal(p("copy 0 0 4 4"), .rejected("copy needs W and H of at least 8"))
        equal(p("type hello"), .rejected("type needs quoted text"))
        equal(p("Move the mouse to the button"), nil)
        equal(p("move the mouse"), nil)
        equal(p("Type the query into the box"), nil)
        equal(p("Click 2000 10"), nil)
        equal(p("I will now open Safari"), nil)
        equal(p(""), nil); equal(p("# comment"), nil); equal(p("// note"), nil)
        equal(p("clicked 1 2"), nil)
    }

    test("drawings and properties") {
        equal(c("circle 10 10 5"), .draw(DrawLine(shape: "circle", numbers: [10, 10, 5])))
        equal(c("ink rect 1 2 3 4"), .draw(DrawLine(shape: "box", numbers: [1, 2, 3, 4])))
        equal(c("clear"), .draw(DrawLine(shape: "clear")))
        equal(c("box #3 \"Save\" keep"), .draw(DrawLine(shape: "box", element: 3, text: "Save", options: ["keep"])))
        equal(p("ink frob 1 2"), .rejected("ink needs a shape (box, circle, arrow, ...)"))
        check(c("circle 10 10 5")!.isShow && c("circle 10 10 5")!.isGuideSafe)
        check(!c("open \"x\"")!.isGuideSafe)
        check(c("wait 5")!.isGuideSafe && !c("wait 5")!.isMutating)
        check(c("inspect 0 0 100 50")!.point! == (50, 25))
        check(c("drag 1 2 3 4")!.point! == (1, 2))
        check(c("say \"x\"")!.point == nil)
    }

    test("streaming parser") {
        var s = StreamingLineParser(width: 100, height: 100)
        var out = s.feed("Sure.\n```text\nclick 1 ")
        equal(out, [])
        out = s.feed("2\n```\nsay \"ok\"")
        equal(out, [.command(.click(x: 1, y: 2, button: .left, count: 1))])
        equal(s.flush(), [.command(.say("ok"))])
        equal(s.prose, ["Sure."])
        var f = StreamingLineParser()
        equal(f.feed("```click 3 4```\n"), [.command(.click(x: 3, y: 4, button: .left, count: 1))])
    }
}
