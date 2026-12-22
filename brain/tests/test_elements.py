"""Accessibility element tables (spec 02 section 14, spec 01 section 5.10, spec 03 section 0)."""

from __future__ import annotations

import asyncio
import threading

import pytest

from palantiri.elements import (
    ElementTable,
    TableStore,
    clean_text,
    describe,
    element_name,
    element_names,
    parse_table,
    px_to_grid,
)
from palantiri.wire import BadEvent


def el(n, role="AXButton", x=0, y=0, w=10, h=10, **kw):
    return {"n": n, "role": role, "x": x, "y": y, "w": w, "h": h, **kw}


def payload(elements=None, **kw):
    data = {"table": "t1", "frame_seq": 5, "frame": [800, 600], "elements": elements or []}
    data.update(kw)
    return data


# --------------------------------------------------------------------------- validation


def test_accepts_and_cleans():
    t, unchanged = parse_table(payload([
        el(1, title="Se\u200bnd\xad", label="a\x07b   c", value=" 5 "),
        el(2, role="  AXTextField ", enabled=False, layer="sheet", help="tip"),
    ]))
    assert not unchanged and t.id == "t1" and t.frame_seq == 5 and (t.width, t.height) == (800, 600)
    assert t.elements[0]["title"] == "Send"          # format characters removed outright
    assert t.elements[0]["label"] == "a b c"         # other non-printables become spaces
    assert t.elements[0]["value"] == "5"
    assert t.elements[1]["role"] == "AXTextField"
    assert t.elements[1]["enabled"] is False and t.elements[1]["layer"] == "sheet"
    assert not t.truncated


def test_text_caps():
    t, _ = parse_table(payload([el(1, role="R" * 100, title="x" * 500)]))
    assert len(t.elements[0]["role"]) == 64
    assert len(t.elements[0]["title"]) == 200
    assert clean_text("a\u202eb\u2060c\u200dd") == "abcd"


@pytest.mark.parametrize("bad", [
    {"table": ""}, {"table": "x" * 65}, {"table": "a\nb"}, {"table": 5},
    {"frame_seq": -1}, {"frame_seq": 1 << 32}, {"frame_seq": "1"}, {"frame_seq": True},
    {"frame": [0, 10]}, {"frame": [10]}, {"frame": "800x600"}, {"frame": [10.5, 10]},
    {"elements": "nope"}, {"elements": [el(1)] * 0 + [el(i + 1) for i in range(301)]},
    {"truncated": "yes"}, {"unchanged": 1},
])
def test_refuses_bad_tables(bad):
    with pytest.raises(BadEvent):
        parse_table(payload(**bad))


@pytest.mark.parametrize("bad_el", [
    "string", el(0), el(-1), {**el(1), "n": "1"}, {**el(1), "n": True}, el(1, role=""), el(1, role="  "),
    {**el(1), "role": None}, {**el(1), "x": 1.5}, {**el(1), "w": 1 << 31}, {k: v for k, v in el(1).items() if k != "h"},
    el(1, title=5), el(1, enabled="no"), el(1, layer="window"),
])
def test_refuses_bad_elements(bad_el):
    with pytest.raises(BadEvent):
        parse_table(payload([bad_el]))


def test_duplicate_n_refused():
    with pytest.raises(BadEvent):
        parse_table(payload([el(1), el(1, x=50)]))
    # even when the duplicate would have been skipped
    with pytest.raises(BadEvent):
        parse_table(payload([el(1), el(1, w=0)]))


def test_skips_empty_and_offscreen():
    t, _ = parse_table(payload([
        el(1, w=0), el(2, h=-5), el(3, x=795, w=20), el(4, x=-30, w=20), el(5, y=595, h=8), el(6, x=790, w=10),
    ]))
    # #3 centre 805 (out), #4 centre -20 (out), #5 centre 599 (in), #6 centre 795 (in)
    assert [e["n"] for e in t.elements] == [5, 6]


def test_cap_150_and_truncated():
    t, _ = parse_table(payload([el(i + 1) for i in range(300)]))
    assert len(t.elements) == 150 and t.truncated
    assert [e["n"] for e in t.elements[:3]] == [1, 2, 3]   # client order kept
    t, _ = parse_table(payload([el(i + 1) for i in range(150)]))
    assert len(t.elements) == 150 and not t.truncated
    t, _ = parse_table(payload([el(1)], truncated=True))
    assert t.truncated


def test_missing_elements_is_empty_table():
    data = payload()
    del data["elements"]
    t, _ = parse_table(data)
    assert t.elements == []


# --------------------------------------------------------------------------- table lookups


def test_get_and_at():
    t = ElementTable("t", 1, 800, 600, [
        el(1, x=0, y=0, w=100, h=100), el(2, x=10, y=10, w=20, h=20), el(3, x=10, y=10, w=20, h=20),
    ], False)
    assert t.get(2)["n"] == 2 and t.get(9) is None
    assert t.at(15, 15)["n"] == 2              # smallest; tie -> lowest n
    assert t.at(50, 50)["n"] == 1
    assert t.at(100, 50) is None               # right edge is exclusive
    assert t.at(500, 500) is None


