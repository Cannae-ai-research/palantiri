"""Live clicks: numbers mean the list the model saw, and the safety check answers on this Mac first."""

from __future__ import annotations

import types

from palantiri.command import ALLOW, CONFIRM, Command
from palantiri.decide.fake import FakeDecider
from palantiri.elements import TableStore
from palantiri.live import agent as A
from palantiri.live.realtime import LiveEvent
from palantiri.models.planner import ProviderError
from palantiri.models.providers import ProviderError as ServiceError
from palantiri.planner.loop import Brain
from palantiri.safety.gate import Gate

W, H = 1280, 832


def table(i, *names):
    return {"table": f"e{i}", "frame_seq": i, "frame": [W, H], "elements": [
        {"n": k + 1, "role": "AXButton", "x": 10, "y": 10 + 40 * k, "w": 80, "h": 30, "title": x}
        for k, x in enumerate(names)]}


async def test_numbers_mean_the_list_the_reply_was_made_from():
    got = {}

    class S:
        mode = "action"
        busy = False
        frames_held = None
        tables = TableStore()
        ring = types.SimpleNamespace(latest=lambda: None)

        def emit(self, *a):
            pass

        async def live_run(self, lines, *, draw_only, shown=None):
            got["shown"] = shown
            return {"ok": True}

    class B:
        max_fps, speak = 1.0, False

        async def send_image(self, jpeg, note=""):
            return ""

    frame = types.SimpleNamespace(width=W, height=H, jpeg=b"", seq=1)
    agent = A.LiveAgent(S(), B())
    agent._show_after = lambda *a, **k: _false()
    A_seen = A.seen_size
    A.seen_size = lambda w, h: (w, h)
    try:
        S.tables.accept(table(1, "Save", "Share"))
        assert await agent._send_frame(frame)
        await agent.on_event(LiveEvent("response_started"))
        S.tables.accept(table(2, "New", "Save", "Share"))
        assert await agent._send_frame(frame)                 # a newer screen while it is thinking
    finally:
        A.seen_size = A_seen
    await agent.tool_act(["press #2"])
    assert got["shown"].get(2)["title"] == "Share"


async def _false():
    return False


def test_the_batch_uses_the_pinned_list():
    store = TableStore()
    store.accept(table(1, "Save", "Share"))
    seen = store.latest()
    store.accept(table(2, "New", "Save", "Share"))
    frame = types.SimpleNamespace(width=W, height=H, seq=2)
    b = types.SimpleNamespace(ring=types.SimpleNamespace(latest=lambda: frame), tables=store, platform="macos",
                              can_draw=False, shown_table=seen, _table_for=lambda f: store.latest())
    cmd = Brain.parse_batch(b, ["press #2"])[0]
    assert (cmd.element["title"], cmd.table) == ("Share", "e1")


def click():
    return Command("click", raw="click 5 5", x=5, y=5)


def button(name):
    return [{"n": 1, "role": "AXButton", "title": name, "x": 0, "y": 0, "w": 20, "h": 20}]


def live_gate(decider):
    g = Gate(decider)
    g.offline_first = True
    return g


async def test_a_named_harmless_click_does_not_wait_for_the_online_check():
    d = FakeDecider({"risk": 4})
    v = await live_gate(d).assess(click(), targets=button("Next page"))
    assert v.action == ALLOW and len(d.calls) == 0


async def test_risky_clicks_still_ask_the_user():
    d = FakeDecider({"risk": 0})
    v = await live_gate(d).assess(click(), targets=button("Delete account"))
    assert v.action == CONFIRM


async def test_unclear_steps_still_go_to_the_online_check():
    d = FakeDecider({"risk": 4})
    v = await live_gate(d).assess(click())                    # nothing known under the pointer
    assert v.action == CONFIRM and len(d.calls) == 1
    v = await live_gate(d).assess(Command("type", raw='type "x"', text="x"))
    assert v.action == CONFIRM and len(d.calls) == 2


