"""Accessibility element tables (spec 02 section 14, spec 01 section 5.10).

The client pushes a numbered table of the target app's elements with each
`ax.elements` event. `TableStore.accept` validates and cleans it; the planner
shows it to the model as `#N ...` prompt lines and the grammar resolves `#N`
references against it.

This module also holds the small naming helpers the safety gate uses
(`element_name`, `element_names`, `describe`) and the canonical `quote`
used for display and the wire (the grammar re-exports it).
"""

from __future__ import annotations

import asyncio
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .wire import BadEvent

WIRE_MAX = 300          # a longer list refuses the whole table
TABLE_CAP = 150         # elements kept (client order: actionable and enabled first)
PROMPT_CAP = 150        # prompt lines at most
TEXT_CAP = 200          # cleaned text per field
ROLE_CAP = 64
PROMPT_TEXT_CAP = 60    # name / value shown in prompt lines
DESCRIBE_CAP = 80       # name / ancestor in describe()
TABLE_ID_MAX = 64
INT32 = (-(1 << 31), (1 << 31) - 1)
SEQ_MAX = (1 << 32) - 1

NAME_KEYS = ("title", "label", "placeholder", "help", "id")
TEXT_KEYS = ("title", "label", "placeholder", "id", "value", "help", "ancestor", "dialog")
LAYERS = frozenset({"menu", "popover", "sheet", "dialog"})

ACTIONABLE_ROLES = frozenset({
    "AXButton", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXLink",
    "AXDisclosureTriangle", "AXTab", "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXCell",
    "AXRow", "AXSlider", "AXIncrementor", "AXColorWell",
})


# --------------------------------------------------------------------------- text helpers


def quote(text: str) -> str:
    """Canonical double-quoted form: escapes backslash, quote, newline and tab."""
    body = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{body}"'


def clean_text(value: str, cap: int = TEXT_CAP) -> str:
    """Element text as the model may see it.

    Format characters (zero-width spaces, joiners, soft hyphens, direction
    marks: Unicode category Cf) are removed outright so they cannot split or
    disguise words; any other non-printable becomes a space; whitespace is
    collapsed and the result capped.
    """
    out = []
    for ch in value:
        if unicodedata.category(ch) == "Cf":
            continue
        out.append(ch if ch.isprintable() else " ")
    return " ".join("".join(out).split())[:cap]


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def short_role(el: dict[str, Any]) -> str:
    """`AXButton` -> `button`; lower-case client roles stay; missing -> `element`."""
    role = el.get("role")
    if not isinstance(role, str) or not role.strip():
        return "element"
    role = role.strip()
    if role.startswith("AX") and len(role) > 2:
        role = role[2:]
    return role.lower()


def element_name(el: dict[str, Any]) -> str:
    """First non-blank of title, label, placeholder, help, id (trimmed); '' if none."""
    for key in NAME_KEYS:
        v = el.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def element_names(el: dict[str, Any]) -> list[str]:
    """Every non-blank name key, or the ancestor when there is none."""
    names = [v.strip() for k in NAME_KEYS if isinstance(v := el.get(k), str) and v.strip()]
    if names:
        return names
    anc = el.get("ancestor")
    return [anc.strip()] if isinstance(anc, str) and anc.strip() else []


def describe(el: dict[str, Any]) -> str:
    """`button "Send"`, `textfield in "Search"`, or just the role (logs, confirmations)."""
    role = short_role(el)
    name = element_name(el)
    if name:
        return f"{role} {quote(name[:DESCRIBE_CAP])}"
    anc = el.get("ancestor")
    if isinstance(anc, str) and anc.strip():
        return f"{role} in {quote(anc.strip()[:DESCRIBE_CAP])}"
    return role


element_describe = describe


