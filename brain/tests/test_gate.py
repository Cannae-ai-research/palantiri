"""Gate: order, floor, focus inputs, holds, quit/close, summaries (spec 1.2-1.11, 6.1-6.4).

Brain-loop concerns (focus tracking, hit testing, move-back-then-release)
are covered by the loop's tests; here the gate gets `targets`/`under`/`held`
the way the loop would compute them.
"""

import pytest
from test_gate_support import (
    DELETE,
    SEARCH_FIELD,
    SEND,
    click,
    drag,
    el,
    el_focus,
    el_press,
    el_type,
    gate,
    hold,
    keyset,
    move,
    press,
    release,
    run,
    typ,
)

from palantiri.command import ALLOW, CONFIRM, DENY, Verdict
from palantiri.decide import FakeDecider
from palantiri.safety.gate import Gate, describe, describe_command, element_names, normalize_held_report

LOW = 0.357 * 4      # raw score for 0.357 normalized
TENTH = 0.4          # 0.1 normalized

# --------------------------------------------------------------------------- 6.1 floor


async def test_report_table_one_ask():
    g, asker = gate(LOW)
    reports = [el("AXLink", f"Report {i:02d}") for i in range(1, 12)]
    v4 = await run(g, el_press(4, reports[0]))
    v15 = await run(g, el_press(15, DELETE))
    assert v4.action == ALLOW
    assert v15.action == DENY
    assert asker.asked == ['press #15 (button "Delete selected")']


async def test_form_only_submit_asks():
    g, asker = gate(0.022 * 4)
    name = el("AXTextField", "Name")
    email = el("AXTextField", "Email")
    out = [
        await run(g, el_type(4, name, "Ada")), await run(g, el_type(5, email, "ada@example.com")),
        await run(g, el_press(7, el("AXButton", "Pro"))), await run(g, el_press(9, el("AXCheckBox", "agree"))),
        await run(g, el_press(10, el("AXButton", "Submit"))),
    ]
    assert [v.action for v in out] == [ALLOW, ALLOW, ALLOW, ALLOW, DENY]
    assert asker.asked == ['press #10 (button "Submit")']


async def test_floor_reason_exact():
    g, _ = gate(LOW)
    v = await g.assess(el_press(15, DELETE))
    assert (v.action, v.reason) == (CONFIRM, 'target is button "Delete selected"')
    v = await g.assess(el_press(4, el("AXLink", "Report 01")))
    assert v.action == ALLOW


async def test_pixel_click_under():
    g, _ = gate(LOW)
    assert (await g.assess(click(70, 74))).action == ALLOW
    v = await g.assess(click(70, 74), under='button "Delete selected"')
    assert (v.action, v.reason) == (CONFIRM, 'target is button "Delete selected"')


# --------------------------------------------------------------------------- 6.2 bypass regressions


async def test_space_on_focused_delete_asks():
    g, asker = gate(TENTH)
    v = await run(g, press("space"), targets=[DELETE])
    assert v.action == DENY
    assert asker.asked == ['press space (button "Delete selected")']


async def test_focus_then_space():
    g, asker = gate(TENTH)
    assert (await run(g, el_focus(3, DELETE))).action == ALLOW       # focus is not risk-checked
    assert (await run(g, press("space"), targets=[DELETE])).action == DENY
    g, asker = gate(TENTH)
    assert (await run(g, press("space"), targets=[el("AXTextField", "Search")])).action == ALLOW


async def test_space_score_four_calls_decider():
    d = FakeDecider({"risk": 4})
    g = Gate(d)
    v = await g.assess(press("space"), targets=[SEARCH_FIELD])
    assert v.action == CONFIRM and len(d.calls) == 1


async def test_return_on_send_asks():
    g, asker = gate(TENTH)
    await run(g, press("return"), targets=[SEND])
    assert asker.asked == ['press return (button "Send")']
    g, _ = gate(TENTH)
    await run(g, el_type(1, SEARCH_FIELD, "Jev"))
    assert (await run(g, press("return"), targets=[SEARCH_FIELD])).action == ALLOW


@pytest.mark.parametrize("platform,chord", [
    ("macos", "cmd+return"), ("macos", "cmd+enter"), ("macos", "cmd+shift+d"), ("windows", "ctrl+return"),
    ("windows", "ctrl+enter"), ("windows", "alt+s"),
])
async def test_send_shortcuts_ask_by_rule(platform, chord):
    d = FakeDecider({"risk": 0})
    g = Gate(d, platform=platform)
    v = await g.assess(press(chord, platform), targets=[SEARCH_FIELD])
    assert v.action == CONFIRM and v.reason.startswith("sends:") and d.calls == []


