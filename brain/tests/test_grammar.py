"""Planner line grammar (spec 02 sections 2 and 3.1)."""

from __future__ import annotations

import pytest

from palantiri.command import Command, Rejected
from palantiri.elements import ElementTable
from palantiri.grammar import CANNOT_DRAW, LineParser, clean_line, parse_line, quote, resolve_space

W, H = 800, 600


def p(line: str, **kw):
    return parse_line(line, kw.pop("width", W), kw.pop("height", H), **kw)


def cmd(line: str, **kw) -> Command:
    r = p(line, **kw)
    assert isinstance(r, Command), r
    return r


def rej(line: str, **kw) -> Rejected:
    r = p(line, **kw)
    assert isinstance(r, Rejected), r
    return r


@pytest.fixture
def table() -> ElementTable:
    return ElementTable("t1", 3, W, H, [
        {"n": 7, "role": "AXTextField", "x": 10, "y": 10, "w": 100, "h": 20, "title": "Name"},
        {"n": 12, "role": "AXButton", "x": 0, "y": 0, "w": 400, "h": 400, "title": "Big", "enabled": False},
        {"n": 3, "role": "AXButton", "x": 500, "y": 500, "w": 40, "h": 20, "label": "Send"},
    ], False)


# --------------------------------------------------------------------------- cleaning


@pytest.mark.parametrize("line,want", [
    ("  click 1 2  ", "click 1 2"),
    ("- click 1 2", "click 1 2"),
    ("* click 1 2", "click 1 2"),
    ("• click 1 2", "click 1 2"),
    ("> click 1 2", "click 1 2"),
    (">> click 1 2", "click 1 2"),
    ("1. click 1 2", "click 1 2"),
    ("2) click 1 2", "click 1 2"),
    ("`click 1 2`", "click 1 2"),
    ("click(10, 20)", "click 10, 20"),
    ("click(10, 20);", "click 10, 20"),
    ("say(“hi”)", 'say "hi"'),
    ("type ‘x’", "type 'x'"),
])
def test_clean_line(line, want):
    assert clean_line(line) == want


def test_only_one_decoration_removed():
    assert clean_line("- - click 1 2") == "- click 1 2"


# --------------------------------------------------------------------------- ignored lines


@pytest.mark.parametrize("line", [
    "", "   ", "# heading", "// comment", "I will click the button", "Let me look", "hello world",
    "Move the mouse to the button", "Type the query into the box", "Press the big button",
    "Click on the button", "Wait for the page", "Say hello", "Open Safari", "Done.",
    "move the mouse", "click the button", "double it", "click", "Answer the question",
    "```", "```python", "```json", "Focus the field", "Ink something", "clicked 10 20",
])
def test_ignored(line):
    assert p(line) is None


def test_capitalised_valid_command_parses():
    c = cmd("Click 10 20")
    assert c.raw == "click 10 20" and c.as_written == "Click 10 20"
    assert cmd("Press Return").keys == ("return",)


def test_capitalised_out_of_bounds_is_still_rejected():
    assert rej("Click 900 20").reason == "point 900,20 outside screenshot"


def test_lowercase_bad_args_rejected():
    assert "quoted" in rej("type the query").reason
    assert rej("wait soon").reason.startswith("usage")


# --------------------------------------------------------------------------- acting verbs


def test_move_click_double():
    assert cmd("move 5 6").raw == "move 5 6"
    c = cmd("click 10 20")
    assert (c.verb, c.x, c.y, c.button, c.count) == ("click", 10, 20, "left", 1)
    assert cmd("double 3 4").verb == "double"
    assert cmd("doubleclick 3 4").verb == "double"
    assert cmd("dblclick 3,4").raw == "double 3 4"
    assert cmd("hover 1 1").verb == "move"
    assert cmd("mouse_move 1 1").verb == "move"