async def test_a_refusing_online_check_is_not_asked_again():
    class Gone:
        name, text_only, calls = "gone", False, 0

        async def decide(self, *a, **k):
            self.calls += 1
            try:
                raise ServiceError("no such model", provider="openai", status=404)
            except ServiceError as exc:
                raise ProviderError(str(exc)) from None       # how the planner models report it

    d = Gone()
    for _ in range(3):
        v = await live_gate(d).assess(click())
        assert v.action == ALLOW and v.backend.startswith("local")
    assert d.calls == 1


async def test_a_passing_failure_is_asked_again():
    d = FakeDecider({"risk": RuntimeError("down")})
    g = live_gate(d)
    await g.assess(click())
    await g.assess(click())
    assert len(d.calls) == 2


# -- typed text is read back ----------------------------------------------------------------


def typing_agent(monkeypatch, check, moved_on=False):
    notes = []

    class S:
        mode, busy = "action", False
        tables = TableStore()
        ring = types.SimpleNamespace(latest=lambda: None)

        def emit(self, *a):
            pass

        async def live_run(self, lines, *, draw_only, shown=None):
            typed = [ln.split('"')[1] for ln in lines if ln.startswith("type")]
            return {"ok": True, **({"typed": typed, "moved_on": moved_on} if typed else {})}

        async def typed_check(self, texts):
            return check

    class B:
        max_fps, speak = 1.0, False

        async def send_note(self, text, respond=True):
            notes.append(text)

    agent = A.LiveAgent(S(), B())
    agent._show_after = lambda *a, **k: _false()
    return agent, notes


async def say(agent, text):
    import asyncio

    await agent.on_event(LiveEvent("response_started"))
    await agent.on_event(LiveEvent("agent_text", text=text))
    await agent.on_event(LiveEvent("response_done"))
    await asyncio.sleep(0.01)


async def test_text_that_is_not_there_is_a_failure_and_a_false_done_is_corrected(monkeypatch):
    agent, notes = typing_agent(monkeypatch, ([False, False], "\n"))
    res = await agent.tool_act(['type "Milk"', "press return", 'type "Bread"'])
    assert res["ok"] is False and "is empty" in res["error"] and "typed" not in res
    assert "failed" in res["recent"][-1]
    await say(agent, "Done, I added milk and bread.")
    assert len(notes) == 1 and "that was wrong" in notes[0]
    await say(agent, "Sorry, it is not there yet.")
    assert len(notes) == 1                                    # once, never a loop


async def test_text_that_is_there_passes(monkeypatch):
    agent, notes = typing_agent(monkeypatch, ([True], "Milk"))
    res = await agent.tool_act(['type "Milk"'])
    assert res["ok"] is True and "holds all" in res["text_check"]
    await say(agent, "Done.")
    assert notes == []


async def test_sent_or_unreadable_text_is_never_called_written_or_failed(monkeypatch):
    agent, notes = typing_agent(monkeypatch, ([False], ""), moved_on=True)
    res = await agent.tool_act(['type "hello"', "press return"])
    assert res["ok"] is True and "may have been sent" in res["text_check"]
    agent, notes = typing_agent(monkeypatch, None)
    res = await agent.tool_act(['type "hello"'])
    assert res["ok"] is True and "could not read" in res["text_check"]


async def test_history_names_buttons_and_flags_repeats(monkeypatch):
    agent, _ = typing_agent(monkeypatch, None)
    store = TableStore()
    store.accept(table(1, "Checklist", "New Note"))
    agent.sent_table = store.latest()
    res = await agent.tool_act(["press #2"])
    assert res["recent"] == ['press button "New Note" -> worked'] and "repeated" not in res
    store.accept(table(2, "New Note"))                        # same button, another number
    agent.sent_table = store.latest()
    res = await agent.tool_act(["press #1"])
    assert "2 times" in res["repeated"]
    await agent.on_event(LiveEvent("user_text", text="another one", final=True))
    assert "repeated" not in await agent.tool_act(["press #1"])