def centre(el: dict[str, Any]) -> tuple[int, int]:
    return (int(el["x"]) + int(el["w"]) // 2, int(el["y"]) + int(el["h"]) // 2)


def px_to_grid(v: int, size: int) -> int:
    """Pixel coordinate -> 0-1000 grid (inverse of the grammar's grid -> pixel map)."""
    if size <= 0:
        return 0
    return max(0, min(1000, int(v * 1000 / size + 0.5)))


# --------------------------------------------------------------------------- table


@dataclass
class ElementTable:
    id: str
    frame_seq: int
    width: int
    height: int
    elements: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False

    def get(self, n: int) -> dict[str, Any] | None:
        for el in self.elements:
            if el.get("n") == n:
                return el
        return None

    def at(self, x: int, y: int) -> dict[str, Any] | None:
        """Smallest-area element containing the point; ties go to the lowest n."""
        best: dict[str, Any] | None = None
        best_key: tuple[int, int] | None = None
        for el in self.elements:
            ex, ey, ew, eh = el["x"], el["y"], el["w"], el["h"]
            if ex <= x < ex + ew and ey <= y < ey + eh:
                key = (ew * eh, el["n"])
                if best_key is None or key < best_key:
                    best, best_key = el, key
        return best

    def prompt_lines(self, space: str = "pixels", seen: tuple[int, int] | None = None,
                     view: tuple[int, int, int, int] | None = None) -> list[str]:
        """`#N role ["name"] [= "value"] [(disabled)] [(in open <layer>)] @cx,cy` lines."""
        lines = []
        x0, y0, vw, vh = view or (0, 0, self.width, self.height)
        shown = self.elements
        if view:
            shown = [el for el in shown if x0 <= centre(el)[0] < x0 + vw and y0 <= centre(el)[1] < y0 + vh]
        for el in shown[:PROMPT_CAP]:
            parts = [f"#{el['n']}", short_role(el)]
            name = element_name(el)
            if name:
                parts.append(quote(name[:PROMPT_TEXT_CAP]))
            value = el.get("value")
            if isinstance(value, str) and value.strip() and value.strip() != name:
                parts.append("= " + quote(value.strip()[:PROMPT_TEXT_CAP]))
            if el.get("enabled") is False:
                parts.append("(disabled)")
            layer = el.get("layer")
            if layer in LAYERS:
                parts.append(f"(in open {layer})")
            cx, cy = centre(el)
            if space == "norm1000":
                cx, cy = px_to_grid(cx, self.width), px_to_grid(cy, self.height)
            elif seen and vw > 0 and vh > 0:
                cx, cy = int((cx - x0) * seen[0] / vw), int((cy - y0) * seen[1] / vh)
            parts.append(f"@{cx},{cy}")
            lines.append(" ".join(parts))
        return lines


def _clean_element(raw: object, width: int, height: int) -> dict[str, Any] | None:
    """Validated, cleaned element; None to skip it silently; raises BadEvent to refuse the table."""
    if not isinstance(raw, dict):
        raise BadEvent("element is not an object")
    n = raw.get("n")
    if not _is_int(n) or n < 1:
        raise BadEvent("element n must be an int >= 1")
    role = raw.get("role")
    if not isinstance(role, str):
        raise BadEvent("element role must be text")
    role = clean_text(role, ROLE_CAP)
    if not role:
        raise BadEvent("element role is empty")
    box = []
    for key in ("x", "y", "w", "h"):
        v = raw.get(key)
        if not _is_int(v) or not INT32[0] <= v <= INT32[1]:
            raise BadEvent(f"element {key} must be a 32-bit int")
        box.append(v)
    x, y, w, h = box
    el: dict[str, Any] = {"n": n, "role": role, "x": x, "y": y, "w": w, "h": h}
    for key in TEXT_KEYS:
        v = raw.get(key)
        if v is None:
            continue
        if not isinstance(v, str):
            raise BadEvent(f"element {key} must be text")
        text = clean_text(v)
        if text:
            el[key] = text
    enabled = raw.get("enabled")
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise BadEvent("element enabled must be a bool")
        el["enabled"] = enabled
    layer = raw.get("layer")
    if layer is not None:
        if layer not in LAYERS:
            raise BadEvent("element layer is not menu, popover, sheet or dialog")
        el["layer"] = layer
    # Skipped silently: empty boxes, and anything whose centre the screenshot does not show.
    if w <= 0 or h <= 0:
        return None
    cx, cy = x + w // 2, y + h // 2
    if not (0 <= cx < width and 0 <= cy < height):
        return None
    return el


def parse_table(data: dict[str, Any]) -> tuple[ElementTable, bool]:
    """Validate an `ax.elements` payload. Returns (table, unchanged flag).

    For an `unchanged` update the returned table carries no elements; only its
    id, seq and size matter.
    """
    if not isinstance(data, dict):
        raise BadEvent("ax.elements data is not an object")
    tid = data.get("table")
    if not isinstance(tid, str) or not 1 <= len(tid) <= TABLE_ID_MAX or not tid.isprintable():
        raise BadEvent("bad table id")
    seq = data.get("frame_seq")
    if not _is_int(seq) or not 0 <= seq <= SEQ_MAX:
        raise BadEvent("bad frame_seq")
    frame = data.get("frame")
    if (not isinstance(frame, (list, tuple)) or len(frame) != 2
            or not all(_is_int(v) and v > 0 for v in frame)):
        raise BadEvent("bad frame size")
    width, height = int(frame[0]), int(frame[1])
    unchanged = data.get("unchanged", False)
    if not isinstance(unchanged, bool):
        raise BadEvent("bad unchanged flag")
    truncated = data.get("truncated", False)
    if not isinstance(truncated, bool):
        raise BadEvent("bad truncated flag")
    if unchanged:
        return ElementTable(tid, seq, width, height, [], truncated), True
    raw_elements = data.get("elements", [])
    if raw_elements is None:
        raw_elements = []
    if not isinstance(raw_elements, list):
        raise BadEvent("elements must be a list")
    if len(raw_elements) > WIRE_MAX:
        raise BadEvent(f"more than {WIRE_MAX} elements")
    seen: set[int] = set()
    kept: list[dict[str, Any]] = []
    capped = False
    for raw in raw_elements:
        el = _clean_element(raw, width, height)
        n = raw["n"]  # validated above
        if n in seen:
            raise BadEvent(f"duplicate element n {n}")
        seen.add(n)
        if el is None:
            continue
        if len(kept) >= TABLE_CAP:
            capped = True   # keep validating the rest; a bad one still refuses the table
            continue
        kept.append(el)
    return ElementTable(tid, seq, width, height, kept, truncated or capped), False


class TableStore:
    """Holds the latest element table; wakes async waiters when it changes.

    Safe to call `accept` from any thread; waiters are woken on their own loop.
    """

    def __init__(self) -> None:
        self._latest: ElementTable | None = None
        self._version = 0
        self._lock = threading.Lock()
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def accept(self, data: dict[str, Any]) -> None:
        table, unchanged = parse_table(data)
        with self._lock:
            if unchanged:
                cur = self._latest
                if cur is None or cur.id != table.id or (cur.width, cur.height) != (table.width, table.height):
                    return
                cur.frame_seq = max(cur.frame_seq, table.frame_seq)
            else:
                self._latest = table
                self._version += 1
        self._wake()

    def clear(self) -> None:
        with self._lock:
            self._latest = None
            self._version += 1
        self._wake()

    def latest(self) -> ElementTable | None:
        with self._lock:
            return self._latest

    def for_frame(self, width: int, height: int) -> ElementTable | None:
        t = self.latest()
        if t is None or (t.width, t.height) != (width, height):
            return None
        return t

    def _wake(self) -> None:
        with self._lock:
            waiters = list(self._waiters)
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:   # loop closed
                pass

    async def _wait(self, ready, timeout: float) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        event = asyncio.Event()
        entry = (loop, event)
        with self._lock:
            self._waiters.append(entry)
        try:
            while not ready():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return False
                event.clear()
                try:
                    await asyncio.wait_for(event.wait(), remaining)
                except TimeoutError:
                    return ready()
            return True
        finally:
            with self._lock:
                if entry in self._waiters:
                    self._waiters.remove(entry)

    async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.3) -> ElementTable | None:
        """Wait until the latest table is for frame `seq` or newer, then `for_frame`.

        Returns at once when no table was ever received (the client may not
        send tables at all).
        """
        if self.latest() is None:
            return None

        def ready() -> bool:
            t = self.latest()
            return t is not None and t.frame_seq >= seq

        await self._wait(ready, timeout)
        return self.for_frame(width, height)

    async def next_table(self, previous: ElementTable | None, timeout: float = 30.0) -> ElementTable | None:
        """Wait for a table with new contents (not just an `unchanged` seq bump)."""
        with self._lock:
            start = self._version
            cur = self._latest
        if cur is not None and cur is not previous:
            return cur

        def ready() -> bool:
            with self._lock:
                return self._version != start

        if await self._wait(ready, timeout):
            return self.latest()
        return None