def test_click_options_any_order():
    c = cmd("click 10 20 x3 middle")
    assert (c.button, c.count, c.raw) == ("middle", 3, "click 10 20 middle x3")
    assert cmd("click 10,20,right").button == "right"
    assert rej("click 10 20 triple").reason == "unknown click option 'triple'"
    assert rej("click 10 20 x4").reason == "unknown click option 'x4'"


def test_rightclick_alias_forces_right():
    c = cmd("rightclick 10 20")
    assert c.verb == "click" and c.button == "right" and c.raw == "click 10 20 right"
    assert cmd("right_click 10 20 left").button == "right"


def test_numbers():
    assert cmd("click 10.4 20.5").raw == "click 10 21"
    assert cmd("click 10 , 20").raw == "click 10 20"
    assert "out of range" in rej("click 99999999999 1").reason
    assert rej("click -1 5").reason == "point -1,5 outside screenshot"


def test_bounds():
    assert isinstance(p("click 799 599"), Command)
    assert rej("click 800 0").reason == "point 800,0 outside screenshot"
    assert rej("click 0 600").reason == "point 0,600 outside screenshot"
    # unknown frame: only non-negative
    assert isinstance(parse_line("click 5000 5000", 0, 0), Command)
    assert isinstance(parse_line("click -1 0", None, None), Rejected)


def test_drag_scroll():
    c = cmd("drag 1 2 3 4")
    assert (c.x, c.y, c.x2, c.y2) == (1, 2, 3, 4)
    assert rej("drag 1 2 900 4").reason.startswith("point 900,4")
    s = cmd("scroll 10 10 0 -5000")
    assert (s.dx, s.dy) == (0, -5000)
    assert rej("scroll 900 10 0 1").reason.startswith("point")


def test_type():
    c = cmd('type "hello\\nworld \\"x\\" \\q"')
    assert c.text == 'hello\nworld "x" \\q'
    assert c.raw == 'type "hello\\nworld \\"x\\" \\\\q"'
    assert cmd("write 'a'").verb == "type"
    assert cmd('type: "a"').text == "a"
    assert rej('type ""').reason == "type text is empty"
    assert "2000" in rej('type "' + "a" * 2001 + '"').reason
    assert isinstance(p('type "' + "a" * 2000 + '"'), Command)
    assert rej('type "abc').reason == "unterminated quoted string"
    assert rej("type 'abc\"").reason == "unterminated quoted string"


def test_press():
    assert cmd("press cmd+shift+t").keys == ("cmd", "shift", "t")
    assert cmd("press cmd + shift + t").raw == "press cmd+shift+t"
    assert cmd("press Enter").keys == ("return",)
    assert cmd("key esc").keys == ("escape",)
    assert cmd("hotkey ctrl+alt+del").keys == ("control", "option", "forwarddelete")
    assert cmd("press cmd++").keys == ("cmd", "+")
    assert cmd("press return then tab").keys == ("return",)   # first token only
    assert cmd("press ,").keys == (",",)
    assert cmd("press cmd+,").keys == ("cmd", ",")
    assert rej("press cmd+bogus").reason == "unknown key in 'cmd+bogus'"
    assert rej("press +").reason.startswith("unknown key")
    assert rej("press cmd+").reason.startswith("unknown key")
    assert cmd("press delete", platform="windows").keys == ("forwarddelete",)
    assert cmd("press delete").keys == ("delete",)


def test_hold_release():
    assert cmd("hold shift").keys == ("shift",)
    assert cmd("release shift").verb == "release"
    assert cmd("release all").release_all
    h = cmd("hold mouse")
    assert h.mouse and h.button == "left" and h.raw == "hold mouse"
    assert cmd("hold mouse right").raw == "hold mouse right"
    assert cmd("release mouse").mouse
    assert isinstance(p("hold mouse sideways"), Rejected)
    assert rej("hold banana").reason.startswith("unknown key")


def test_wait():
    assert cmd("wait 500").ms == 500
    assert cmd("sleep 0").ms == 0
    assert cmd("wait 10000").ms == 10000
    assert rej("wait 10001").reason.startswith("wait must be")
    assert rej("wait -1").reason.startswith("wait must be")


