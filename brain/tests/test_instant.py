"""Instant (no-model) commands (spec 02 section 13)."""

from __future__ import annotations

import pytest

from palantiri.instant import (
    NO_FRAME,
    NO_POINTER,
    InstantError,
    Intent,
    failure_message,
    friendly_reason,
    is_browser,
    make_plan,
    map_pointer,
    match,
    plan,
)

NOW = 1000.0


def m(text, app="Safari", platform="macos", last_scroll=None, now=NOW):
    return match(text, app=app, platform=platform, last_scroll=last_scroll, now=now)


def lines(text, app="Safari", platform="macos", last_scroll=None, w=1000, h=800, pointer=None):
    intent = m(text, app=app, platform=platform, last_scroll=last_scroll)
    assert intent is not None, text
    return plan(intent, w, h, pointer)


# --------------------------------------------------------------------------- normalisation


@pytest.mark.parametrize("text", [None, 5, "scroll down\nnow", "a" * 2017])
def test_rejects_bad_input(text):
    assert m(text) is None


@pytest.mark.parametrize("text", [
    "please scroll down", "Please, scroll down", "hey palantiri, scroll down", "Palantiri scroll down",
    "can you scroll down", "could you please scroll down", "scroll down please", "scroll down, please.",
    "please can you scroll down please!", "Scroll down.", "SCROLL DOWN!", "scroll\tdown", "scroll down",
])
def test_politeness_and_punctuation(text):
    i = m(text)
    assert i is not None and i.kind == "scroll" and i.dy == 360, text


# --------------------------------------------------------------------------- shortcuts


@pytest.mark.parametrize("text,name", [
    ("find", "find"), ("find on this page", "find"), ("find in the page", "find"), ("find on page", "find"),
    ("open the find bar", "find"), ("show find", "find"), ("search this page", "find"),
    ("search on the page", "find"), ("abre la barra de búsqueda", "find"), ("abra barra de busqueda", "find"),
    ("buscar en esta página", "find"),
    ("back", "back"), ("go back", "back"), ("go back a page", "back"), ("atrás", "back"), ("ir atras", "back"),
    ("vuelve atrás", "back"), ("volver", "back"), ("volver atrás", "back"), ("regresar", "back"),
    ("go forward", "forward"), ("adelante", "forward"), ("ir adelante", "forward"), ("avanzar", "forward"),
    ("reload", "reload"), ("refresh the page", "reload"), ("reload this page", "reload"),
    ("recarga", "reload"), ("actualizar la página", "reload"), ("recargar esta pagina", "reload"),
    ("new tab", "new tab"), ("open a new tab", "new tab"), ("open new tab", "new tab"), ("a new tab", "new tab"),
    ("nueva pestaña", "new tab"), ("abre una nueva pestaña", "new tab"), ("abra nueva pestana", "new tab"),
    ("undo", "undo"), ("undo that", "undo"), ("deshacer", "undo"), ("deshace eso", "undo"),
    ("¿atrás?", None), ("¡atrás", "back"),
])
def test_shortcut_phrases(text, name):
    i = m(text)
    if name is None:
        assert i is None or i.kind != "shortcut"
    else:
        assert i is not None and i.kind == "shortcut" and i.name == name, text


def test_shortcut_keys_per_platform():
    assert lines("find") == ["press cmd+f"]
    assert lines("go back") == ["press cmd+["]
    assert lines("go forward") == ["press cmd+]"]
    assert lines("reload") == ["press cmd+r"]
    assert lines("new tab") == ["press cmd+t"]
    assert lines("undo") == ["press cmd+z"]
    assert lines("find", app="chrome.exe", platform="windows") == ["press control+f"]
    assert lines("go back", app="firefox", platform="linux") == ["press option+left"]
    assert lines("go forward", app="msedge", platform="windows") == ["press option+right"]
    assert lines("undo", app="Notepad", platform="windows") == ["press control+z"]


def test_browser_only_shortcuts_are_no_match_elsewhere():
    for text in ("open the find bar", "find", "go back", "reload", "new tab", "open new tab", "go forward"):
        assert m(text, app="Finder") is None, text
        assert m(text, app=None) is None, text
    assert m("undo", app="Finder").name == "undo"


def test_bare_forward_never_matches():
    assert m("forward") is None


def test_quotes_disable_shortcuts():
    assert m('"undo"') is None
    i = m("type 'undo'")
    assert i.kind == "type" and i.text == "undo"


