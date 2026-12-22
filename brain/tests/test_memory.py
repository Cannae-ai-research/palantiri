import json
import os

from palantiri import memory
from palantiri.grammar import parse_line


def test_add_list_forget_and_private_file():
    assert memory.items() == [] and memory.block() == ""
    a = memory.add("The user wants YouTube at 1.5x speed.")
    memory.add("  the user wants youtube at 1.5x speed  ")          # the same note is kept once
    memory.add("The user's name is Maya.")
    assert [r["text"] for r in memory.items()] == ["The user wants YouTube at 1.5x speed.", "The user's name is Maya."]
    assert memory.block().startswith("- The user wants YouTube")
    assert oct(os.stat(memory.path()).st_mode & 0o777) == "0o600"     # private to the user
    assert [r["text"] for r in memory.forget("youtube speed")] == [a["text"]]
    assert memory.forget(memory.items()[0]["id"])
    assert memory.items() == [] and json.loads(memory.path().read_text())["items"] == []


def test_notes_are_short_and_capped():
    memory.add("x" * 900)
    assert len(memory.items()[0]["text"]) == memory.MAX_TEXT
    for i in range(memory.MAX_ITEMS + 5):
        memory.add(f"note number {i}")
    assert len(memory.items()) == memory.MAX_ITEMS


def test_planner_can_remember_and_forget():
    assert parse_line('remember "The user likes dark mode."', 100, 100).verb == "remember"
    assert parse_line('forget "dark mode"', 100, 100).verb == "forget"


async def test_live_remember_tool_saves_and_updates_instructions():
    from palantiri.live import agent as A

    sent = []

    class B:
        max_fps = 1.0
        speak = False
        coordinate_space = "pixels"

        async def update_instructions(self, text):
            sent.append(text)

    class S:
        displays = {}
        mode = "action"

    ag = A.LiveAgent(S(), B())
    res = await ag.tool_remember(note="The user wants replies in French.")
    assert res["ok"] and "French" in memory.block()
    assert sent and "The user wants replies in French." in sent[-1]       # the running session knows at once
    res = await ag.tool_forget(what="french")
    assert res["ok"] and memory.items() == []


def test_leaked_model_tokens_are_dropped():
    assert parse_line('done "Remembered it."<|close|>', 100, 100).raw == 'done "Remembered it."'