def test_inspect_copy():
    i = cmd("inspect -10 5 100 50")   # x/y not bounds-checked
    assert (i.x, i.y, i.w, i.h) == (-10, 5, 100, 50)
    assert rej("inspect 1 1 0 5").reason.endswith("> 0")
    c = cmd("copy 1 1 8 8")
    assert c.verb == "copy"
    assert "at least 8" in rej("copy 1 1 7 8").reason
    assert rej("copy 900 1 10 10").reason.startswith("point")


def test_open():
    assert cmd('open "Safari"').text == "Safari"
    assert cmd('open "https://example.com/a?b=1"').raw == 'open "https://example.com/a?b=1"'
    assert rej('open "ftp://x"').reason.startswith("open_scheme_refused")
    assert rej('open "https://exa mple.com"').reason.startswith("open_invalid_url")
    assert "200" in rej('open "' + "a" * 201 + '"').reason
    assert rej("open safari").reason.startswith("open needs")


def test_say_note_done():
    assert cmd('say: "hi"').text == "hi"
    assert cmd("note 'remember'").raw == 'note "remember"'
    d = cmd("done")
    assert d.text == "done" and d.raw == 'done "done"'
    assert cmd('finish "all set"').text == "all set"
    assert cmd('done ""').text == "done"
    assert isinstance(p("say hello"), Rejected)


def test_task():
    a = cmd('task add "Buy milk"')
    assert (a.op, a.text) == ("add", "Buy milk")
    assert cmd("task activate 3").task_id == 3
    assert cmd('task done "42"').task_id == 42
    assert rej("task frob 1").reason == "task needs add|activate|done"
    assert rej('task add ""').reason == "task add needs a title"
    assert "18 digits" in rej("task done 1234567890123456789").reason
    assert rej("task").reason == "task needs add|activate|done"


def test_point_instruction():
    c = cmd('point "the blue button"')
    assert c.verb == "point" and c.text == "the blue button"
    assert "200" in rej('point "' + "a" * 201 + '"').reason


def test_point_at():
    c = cmd('point 10 20 "Here"')
    assert (c.verb, c.x, c.y, c.label, c.raw) == ("point_at", 10, 20, "Here", 'point 10 20 "Here"')
    assert cmd("point 10 20").label is None
    assert cmd('point 1 1 "a\\n  b"').label == "a b"
    assert "120" in rej('point 1 1 "' + "a" * 121 + '"').reason


# --------------------------------------------------------------------------- element verbs


def test_element_verbs(table):
    c = cmd("press #7", table=table)
    assert (c.verb, c.element_n, c.table, c.raw) == ("el_press", 7, "t1", "press #7")
    assert c.element["title"] == "Name"
    assert cmd("click #7", table=table).verb == "el_press"
    t = cmd('type #7: "Jev"', table=table)
    assert (t.verb, t.text, t.raw, t.as_written) == ("el_type", "Jev", 'type #7 "Jev"', 'type #7: "Jev"')
    assert cmd("type #7 'x'", table=table).text == "x"
    assert cmd("focus #7", table=table).verb == "el_focus"
    pt = cmd("point #3", table=table)
    assert (pt.verb, pt.label, pt.raw) == ("el_point", "Send", 'point #3 "Send"')
    assert cmd('point #3 "Click it"', table=table).label == "Click it"


def test_element_validation(table):
    assert rej("press #7").reason == "no element table this turn; use coordinates"
    assert rej("press #99", table=table).reason == "no element #99 in the table"
    assert rej("press #12", table=table).reason == "element #12 is disabled"
    assert rej('type #12 "x"', table=table).reason == "element #12 is disabled"
    assert cmd("focus #12", table=table).verb == "el_focus"
    assert cmd("point #12", table=table).verb == "el_point"
    assert rej("press #0", table=table).reason.startswith("element number")
    assert rej("press #1234567", table=table).reason.startswith("element number")
    assert rej("press #100001", table=table).reason.startswith("element number")