@pytest.mark.parametrize("app,yes", [
    ("Safari", True), ("Safari Technology Preview", True), ("Google Chrome", True), ("Google Chrome Canary", True),
    ("chrome.exe", True), ("Arc", True), ("Firefox Developer Edition", True), ("Mozilla Firefox", True),
    ("Brave Browser", True), ("Opera GX", True), ("Microsoft Edge Beta", True), ("Zen Browser", True),
    ("Chromium", True), ("dia", True), ("Mail", False), ("Finder", False), ("Operator", False),
    ("", False), (None, False), ("Safarix", False),
])
def test_is_browser(app, yes):
    assert is_browser(app) is yes


# --------------------------------------------------------------------------- type


def test_type():
    assert lines('type "a reply to Anna"') == ['type "a reply to Anna"']
    assert lines("type hello world") == ['type "hello world"']
    assert lines("type Hello World") == ['type "Hello World"']     # case kept
    assert lines("type 'it''s'") == ['type "it\'\'s"']
    for text in ("type a reply to Anna", "type the address", "type hello and press enter", "type hi, there",
                 "type my name", "type x: y", "type what?", "type ", "type"):
        i = m(text)
        assert i is None or i.kind != "type", text
    assert m("type " + "a" * 2001) is None
    assert m('type ""') is None


# --------------------------------------------------------------------------- open


def test_open_links_first():
    assert m("open example.com").text == "https://example.com"
    assert m("open example.com/a.b.").text == "https://example.com/a.b."   # final dot kept
    assert m("open 'docs.python.org/3'").text == "https://docs.python.org/3"
    assert m("please open https://x.com/q?a=1").text == "https://x.com/q?a=1"
    assert lines("open example.com") == ['open "https://example.com"']


def test_open_names():
    assert lines("open Safari", app="Finder") == ['open "Safari"']
    assert m("open the Notes app").text == "Notes"
    assert m("open my Downloads folder").text == "Downloads"
    assert m("open Visual Studio Code application").text == "Visual Studio Code"
    assert m("open Notes.app").text == "Notes.app"
    assert m("open com.apple.mail").text == "com.apple.mail"     # bundle id is a name, not a link
    for text in ("open tab", "open it", "open a file", "open the window", "open mail and reply",
                 "open one two three four five", "open " + "x" * 61, "open foo$bar", "open up", "open"):
        i = m(text, app="Finder")
        assert i is None or i.kind != "open", text


def test_open_refused_scheme_is_plan_error():
    i = m("open ftp://example.com")
    assert i.kind == "open" and i.text == "ftp://example.com"
    with pytest.raises(InstantError, match="open_scheme_refused"):
        plan(i, 100, 100, None)
    with pytest.raises(InstantError, match="200"):
        plan(Intent("open", text="x" * 201), 100, 100, None)


# --------------------------------------------------------------------------- scrolling


@pytest.mark.parametrize("text,dy", [
    ("scroll down", 360), ("scroll up", -360), ("scroll down 5", 600), ("scroll down by 2 times", 240),
    ("scroll up 1 notch", None), ("scroll up 1 notches", -120), ("scroll down 30 lines", 3600),
    ("scroll down a bit", 120), ("scroll down a little", 120), ("scroll up a little bit", -120),
    ("scroll down a lot", 960), ("scroll down more", 360), ("scroll down 31", None), ("scroll down 0", None),
])
def test_scroll_notches(text, dy):
    i = m(text)
    if dy is None:
        assert i is None or i.kind != "scroll"
    else:
        assert i.kind == "scroll" and i.dy == dy


def test_scroll_lines_use_pointer_or_centre():
    assert lines("scroll down") == ["scroll 500 400 0 360"]
    assert lines("scroll down", pointer=(10, 20)) == ["scroll 10 20 0 360"]
    assert lines("scroll down", pointer=(2000, 20)) == ["scroll 500 400 0 360"]   # off frame -> centre


@pytest.mark.parametrize("text,pages", [
    ("scroll down one page", 1), ("scroll down a page", 1), ("go down two pages", 2), ("move up 3 screens", -3),
    ("scroll down half a page", 0.5), ("scroll up half of a page", -0.5), ("scroll down half page", 0.5),
    ("scroll down by one full page", 1), ("scroll down 10 pages", 10), ("scroll down 11 pages", None),
    ("page down", 1), ("page up", -1),
])
def test_scroll_pages(text, pages):
    i = m(text)
    if pages is None:
        assert i is None or i.kind != "pages"
    else:
        assert i.kind == "pages" and i.pages == pages


