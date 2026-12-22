"""Instant commands: common requests that need no model (spec 02 section 13).

`match` turns a request ("scroll down a bit", "open example.com", "undo")
into an `Intent`, or None when the planner should handle it. `plan` turns an
intent into ordinary command lines that then go through the same gate,
mode and acknowledgement path as model lines.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

from .command import parse_chord
from .grammar import quote, recognise_link, validate_link

MAX_TEXT = 2016
MAX_TYPE = 2000
MAX_OPEN = 200
MAX_OPEN_NAME = 60
NOTCH_PX = 120
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
PAGE_FRACTION = 0.85
MAX_PAGES = 10
REPEAT_WINDOW_S = 15.0

NO_FRAME = "no screen frame yet"
NO_POINTER = ("Point at what to click, then hold the talk keys and say 'click': the pointer is not over "
              "the screen Palantiri sees.")

FRIENDLY = {
    "open_scheme_refused": "only HTTP, HTTPS and mailto drafts are supported",
    "open_invalid_url": "check the link or mail address",
    "open_not_found": "no app or folder by that name",
    "off_target_app": "this session only acts in its target app",
    "stale_target": "the screen changed; try again",
    "mode_unavailable": "that mode is not available",
    "guide_mode": "Guide mode never acts; switch to Background or Drive to run it",
}
BLOCKED = "blocked by the safety gate"


class InstantError(Exception):
    """An instant command that cannot be planned; the message is shown to the user."""


@dataclass
class Intent:
    """A matched instant request. Only `kind` is ever recorded in telemetry.

    kinds: shortcut (name, keys), press (keys), type (text), open (text),
    scroll (dy, notches), pages (pages), repeat (dx, dy, scale), click (button, count).
    """

    kind: str
    name: str = ""
    keys: tuple[str, ...] = ()
    text: str = ""
    dx: int = 0
    dy: int = 0
    pages: float = 0.0
    scale: float = 1.0
    button: str = "left"
    count: int = 1


@dataclass
class InstantPlan:
    kind: str
    lines: list[str]


# --------------------------------------------------------------------------- browsers

_BROWSERS = frozenset({
    "chrome", "msedge", "edge", "arc", "orion", "zen", "zen browser", "duckduckgo", "librewolf", "waterfox",
    "floorp", "vivaldi", "sigmaos", "dia", "comet", "thorium", "yandex", "whale", "naver whale", "epiphany",
    "gnome web", "konqueror",
})
_BROWSER_FAMILY = re.compile(
    r"^(?:google chrome|chromium|microsoft edge|mozilla firefox|firefox|safari|brave|opera)\b")


def is_browser(app: str | None) -> bool:
    if not app:
        return False
    name = app.strip().lower()
    if name.endswith(".exe"):
        name = name[:-4].strip()
    return name in _BROWSERS or _BROWSER_FAMILY.match(name) is not None


# --------------------------------------------------------------------------- phrases

# Matched against lowercase, accent-free text with ¡ / ¿ removed.
_SHORTCUTS: list[tuple[str, bool, re.Pattern[str]]] = [
    ("find", True, re.compile(
        r"find|find (?:on|in)(?: (?:this|the))? page|(?:open|show)(?: the)? find(?: bar)?"
        r"|search(?: on)? (?:this|the) page|(?:abre|abra)(?: la)? barra de busqueda|buscar en (?:la|esta) pagina")),
    ("back", True, re.compile(
        r"back|go back|go back a page|(?:ir )?atras|vuelve atras|volver(?: atras)?|regresar")),
    ("forward", True, re.compile(r"go forward|(?:ir )?adelante|avanzar")),
    ("reload", True, re.compile(
        r"(?:reload|refresh)(?: (?:the|this) page)?|(?:recarga|recargar|actualiza|actualizar)(?: (?:la|esta) pagina)?")),
    ("new tab", True, re.compile(r"(?:open )?(?:a )?new tab|(?:(?:abre|abra) )?(?:una )?nueva pestana")),
    ("undo", False, re.compile(r"undo(?: (?:that|it|this))?|(?:deshacer|deshace)(?: eso)?")),
]
_SHORTCUT_KEYS = {
    "find": ("f", "f"), "back": ("[", "left"), "forward": ("]", "right"),
    "reload": ("r", "r"), "new tab": ("t", "t"), "undo": ("z", "z"),
}

_ARTICLES = frozenset({"a", "an", "the", "my", "some", "this", "that", "new"})
_TASKY = frozenset({
    "and", "then", "in", "into", "on", "onto", "to", "with", "for", "from", "at", "about", "after", "before",
    "until", "so", "that", "which", "if",
})
_OPEN_REFUSED = frozenset({"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"})
_OPEN_CHARS = re.compile(r"[\w .'&+~/-]+")
_QUOTES = "\"'“”‘’"

_POLITE = re.compile(r"^(?:please,?\s+|hey\s+palantiri\b,?\s*|palantiri\b,?\s*|can\s+you\s+|could\s+you\s+)",
                     re.IGNORECASE)
_TRAILING_PLEASE = re.compile(r",?\s+please[.!]*$", re.IGNORECASE)

_SCROLL_NOTCH = re.compile(
    r"scroll (up|down)(?: (?:(?:by )?(\d+)(?: (?:times|notches|steps|lines))?"
    r"|(a little bit|a little|a bit|a lot|more)))?")
_SCROLL_PAGES = re.compile(
    r"(?:scroll|go|move) (up|down) (?:by )?(half(?: a| of a)?|a|one|two|three|four|five|\d+)"
    r"(?: (?:full|whole|entire))? (?:pages?|screens?)")
_WORD_NUM = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_ANOTHER_PAGE = re.compile(r"(?:another|one more|next)(?: full)? (?:page|screen)")
_ANOTHER = re.compile(r"another(?: one)?")
_TABS = re.compile(r"(?:go (?:to )?|switch to )?(?:the )?(next|previous|prev) tab")
_ZOOM = re.compile(r"zoom (in|out)")
_CLICK = re.compile(r"(?:(double|right)[ -]?)?click(?: (?:here|there|it|that))?")
_REPEAT = re.compile(r"again|once more|one more time|keep going|keep scrolling|scroll more|more")
_REPEAT_HALF = re.compile(r"(?:a )?(?:little|tiny|bit|wee)(?: bit)? more")


def _fold(text: str) -> str:
    """Lowercase and drop accents (á -> a, ñ -> n) for phrase matching."""
    nfd = unicodedata.normalize("NFD", text.lower())
    return "".join(ch for ch in nfd if not unicodedata.combining(ch))


def _strip_politeness(text: str) -> str:
    while True:
        new = _POLITE.sub("", text, count=1)
        if new == text:
            break
        text = new
    return _TRAILING_PLEASE.sub("", text)


def _recent_scroll(last_scroll: tuple[float, int, int] | None, now: float) -> tuple[int, int] | None:
    if last_scroll is None:
        return None
    t, dx, dy = last_scroll
    if (dx or dy) and 0 <= now - t <= REPEAT_WINDOW_S:
        return int(dx), int(dy)
    return None


def _words(text: str) -> list[str]:
    return re.findall(r"[\w']+", text.lower())


def _match_type(rest: str) -> Intent | None:
    body = rest.strip()
    if len(body) >= 2 and body[0] in "\"'" and body[-1] == body[0]:
        body = body[1:-1]
    else:
        words = _words(body)
        if not words or words[0] in _ARTICLES or any(w in _TASKY for w in words):
            return None
        if any(c in body for c in ",;:!?"):
            return None
    if not body or len(body) > MAX_TYPE or "\n" in body or not body.isprintable():
        return None
    return Intent("type", text=body)


def _match_open(rest: str, apps: frozenset[str] | None = None) -> Intent | None:
    name = rest.strip()
    name = re.sub(r"^(?:the|my)\s+", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+(?:app|application|folder)$", "", name, flags=re.IGNORECASE).strip()
    low = name.lower()
    if not name or len(name) > MAX_OPEN_NAME or len(name.split()) > 4:
        return None
    if not _OPEN_CHARS.fullmatch(name) or low in _OPEN_REFUSED:
        return None
    words = _words(low)
    if not words or words[0] in _ARTICLES or any(w in _TASKY for w in words):
        return None
    if apps is not None and low not in apps:
        return None              # not an installed app (a site, a typo, a thing): the model works it out
    return Intent("open", text=name)


def match(text: object, *, app: str | None, platform: str, last_scroll: tuple[float, int, int] | None,
          now: float, apps: frozenset[str] | None = None) -> Intent | None:
    """Match a request to an instant intent, or None to send it to the planner.

    `app` is the app receiving input (the session's target app, else the
    frontmost app); `last_scroll` is (time, dx, dy) of the last scroll that ran.
    """
    if not isinstance(text, str):
        return None
    s = text.strip()
    if "\n" in s or "\r" in s or len(s) > MAX_TEXT:
        return None
    s = _strip_politeness(s).strip()

    # Links first, before punctuation stripping: a final dot may belong to the address.
    m = re.match(r"open\s+(.+)$", s, re.IGNORECASE | re.DOTALL)
    if m:
        rest = m.group(1).strip()
        if len(rest) >= 2 and rest[0] in "\"'" and rest[-1] == rest[0]:
            target = rest[1:-1].strip()
        elif not any(c.isspace() for c in rest):
            target = rest
        else:
            target = ""
        link = recognise_link(target) if target else None
        if link:
            return Intent("open", text=link)

    orig = s.replace("‘", "'").replace("’", "'").rstrip(" .!").strip()
    if not orig:
        return None
    low = orig.lower()
    parts = low.split(None, 1)
    verb = parts[0]
    orig_rest = orig.split(None, 1)[1] if len(orig.split(None, 1)) > 1 else ""
    spaced = " ".join(low.split())    # any whitespace run (tabs, NBSP) becomes one space
    mac = platform == "macos"

    # 1. App shortcuts: exact phrases, never when quotes are present.
    if not any(q in orig for q in _QUOTES):
        folded = _fold(spaced).lstrip("¡¿").strip()
        for name, browser_only, pattern in _SHORTCUTS:
            if pattern.fullmatch(folded):
                if browser_only and not is_browser(app):
                    return None    # never fall through: "open the find bar" must not become open "find bar"
                mac_key, pc_key = _SHORTCUT_KEYS[name]
                if mac:
                    keys = ("cmd", mac_key)
                elif name in ("back", "forward"):
                    keys = ("option", pc_key)     # alt+left / alt+right
                else:
                    keys = ("control", pc_key)
                return Intent("shortcut", name=name, keys=keys)

    # 2. type
    if verb == "type":
        return _match_type(orig_rest)
    # 3. open
    if verb == "open":
        return _match_open(orig_rest, apps)

    # 4. scroll by notches
    m = _SCROLL_NOTCH.fullmatch(spaced)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        if m.group(2) is not None:
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3) is not None:
            notches = {"a lot": 8, "more": 3}.get(m.group(3), 1)
        else:
            notches = DEFAULT_NOTCHES
        return Intent("scroll", dy=sign * notches * NOTCH_PX, count=notches)

    # 5. scroll by pages
    m = _SCROLL_PAGES.fullmatch(spaced)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        amount = m.group(2)
        if amount.startswith("half"):
            pages = 0.5
        else:
            n = _WORD_NUM.get(amount)
            if n is None:
                n = int(amount)
            if not 1 <= n <= MAX_PAGES:
                return None
            pages = float(n)
        return Intent("pages", pages=sign * pages)

    # 6. page up / page down
    if spaced in ("page up", "page down"):
        return Intent("pages", pages=1.0 if spaced == "page down" else -1.0)

    # 7. another page
    if _ANOTHER_PAGE.fullmatch(spaced) or _ANOTHER.fullmatch(spaced):
        recent = _recent_scroll(last_scroll, now)
        if recent is not None:
            return Intent("repeat", dx=recent[0], dy=recent[1], scale=1.0)
        if _ANOTHER.fullmatch(spaced):
            return None
        return Intent("pages", pages=1.0)

    # 8. tabs (control+tab on every platform)
    m = _TABS.fullmatch(spaced)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", name="tab", keys=keys)

    # 9. zoom
    m = _ZOOM.fullmatch(spaced)
    if m:
        key = "=" if m.group(1) == "in" else "-"
        return Intent("press", name="zoom", keys=("cmd" if mac else "control", key))

    # 10. press <chord>
    if verb == "press":
        body = parts[1] if len(parts) > 1 else ""
        body = re.sub(r"^the\s+", "", body)
        body = re.sub(r"\s+keys?$", "", body)
        words = body.replace("+", " ").split()
        if not 1 <= len(words) <= 5:
            return None
        keys = parse_chord("+".join(words), platform)
        if keys is None:
            return None
        return Intent("press", keys=keys)

    # 11. click
    m = _CLICK.fullmatch(spaced)
    if m:
        kind = m.group(1)
        if kind == "double":
            return Intent("click", button="left", count=2)
        return Intent("click", button="right" if kind == "right" else "left", count=1)

    # 12. repeat the last scroll
    half = _REPEAT_HALF.fullmatch(spaced) is not None
    if half or _REPEAT.fullmatch(spaced):
        recent = _recent_scroll(last_scroll, now)
        if recent is None:
            return None
        return Intent("repeat", dx=recent[0], dy=recent[1], scale=0.5 if half else 1.0)
    return None


# --------------------------------------------------------------------------- planning


def _half_up(v: float) -> int:
    return math.floor(v + 0.5)


def _scaled(v: int, scale: float) -> int:
    if v == 0:
        return 0
    mag = max(40, _half_up(abs(v) * scale))
    return mag if v > 0 else -mag


def plan(intent: Intent, frame_w: int, frame_h: int, pointer_px: tuple[int, int] | None) -> list[str]:
    """Command lines for an intent. Raises InstantError with a user-facing message."""
    if frame_w <= 0 or frame_h <= 0:
        raise InstantError(NO_FRAME)
    pointer = None
    if pointer_px is not None:
        px, py = pointer_px
        if 0 <= px < frame_w and 0 <= py < frame_h:
            pointer = (int(px), int(py))
    x, y = pointer if pointer is not None else (frame_w // 2, frame_h // 2)

    kind = intent.kind
    if kind in ("shortcut", "press"):
        return ["press " + "+".join(intent.keys)]
    if kind == "type":
        return [f"type {quote(intent.text)}"]
    if kind == "open":
        err = validate_link(intent.text)
        if err:
            raise InstantError(err)
        if not intent.text or len(intent.text) > MAX_OPEN:
            raise InstantError(f"open text must be 1 to {MAX_OPEN} characters")
        return [f"open {quote(intent.text)}"]
    if kind == "scroll":
        return [f"scroll {x} {y} 0 {intent.dy}"]
    if kind == "pages":
        mag = max(NOTCH_PX, _half_up(abs(intent.pages) * frame_h * PAGE_FRACTION))
        return [f"scroll {x} {y} 0 {mag if intent.pages > 0 else -mag}"]
    if kind == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if kind == "click":
        if pointer is None:
            raise InstantError(NO_POINTER)
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant intent {kind}")


def make_plan(intent: Intent, frame_w: int, frame_h: int, pointer_px: tuple[int, int] | None) -> InstantPlan:
    return InstantPlan(intent.kind, plan(intent, frame_w, frame_h, pointer_px))


def map_pointer(gx: float, gy: float, origin: tuple[float, float], size_pt: tuple[float, float],
                frame_w: int, frame_h: int) -> tuple[int, int] | None:
    """Global pointer (points) -> frame pixels.

    `origin`/`size_pt` are the frame's `region` for a cropped frame, or the
    display's origin and point size for a whole-display frame. None when the
    pointer is not finite or not on the frame.
    """
    if not all(math.isfinite(v) for v in (gx, gy, *origin, *size_pt)):
        return None
    ow, oh = size_pt
    if ow <= 0 or oh <= 0 or frame_w <= 0 or frame_h <= 0:
        return None
    lx, ly = gx - origin[0], gy - origin[1]
    if not (0 <= lx < ow and 0 <= ly < oh):
        return None
    return int(lx * frame_w / ow), int(ly * frame_h / oh)


def friendly_reason(error: str | None, denied: bool = False) -> str:
    """User-facing reason for a failed instant line (the code before ':' picks the text)."""
    if error:
        code = error.split(":", 1)[0].strip()
        return FRIENDLY.get(code, error)
    return BLOCKED if denied else "it did not run"


def failure_message(request: str, why: str) -> str:
    return f"“{request}” did not run: {why}"
