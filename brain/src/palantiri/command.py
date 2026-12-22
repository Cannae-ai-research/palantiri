"""Shared command vocabulary: parsed command lines, verdicts, verb classes and
key names. The grammar produces `Command`s; the safety gate returns
`Verdict`s; the loop, the session and the executor bridge pass both around.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------------- verbs

MUTATING = frozenset({
    "click", "double", "drag", "type", "press", "hold", "scroll", "open", "copy",
    "el_press", "el_type", "el_focus",
})
POINTER = frozenset({"move", "click", "double", "drag", "scroll", "inspect"})
DRAW_VERBS = frozenset({
    "box", "highlight", "circle", "ellipse", "line", "arrow", "stroke", "step", "label", "card",
    "text", "pen", "marker", "erase", "clear", "answer",
})
COORD = POINTER | {"point_at", "circle", "arrow", "highlight", "copy"}
GUIDE_VERBS = frozenset({"say", "done", "note", "task", "wait", "inspect", "point_at", "el_point", "remember",
                         "forget"}) | DRAW_VERBS
ELEMENT_VERBS = frozenset({"el_press", "el_type", "el_focus", "el_point"})
FOCUS_MOVING = frozenset({"el_focus", "el_type", "el_press", "click", "double", "drag", "open", "type"})
TEXT_ROLES = frozenset({"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "field", "combobox"})

# --------------------------------------------------------------------------- keys

MODIFIERS = frozenset({"cmd", "shift", "option", "control", "fn"})
SIDED = {"rightcmd": "cmd", "rightshift": "shift", "rightoption": "option", "rightcontrol": "control"}
NAMED_KEYS = frozenset({
    "return", "tab", "space", "delete", "escape", "forwarddelete", "home", "end", "pageup", "pagedown",
    "left", "right", "down", "up", "help", "capslock", "volumeup", "volumedown", "mute",
    *(f"f{i}" for i in range(1, 13)),
})
PUNCT_KEYS = frozenset("=+-][';\\,/.`")
KEY_ALIASES = {
    "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "⌘": "cmd",
    "rightwin": "rightcmd", "rightalt": "rightoption", "rightctrl": "rightcontrol",
    "alt": "option", "opt": "option", "⌥": "option",
    "ctrl": "control", "ctl": "control", "⌃": "control", "⇧": "shift",
    "enter": "return", "ret": "return", "↩": "return", "esc": "escape",
    "backspace": "delete", "bksp": "delete", "del": "forwarddelete",
    "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "spacebar": "space", "minus": "-", "equal": "=", "equals": "=", "comma": ",", "period": ".",
    "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'", "backtick": "`", "grave": "`",
    "plus": "+",
}
SAFE_KEYS = frozenset({"up", "down", "left", "right", "tab", "escape", "pageup", "pagedown", "home", "end"})


def canonical_key(name: str, platform: str = "macos") -> str | None:
    """Canonical key name, or None if unknown."""
    k = name.strip().lower()
    if not k:
        return None
    k = KEY_ALIASES.get(k, k)
    if platform == "windows" and k == "delete":
        k = "forwarddelete"
    if k in MODIFIERS or k in SIDED or k in NAMED_KEYS or k in PUNCT_KEYS:
        return k
    if len(k) == 1 and (k.isascii() and k.isalnum()):
        return k
    return None


def unsided(key: str) -> str:
    return SIDED.get(key, key)


def parse_chord(text: str, platform: str = "macos") -> tuple[str, ...] | None:
    """`cmd+shift+t` -> ("cmd", "shift", "t"). `cmd++` is cmd plus `+`."""
    s = "".join(text.split())
    if not s or s == "+":
        return None
    parts: list[str] = []
    if s.endswith("++"):
        head, parts = s[:-2], ["+"]
        if not head:
            return None
        raw = head.split("+")
    else:
        raw = s.split("+")
    keys = []
    for p in raw:
        if not p:
            return None
        k = canonical_key(p, platform)
        if k is None:
            return None
        keys.append(k)
    keys.extend(parts)
    return tuple(keys)


# --------------------------------------------------------------------------- types


@dataclass
class Command:
    """One parsed planner line, in frame pixels.

    Fields used by verb:
      move/click/double: x, y (+ button, count for click)
      drag: x, y, x2, y2           scroll: x, y, dx, dy
      type: text                   press: keys          hold/release: keys or mouse button
      wait: ms                     inspect/copy: x, y, w, h
      open/say/note/done: text     task: op ("add"|"activate"|"done"), task_id or text
      el_press/el_focus/el_type/el_point: element (dict), element_n, table (+ text for el_type/label)
      point_at: x, y, label        drawing verbs: geometry in x,y,w,h,x2,y2,r,points, plus text/options
    """

    verb: str
    raw: str                         # canonical text (pixels), shown to gate/logs/client
    as_written: str = ""             # what the model wrote (for its own context)
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    w: int | None = None
    h: int | None = None
    r: int | None = None
    dx: int | None = None
    dy: int | None = None
    ms: int | None = None
    text: str | None = None
    keys: tuple[str, ...] = ()
    button: str = "left"
    count: int = 1
    mouse: bool = False              # hold/release of the mouse button
    release_all: bool = False
    op: str | None = None            # task op
    task_id: int | None = None
    label: str | None = None
    element: dict[str, Any] | None = None
    element_n: int | None = None
    table: str | None = None
    points: list[tuple[int, int]] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)
    index: int = 0                   # line number in the reply

    @property
    def mutating(self) -> bool:
        return self.verb in MUTATING

    @property
    def point(self) -> tuple[int, int] | None:
        if self.x is None or self.y is None:
            return None
        return (self.x, self.y)

    def written(self) -> str:
        return self.as_written or self.raw


@dataclass
class Rejected:
    raw: str
    reason: str
    index: int = 0


ALLOW, CONFIRM, DENY = "allow", "confirm", "deny"


@dataclass
class Verdict:
    action: str                      # allow | confirm | deny
    reason: str = ""
    risk: float | None = None
    decision_ms: float = 0.0
    backend: str = ""
    fast: bool = False

    def replace(self, action: str, reason: str) -> "Verdict":
        return Verdict(action, reason, self.risk, self.decision_ms, self.backend, self.fast)


@dataclass
class ExecResult:
    """What the executor bridge reports for one line."""

    error: str | None = None         # None = ok; "code: detail" on failure
    posted_t: float | None = None    # brain clock when posted
    posted_client_t: float | None = None
    opened_app: str | None = None
    events: list[str] = field(default_factory=list)   # dry-run planned events
    skipped: bool = False            # stopped_before_send / not sent

    @property
    def ok(self) -> bool:
        return self.error is None and not self.skipped

    @property
    def code(self) -> str | None:
        return None if self.error is None else self.error.split(":", 1)[0].strip()
