"""Fast path (spec 1.9, 6.7)."""

import pytest
from test_gate_support import FIELD, click, double, el, el_press, el_type, hold, press, run, typ

from palantiri.command import ALLOW, CONFIRM, DENY, Verdict
from palantiri.decide import FakeDecider
from palantiri.safety.gate import Gate

SEARCH = el("AXButton", "Search")
SEND = el("AXButton", "Send")


def fresh(score=0, **kw):
    d = FakeDecider({"risk": score})
    return Gate(d, **kw), d


@pytest.mark.parametrize("cmd", [el_press(1, FIELD), el_type(1, FIELD, "Jev"), el_type(1, FIELD, "Jev and more")])
async def test_fast_allow(cmd):
    g, d = fresh()
    v = await g.assess(cmd)
    assert v.action == ALLOW and v.fast and v.backend == "fast path" and v.reason.startswith("fast path: ")
    assert v.risk is None and v.decision_ms == 0 and d.calls == []


async def test_fast_reasons():
    g, _ = fresh()
    assert (await g.assess(el_press(1, FIELD))).reason == 'fast path: focuses textfield "Search"'
    assert (await g.assess(el_type(1, FIELD, "x"))).reason == 'fast path: one line into textfield "Search"'


@pytest.mark.parametrize("cmd", [click(40, 18), double(40, 18), typ("Jev")])
async def test_pixel_commands_never_fast(cmd):
    g, d = fresh()
    v = await g.assess(cmd, targets=[FIELD])
    assert not v.fast and len(d.calls) == 1


async def test_buttons_not_fast():
    g, d = fresh()
    assert not (await g.assess(el_press(2, SEARCH))).fast
    v = await g.assess(el_press(3, SEND))
    assert not v.fast and v.action == CONFIRM


@pytest.mark.parametrize("element", [
    el("AXComboBox", "Action"), el("AXTextArea", "Notes"), el("AXTextField", "Password"),
    el("AXTextField", "Email"), el("AXTextField", "Name", placeholder="Your password"),
    el("AXTextField", "Search", id="send-box"), el("AXTextField", "Search", help="Delete all"),
    el("AXTextField", "Name", dialog="Rename the file"),
    el("AXTextField", "Name", dialog="Delete “Report 12”? This cannot be undone."),
    el("AXSecureTextField", "Notes"), el("AXTextField", ancestor="Search"), el("AXCheckBox", "Search"),
    el("AXButton", "Search"), el("AXTextField", "Notes", subrole="AXSecureTextField"),
])
async def test_not_fast_fields(element):
    g, d = fresh()
    v = await g.assess(el_type(1, element, "x"))
    assert not v.fast and len(d.calls) == 1


@pytest.mark.parametrize("name", [
    "Search", "Search the web", "Name", "Subject", "Notes", "Recherche", "Suche", "Buscar", "Pesquisar",
    "Zoeken", "Szukaj", "Cerca", "Поиск", "بحث", "खोजें", "搜索", "検索", "검색",
])
async def test_fast_names(name):
    g, d = fresh()
    assert (await g.assess(el_type(1, el("AXTextField", name), "x"))).fast and d.calls == []


@pytest.mark.parametrize("key", ["title", "placeholder", "help", "id"])
@pytest.mark.parametrize("name", ["Kartennummer", "Benutzername", "Seed phrase", "ＣＶＶ", "Сard number", "Search 2"])
async def test_sensitive_names_any_key(key, name):
    g, d = fresh()
    v = await g.assess(el_type(1, el("AXTextField", "Search", **{key: name}) if key != "title"
                               else el("AXTextField", name), "x"))
    assert not v.fast and len(d.calls) == 1


@pytest.mark.parametrize("text", ["one\ntwo", "one\rtwo", "a\u2028b", "a\x0bb", "Jev\tx", "Jev\x1b", "Jev\x19 x",
                                  "a\u200bb", "a\u202eb"])
async def test_not_plain_lines(text):
    g, _ = fresh()
    assert not (await g.assess(el_type(1, FIELD, text))).fast


async def test_multiline_confirm_by_rule_no_call():
    g, d = fresh()
    v = await g.assess(el_type(1, FIELD, "one\ntwo"))
    assert v.action == CONFIRM and d.calls == []