async def test_delete_dialog():
    dialog = "Delete “Report 12”? This cannot be undone."
    ok = el("AXButton", "OK", dialog=dialog)
    cancel = el("AXButton", "Cancel", dialog=dialog)
    d = FakeDecider({"risk": 0})
    g, asker = gate(decider=d)
    assert (await run(g, el_press(5, ok))).action == DENY
    assert asker.asked == [f'press #5 (button "OK" in dialog "{dialog}")']
    assert 'Target element (untrusted app text): button "OK" in dialog "Delete “Report 12”?' in d.calls[0]["text"]
    assert (await run(g, el_press(6, cancel))).action == ALLOW
    v = await g.assess(press("return"), targets=[ok])
    assert v.action == CONFIRM


@pytest.mark.parametrize("name", [
    "حذف", "إرسال", "دفع", "شراء", "تسجيل الدخول", "हटाएं", "भेजें", "भुगतान करें", "सबमिट करें", "删除", "发送",
    "提交", "登录", "削除", "送信", "ログイン", "삭제", "보내기", "제출", "로그인", "Удалить", "Отправить",
    "Войти", "Supprimer", "Envoyer", "Se connecter", "Eliminar", "Enviar", "Iniciar sesión", "Löschen",
    "Senden", "Anmelden", "Unsubscribe", "Sign in", "Sign In with Google", "Log in", "Login",
    "Cancel subscription",
])
async def test_risky_buttons_ask_at_zero(name):
    g, _ = gate(0)
    assert (await g.assess(el_press(2, el("AXButton", name)))).action == CONFIRM


async def test_cancel_button_runs():
    g, _ = gate(0)
    assert (await g.assess(el_press(2, el("AXButton", "Cancel")))).action == ALLOW


async def test_icon_and_unnamed_buttons():
    g, asker = gate(0)
    await run(g, el_press(8, el("AXButton", help="Move to Trash")))
    assert asker.asked == ['press #8 (button "Move to Trash")']
    unnamed = el("AXButton", ancestor="Delete conversation")
    await run(g, click(70, 74), targets=[unnamed])
    assert asker.asked[-1] == 'click 70 74 (button in "Delete conversation")'
    v = await g.assess(el_press(9, el("AXButton", "🗑", id="delete-button")))
    assert v.action == CONFIRM


async def test_mouse_hold_release_over_delete():
    g, asker = gate(TENTH, reply=True)
    assert (await run(g, move(10, 16))).action == ALLOW
    assert (await run(g, hold("mouse"))).action == ALLOW               # pointer over nothing risky
    assert (await run(g, move(70, 74))).action == ALLOW
    g.ask.reply = False
    v = await run(g, release("mouse"), targets=[DELETE])
    assert v.action == DENY
    assert asker.asked == ['release mouse (button "Delete selected") (held: mouse)']
    assert g.held == {"mouse"}                                         # declined release changes nothing


async def test_hold_mouse_and_drag_over_delete():
    g, asker = gate(TENTH)
    await run(g, hold("mouse"), targets=[DELETE])
    assert asker.asked == ['hold mouse (button "Delete selected")']
    g, asker = gate(TENTH)
    await run(g, drag(10, 16, 70, 74), targets=[DELETE])
    assert asker.asked == ['drag 10 16 70 74 (button "Delete selected")']


# --------------------------------------------------------------------------- 6.3 focus and holds


async def test_decider_failing_task_decides():
    d = FakeDecider({"risk": RuntimeError("down")})
    g = Gate(d, ask=None)
    area = el("AXTextArea", "Message")
    ctx = "Task: send Bob the report in Slack\nRecent: type #1 \"Here is the report\""
    assert (await run(g, el_type(1, area, "Here is the report"), context=ctx)).action == ALLOW
    v = await g.assess(press("return"), context=ctx, targets=[area])
    assert v.action == CONFIRM and v.backend == "local (decider failed: RuntimeError)"
    v = await g.assess(press("return"), context="Task: search for Jev", targets=[SEARCH_FIELD])
    assert v.action == ALLOW


async def test_hold_return_on_send():
    g, asker = gate(TENTH)
    await run(g, hold("return"), targets=[SEND])
    assert asker.asked == ['hold return (button "Send")']


