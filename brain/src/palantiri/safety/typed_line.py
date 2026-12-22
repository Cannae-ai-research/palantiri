"""The line typed since the last Return, so a command typed in pieces is
checked as a whole when Return goes down (spec 1.12).

One record per session, shared by every gate of that session (tasks, MCP
acts, Live acts).
"""

from __future__ import annotations

from collections.abc import Iterable

from palantiri.command import CONFIRM, DENY, Command, unsided
from palantiri.safety.rules import CHORD_MODIFIERS, LINE_BREAKS, has_line_break, is_typed, text_rules

CAP = 4000
WHOLE_LINE = " (the whole typed line)"
TOO_LONG = f"the typed line is over {CAP} characters, too long to check"


def _ends_line(s: str, i: int) -> bool:
    """Is the line break at i a real end of line (not a backslash continuation)?"""
    if i > 0 and s[i - 1] == "\\":
        return False
    if s[i] == "\n" and i > 1 and s[i - 1] == "\r" and s[i - 2] == "\\":
        return False
    return True


def line_after(text: str) -> str | None:
    """Text after the last line break not preceded by a backslash, or None."""
    for i in range(len(text) - 1, -1, -1):
        if text[i] in LINE_BREAKS and _ends_line(text, i):
            return text[i + 1:]
    return None


def _held(held: Iterable[str]) -> frozenset[str]:
    return frozenset(unsided(k) for k in held) - {"mouse"}


def enters_line(cmd: Command, held: Iterable[str] = ()) -> bool:
    """Does this command put Return down (Return, a typed line break, Control+M/J)?"""
    h = _held(held)
    if is_typed(cmd):
        text = cmd.text or ""
        if has_line_break(text):
            return True
        return "control" in h and any(c in "mjMJ" for c in text)
    if cmd.verb in ("press", "hold") and not cmd.mouse and cmd.keys:
        own = frozenset(unsided(k) for k in cmd.keys)
        down = own | h
        if "return" in own:
            return True
        if "control" in down and down & {"m", "j"} and (own & {"m", "j"} or "control" in own):
            return True
    return False


class TypedLine:
    def __init__(self) -> None:
        self.text = ""
        self.overflow = False

    def check(self, cmd: Command, held: Iterable[str] = (), platform: str = "macos") -> tuple[str, str] | None:
        """Verdict for the whole line when this command enters it. Pure."""
        if not enters_line(cmd, held):
            return None
        if not self.text and not self.overflow:
            return None
        h = _held(held)
        line = self.text
        if is_typed(cmd) and not (h & CHORD_MODIFIERS):
            line += cmd.text or ""
        v = text_rules(line, platform)
        if v:
            return v[0], v[1] + WHOLE_LINE
        if self.overflow:
            return CONFIRM, TOO_LONG
        return None

    def update(self, cmd: Command, held: Iterable[str] = ()) -> None:
        """Record a command that ran (call only when it was not denied)."""
        h = _held(held)
        if is_typed(cmd) and not (h & CHORD_MODIFIERS):
            t = self.text + (cmd.text or "")
            after = line_after(t)
            if after is not None:
                t = after
                self.overflow = False
            self.text = t
        elif enters_line(cmd, held):
            if not self.text.endswith("\\"):
                self.text = ""
                self.overflow = False
            else:
                self.text += "\n"
        elif cmd.verb == "press" and tuple(unsided(k) for k in cmd.keys) == ("delete",):
            self.text = self.text[:-1]
        if len(self.text) > CAP:
            self.text = self.text[-CAP:]
            self.overflow = True

    def clear(self) -> None:
        self.text = ""
        self.overflow = False


__all__ = ["CAP", "DENY", "TOO_LONG", "WHOLE_LINE", "TypedLine", "enters_line", "line_after"]