def test_element_press_takes_no_options(table):
    msg = "press #N takes no options; use coordinates for right or multiple clicks"
    assert rej("press #7 twice", table=table).reason == msg
    assert rej("click #7 right", table=table).reason == msg
    assert rej("rightclick #7", table=table).reason == msg


def test_element_prose_when_capitalised(table):
    assert p("Focus the search field", table=table) is None
    assert p("Type something here", table=table) is None


def test_point_snaps_to_smallest_element(table):
    c = cmd("point 50 15", table=table)       # inside #7 and the bigger #12
    assert (c.verb, c.element_n, c.label, c.raw, c.as_written) == (
        "el_point", 7, "Name", 'point #7 "Name"', "point 50 15")
    c = cmd('point 50 15 "Type here"', table=table)
    assert c.label == "Type here"
    assert cmd("point 700 100", table=table).verb == "point_at"


def test_point_snap_tie_goes_to_lowest_n():
    t = ElementTable("t", 1, W, H, [
        {"n": 5, "role": "AXButton", "x": 0, "y": 0, "w": 10, "h": 10},
        {"n": 2, "role": "AXButton", "x": 0, "y": 0, "w": 10, "h": 10},
    ], False)
    assert cmd("point 1 1", table=t).element_n == 2


# --------------------------------------------------------------------------- norm1000


def test_norm1000_conversion():
    c = cmd("click 500 1000", space="norm1000")
    assert (c.x, c.y, c.raw, c.as_written) == (400, 599, "click 400 599", "click 500 1000")
    assert cmd("click 0 0", space="norm1000").raw == "click 0 0"
    assert cmd("click 1000 1000", space="norm1000").point == (799, 599)
    assert rej("click 1001 5", space="norm1000").reason == "point 1001,5 outside screenshot"
    i = cmd("inspect 100 100 500 500", space="norm1000")
    assert (i.x, i.y, i.w, i.h) == (80, 60, 400, 300)
    s = cmd("scroll 500 500 0 300", space="norm1000")
    assert (s.dx, s.dy) == (0, 300)          # amounts are not converted


def test_norm1000_needs_frame():
    with pytest.raises(ValueError):
        parse_line("click 1 1", 0, 0, space="norm1000")
    with pytest.raises(ValueError):
        LineParser(0, 0, space="norm1000")
    with pytest.raises(ValueError):
        parse_line("click 1 1", 10, 10, space="weird")


def test_norm1000_draw():
    b = cmd("box 900 900 100 100", space="norm1000", can_draw=True)
    assert (b.x, b.y, b.w, b.h) == (720, 540, 80, 60)
    assert "past" in rej("box 900 900 200 200", space="norm1000", can_draw=True).reason
    c = cmd("circle 500 500 100", space="norm1000")
    assert c.r == 70                          # mean of 800 and 600 = 700
    assert "different" in rej("line 0 0 1 0", space="norm1000", width=100, height=100, can_draw=True).reason
    pen = cmd("pen 0 0 500 0", space="norm1000", can_draw=True)
    assert pen.points == [(400, 0)]
    assert "dot" in rej("pen 0 0 1 0", space="norm1000", width=100, height=100, can_draw=True).reason


def test_resolve_space():
    assert resolve_space("pixels", "gemini-2.5") == "pixels"
    assert resolve_space("norm1000", "gpt") == "norm1000"
    assert resolve_space("auto", "google/gemini-2.5-flash") == "norm1000"
    assert resolve_space("auto", "qwen/qwen3-vl") == "norm1000"
    assert resolve_space("auto", "qwen3-vl:8b") == "norm1000"
    assert resolve_space("auto", "openrouter/qwen/qwen3-vl-235b") == "norm1000"
    assert resolve_space("auto", "qwen3-vlx") == "pixels"
    assert resolve_space("auto", "claude-opus") == "pixels"


# --------------------------------------------------------------------------- drawing