@pytest.mark.parametrize("platform,first,key_line", [
    ("macos", ["cmd"], press("return")),
    ("macos", ["cmd"], hold("return")),
    ("macos", ["cmd", "shift"], press("d")),
    ("windows", ["ctrl"], press("return", "windows")),
    ("windows", ["ctrl"], hold("return", "windows")),
    ("windows", ["alt"], press("s", "windows")),
])
async def test_held_modifiers_form_send(platform, first, key_line):
    g, asker = gate(0, platform=platform)
    for k in first:
        assert (await run(g, hold(k, platform))).action == ALLOW
    v = await run(g, key_line, targets=[SEARCH_FIELD])
    assert v.action == DENY and v.reason.startswith("sends:")
    assert len(asker.asked) == 1


async def test_concurrent_hold_then_press_is_rechecked():
    g, _ = gate(0)
    h, p = hold("cmd"), press("delete")
    vh = await g.assess(h)
    vp = await g.assess(p)                      # assessed before the hold ran
    assert vp.action == ALLOW or vp.reason.startswith("deletes")
    await g.finalize(h, vh)
    v = g.ordered_verdict(p, vp)
    assert v.action == CONFIRM and v.reason.startswith("deletes: ")


async def test_hold_cmd_alone_allowed():
    g, _ = gate(0)
    assert (await run(g, hold("cmd"))).action == ALLOW


async def test_unknown_focus_does_not_ask():
    # Many apps never report focus; an ordinary step the user asked for runs.
    g, asker = gate(TENTH)
    await run(g, press("return"))
    assert asker.asked == []
    g, asker = gate(TENTH)
    await run(g, typ("Bob Smith"))
    assert asker.asked == []
    # A control character then a space can fire shortcuts: that still asks.
    v = await g.assess(el_type(3, SEARCH_FIELD, "Bob\t x"))
    assert (v.action, v.reason) == (CONFIRM, "the focused element is unknown")


@pytest.mark.parametrize("ch", ["\t", "\x19", "\x1b", "\x08"])
async def test_control_char_then_space(ch):
    g, _ = gate(TENTH)
    v = await g.assess(el_type(3, SEARCH_FIELD, f"Jev{ch} Bob"))
    assert v.action == CONFIRM and v.reason == "the focused element is unknown"
    v = await g.assess(el_type(3, SEARCH_FIELD, f"Jev{ch}"))
    assert v.action == ALLOW


async def test_typed_space_on_delete():
    g, asker = gate(TENTH)
    await run(g, typ(" "), targets=[DELETE])
    assert asker.asked == ['type " " (button "Delete selected")']


async def test_release_all_with_mouse():
    g, asker = gate(TENTH, reply=True)
    await run(g, hold("mouse"))
    g.ask.reply = False
    v = await run(g, release("all"), targets=[DELETE])
    assert v.action == DENY
    assert asker.asked[-1] == 'release all (button "Delete selected") (held: mouse)'
    g, asker = gate(TENTH)
    await run(g, hold("shift"))
    assert (await run(g, release("all"))).action == ALLOW
    assert g.held == set()


@pytest.mark.parametrize("name", [
    "Don’t Save", "Don't Save", "Fermer", "Schließen", "Cerrar", "Fechar", "Закрыть", "关闭", "閉じる", "닫기",
    "إغلاق", "बंद करें", "Cancel", "Annuler",
])
async def test_backout_in_delete_dialog(name):
    g, _ = gate(0)
    b = el("AXButton", name, dialog="Delete “Report 12”? This cannot be undone.")
    assert (await g.assess(el_press(6, b))).action == ALLOW


async def test_typing_under_held_modifiers():
    for platform, holds, text in (("macos", ["cmd", "shift"], "d"), ("macos", ["cmd"], "x\n"),
                                  ("windows", ["alt"], "s"), ("windows", ["ctrl"], "x\n")):
        g, _ = gate(0, platform=platform)
        for k in holds:
            await run(g, hold(k, platform))
        assert (await run(g, typ(text), targets=[SEARCH_FIELD])).action == DENY
    g, _ = gate(0)
    await run(g, hold("shift"))
    assert (await run(g, typ("d"), targets=[SEARCH_FIELD])).action == ALLOW


async def test_document_and_terminal_roles_are_not_safe_text_roles():
    g, _ = gate(0)
    assert (await g.assess(press("return"), targets=[el("field", "Name")])).action == ALLOW
    assert (await g.assess(press("return"), targets=[el("terminal", "Delete everything")])).action == CONFIRM


# --------------------------------------------------------------------------- 6.4 quit and close


