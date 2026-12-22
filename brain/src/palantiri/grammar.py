"""The planner's command-line grammar (spec 02 sections 2, 3.1 and 15).

One command per line. `LineParser` is fed streamed model text and returns a
`Command` or `Rejected` for each complete line the moment its newline
arrives. Every `Command` carries canonical `raw` text in frame pixels (what
the gate, logs and client see) and `as_written`, the model's own line.

Ignored lines (blank, comments, prose, code-fence markers) produce nothing;
non-blank ignored lines are kept in `LineParser.prose`.

Rejections come in two flavours internally: *shape* errors (the arguments do
not fit the grammar at all) and *validation* errors (they fit, but a value is
out of range). A capitalised verb with a shape error is prose ("Move the
mouse to the button"); a lowercase one is rejected so the model gets
feedback.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from urllib.parse import unquote, urlsplit

from .command import DRAW_VERBS, Command, Rejected, parse_chord
from .elements import ElementTable, element_name, quote

__all__ = [
    "ALIASES",
    "CANNOT_DRAW",
    "VERBS",
    "LineParser",
    "clean_line",
    "parse_line",
    "quote",
    "recognise_link",
    "resolve_space",
    "validate_link",
]

# --------------------------------------------------------------------------- constants

MAX_TYPE = 2000
MAX_WAIT_MS = 10_000
MIN_COPY = 8
MAX_OPEN = 200
MAX_POINT_INSTRUCTION = 200
MAX_LABEL = 120
MAX_CARD = 600
MAX_ANSWER = 4000
MAX_ELEMENT = 100_000
INT32_MIN, INT32_MAX = -(1 << 31), (1 << 31) - 1
GRID = 1001  # norm1000 lines are validated as if the frame were 1001x1001

SPACES = ("pixels", "norm1000")

CANNOT_DRAW = ("this client cannot draw that; use say, point, or plain circle, arrow and highlight "
               "lines without labels, ids or options")
NO_TABLE = "no element table this turn; use coordinates"
EL_PRESS_OPTIONS = "press #N takes no options; use coordinates for right or multiple clicks"
OPEN_SCHEME_REFUSED = "open_scheme_refused: use an HTTP or HTTPS link or a mailto draft"
OPEN_INVALID_URL = "open_invalid_url: check the address and encode spaces as %20"

# Verbs as the model writes them (before aliasing).
BASE_VERBS = frozenset({
    "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait", "inspect",
    "copy", "open", "say", "note", "task", "done", "point", "focus", "remember", "forget",
}) | DRAW_VERBS

ALIASES: dict[str, str] = {
    "doubleclick": "double", "double_click": "double", "dblclick": "double",
    "rightclick": "click", "right_click": "click",
    "mouse_move": "move", "hover": "move",
    "key": "press", "hotkey": "press", "keypress": "press",
    "sleep": "wait", "finish": "done", "write": "type",
    "rect": "box", "rectangle": "box", "oval": "ellipse", "polyline": "stroke",
    "highlighter": "marker", "badge": "step", "eraser": "erase", "callout": "card",
}
RIGHT_ALIASES = frozenset({"rightclick", "right_click"})
VERBS = BASE_VERBS | frozenset(ALIASES) | {"ink"}

COLOURS = frozenset({
    "red", "orange", "yellow", "green", "mint", "teal", "cyan", "blue", "indigo", "purple", "pink",
    "brown", "gray", "white", "black",
})
SPEEDS = {"slow": 300, "normal": 700, "fast": 1600}

_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_ELEMENT = re.compile(r"#(\d+)")
_DRAW_ID = re.compile(r"[A-Za-z0-9_-]{1,24}")
_HEX = re.compile(r"#([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?")
_ICON = re.compile(r"[A-Za-z0-9._-]{1,64}")
_DECORATION = re.compile(r"^(?:[-*•>]+\s+|\d+[.)]\s+|`+)")
_CALL = re.compile(r"^([A-Za-z_]+)\((.*)\)\s*;?$")
_WORD = re.compile(r"^([A-Za-z_]+)")
_LANG_TAG = re.compile(r"^[A-Za-z0-9_-]+$")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_MD_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\s]*\)")
# Drawn text must never ask the user for a secret (the app never asks on screen).
_SECRET_ASK = re.compile(
    r"\b(?:passwords?|passcodes?|pins?)\b"
    r"|\b(?:verification|one[- ]?time|2fa|two[- ]factor|login|log-in|sms|authentication|auth|otp)\s+codes?\b",
    re.IGNORECASE,
)
_CURLY = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})


# --------------------------------------------------------------------------- errors


class _Reject(Exception):
    """A rejection. `shape` = the arguments do not fit the grammar (prose if capitalised)."""

    def __init__(self, reason: str, shape: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.shape = shape


def _shape(reason: str) -> _Reject:
    return _Reject(reason, shape=True)


# --------------------------------------------------------------------------- coordinate space


def resolve_space(setting: str, model_id: str = "") -> str:
    """`coordinate_space` config (auto | pixels | norm1000) -> the space to use.

    In auto mode Qwen3-VL (last path segment) and Gemini models use the
    0-1000 grid; everything else uses pixels.
    """
    if setting in SPACES:
        return setting
    mid = (model_id or "").lower()
    last = mid.rstrip("/").rsplit("/", 1)[-1]
    if re.match(r"qwen3-vl(?:$|[:-])", last) or "gemini" in mid:
        return "norm1000"
    return "pixels"


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else min(v, hi)


def _half_up(v: float) -> int:
    return math.floor(v + 0.5) if v >= 0 else -math.floor(-v + 0.5)


def grid_point(v: int, size: int) -> int:
    """0-1000 grid coordinate -> pixel."""
    return int(_clamp(int(_clamp(v, 0, 999) / 1000 * size), 0, size - 1))


def grid_length(v: int, size: int) -> int:
    """0-1000 grid length (width, height) -> pixels, at least 1."""
    return max(1, _half_up(_clamp(v, 0, 1000) / 1000 * size))


@dataclass
class _Ctx:
    width: int
    height: int
    space: str
    table: ElementTable | None
    platform: str
    can_draw: bool
    #: Pixel size of the (smaller) image the model actually saw, when it differs
    #: from the frame: its X Y are scaled up to frame pixels.
    seen: tuple[int, int] | None = None
    #: The part of the frame (x, y, w, h in frame pixels) that image showed.
    view: tuple[int, int, int, int] | None = None

    @property
    def norm(self) -> bool:
        return self.space == "norm1000"

    @property
    def bounds(self) -> tuple[int, int]:
        """The frame the model's numbers are validated against."""
        if self.norm:
            return (GRID, GRID)
        return self.seen or (self.width, self.height)

    def check(self, x: int, y: int) -> None:
        w, h = self.bounds
        ok = (0 <= x < w and 0 <= y < h) if (w > 0 and h > 0) else (x >= 0 and y >= 0)
        if not ok:
            raise _Reject(f"point {x},{y} outside screenshot")

    def pt(self, x: int, y: int) -> tuple[int, int]:
        """Bounds-check a model point and convert it to pixels."""
        self.check(x, y)
        return self.px(x, y)

    def px(self, x: int, y: int) -> tuple[int, int]:
        if self.seen and not self.norm:
            sw, sh = self.seen
            x0, y0, vw, vh = self.view or (0, 0, self.width, self.height)
            return (min(self.width - 1, x0 + int((x + 0.5) * vw / sw)),
                    min(self.height - 1, y0 + int((y + 0.5) * vh / sh)))
        if not self.norm:
            return x, y
        return grid_point(x, self.width), grid_point(y, self.height)

    def length(self, v: int, axis: str) -> int:
        if self.seen and not self.norm:
            sw, sh = self.seen
            _, _, vw, vh = self.view or (0, 0, self.width, self.height)
            return max(1, round(v * (vw / sw if axis == "x" else vh / sh)))
        if not self.norm:
            return v
        return grid_length(v, self.width if axis == "x" else self.height)

    def check_box(self, x: int, y: int, w: int, h: int, name: str) -> None:
        """A drawn box must have a positive size and stay inside the frame."""
        if w <= 0 or h <= 0:
            raise _Reject(f"{name} width and height must be > 0")
        self.check(x, y)
        fw, fh = self.bounds
        if fw > 0 and fh > 0 and (x + w > fw or y + h > fh):
            raise _Reject(f"{name} {x},{y} {w}x{h} runs past the screenshot edge")

    def box_px(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
        px, py = self.px(x, y)
        if not self.norm:
            return px, py, w, h
        pw = max(1, min(grid_length(w, self.width), self.width - px))
        ph = max(1, min(grid_length(h, self.height), self.height - py))
        return px, py, pw, ph


# --------------------------------------------------------------------------- tokens


@dataclass
class _Tok:
    text: str          # the token as written (quoted strings: the decoded content)
    quoted: bool = False


def _read_quoted(s: str, i: int) -> tuple[str, int]:
    """Decode the quoted string starting at s[i]; return (content, index after the closing quote)."""
    q = s[i]
    out: list[str] = []
    i += 1
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            out.append({"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(nxt, "\\" + nxt))
            i += 2
            continue
        if ch == q:
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    raise _shape("unterminated quoted string")


def _tokens(s: str) -> list[_Tok]:
    """Split on whitespace and commas; quoted strings are single tokens."""
    toks: list[_Tok] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch.isspace() or ch == ",":
            i += 1
            continue
        if ch in "\"'":
            text, i = _read_quoted(s, i)
            toks.append(_Tok(text, True))
            continue
        j = i
        while j < n and not (s[j].isspace() or s[j] in ",\"'"):
            j += 1
        toks.append(_Tok(s[i:j]))
        i = j
    return toks


def _is_num(tok: _Tok | None) -> bool:
    return tok is not None and not tok.quoted and _NUM.fullmatch(tok.text) is not None


def _num(tok: _Tok | None, what: str) -> int:
    if tok is None or tok.quoted or not _NUM.fullmatch(tok.text):
        raise _shape(f"{what} must be a number")
    try:
        v = int(Decimal(tok.text).to_integral_value(rounding=ROUND_HALF_UP))
    except InvalidOperation as exc:  # pragma: no cover - the regex guarantees a decimal
        raise _shape(f"{what} must be a number") from exc
    if not INT32_MIN <= v <= INT32_MAX:
        raise _Reject(f"{what} {tok.text} is out of range")
    return v


def _nums(toks: list[_Tok], count: int, usage: str) -> list[int]:
    if len(toks) < count or not all(_is_num(t) for t in toks[:count]):
        raise _shape(f"usage: {usage}")
    return [_num(t, "value") for t in toks[:count]]


def _no_more(toks: list[_Tok], usage: str) -> None:
    if toks:
        raise _shape(f"usage: {usage}")


def _single_string(rest: str, verb: str, *, allow_empty: bool = False) -> str | None:
    """The one quoted string a string verb takes; None when rest is empty."""
    toks = _tokens(rest)
    if not toks:
        return None
    if len(toks) != 1 or not toks[0].quoted:
        raise _shape(f'{verb} needs one quoted string: {verb} "text"')
    return toks[0].text


def _element_n(tok_text: str) -> int:
    m = _ELEMENT.fullmatch(tok_text)
    if not m:
        raise _shape(f"bad element reference '{tok_text}'")
    digits = m.group(1)
    n = int(digits)
    if len(digits) > 6 or not 1 <= n <= MAX_ELEMENT:
        raise _Reject(f"element number must be 1 to {MAX_ELEMENT}")
    return n


def _resolve_element(ctx: _Ctx, n: int, verb: str) -> dict[str, Any]:
    if ctx.table is None:
        raise _Reject(NO_TABLE)
    el = ctx.table.get(n)
    if el is None:
        raise _Reject(f"no element #{n} in the table")
    if verb in ("el_press", "el_type") and el.get("enabled") is False:
        raise _Reject(f"element #{n} is disabled")
    return el


def _one_line(text: str) -> str:
    return " ".join(text.split())


# --------------------------------------------------------------------------- cleaning


def clean_line(line: str) -> str:
    """Spec 2.1 cleaning: quotes, trim, one decoration, trailing backticks, call style."""
    s = line.translate(_CURLY).strip()
    s = _DECORATION.sub("", s, count=1)
    s = s.rstrip("`").strip()
    m = _CALL.match(s)
    if m:
        s = f"{m.group(1)} {m.group(2)}".strip()
    return s


# --------------------------------------------------------------------------- verb parsers


def _cmd(verb: str, raw: str, **kw: Any) -> Command:
    return Command(verb=verb, raw=raw, **kw)


def _parse_point_verb(verb: str, rest: str, ctx: _Ctx) -> Command:
    toks = _tokens(rest)
    x, y = _nums(toks, 2, f"{verb} X Y")
    _no_more(toks[2:], f"{verb} X Y")
    px, py = ctx.pt(x, y)
    return _cmd(verb, f"{verb} {px} {py}", x=px, y=py)


def _parse_click(rest: str, ctx: _Ctx, right: bool) -> Command:
    toks = _tokens(rest)
    x, y = _nums(toks, 2, "click X Y [left|right|middle] [x1|x2|x3]")
    button, count = "left", 1
    for t in toks[2:]:
        word = t.text.lower()
        if not t.quoted and word in ("left", "right", "middle"):
            button = word
        elif not t.quoted and word in ("x1", "x2", "x3"):
            count = int(word[1])
        else:
            raise _shape(f"unknown click option '{t.text}'")
    if right:
        button = "right"
    px, py = ctx.pt(x, y)
    raw = f"click {px} {py}" + (f" {button}" if button != "left" else "") + (f" x{count}" if count > 1 else "")
    return _cmd("click", raw, x=px, y=py, button=button, count=count)


def _parse_drag(rest: str, ctx: _Ctx) -> Command:
    toks = _tokens(rest)
    x1, y1, x2, y2 = _nums(toks, 4, "drag X1 Y1 X2 Y2")
    _no_more(toks[4:], "drag X1 Y1 X2 Y2")
    a, b = ctx.pt(x1, y1), ctx.pt(x2, y2)
    return _cmd("drag", f"drag {a[0]} {a[1]} {b[0]} {b[1]}", x=a[0], y=a[1], x2=b[0], y2=b[1])


def _parse_scroll(rest: str, ctx: _Ctx) -> Command:
    toks = _tokens(rest)
    x, y, dx, dy = _nums(toks, 4, "scroll X Y DX DY")
    _no_more(toks[4:], "scroll X Y DX DY")
    px, py = ctx.pt(x, y)   # DX/DY are amounts: neither bounds-checked nor converted
    return _cmd("scroll", f"scroll {px} {py} {dx} {dy}", x=px, y=py, dx=dx, dy=dy)


def _check_type_text(text: str) -> None:
    if not text:
        raise _Reject("type text is empty")
    if len(text) > MAX_TYPE:
        raise _Reject(f"type text is longer than {MAX_TYPE} characters")


def _parse_type(rest: str, ctx: _Ctx) -> Command:
    s = rest.strip()
    if s.startswith("#"):
        m = re.match(r"(#\S*?)\s*(?::|\s|$)(.*)$", s, re.DOTALL)
        head, tail = (m.group(1), m.group(2)) if m else (s, "")
        n = _element_n(head)
        text = _single_string(tail, "type #N")
        if text is None:
            raise _shape('usage: type #N "text"')
        _check_type_text(text)
        el = _resolve_element(ctx, n, "el_type")
        return _cmd("el_type", f"type #{n} {quote(text)}", text=text, element=el, element_n=n,
                    table=ctx.table.id if ctx.table else None)
    text = _single_string(s, "type")
    if text is None:
        raise _shape('usage: type "text"')
    _check_type_text(text)
    return _cmd("type", f"type {quote(text)}", text=text)


def _parse_el_press(n_text: str, tail: str, ctx: _Ctx, right: bool) -> Command:
    n = _element_n(n_text)
    if tail.strip() or right:
        raise _Reject(EL_PRESS_OPTIONS)
    el = _resolve_element(ctx, n, "el_press")
    return _cmd("el_press", f"press #{n}", element=el, element_n=n, table=ctx.table.id if ctx.table else None)


def _strip_quotes(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    return s


def _parse_press(rest: str, ctx: _Ctx) -> Command:
    s = rest.strip()
    if not s:
        raise _shape("usage: press KEY[+KEY...]")
    if _ELEMENT.match(s):
        head, _, tail = s.partition(" ")
        return _parse_el_press(head, tail, ctx, right=False)
    s = _strip_quotes(s)
    text = "".join(s.split()) if "+" in s else s.split()[0]
    keys = parse_chord(text, ctx.platform)
    if keys is None:
        raise _shape(f"unknown key in '{rest.strip()}'")
    return _cmd("press", "press " + "+".join(keys), keys=keys)


def _parse_hold_release(verb: str, rest: str, ctx: _Ctx) -> Command:
    words = rest.split()
    if not words:
        raise _shape(f"usage: {verb} KEY | {verb} mouse")
    head = words[0].lower()
    if verb == "release" and head == "all" and len(words) == 1:
        return _cmd("release", "release all", release_all=True)
    if head == "mouse":
        button = "left"
        if len(words) > 1:
            b = words[1].lower()
            if b not in ("left", "right", "middle") or len(words) > 2:
                raise _shape(f"usage: {verb} mouse [left|right|middle]")
            button = b
        raw = f"{verb} mouse" + (f" {button}" if button != "left" else "")
        return _cmd(verb, raw, mouse=True, button=button)
    if len(words) > 1:
        raise _shape(f"usage: {verb} KEY")
    keys = parse_chord(_strip_quotes(words[0]), ctx.platform)
    if keys is None:
        raise _shape(f"unknown key in '{rest.strip()}'")
    return _cmd(verb, f"{verb} " + "+".join(keys), keys=keys)


def _parse_wait(rest: str) -> Command:
    toks = _tokens(rest)
    (ms,) = _nums(toks, 1, "wait MS")
    _no_more(toks[1:], "wait MS")
    if not 0 <= ms <= MAX_WAIT_MS:
        raise _Reject(f"wait must be 0 to {MAX_WAIT_MS} ms")
    return _cmd("wait", f"wait {ms}", ms=ms)


def _parse_region(verb: str, rest: str, ctx: _Ctx) -> Command:
    toks = _tokens(rest)
    x, y, w, h = _nums(toks, 4, f"{verb} X Y W H")
    _no_more(toks[4:], f"{verb} X Y W H")
    if verb == "inspect":
        if w <= 0 or h <= 0:
            raise _Reject("inspect width and height must be > 0")
        px, py = ctx.px(x, y)   # clipped at run time, not bounds-checked here
    else:
        if w < MIN_COPY or h < MIN_COPY:
            raise _Reject(f"copy width and height must be at least {MIN_COPY}")
        px, py = ctx.pt(x, y)
    pw, ph = ctx.length(w, "x"), ctx.length(h, "y")
    return _cmd(verb, f"{verb} {px} {py} {pw} {ph}", x=px, y=py, w=pw, h=ph)


def _parse_open(rest: str, platform: str = "macos") -> Command:
    text = _single_string(rest, "open")
    if text is None:
        raise _shape('usage: open "Name"')
    if platform == "macos":
        # A site named like an app (open "YouTube") opens the site when no app has that name.
        from palantiri.user_apps import site_for

        text = site_for(text) or text
    if not text or len(text) > MAX_OPEN or not text.isprintable():
        raise _Reject(f"open needs 1 to {MAX_OPEN} printable characters")
    err = validate_link(text)
    if err:
        raise _Reject(err)
    return _cmd("open", f"open {quote(text)}", text=text)


def _parse_text_verb(verb: str, rest: str) -> Command:
    text = _single_string(rest, verb)
    if text is None or not text.strip():
        raise _shape(f'usage: {verb} "text"')
    return _cmd(verb, f"{verb} {quote(text)}", text=text)


def _parse_done(rest: str) -> Command:
    text = _single_string(rest, "done")
    text = (text or "").strip() or "done"
    return _cmd("done", f"done {quote(text)}", text=text)


def _task_id(tok: _Tok) -> int:
    if not re.fullmatch(r"\d{1,18}", tok.text):
        raise _Reject("task id must be 1 to 18 digits")
    return int(tok.text)


def _parse_task(rest: str) -> Command:
    toks = _tokens(rest)
    usage = "task needs add|activate|done"
    if not toks or toks[0].quoted:
        raise _shape(usage)
    op = toks[0].text.lower()
    if op == "add":
        if len(toks) != 2 or not toks[1].quoted:
            raise _shape(usage)
        title = toks[1].text.strip()
        if not title:
            raise _Reject("task add needs a title")
        return _cmd("task", f"task add {quote(title)}", op="add", text=title)
    if op in ("activate", "done"):
        if len(toks) != 2:
            raise _shape(usage)
        tid = _task_id(toks[1])
        return _cmd("task", f"task {op} {tid}", op=op, task_id=tid)
    raise _shape(usage)


def _point_label(text: str) -> str:
    label = _one_line(text)
    if len(label) > MAX_LABEL or not label.isprintable():
        raise _Reject(f"point label must be at most {MAX_LABEL} printable characters on one line")
    return label


def _parse_point(rest: str, ctx: _Ctx) -> Command:
    toks = _tokens(rest)
    if not toks:
        raise _shape('usage: point X Y ["label"] | point #N ["label"]')
    first = toks[0]
    label: str | None = None
    if not first.quoted and first.text.startswith("#"):
        n = _element_n(first.text)
        if len(toks) > 2 or (len(toks) == 2 and not toks[1].quoted):
            raise _shape('usage: point #N ["label"]')
        if len(toks) == 2:
            label = _point_label(toks[1].text) or None
        el = _resolve_element(ctx, n, "el_point")
        return _el_point(el, n, label, ctx)
    if _is_num(first):
        x, y = _nums(toks, 2, 'point X Y ["label"]')
        tail = toks[2:]
        if len(tail) > 1 or (tail and not tail[0].quoted):
            raise _shape('usage: point X Y ["label"]')
        if tail:
            label = _point_label(tail[0].text) or None
        px, py = ctx.pt(x, y)
        if ctx.table is not None:
            el = ctx.table.at(px, py)
            if el is not None:   # snap to the element under the point
                return _el_point(el, int(el["n"]), label, ctx)
        raw = f"point {px} {py}" + (f" {quote(label)}" if label else "")
        return _cmd("point_at", raw, x=px, y=py, label=label)
    if first.quoted and len(toks) == 1:
        text = first.text
        if not text or len(text) > MAX_POINT_INSTRUCTION or not text.isprintable():
            raise _Reject(f"point instruction must be 1 to {MAX_POINT_INSTRUCTION} printable characters")
        return _cmd("point", f"point {quote(text)}", text=text)
    raise _shape('usage: point X Y ["label"] | point #N ["label"]')


def _el_point(el: dict[str, Any], n: int, label: str | None, ctx: _Ctx) -> Command:
    if label is None:
        name = _one_line(element_name(el))[:MAX_LABEL]
        label = name or None
    cx, cy = el["x"] + el["w"] // 2, el["y"] + el["h"] // 2
    raw = f"point #{n}" + (f" {quote(label)}" if label else "")
    return _cmd("el_point", raw, x=cx, y=cy, label=label, element=el, element_n=n,
                table=ctx.table.id if ctx.table else None)


def _parse_focus(rest: str, ctx: _Ctx) -> Command:
    s = rest.strip()
    if not s.startswith("#"):
        raise _shape("usage: focus #N")
    head, _, tail = s.partition(" ")
    n = _element_n(head)
    if tail.strip():
        raise _Reject("focus #N takes no options")
    el = _resolve_element(ctx, n, "el_focus")
    return _cmd("el_focus", f"focus #{n}", element=el, element_n=n, table=ctx.table.id if ctx.table else None)


# --------------------------------------------------------------------------- drawing

# Per drawing verb: label = text policy (None / "optional" / "required"), cap, multiline;
# opts = options it accepts besides id/color/keep.
@dataclass(frozen=True)
class _DrawSpec:
    text: str | None = None
    cap: int = MAX_LABEL
    multiline: bool = False
    opts: frozenset[str] = frozenset()
    element: bool = False


_SHAPE_OPTS = frozenset({"width"})
_DRAW: dict[str, _DrawSpec] = {
    "box": _DrawSpec("optional", opts=_SHAPE_OPTS, element=True),
    "highlight": _DrawSpec("optional", opts=_SHAPE_OPTS, element=True),
    "circle": _DrawSpec("optional", opts=_SHAPE_OPTS, element=True),
    "ellipse": _DrawSpec("optional", opts=_SHAPE_OPTS, element=True),
    "line": _DrawSpec(None, opts=_SHAPE_OPTS),
    "arrow": _DrawSpec("optional", opts=_SHAPE_OPTS | {"straight"}, element=True),
    "stroke": _DrawSpec(None, opts=_SHAPE_OPTS | {"speed"}),
    "step": _DrawSpec("optional", opts=frozenset({"icon"}), element=True),
    "label": _DrawSpec("required", opts=frozenset({"icon"}), element=True),
    "card": _DrawSpec("required", cap=MAX_CARD, multiline=True, opts=frozenset({"icon"}), element=True),
    "text": _DrawSpec("required"),
    "pen": _DrawSpec(None, opts=_SHAPE_OPTS | {"speed"}),
    "marker": _DrawSpec(None, opts=_SHAPE_OPTS | {"speed"}),
    "answer": _DrawSpec("required", cap=MAX_ANSWER, multiline=True, opts=frozenset({"icon"}), element=True),
}


def _parse_option(tok: _Tok, verb: str, spec: _DrawSpec, opts: dict[str, Any]) -> None:
    t = tok.text
    low = t.lower()

    def allow(name: str) -> None:
        if name not in ("id", "color", "keep") and name not in spec.opts:
            raise _Reject(f"{verb} takes no {name} option")

    if t.startswith("@") or low.startswith("id="):
        allow("id")
        value = t[1:] if t.startswith("@") else t[3:]
        if not _DRAW_ID.fullmatch(value):
            raise _Reject("a drawing id is 1 to 24 letters, digits, _ or -")
        opts["id"] = value
    elif low in COLOURS or low.startswith(("color=", "colour=")) or _HEX.fullmatch(t):
        allow("color")
        value = t.split("=", 1)[1] if "=" in t else t
        if value.lower() in COLOURS:
            opts["color"] = value.lower()
        else:
            m = _HEX.fullmatch(value)
            if not m:
                raise _Reject(f"unknown colour '{value}'")
            if m.group(2) is not None and int(m.group(2), 16) < 0x40:
                raise _Reject("colour alpha must be at least 40")
            opts["color"] = "#" + (m.group(1) + (m.group(2) or "")).upper()
    elif low == "keep":
        opts["keep"] = True
    elif low == "straight":
        allow("straight")
        opts["straight"] = True
    elif low.startswith("icon="):
        allow("icon")
        value = t[5:]
        if not _ICON.fullmatch(value):
            raise _Reject(f"bad icon name '{value}'")
        if value.lower() == "apple.logo":
            raise _Reject("the apple.logo icon is not allowed")
        opts["icon"] = value
    elif low.startswith("width="):
        allow("width")
        v = t[6:]
        if not v.isdigit() or not 1 <= int(v) <= 24:
            raise _Reject("width must be 1 to 24")
        opts["width"] = int(v)
    elif low.startswith("speed="):
        allow("speed")
        v = low[6:]
        if v in SPEEDS:
            opts["speed"] = SPEEDS[v]
        elif v.isdigit() and 50 <= int(v) <= 4000:
            opts["speed"] = int(v)
        else:
            raise _Reject("speed must be slow, normal, fast or 50 to 4000")
    else:
        raise _shape(f"unknown draw option '{t}'")


def _canon_opts(opts: dict[str, Any]) -> str:
    parts = []
    if "id" in opts:
        parts.append("@" + opts["id"])
    if "color" in opts:
        parts.append("color=" + opts["color"])
    for name in ("width", "speed", "icon"):
        if name in opts:
            parts.append(f"{name}={opts[name]}")
    if opts.get("straight"):
        parts.append("straight")
    if opts.get("keep"):
        parts.append("keep")
    return (" " + " ".join(parts)) if parts else ""


def _draw_text(verb: str, text: str, spec: _DrawSpec) -> str:
    if verb in ("card", "answer"):
        text = _MD_LINK.sub(r"\1", text)   # markdown links become their plain text
    if spec.multiline:
        lines = [" ".join(line.split()) for line in text.replace("\r", "").split("\n")]
        text = "\n".join(lines).strip("\n")
        ok = all(line.isprintable() for line in lines)
    else:
        text = _one_line(text)
        ok = text.isprintable()
    if not text:
        raise _Reject(f"{verb} text is empty")
    if not ok:
        raise _Reject(f"{verb} text must be printable")
    if len(text) > spec.cap:
        raise _Reject(f"{verb} text is longer than {spec.cap} characters")
    if verb != "answer" and _SECRET_ASK.search(text):
        raise _Reject("drawn text must never ask for a password, PIN or verification code")
    return text


def _parse_draw(verb: str, rest: str, ctx: _Ctx, lowercase: bool) -> Command:
    if verb == "clear":
        if rest.strip():
            raise _shape("usage: clear")
        return _cmd("clear", "clear")
    if verb == "erase":
        return _parse_erase(rest, ctx)
    spec = _DRAW[verb]
    try:
        return _parse_draw_body(verb, rest, ctx, spec)
    except _Reject as exc:
        # A lowercase `answer` with unquoted text takes the rest of the line as the text.
        s = rest.strip()
        if verb == "answer" and exc.shape and lowercase and s and s[0] not in "\"'":
            text = _draw_text(verb, s, spec)
            return _cmd("answer", f"answer {quote(text)}", text=text)
        raise


def _parse_erase(rest: str, ctx: _Ctx) -> Command:
    toks = _tokens(rest)
    if len(toks) == 1 and toks[0].text.startswith("@") and not toks[0].quoted:
        value = toks[0].text[1:]
        if not _DRAW_ID.fullmatch(value):
            raise _Reject("a drawing id is 1 to 24 letters, digits, _ or -")
        return _cmd("erase", f"erase @{value}", options={"id": value})
    x, y, w, h = _nums(toks, 4, "erase @id | erase X Y W H")
    _no_more(toks[4:], "erase @id | erase X Y W H")
    ctx.check_box(x, y, w, h, "erase")
    px, py, pw, ph = ctx.box_px(x, y, w, h)
    return _cmd("erase", f"erase {px} {py} {pw} {ph}", x=px, y=py, w=pw, h=ph)


def _parse_draw_body(verb: str, rest: str, ctx: _Ctx, spec: _DrawSpec) -> Command:
    toks = _tokens(rest)
    kw: dict[str, Any] = {}
    geo: str = ""          # canonical geometry text (pixels)
    legacy_shape = False   # geometry matches a legacy shape (circle X Y R, arrow X1 Y1 X2 Y2, highlight X Y W H)
    i = 0
    usage = f"usage: see the {verb} line format"

    if verb == "step":
        if not toks or not _is_num(toks[0]):
            raise _shape("usage: step K X Y | step K #N")
        k = _num(toks[0], "step number")
        if not 1 <= k <= 99:
            raise _Reject("step number must be 1 to 99")
        kw["count"] = k
        geo = f" {k}"
        i = 1

    first = toks[i] if i < len(toks) else None
    if first is not None and not first.quoted and first.text.startswith("#") and _ELEMENT.fullmatch(first.text):
        if not spec.element:
            raise _shape(f"{verb} has no #N form")
        n = _element_n(first.text)
        el = _resolve_element(ctx, n, verb)
        ex, ey, ew, eh = el["x"], el["y"], el["w"], el["h"]
        cx, cy = ex + ew // 2, ey + eh // 2
        kw.update(element=el, element_n=n, table=ctx.table.id if ctx.table else None)
        if verb in ("box", "highlight", "ellipse"):
            kw.update(x=ex, y=ey, w=ew, h=eh)
        elif verb == "circle":
            kw.update(x=cx, y=cy, r=max(1, (max(ew, eh) + 1) // 2))
        elif verb == "arrow":
            kw.update(x2=cx, y2=cy)
        else:
            kw.update(x=cx, y=cy)
        geo += f" #{n}"
        i += 1
    elif verb in ("box", "highlight", "ellipse"):
        x, y, w, h = _nums(toks[i:], 4, f"{verb} X Y W H")
        ctx.check_box(x, y, w, h, verb)
        px, py, pw, ph = ctx.box_px(x, y, w, h)
        kw.update(x=px, y=py, w=pw, h=ph)
        geo += f" {px} {py} {pw} {ph}"
        legacy_shape = verb == "highlight"
        i += 4
    elif verb == "circle":
        x, y, r = _nums(toks[i:], 3, "circle X Y R")
        fw, fh = ctx.bounds
        if r <= 0 or (fw > 0 and fh > 0 and r > max(fw, fh)):
            raise _Reject("circle radius must be > 0 and at most the screenshot size")
        px, py = ctx.pt(x, y)
        pr = max(1, _half_up(r / 1000 * (ctx.width + ctx.height) / 2)) if ctx.norm else r
        kw.update(x=px, y=py, r=pr)
        geo += f" {px} {py} {pr}"
        legacy_shape = True
        i += 3
    elif verb in ("line", "arrow"):
        x1, y1, x2, y2 = _nums(toks[i:], 4, f"{verb} X1 Y1 X2 Y2")
        a, b = ctx.pt(x1, y1), ctx.pt(x2, y2)
        if (x1, y1) == (x2, y2) or a == b:
            raise _Reject(f"{verb} needs two different points")
        kw.update(x=a[0], y=a[1], x2=b[0], y2=b[1])
        geo += f" {a[0]} {a[1]} {b[0]} {b[1]}"
        legacy_shape = verb == "arrow"
        i += 4
    elif verb == "stroke":
        j = i
        while j < len(toks) and _is_num(toks[j]):
            j += 1
        vals = [_num(t, "value") for t in toks[i:j]]
        if len(vals) % 2 or not 2 <= len(vals) // 2 <= 48:
            raise _shape("usage: stroke X1 Y1 X2 Y2 ... (2 to 48 points)")
        pts = [ctx.pt(vals[k], vals[k + 1]) for k in range(0, len(vals), 2)]
        if len(set(pts)) < 2:
            raise _Reject("stroke is a single dot")
        kw["points"] = pts
        geo += "".join(f" {x} {y}" for x, y in pts)
        i = j
    elif verb in ("pen", "marker"):
        j = i
        while j < len(toks) and _is_num(toks[j]):
            j += 1
        vals = [_num(t, "value") for t in toks[i:j]]
        if len(vals) < 4 or len(vals) % 2 or not 1 <= (len(vals) - 2) // 2 <= 64:
            raise _shape(f"usage: {verb} X Y DX DY ... (1 to 64 moves)")
        x, y = vals[0], vals[1]
        absolute = [(x, y)]
        for k in range(2, len(vals), 2):
            x, y = x + vals[k], y + vals[k + 1]
            absolute.append((x, y))
        pix = [ctx.pt(ax, ay) for ax, ay in absolute]   # scale endpoints, then take differences
        moves = [(pix[k][0] - pix[k - 1][0], pix[k][1] - pix[k - 1][1]) for k in range(1, len(pix))]
        if all(m == (0, 0) for m in moves):
            raise _Reject(f"{verb} path is a single dot")
        kw.update(x=pix[0][0], y=pix[0][1], points=moves)
        geo += f" {pix[0][0]} {pix[0][1]}" + "".join(f" {dx} {dy}" for dx, dy in moves)
        i = j
    elif verb in ("step", "label", "card", "text"):
        x, y = _nums(toks[i:], 2, f"{verb} X Y")
        px, py = ctx.pt(x, y)
        kw.update(x=px, y=py)
        geo += f" {px} {py}"
        i += 2
    elif verb == "answer":
        if first is not None and _is_num(first):
            x, y = _nums(toks[i:], 2, 'answer X Y "text"')
            px, py = ctx.pt(x, y)
            kw.update(x=px, y=py)
            geo += f" {px} {py}"
            i += 2
    else:  # pragma: no cover - every drawing verb is handled above
        raise _shape(usage)

    text: str | None = None
    opts: dict[str, Any] = {}
    for tok in toks[i:]:
        if tok.quoted:
            if spec.text is None or text is not None:
                raise _shape(f"{verb} takes no more quoted text")
            text = tok.text
        else:
            _parse_option(tok, verb, spec, opts)
    if spec.text == "required" and text is None:
        raise _shape(f'{verb} needs quoted text')
    if text is not None:
        text = _draw_text(verb, text, spec)
        if spec.text == "optional":
            kw["label"] = text
        else:
            kw["text"] = text

    legacy = legacy_shape and text is None and not opts and "element" not in kw
    if not ctx.can_draw and not legacy:
        raise _Reject(CANNOT_DRAW)
    raw = verb + geo + (f" {quote(text)}" if text is not None else "") + _canon_opts(opts)
    return _cmd(verb, raw, options=opts, **kw)


# --------------------------------------------------------------------------- dispatch


def _parse_verb(word: str, rest: str, ctx: _Ctx) -> Command:
    lowercase = not word[0].isupper()
    name = word.lower()
    if name == "ink":
        shape_word, _, shape_rest = rest.strip().partition(" ")
        shape = ALIASES.get(shape_word.lower(), shape_word.lower())
        if shape not in DRAW_VERBS:
            raise _shape("ink needs a shape: box, circle, ellipse, line, arrow, stroke, step, label, card, "
                         "text, pen, marker, erase, clear or answer")
        return _parse_draw(shape, shape_rest, ctx, lowercase)
    right = name in RIGHT_ALIASES
    verb = ALIASES.get(name, name)
    rest = rest.strip()
    if rest.startswith(":"):
        rest = rest[1:].strip()

    if verb == "click" and rest.startswith("#"):
        head, _, tail = rest.partition(" ")
        return _parse_el_press(head, tail, ctx, right)
    if verb in ("move", "double"):
        return _parse_point_verb(verb, rest, ctx)
    if verb == "click":
        return _parse_click(rest, ctx, right)
    if verb == "drag":
        return _parse_drag(rest, ctx)
    if verb == "scroll":
        return _parse_scroll(rest, ctx)
    if verb == "type":
        return _parse_type(rest, ctx)
    if verb == "press":
        return _parse_press(rest, ctx)
    if verb in ("hold", "release"):
        return _parse_hold_release(verb, rest, ctx)
    if verb == "wait":
        return _parse_wait(rest)
    if verb in ("inspect", "copy"):
        return _parse_region(verb, rest, ctx)
    if verb == "open":
        return _parse_open(rest, ctx.platform)
    if verb in ("say", "note", "remember", "forget"):
        return _parse_text_verb(verb, rest)
    if verb == "done":
        return _parse_done(rest)
    if verb == "task":
        return _parse_task(rest)
    if verb == "point":
        return _parse_point(rest, ctx)
    if verb == "focus":
        return _parse_focus(rest, ctx)
    if verb in DRAW_VERBS:
        return _parse_draw(verb, rest, ctx, lowercase)
    raise _shape(f"unknown verb {word}")  # pragma: no cover - VERBS gates this


#: Control tokens some models leak into their text (<|close|>, <|im_end|>, <|eot_id|>).
_MODEL_TOKENS = re.compile(r"<\|[A-Za-z0-9_]{1,24}\|>")


def _parse(line: str, ctx: _Ctx, index: int) -> tuple[str, Command | Rejected | None]:
    """Returns (kind, result); kind is blank, fence, prose or line."""
    s = _MODEL_TOKENS.sub("", line).translate(_CURLY).strip()
    if not s:
        return "blank", None
    if s.startswith("```"):
        inner = s.lstrip("`").rstrip("`").strip()
        if not inner or (_LANG_TAG.fullmatch(inner) and inner.lower() not in VERBS):
            return "fence", None
        s = inner
    s = clean_line(s)
    if not s:
        return "blank", None
    if s.startswith(("#", "//")):
        return "prose", None
    m = _WORD.match(s)
    if not m:
        return "prose", None
    word = m.group(1)
    rest = s[m.end():]
    if rest and not (rest[0].isspace() or rest[0] in ":\"'#"):
        return "prose", None
    name = word.lower()
    if name not in VERBS:
        return "prose", None
    verb = ALIASES.get(name, name)
    # Lowercase move/double/click with no numeric first token is prose too.
    if verb in ("move", "double", "click"):
        body = rest.strip().lstrip(":").strip()
        first = next((t for t in re.split(r"[\s,]+", body) if t), "")
        if not _NUM.fullmatch(first) and not (verb == "click" and body.startswith("#")):
            return "prose", None
    try:
        cmd = _parse_verb(word, rest, ctx)
    except _Reject as exc:
        if exc.shape and word[0].isupper():
            return "prose", None
        return "line", Rejected(s, exc.reason, index)
    cmd.as_written = s
    cmd.index = index
    return "line", cmd


def _ctx(width: int | None, height: int | None, space: str, table: ElementTable | None,
         platform: str, can_draw: bool) -> _Ctx:
    if space not in SPACES:
        raise ValueError(f"coordinate space must be pixels or norm1000, not {space!r}")
    w, h = int(width or 0), int(height or 0)
    if space == "norm1000" and (w <= 0 or h <= 0):
        raise ValueError("norm1000 coordinates need a known, positive frame size")
    return _Ctx(w, h, space, table, platform, can_draw)


def parse_line(line: str, width: int | None, height: int | None, *, space: str = "pixels",
               table: ElementTable | None = None, platform: str = "macos", can_draw: bool = False,
               index: int = 0, seen: tuple[int, int] | None = None,
               view: tuple[int, int, int, int] | None = None) -> Command | Rejected | None:
    """Parse one planner line. None = blank, comment, fence marker or prose.

    `seen`: the pixel size of a downscaled image the model wrote its X Y for.
    """
    ctx = _ctx(width, height, space, table, platform, can_draw)
    full = (0, 0, ctx.width, ctx.height)
    if view and (view[2] <= 0 or view[3] <= 0):
        view = None
    if seen and seen[0] > 0 and seen[1] > 0 and ctx.width > 0 and (
            tuple(seen) != (ctx.width, ctx.height) or (view and tuple(view) != full)):
        ctx.seen = (int(seen[0]), int(seen[1]))
        ctx.view = tuple(int(v) for v in view) if view else None
    _, result = _parse(line, ctx, index)
    return result


class LineParser:
    """Incremental parser for one streamed reply.

    `feed` returns results for complete lines only; `flush` parses what is
    left at end of stream. Results are numbered from 1 in `index`.
    """

    def __init__(self, width: int, height: int, space: str = "pixels", table: ElementTable | None = None,
                 platform: str = "macos", can_draw: bool = False):
        self._ctx = _ctx(width, height, space, table, platform, can_draw)
        self._buf = ""
        self.count = 0
        self.in_fence = False
        self.prose: list[str] = []

    @property
    def recent_prose(self) -> list[str]:
        """The last 5 ignored lines (what gets logged)."""
        return self.prose[-5:]

    def _line(self, line: str) -> Command | Rejected | None:
        kind, result = _parse(line, self._ctx, self.count + 1)
        if kind == "fence":
            self.in_fence = not self.in_fence
        elif kind == "prose":
            self.prose.append(line.strip())
        if result is not None:
            self.count += 1
        return result

    def feed(self, chunk: str) -> list[Command | Rejected]:
        self._buf += chunk
        out: list[Command | Rejected] = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            r = self._line(line.rstrip("\r"))
            if r is not None:
                out.append(r)
        return out

    def flush(self) -> list[Command | Rejected]:
        line, self._buf = self._buf, ""
        if not line.strip():
            return []
        r = self._line(line.rstrip("\r"))
        return [] if r is None else [r]


# --------------------------------------------------------------------------- links (spec 15)

_DNS_LABEL = re.compile(r"[A-Za-z0-9-]{1,63}")
_TLD = re.compile(r"[A-Za-z]{2,63}")
_LOCAL_SUFFIXES = (".app", ".exe", ".txt", ".md", ".pdf", ".docx", ".xlsx")
_MAIL_ADDR = re.compile(r"[^@/:,;?&%]+@[\w.-]+")


def _is_dns_name(domain: str) -> bool:
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    return all(_DNS_LABEL.fullmatch(lb) for lb in labels[:-1]) and _TLD.fullmatch(labels[-1]) is not None


def recognise_link(text: str) -> str | None:
    """A web address or schemed link in a request (instant matcher); None for app names."""
    t = text.strip()
    if not t:
        return None
    host = re.split(r"[/#?]", t, maxsplit=1)[0]
    domain, _, port = host.partition(":")
    low = domain.lower()
    if (low.startswith(("com.", "org.", "net.", "io.")) and low.count(".") >= 2) or low.endswith(_LOCAL_SUFFIXES):
        return None   # a bundle id or a file name, never a web address
    if _is_dns_name(domain) and (port == "" or port.isdigit()):
        return "https://" + t
    if _SCHEME.match(t):
        return t      # kept so the validator can refuse it
    return None


def validate_link(text: str) -> str | None:
    """Error text for a refused or malformed link, or None (plain names are never checked)."""
    m = _SCHEME.match(text)
    if not m:
        return None
    scheme = m.group(0)[:-1].lower()
    if scheme not in ("http", "https", "mailto"):
        return OPEN_SCHEME_REFUSED
    if any(c.isspace() or c in '\\"<>' for c in text):
        return OPEN_INVALID_URL
    if re.search(r"%(?![0-9A-Fa-f]{2})", text):
        return OPEN_INVALID_URL
    if not unquote(text).isprintable():
        return OPEN_INVALID_URL
    body = text[m.end():]
    if scheme == "mailto":
        if body.startswith("//") or "#" in body:
            return OPEN_INVALID_URL
        addr, _, query = body.partition("?")
        if not _MAIL_ADDR.fullmatch(addr):
            return OPEN_INVALID_URL
        if query:
            for part in query.split("&"):
                name, eq, _ = part.partition("=")
                if not eq or name.lower() not in ("subject", "body"):
                    return OPEN_INVALID_URL
        return None
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return OPEN_INVALID_URL
    auth = parts.netloc
    if not auth or not parts.hostname or "@" in auth or "%" in auth or auth.endswith(":") or port == 0:
        return OPEN_INVALID_URL
    return None