def test_legacy_shapes_without_draw():
    assert cmd("circle 10 10 5").verb == "circle"
    assert cmd("arrow 1 1 50 50").verb == "arrow"
    assert cmd("highlight 1 1 50 50").verb == "highlight"
    assert cmd("clear").verb == "clear"
    for line in ['circle 10 10 5 "x"', "box 1 1 50 50", "arrow 1 1 50 50 straight", "circle 10 10 5 red",
                 'label 10 10 "hi"']:
        assert rej(line).reason == CANNOT_DRAW, line


def test_draw_shapes():
    b = cmd('rect 1 2 30 40 "hi" @a red keep', can_draw=True)
    assert (b.verb, b.label, b.options) == ("box", "hi", {"id": "a", "color": "red", "keep": True})
    assert b.raw == 'box 1 2 30 40 "hi" @a color=red keep'
    assert cmd("oval 1 1 5 5", can_draw=True).verb == "ellipse"
    assert cmd("box 1 1 5 5 id=x-1 color=#FF000080 width=3", can_draw=True).options == {
        "id": "x-1", "color": "#FF000080", "width": 3}
    assert "alpha" in rej("box 1 1 5 5 #FF000010", can_draw=True).reason
    assert "past" in rej("box 790 1 20 5", can_draw=True).reason
    assert "radius" in rej("circle 1 1 0", can_draw=True).reason
    assert "radius" in rej("circle 1 1 801", can_draw=True).reason
    assert "different" in rej("line 1 1 1 1", can_draw=True).reason
    assert rej("box 1 1 5 5 sparkly", can_draw=True).reason == "unknown draw option 'sparkly'"
    assert "no speed" in rej("box 1 1 5 5 speed=fast", can_draw=True).reason
    assert cmd("arrow 1 1 9 9 straight", can_draw=True).options == {"straight": True}


def test_draw_stroke_pen():
    s = cmd("polyline 1 1 10 10 20 5", can_draw=True)
    assert s.verb == "stroke" and s.points == [(1, 1), (10, 10), (20, 5)]
    assert isinstance(p("stroke 1 1", can_draw=True), Rejected)
    assert isinstance(p("stroke " + " ".join(["1 1"] * 49), can_draw=True), Rejected)
    pen = cmd("pen 10 10 5 0 0 5 speed=slow", can_draw=True)
    assert pen.points == [(5, 0), (0, 5)] and pen.options["speed"] == 300
    assert cmd("highlighter 10 10 5 0", can_draw=True).verb == "marker"
    assert rej("pen 10 10 900 0", can_draw=True).reason.startswith("point")
    assert "dot" in rej("pen 10 10 0 0", can_draw=True).reason
    assert "speed" in rej("pen 10 10 1 1 speed=9000", can_draw=True).reason


def test_draw_step_label_card_text():
    s = cmd('badge 2 10 10 "first"', can_draw=True)
    assert (s.verb, s.count, s.label) == ("step", 2, "first")
    assert "1 to 99" in rej("step 100 10 10", can_draw=True).reason
    lb = cmd('label 10 10 "Search" icon=magnifyingglass', can_draw=True)
    assert lb.text == "Search" and lb.options["icon"] == "magnifyingglass"
    assert "apple.logo" in rej('label 10 10 "x" icon=apple.logo', can_draw=True).reason
    assert "no icon" in rej('text 10 10 "x" icon=star', can_draw=True).reason
    c = cmd('callout 10 10 "line one\\nsee [docs](https://x.com)"', can_draw=True)
    assert c.verb == "card" and c.text == "line one\nsee docs"
    assert "600" in rej('card 1 1 "' + "a" * 601 + '"', can_draw=True).reason
    assert "120" in rej('label 1 1 "' + "a" * 121 + '"', can_draw=True).reason
    assert isinstance(p("label 10 10", can_draw=True), Rejected)


@pytest.mark.parametrize("text", [
    "Enter your password", "type your PIN", "the verification code", "your one-time code",
    "2FA code here", "SMS code", "login code", "authentication code",
])
def test_drawn_text_never_asks_for_secrets(text):
    assert "password" in rej(f'label 1 1 "{text}"', can_draw=True).reason
    assert "password" in rej(f'card 1 1 "{text}"', can_draw=True).reason