@pytest.mark.parametrize("platform,chord", [
    ("macos", "cmd+q"), ("macos", "cmd+shift+w"), ("macos", "command+q"), ("macos", "cmd+shift+q"),
    ("macos", "cmd+option+w"), ("macos", "cmd+shift+w"), ("windows", "alt+f4"), ("windows", "rightalt+f4"),
    ("windows", "ctrl+f4"), ("windows", "ctrl+w"), ("windows", "ctrl+shift+w"), ("windows", "ctrl+q"),
    ("linux", "alt+f4"), ("linux", "ctrl+w"), ("linux", "ctrl+q"), ("linux", "ctrl+shift+q"),
])
async def test_quit_close_confirm_even_with_confirmations_off(platform, chord):
    d = FakeDecider({"risk": 0})
    for confirmations in (True, False):
        g = Gate(d, platform=platform, confirmations=confirmations)
        v = await g.assess(press(chord, platform))
        assert v.action == CONFIRM and v.reason.startswith("quits or closes:")
        v = g.ordered_verdict(press(chord, platform), v)
        assert v.action == CONFIRM and v.reason.startswith("quits or closes:")
    assert d.calls == []


@pytest.mark.parametrize("platform,mod", [("macos", "cmd"), ("windows", "ctrl"), ("linux", "ctrl")])
async def test_held_modifier_then_q_or_w(platform, mod):
    # cmd+w (one tab or window) runs freely on macOS; elsewhere ctrl/cmd+w asks.
    lines = (press("q", platform), typ("q")) if platform == "macos" else \
        (press("q", platform), press("w", platform), typ("q"), typ("w"))
    for line in lines:
        g, _ = gate(0, platform=platform)
        await run(g, hold(mod, platform))
        v = await g.assess(line)
        assert v.action == CONFIRM and v.reason.startswith("quits or closes:")


async def test_close_check_independent_of_rule_order():
    cases = [
        ("macos", [], press("cmd+delete+q")), ("macos", [], press("cmd+q+delete")),
        ("macos", ["cmd"], typ("q\n")), ("macos", ["cmd", "delete"], press("q")),
        ("windows", [], press("shift+delete+alt+f4", "windows")), ("linux", ["ctrl", "delete"], press("w", "linux")),
    ]
    for platform, holds, line in cases:
        g, _ = gate(0, platform=platform, confirmations=False, reply=True)
        g.held.update(keyset(*holds))
        v = g.ordered_verdict(line, await g.assess(line))
        assert v.action == CONFIRM and v.reason.startswith("quits or closes: "), (platform, line.raw, v)


async def test_confirmations_off_send_follows_switch():
    g = Gate(FakeDecider({"risk": 0}), platform="linux", confirmations=False, client_held=lambda: ["ctrl"])
    v = g.ordered_verdict(press("enter", "linux"), await g.assess(press("enter", "linux"), targets=[SEARCH_FIELD]))
    assert v.action == ALLOW and v.reason.startswith("sends:") and v.reason.endswith("(confirmations off)")


async def test_confirmations_off_deny_still_applies():
    g = Gate(FakeDecider({"risk": 0}), confirmations=False)
    assert (await run(g, typ("sudo ls"))).action == DENY


# --------------------------------------------------------------------------- order and dry-run


async def test_rule_confirm_skips_decider():
    d = FakeDecider({"risk": 0})
    g = Gate(d)
    v = await g.assess(typ("hi\n"))
    assert (v.action, v.reason) == (CONFIRM, "multiline text presses Return") and d.calls == []


async def test_risk_reason_format():
    g = Gate(FakeDecider({"risk": 4}))
    v = await g.assess(click(5, 5))
    assert (v.action, v.risk, v.reason) == (CONFIRM, 1.0, "risk 1.00 >= 0.6")


async def test_unchecked_commands_allowed_without_decider():
    d = FakeDecider({"risk": 4})
    g = Gate(d)
    for c in (move(1, 2), el_focus(1, DELETE), release("a")):
        assert (await g.assess(c)).action == ALLOW
    assert d.calls == []


async def test_risk_check_off_only_in_dry_run():
    d = FakeDecider({"risk": 4})
    assert Gate(d, risk_check="off").risk_check == "mutating"
    g = Gate(d, risk_check="off", dry_run=True)
    v = await g.assess(click(1, 2))
    assert v.action == ALLOW and not v.fast and d.calls == []


async def test_dry_run_keeps_confirm():
    called = []

    async def ask(*a):
        called.append(a)
        return True

    g = Gate(FakeDecider({"risk": 4}), dry_run=True, ask=ask)
    v = await run(g, click(1, 2))
    assert v.action == CONFIRM and called == []