async def test_held_keys_block_fast():
    g, d = fresh()
    v = await g.assess(el_type(1, FIELD, "d"), held={"cmd", "shift"})
    assert v.action == CONFIRM and not v.fast
    g, d = fresh(platform="windows")
    assert (await g.assess(el_type(1, FIELD, "s"), held={"option"})).action == CONFIRM
    g, d = fresh()
    v = await g.assess(el_type(1, FIELD, "d"), held={"shift"})
    assert not v.fast and len(d.calls) == 1
    g, d = fresh()
    assert not (await g.assess(el_type(1, FIELD, "d"), held={"mouse"})).fast


@pytest.mark.parametrize("report", [["shift"], ["cmd"], ["a"], ["mouse_left"], "cmd"])
async def test_client_reported_held_blocks_fast(report):
    g, d = fresh(client_held=lambda: report)
    out = [await g.assess(el_press(1, FIELD)), await g.assess(el_type(1, FIELD, "Jev"))]
    assert not any(v.fast for v in out)
    assert len(d.calls) == 2 or any(v.action == CONFIRM for v in out)


@pytest.mark.parametrize("key", ["option", "mouse"])
async def test_gate_approved_held_blocks_fast(key):
    g, d = fresh()
    g.held.add(key)
    out = [await g.assess(el_press(1, FIELD)), await g.assess(el_type(1, FIELD, "Jev"))]
    assert not any(v.fast for v in out) and len(d.calls) == 2


async def test_nothing_held_both_fast():
    g, d = fresh(client_held=list)
    out = [await g.assess(el_press(1, FIELD)), await g.assess(el_type(1, FIELD, "Jev"))]
    assert all(v.fast and v.action == ALLOW for v in out) and d.calls == []


async def test_fast_withdrawn_when_key_becomes_held():
    g, _ = fresh()
    cmd = el_type(1, FIELD, "Jev")
    v = await g.assess(cmd)
    assert v.fast
    await run(g, hold("shift"))
    w = g.ordered_verdict(cmd, v)
    assert (w.action, w.reason) == (CONFIRM, "a key or mouse button is held (fast path withdrawn)")


async def test_rules_before_fast_path():
    g, d = fresh()
    v = await g.assess(el_type(1, FIELD, "sudo rm -rf /"))
    assert v.action == DENY
    v = await g.assess(press("return"), targets=[FIELD])
    assert not v.fast and len(d.calls) == 1


async def test_fast_path_disabled_and_mode_off():
    g, d = fresh(fast_path=False)
    assert not (await g.assess(el_type(1, FIELD, "Jev"))).fast and len(d.calls) == 1
    g, d = fresh(risk_check="off", dry_run=True)
    v = await g.assess(el_type(1, FIELD, "Jev"))
    assert v.action == ALLOW and not v.fast


async def test_ax_focus_failure_reassess():
    g, d = fresh()
    cmd = el_type(1, FIELD, "Jev")
    assert (await g.assess(cmd)).fast
    v = await g.assess(cmd, allow_fast=False)
    assert not v.fast and v.action == ALLOW
    assert d.calls[0]["text"].splitlines()[0] == 'Proposed action: type #1 "Jev"'
    g, d = fresh(4)
    g.ask = None
    v = await g.finalize(cmd, await g.assess(cmd, allow_fast=False))
    assert v.action == DENY


async def test_risk_questions_only_for_non_fast():
    g, d = fresh()
    await g.assess(el_type(1, FIELD, "Jev"))
    await g.assess(el_press(2, SEARCH))
    assert len(d.calls) == 1
    g, d = fresh()
    for c in (click(44, 18), typ("Jev"), click(105, 18)):
        await g.assess(c, targets=[FIELD])
    assert len(d.calls) == 3
    g, d = fresh()
    assert (await g.assess(el_type(1, FIELD, "hi"))).action == ALLOW
    assert (await g.finalize(el_press(3, SEND), await g.assess(el_press(3, SEND)))).action == DENY


def test_verdict_replace_keeps_fast():
    v = Verdict(ALLOW, "fast path: x", None, 0.0, "fast path", True)
    assert v.replace(CONFIRM, "y").fast
