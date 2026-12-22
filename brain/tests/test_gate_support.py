"""Builders for gate tests: commands, elements and a small line runner.

The grammar is another module's job; these build `Command`s directly in the
shape the grammar produces.
"""

from __future__ import annotations

from palantiri.command import Command, canonical_key, parse_chord, unsided
from palantiri.decide import FakeDecider
from palantiri.safety.gate import Gate, quote


def press(chord: str, platform: str = "macos") -> Command:
    keys = parse_chord(chord, platform)
    assert keys is not None, chord
    return Command("press", raw=f"press {chord}", keys=keys)


def hold(key: str, platform: str = "macos") -> Command:
    if key.startswith("mouse"):
        return Command("hold", raw="hold mouse", mouse=True)
    k = canonical_key(key, platform)
    assert k is not None, key
    return Command("hold", raw=f"hold {key}", keys=(k,))


def release(key: str, platform: str = "macos") -> Command:
    if key == "all":
        return Command("release", raw="release all", release_all=True)
    if key.startswith("mouse"):
        return Command("release", raw="release mouse", mouse=True)
    k = canonical_key(key, platform)
    assert k is not None, key
    return Command("release", raw=f"release {key}", keys=(k,))


def typ(text: str) -> Command:
    return Command("type", raw=f"type {quote(text)}", text=text)


def click(x: int, y: int) -> Command:
    return Command("click", raw=f"click {x} {y}", x=x, y=y)


def double(x: int, y: int) -> Command:
    return Command("double", raw=f"double {x} {y}", x=x, y=y)


def drag(x: int, y: int, x2: int, y2: int) -> Command:
    return Command("drag", raw=f"drag {x} {y} {x2} {y2}", x=x, y=y, x2=x2, y2=y2)


def move(x: int, y: int) -> Command:
    return Command("move", raw=f"move {x} {y}", x=x, y=y)


def el_press(n: int, el: dict) -> Command:
    return Command("el_press", raw=f"press #{n}", element=el, element_n=n)


def el_type(n: int, el: dict, text: str) -> Command:
    return Command("el_type", raw=f"type #{n} {quote(text)}", element=el, element_n=n, text=text)


def el_focus(n: int, el: dict) -> Command:
    return Command("el_focus", raw=f"focus #{n}", element=el, element_n=n)


def el(role: str = "AXButton", title: str | None = None, **kw) -> dict:
    d = {"role": role, "x": 0, "y": 0, "w": 10, "h": 10}
    if title is not None:
        d["title"] = title
    d.update(kw)
    return d


DELETE = el("AXButton", "Delete selected", id="delete-button")
SEND = el("AXButton", "Send")
SEARCH_FIELD = el("AXSearchField", placeholder="Search")
FIELD = el("AXTextField", placeholder="Search", id="search-field")


class Asker:
    """Records summaries; answers with a fixed reply."""

    def __init__(self, reply: bool = False):
        self.reply = reply
        self.asked: list[str] = []

    async def __call__(self, cmd, verdict, summary):
        self.asked.append(summary)
        return self.reply


def gate(score: float | None = 0.0, *, reply: bool = False, platform: str = "macos", **kw) -> tuple[Gate, Asker]:
    """A gate over a fake decider scoring `score` on the 0..4 scale."""
    asker = Asker(reply)
    decider = kw.pop("decider", None) or FakeDecider({"risk": score})
    return Gate(decider, platform=platform, ask=asker, **kw), asker


async def run(g: Gate, cmd: Command, **assess_kw):
    """assess + finalize one line, returning the final verdict."""
    v = await g.assess(cmd, **assess_kw)
    return await g.finalize(cmd, v)


def keyset(*names: str) -> set[str]:
    return {unsided(canonical_key(n) or n) for n in names}