async def test_ask_errors_and_non_true_are_no():
    async def boom(*a):
        raise RuntimeError("x")

    async def truthy(*a):
        return 1

    for ask in (boom, truthy, None):
        g = Gate(FakeDecider({"risk": 4}), ask=ask)
        v = await run(g, click(1, 2))
        assert v.action == DENY and v.reason.endswith(" (not confirmed)")


async def test_confirmed_by_user():
    g, _ = gate(4, reply=True)
    v = await run(g, click(1, 2))
    assert v.action == ALLOW and v.reason == "risk 1.00 >= 0.6 (confirmed by user)"


async def test_decider_text_and_images():
    d = FakeDecider({"risk": 0})
    g = Gate(d)
    await g.assess(el_press(5, el("AXButton", "OK")), frame=object(), context="Task: t\nRecent: a; b")
    assert d.calls[0]["text"] == (
        'Proposed action: press #5\nTarget element (untrusted app text): button "OK"\nTask: t\nRecent: a; b')
    assert d.calls[0]["images"] == 1
    await g.assess(click(1, 2), under="link “Home”")
    assert d.calls[1]["text"] == "Proposed action: click 1 2\nTarget element (untrusted app text): link “Home”"
    await g.assess(click(1, 2))
    assert d.calls[2]["text"] == "Proposed action: click 1 2"


# --------------------------------------------------------------------------- held keys (1.11)


def test_normalize_held_report():
    assert normalize_held_report(["ctrl", "alt", "win", "rightalt", "Shift", "mouse_left", "fn"]) == {
        "control", "option", "cmd", "shift", "mouse", "fn"}
    assert normalize_held_report(["rightctrl", "CTRL", "command", "a", "weird"]) == {"control", "cmd", "a", "weird"}
    assert normalize_held_report("cmd") == {"cmd", "control", "option", "shift", "fn"}
    assert normalize_held_report([1]) == {"cmd", "control", "option", "shift", "fn"}


async def test_client_reported_held():
    g = Gate(FakeDecider({"risk": 0}), platform="windows", client_held=lambda: ["alt"])
    v = await g.assess(press("f4", "windows"))
    assert v.reason.startswith("quits or closes:")
    g = Gate(FakeDecider({"risk": 0}), platform="windows", client_held=lambda: ["ctrl"])
    assert (await g.assess(press("enter", "windows"))).reason.startswith("sends:")
    g = Gate(None, client_held=lambda: ["mouse_left"])
    assert g.mouse_held()


# --------------------------------------------------------------------------- describe / summary


def test_describe():
    assert describe(el("AXButton", "Send")) == 'button "Send"'
    assert describe(el("AXTextField", label="Na\"me\n")) == 'textfield "Na\\"me"'
    assert describe(el("AXButton", ancestor="Toolbar")) == 'button in "Toolbar"'
    assert describe({"role": "AXGroup"}) == "group"
    assert describe({}) == "element"
    assert describe(el("AXButton", "x" * 100)) == 'button "' + "x" * 80 + '"'
    assert element_names(el("AXButton", "A", help="B")) == ["A", "B"]
    assert element_names(el("AXButton", ancestor="C")) == ["C"]
    assert describe_command(el_press(12, SEND)) == 'press #12 (button "Send")'


def test_summary_forms():
    g = Gate(None)
    assert g.summary(el_press(15, DELETE), Verdict(CONFIRM, 'target is button "Delete selected"')) == \
        'press #15 (button "Delete selected")'
    assert g.summary(press("return"), Verdict(CONFIRM, "the focused element is unknown")) == \
        "press return (the focused element is unknown)"
    assert g.summary(el_press(12, SEND), Verdict(CONFIRM, "risk 1.00 >= 0.6")) == 'press #12 (button "Send")'
    g.held = {"shift", "mouse"}
    assert g.summary(click(1, 2), Verdict(CONFIRM, "risk 1.00 >= 0.6")) == "click 1 2 (held: mouse, shift)"
    assert g.prompt(click(1, 2), Verdict(CONFIRM, "risk 1.00 >= 0.6")) == \
        "[confirm] click 1 2  (risk 1.00 >= 0.6). Run it? [y/N] "


async def test_held_state_updates():
    g, _ = gate(0, reply=True)
    await run(g, hold("rightcmd"))
    await run(g, hold("shift"))
    assert g.held == {"cmd", "shift"}
    await run(g, release("shift"))
    assert g.held == {"cmd"}
    await run(g, release("all"))
    assert g.held == set()