def test_page_lines():
    assert lines("page down", h=800) == ["scroll 500 400 0 680"]
    assert lines("scroll up half a page", h=800) == ["scroll 500 400 0 -340"]
    assert lines("page down", h=100) == ["scroll 500 50 0 120"]     # at least one notch


def test_another_page():
    recent = (NOW - 5, 0, 360)
    old = (NOW - 20, 0, 360)
    assert m("another page", last_scroll=recent).kind == "repeat"
    assert lines("another one", last_scroll=recent) == ["scroll 500 400 0 360"]
    assert m("another", last_scroll=old) is None
    assert m("another", last_scroll=(NOW - 1, 0, 0)) is None          # zero delta does not count
    i = m("next page", last_scroll=old)
    assert i.kind == "pages" and i.pages == 1
    assert m("one more screen").kind == "pages"


def test_repeat():
    recent = (NOW - 3, 0, -360)
    assert lines("again", last_scroll=recent) == ["scroll 500 400 0 -360"]
    for text in ("once more", "one more time", "keep going", "keep scrolling", "scroll more", "more"):
        assert m(text, last_scroll=recent).kind == "repeat", text
    assert lines("a little more", last_scroll=recent) == ["scroll 500 400 0 -180"]
    assert lines("tiny bit more", last_scroll=(NOW, 30, 60)) == ["scroll 500 400 40 40"]   # min 40 each
    assert m("again", last_scroll=None) is None
    assert m("again", last_scroll=(NOW - 16, 0, 100)) is None


# --------------------------------------------------------------------------- tabs, zoom, press, click


def test_tabs_and_zoom():
    assert lines("next tab") == ["press control+tab"]
    assert lines("go to the previous tab") == ["press control+shift+tab"]
    assert lines("switch to prev tab", platform="windows") == ["press control+shift+tab"]
    assert lines("zoom in") == ["press cmd+="]
    assert lines("zoom out", platform="linux") == ["press control+-"]


def test_press():
    assert lines("press enter") == ["press return"]
    assert lines("press the escape key") == ["press escape"]
    assert lines("press command shift t") == ["press cmd+shift+t"]
    assert lines("press cmd+c") == ["press cmd+c"]
    assert lines("press delete", platform="windows") == ["press forwarddelete"]
    assert m("press the big red button") is None
    assert m("press a b c d e f") is None
    assert m("press") is None


def test_click():
    assert lines("click", pointer=(5, 6)) == ["click 5 6"]
    assert lines("double click here", pointer=(5, 6)) == ["double 5 6"]
    assert lines("double-click it", pointer=(5, 6)) == ["double 5 6"]
    assert lines("right click that", pointer=(5, 6)) == ["click 5 6 right"]
    assert lines("rightclick", pointer=(5, 6)) == ["click 5 6 right"]
    with pytest.raises(InstantError) as exc:
        lines("click", pointer=None)
    assert str(exc.value) == NO_POINTER
    with pytest.raises(InstantError):
        lines("click", pointer=(5000, 6))
    assert m("click the send button") is None


def test_no_frame():
    with pytest.raises(InstantError, match=NO_FRAME):
        plan(Intent("press", keys=("cmd", "z")), 0, 100, None)


def test_planner_fallthrough():
    for text in ("write an email to Bob", "what is on screen", "scroll to the bottom of the page and click"):
        assert m(text) is None, text


def test_make_plan_and_helpers():
    p = make_plan(Intent("type", text="hi"), 10, 10, None)
    assert p.kind == "type" and p.lines == ['type "hi"']
    assert map_pointer(150, 250, (100, 200), (400, 300), 800, 600) == (100, 100)
    assert map_pointer(99, 250, (100, 200), (400, 300), 800, 600) is None
    assert map_pointer(float("nan"), 1, (0, 0), (10, 10), 10, 10) is None
    assert friendly_reason("open_not_found: Foo") == "no app or folder by that name"
    assert friendly_reason("guide_mode: x").startswith("Guide mode never acts")
    assert friendly_reason(None, denied=True) == "blocked by the safety gate"
    assert friendly_reason("weird: thing") == "weird: thing"
    assert failure_message("open Foo", "no app") == "“open Foo” did not run: no app"