def test_draw_element_forms(table):
    b = cmd('box #3 "Send"', table=table, can_draw=True)
    assert (b.x, b.y, b.w, b.h, b.element_n, b.raw) == (500, 500, 40, 20, 3, 'box #3 "Send"')
    a = cmd("arrow #3", table=table, can_draw=True)
    assert (a.x2, a.y2) == (520, 510)
    assert cmd("step 1 #3", table=table, can_draw=True).element_n == 3
    assert rej("box #3", can_draw=True).reason.startswith("no element table")
    assert rej("circle #3", table=table).reason == CANNOT_DRAW   # element forms are not legacy
    assert cmd("box #12", table=table, can_draw=True).element_n == 12   # disabled is fine for drawing


def test_erase_clear_ink():
    assert cmd("erase @a", can_draw=True).options == {"id": "a"}
    assert cmd("eraser 1 1 10 10", can_draw=True).verb == "erase"
    assert isinstance(p("clear now"), Rejected)
    assert cmd("ink circle 10 10 5").verb == "circle"
    assert cmd("ink rect 1 1 5 5", can_draw=True).verb == "box"
    assert rej("ink blob 1 2").reason.startswith("ink needs a shape")
    assert p("Ink blob 1 2") is None


def test_answer():
    a = cmd('answer "## Title\\n1. one"', can_draw=True)
    assert a.text == "## Title\n1. one"
    assert cmd("answer the capital is Paris", can_draw=True).text == "the capital is Paris"
    assert cmd('answer 10 10 "x"', can_draw=True).point == (10, 10)
    assert "4000" in rej('answer "' + "a" * 4001 + '"', can_draw=True).reason
    assert p("Answer the question") is None


# --------------------------------------------------------------------------- fences, quoting


def test_fences():
    assert cmd("```click 1 2```").raw == "click 1 2"
    assert p("```python") is None
    assert p("```") is None
    assert p("```click") is None   # a verb, not a language tag: parsed (and click with no numbers is prose)


def test_quote():
    assert quote('a"b\\c\nd\te') == '"a\\"b\\\\c\\nd\\te"'


# --------------------------------------------------------------------------- LineParser


def test_line_parser_incremental():
    lp = LineParser(W, H)
    assert lp.feed("cli") == []
    assert lp.feed("ck 1 ") == []
    out = lp.feed("2\nsay \"hi\"\nI think\n")
    assert [c.raw for c in out] == ["click 1 2", 'say "hi"']
    assert [c.index for c in out] == [1, 2]
    assert lp.prose == ["I think"]
    assert lp.feed("done") == []
    (last,) = lp.flush()
    assert last.verb == "done" and last.index == 3
    assert lp.flush() == []


def test_line_parser_rejected_counted_and_crlf():
    lp = LineParser(W, H)
    out = lp.feed("click 900 1\r\nwait 5\r\n")
    assert isinstance(out[0], Rejected) and out[0].index == 1
    assert out[1].ms == 5 and out[1].index == 2


def test_line_parser_fences_and_prose():
    lp = LineParser(W, H)
    out = lp.feed("```\nclick 1 2\n```\nSure, here you go\n# comment\n\n")
    assert [c.raw for c in out] == ["click 1 2"]
    assert lp.prose == ["Sure, here you go", "# comment"]
    assert lp.in_fence is False
    for i in range(7):
        lp.feed(f"prose {i}\n")
    assert len(lp.recent_prose) == 5


def test_line_parser_flush_blank():
    lp = LineParser(W, H)
    lp.feed("click 1 2\n   ")
    assert lp.flush() == []


def test_line_parser_uses_table_and_space(table):
    lp = LineParser(W, H, table=table)
    (c,) = lp.feed("press #7\n")
    assert c.verb == "el_press"
    lp = LineParser(W, H, space="norm1000")
    (c,) = lp.feed("move 500 500\n")
    assert c.raw == "move 400 300"