def test_prompt_lines():
    t = ElementTable("t", 1, 800, 600, [
        el(1, x=10, y=20, w=30, h=10, title="Send"),
        el(2, role="AXTextField", x=0, y=0, w=100, h=20, placeholder="Search", value="cats"),
        el(3, role="AXCheckBox", x=0, y=0, w=10, h=10, label="Same", value="Same", enabled=False, layer="menu"),
        el(4, role="", x=0, y=0, w=4, h=4),
        el(5, role="field", x=0, y=0, w=4, h=4, title="x" * 70),
    ], False)
    lines = t.prompt_lines()
    assert lines[0] == '#1 button "Send" @25,25'
    assert lines[1] == '#2 textfield "Search" = "cats" @50,10'
    assert lines[2] == '#3 checkbox "Same" (disabled) (in open menu) @5,5'
    assert lines[3] == "#4 element @2,2"
    assert lines[4] == f'#5 field "{"x" * 60}" @2,2'
    norm = t.prompt_lines("norm1000")
    assert norm[0].endswith("@31,42")         # 25/800, 25/600 on the grid


def test_prompt_lines_cap():
    t = ElementTable("t", 1, 800, 600, [el(i + 1) for i in range(200)], False)
    assert len(t.prompt_lines()) == 150


def test_px_to_grid():
    assert px_to_grid(0, 800) == 0
    assert px_to_grid(799, 800) == 999
    assert px_to_grid(400, 800) == 500
    assert px_to_grid(10, 0) == 0


# --------------------------------------------------------------------------- naming helpers


def test_names_and_describe():
    e = {"role": "AXButton", "title": "  ", "label": " Send ", "help": "Sends", "id": "send-btn"}
    assert element_name(e) == "Send"
    assert element_names(e) == ["Send", "Sends", "send-btn"]
    assert describe(e) == 'button "Send"'
    unnamed = {"role": "AXTextField", "ancestor": "Search"}
    assert element_name(unnamed) == ""
    assert element_names(unnamed) == ["Search"]
    assert describe(unnamed) == 'textfield in "Search"'
    assert describe({"role": "AXGroup"}) == "group"
    assert describe({}) == "element"
    assert element_names({"role": "x"}) == []
    assert describe({"role": "AXButton", "title": 'a "b"\n' + "z" * 100}) == 'button "a \\"b\\"\\n' + "z" * 74 + '"'
    assert describe({"role": "combobox", "placeholder": "To"}) == 'combobox "To"'


# --------------------------------------------------------------------------- store


def test_store_for_frame_and_unchanged():
    s = TableStore()
    assert s.latest() is None and s.for_frame(800, 600) is None
    s.accept(payload([el(1)]))
    assert s.for_frame(800, 600).id == "t1"
    assert s.for_frame(1024, 768) is None
    s.accept({"table": "t1", "frame_seq": 9, "frame": [800, 600], "unchanged": True})
    assert s.latest().frame_seq == 9 and len(s.latest().elements) == 1
    s.accept({"table": "t1", "frame_seq": 7, "frame": [800, 600], "unchanged": True})
    assert s.latest().frame_seq == 9            # max of the two
    s.accept({"table": "other", "frame_seq": 20, "frame": [800, 600], "unchanged": True})
    s.accept({"table": "t1", "frame_seq": 20, "frame": [10, 10], "unchanged": True})
    assert s.latest().frame_seq == 9            # ignored: wrong id / size
    with pytest.raises(BadEvent):
        s.accept(payload([el(1), el(1)]))
    assert s.latest().id == "t1"                # a refused table leaves the old one


async def test_wait_for_returns_immediately_without_tables():
    s = TableStore()
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    assert await s.wait_for(5, 800, 600, timeout=1.0) is None
    assert loop.time() - t0 < 0.1


async def test_wait_for_wakes_on_new_table():
    s = TableStore()
    s.accept(payload([el(1)], frame_seq=1))

    async def later():
        await asyncio.sleep(0.02)
        s.accept(payload([el(2)], frame_seq=4, table="t2"))

    task = asyncio.create_task(later())
    t = await s.wait_for(3, 800, 600, timeout=1.0)
    await task
    assert t is not None and t.id == "t2"


async def test_wait_for_wakes_on_unchanged_and_threads():
    s = TableStore()
    s.accept(payload([el(1)], frame_seq=1))
    threading.Timer(0.02, lambda: s.accept(
        {"table": "t1", "frame_seq": 6, "frame": [800, 600], "unchanged": True})).start()
    t = await s.wait_for(6, 800, 600, timeout=1.0)
    assert t is not None and t.frame_seq == 6


async def test_wait_for_times_out_with_old_table_and_size_check():
    s = TableStore()
    s.accept(payload([el(1)], frame_seq=1))
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    t = await s.wait_for(10, 800, 600, timeout=0.05)
    assert t is not None and t.frame_seq == 1      # still for_frame after the timeout
    assert 0.04 <= loop.time() - t0 < 0.5
    assert await s.wait_for(1, 1024, 768) is None  # size mismatch


async def test_next_table():
    s = TableStore()
    s.accept(payload([el(1)]))
    first = s.latest()
    assert await s.next_table(None) is first

    async def later():
        await asyncio.sleep(0.02)
        s.accept({"table": "t1", "frame_seq": 99, "frame": [800, 600], "unchanged": True})
        await asyncio.sleep(0.02)
        s.accept(payload([el(3)], table="t3"))

    task = asyncio.create_task(later())
    nxt = await s.next_table(first, timeout=1.0)
    await task
    assert nxt.id == "t3"
    assert await s.next_table(s.latest(), timeout=0.02) is None
