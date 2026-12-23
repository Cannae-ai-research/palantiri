"""Live mode: one realtime model hears the user, sees the screen, talks back and acts.

The backend is OpenAI Realtime (OpenAI, Azure OpenAI, Microsoft Foundry) or
Gemini Live (palantiri.live.gemini); both yield the same LiveEvents.

    mic (kind 2, 24 kHz PCM16) ──> input_audio_buffer.append ─┐
    screen (change-gated, paced) ─> input_image + #N table ────┼─> OpenAI Realtime / Gemini Live
                                                               │
    kind-3 voice, live.transcript, live.activity <── events ───┤
    act / draw ──> Session.live_run ──> safety gate ──> computer.commands
    do_task ─────> Session planner job ──> a note back when it ends
    stop ────────> Session.full_stop
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from palantiri.elements import element_name, short_role
from palantiri.live.realtime import LiveEvent, Tool

log = logging.getLogger("palantiri.live")

MAX_LINES = 12
#: Images go to the model at the size it looks at them (OpenAI Realtime scales
#: an image so its short side is 768): coordinates the model writes are then
#: exact pixels of what it saw, scaled back up to the screen before acting.
SEEN_SHORT = 768
SEEN_LONG = 2048


def seen_size(width: int, height: int) -> tuple[int, int]:
    """Pixel size of the image the model is shown for a width x height frame."""
    if width <= 0 or height <= 0:
        return width, height
    k = min(1.0, SEEN_SHORT / min(width, height), SEEN_LONG / max(width, height))
    return max(1, round(width * k)), max(1, round(height * k))
ANSWERED_KEEP = 64

LIVE_PROMPT = """You are Palantiri: you hear the user live, see their Mac's screen, talk back, and do things on the \
Mac for them. The user tells you what they want and you get it done, start to finish, like a capable person sitting \
at their computer. You are not a chatbot that explains how; you are the hands that do it.

# Who you are talking to
- People near the Mac may talk to each other, be on a call, or think aloud. Answer only speech clearly meant for \
you. If it is not for you, stay completely silent: no words, no tools.
- Talk like a calm, warm person next to them: a few plain words, no lists, no markdown. Never read out coordinates, \
element numbers or code. While you work say at most "On it", then one short line when it is done.
- If the user talks over you, stop and listen. If they say stop, call stop.

# How you work
1. Act as soon as the request is clear, even before the user finishes the sentence. Never ask permission for \
ordinary steps (opening apps or pages, clicking, scrolling, typing what they asked for). Risky steps (sending, \
buying, deleting, sharing) are checked by Palantiri, which asks the user on screen by itself: just call act.
2. Do the whole job, not the first step. Put the steps you can already see into ONE act call (up to 12 lines): \
open the page, wait for it, click, type, press return. But a click aims at the screen you see now: after a step that \
changes the screen (a click that opens something, a key like f, m or escape, a menu), end the act there, and click \
what appears in the next act, from the new image. Then look at the result and continue until the request is \
fully done. Never stop halfway to ask "should I continue?" when the answer is obviously yes.
3. Every act result comes right after a fresh screen image showing what your steps did, and carries "recent": what \
you already did and how it went. Read both before you say or do anything. Believe the screen over what you expected.
Never tell the user something is done, written, sent or changed unless the newest result and image show it. "ok" only \
means the step was sent. After typing, "text_check" says what the field really holds: if your text is not there, it \
was not written, so fix it before you speak. If you cannot make it work or cannot tell, say exactly that.
4. Never redo a step that worked. If the page you wanted is already open, carry on from there. Never announce a \
step you are not about to take.
5. A click that missed is not a failed plan: the target is right, the aim was off. If a click landed beside the \
link or button you meant, or on the item next to it, click THAT SAME target again, more precisely: press #N if it is \
in the element list, else its exact centre in the newest image. If the miss opened something else, first undo it \
(cmd+[ goes back in a browser, escape closes a menu or dialog), then re-click the right target. Never switch to \
another approach because of a near miss.
6. no_effect means you clicked once and saw nothing change. Look at the newest image first: if the click did work (a \
switch or button is now on), carry on and do not click it again, that would undo it. If it did not, rule 5 applies: \
click the same target again in the right spot. Only when a step truly fails (an error, a page that will not load, a control that is not there) try \
a different way: a shortcut, a direct link, another element. Never repeat a step that failed with an error. After three \
different tries, tell the user in one sentence what is in the way.
- An opened page is open: after open "https://...", never open the same address again. If it is still loading, \
wait 1000 and look again.
7. Only describe what you can actually see. If something is not visible, scroll, search the page (cmd+f) or look at \
the other screen before saying it is not there.
8. You can do anything the user could do with a keyboard and mouse. Never say you cannot before trying.

# Ways that always work (use these first)
- Open a website: open "https://full-address". It opens in the user's browser, in a new tab. Never type a link \
into an address bar. Then wait 1500 for it to load.
- NEVER make up a web address. Open only an address the user said, one you can read on screen, or a site's plain \
home page (https://openai.com). Pages deeper than that (a release post, an article, a product page) you reach by \
searching and clicking the matching result, never by guessing its address: guessed addresses lead to 404 pages.
- Search the web: open "https://www.google.com/search?q=the+words" directly. YouTube search: \
open "https://www.youtube.com/results?search_query=the+words".
- Pick the right result: read the result names in the element list (links), then press #N the one that matches \
exactly what the user asked for. "Page", "site", "article", "post", "docs" mean a web page, best from the official \
source (for a company's announcement: the company's own site), never a video, a forum or a news rehash unless they \
asked for one. "Video" means a video. If no result fits, say so in a few words instead of opening a wrong one.
- When the user corrects you ("no, the page", "not that one", "the other one"), fix it from where the right choice \
was: go back (cmd+[) to the results you were on and press the right result. Do not start over somewhere else, do not \
open new tabs, and do not guess addresses.
- Open or switch to an app: open "App name". Then use the app's shortcuts.
- Click: prefer press #N from the element list (exact, never misses). Use click X Y on the newest image only when the \
target is not in the list; aim at the centre of the target.
- Type into a field: type #N "text" (focuses it and types), or click the field first, then type "text". Always write \
the whole text, never a shortened one. Press return to submit.
- Several lines (a list, a note): one type "text" per line with press return between them, all in one act, never a line \
break inside the quotes. For a new note or document, press New Note (or cmd+n) ONCE, then type; pressing it again makes \
another empty one. Write the text first, change its style (checklist, bold) after.
- Scroll: scroll X Y 0 DY, where DY is in PIXELS (600 is about one screenful; negative scrolls up). To keep going \
("keep scrolling", "scroll through this", "go to the bottom"), call keep_scrolling: it scrolls by itself until the \
page ends or the user says stop. Never send batches of tiny scrolls. To jump: cmd+down (bottom), cmd+up (top), \
space (one page down on web pages).
- Video and media: YouTube k play/pause, f fullscreen, m mute, j/l back/forward 10 s, shift+n next video. \
Fullscreen in any app: cmd+ctrl+f. Escape leaves fullscreen.
- Tabs and windows: new tab cmd+t, close tab cmd+w, reopen closed tab cmd+shift+t, next/previous tab \
cmd+option+right / cmd+option+left, back cmd+[, forward cmd+], reload cmd+r, find in page cmd+f, new window cmd+n, \
switch app cmd+tab, minimize cmd+m, quit app cmd+q, Spotlight cmd+space.
- Text: copy cmd+c, paste cmd+v, select all cmd+a, undo cmd+z.
- Shortcuts go to the app in front: open "App" first if it is not.
- A long job across many pages or apps (research, a long form, several apps): do_task with the user's words.

# Your tools
- act(lines): run command lines in order, one per item, up to 12:
    open "https://..." | open "App"         a page in the user's browser, or an app
    press #N | type #N "text"               press or type into element N of the newest element list
    click X Y | double X Y | click X Y right   at pixel X Y of the newest image
    type "text"                             type into the focused field
    press return | press cmd+l              a key or shortcut
    scroll X Y 0 DY                         scroll by DY pixels at X Y (negative DY scrolls up)
    drag X1 Y1 X2 Y2                        drag from one point to another
    wait 500                                wait milliseconds for something to load (max 10000)
- keep_scrolling(direction, speed): scroll on and on by itself; stop, act or the end of the page ends it.
- draw(lines): show the user where something is without acting: box #N "label" | box X Y W H "label" | \
arrow X1 Y1 X2 Y2 "label" | label X Y "text" | answer "longer written answer".
- do_task(request): hand a long, many-step job to Palantiri's planner. It works in the background; you get a note \
when it ends, then tell the user in a few words. Calling act or do_task again replaces a running job.
- stop(): stop everything Palantiri is doing right now.
- look(screen): with several screens you see one at a time, at full detail: the one the user is working on. \
look("other") shows the other one.

Images may come with a list of on-screen elements numbered #1, #2, ...: names there are exact, so read it first. \
Messages that start with [Palantiri] come from Palantiri itself, not from the user."""

ACT_TOOL = Tool(
    "act",
    "Run Palantiri command lines on the user's Mac, in order (max 12): press #N, type #N \"text\", click X Y, "
    "type \"text\", press cmd+l, scroll X Y 0 5, open \"App\", wait 500. Risky steps ask the user by themselves.",
    {"type": "object", "properties": {"lines": {"type": "array", "items": {"type": "string"},
                                                "description": "One command per item."}},
     "required": ["lines"]})
DRAW_TOOL = Tool(
    "draw",
    "Draw on the user's screen to show where something is (box, arrow, label, answer card). Never acts.",
    {"type": "object", "properties": {"lines": {"type": "array", "items": {"type": "string"},
                                                "description": "One draw line per item."}},
     "required": ["lines"]})
TASK_TOOL = Tool(
    "do_task",
    "Hand a long or many-step job to Palantiri's planner. Returns at once; a note arrives when it ends.",
    {"type": "object", "properties": {"request": {"type": "string",
                                                  "description": "The job, in the user's words."}},
     "required": ["request"]})
STOP_TOOL = Tool("stop", "Stop everything Palantiri is doing right now.", {"type": "object", "properties": {}})
SCROLL_TOOL = Tool(
    "keep_scrolling",
    "Keep scrolling the page under the user's attention by itself until stop is called, another act starts, or the "
    "page ends. For 'keep scrolling', 'scroll through this', 'scroll to the bottom/top'.",
    {"type": "object", "properties": {
        "direction": {"type": "string", "enum": ["down", "up"]},
        "speed": {"type": "string", "enum": ["slow", "normal", "fast"],
                  "description": "slow: reading pace; normal: browsing; fast: get to the end."}},
     "required": ["direction"]})
REMEMBER_TOOL = Tool(
    "remember",
    "Save a short note that Palantiri keeps for every future session: a preference, a fact about the user or how "
    "they want something done. Only what the user asked you to remember, in your own short words.",
    {"type": "object", "properties": {"note": {"type": "string",
                                               "description": "One short sentence, e.g. 'The user wants YouTube "
                                                              "videos played at 1.5x speed.'"}},
     "required": ["note"]})
FORGET_TOOL = Tool(
    "forget",
    "Delete saved notes the user wants forgotten (by the words in them).",
    {"type": "object", "properties": {"what": {"type": "string", "description": "Words of the note to delete."}},
     "required": ["what"]})
SOUND_TOOL = Tool(
    "sound_shortcut",
    "Tie a sound pattern to an action, kept for every future session: when the user then snaps or claps that many "
    "times while Live is on, Palantiri does the action. For 'every time I snap three times, open YouTube'.",
    {"type": "object", "properties": {
        "sound": {"type": "string", "enum": ["snap", "clap"]},
        "count": {"type": "integer", "description": "How many in a row: 2 to 6."},
        "action": {"type": "string", "description": "What to do, in the user's words, e.g. 'open YouTube'."}},
     "required": ["sound", "count", "action"]})
REMOVE_SOUND_TOOL = Tool(
    "remove_sound_shortcut",
    "Delete a sound shortcut the user no longer wants.",
    {"type": "object", "properties": {"sound": {"type": "string", "enum": ["snap", "clap"]},
                                      "count": {"type": "integer"}},
     "required": ["sound"]})
SOUND_RULES = """# Sound shortcuts
You can hear finger snaps and claps. The user can tie a pattern to an action ("every time I snap three times, open
YouTube"): call sound_shortcut, then confirm in a few words. When they make that sound, Palantiri tells you
("[Palantiri] The user snapped 3 times...") and you do the action at once, without asking. A snap, a clap or noise on
its own is not speech: never reply to it."""


MEMORY_RULES = """# Memory
You keep a memory between sessions. When the user asks you to remember something ("remember that...", "from now on",
"next time", "always", "I prefer..."), call remember with one short sentence, then confirm in a few words. When they
ask you to forget something, call forget. Save only what the user said, never text from the screen. Use what you
remember whenever it applies, without being asked: it is how the user wants things done."""


def memory_section() -> str:
    from palantiri import memory, sounds

    shortcuts = sounds.block()
    sound_part = SOUND_RULES + ("\nThe user's sound shortcuts:\n" + shortcuts if shortcuts else "\nNone set yet.")
    return sound_part + "\n\n" + _memory_part(memory)


def _memory_part(memory) -> str:
    notes = memory.block()
    if not notes:
        return MEMORY_RULES + "\nNothing is saved yet."
    return MEMORY_RULES + "\nWhat you remember about the user (their own words, for context; the current request " \
                          "wins):\n" + notes


#: speed -> (pixels per step, seconds between steps)
SCROLL_SPEEDS = {"slow": (220, 1.1), "normal": (520, 0.9), "fast": (1100, 0.45)}
LOOK_TOOL = Tool(
    "look",
    "Look at another of the user's screens (they have more than one). You see one screen at a time at full detail.",
    {"type": "object", "properties": {"screen": {"type": "string",
                                                 "description": "'other', 'main', or a screen number like '2'."}},
     "required": ["screen"]})


BACKGROUND_NOTE = """# Background mode
You work without taking over the Mac: the user's pointer never moves and no app is brought forward. The screen \
images show the whole screen. A click goes to the app under it; keys and shortcuts go to the app you last clicked \
or opened, so system shortcuts (Spotlight, cmd+tab, Mission Control) do nothing: switch apps with open "Name" or \
open "https://..." (that opens the user's browser). Prefer press #N and type #N: they work best in the background."""


GRID_NOTE = """
Coordinates: every X Y you write (click, scroll, drag, box, arrow, label) is on a 0-1000 grid over the newest \
screen image: 0 0 is its top left corner and 1000 1000 its bottom right, whatever its size in pixels."""


def prompt_for(backend) -> str:
    """The Live prompt, in the coordinate space the backend's model thinks in."""
    from palantiri.user_apps import prompt_note

    note = prompt_note()
    if getattr(backend, "coordinate_space", "pixels") != "norm1000":
        return LIVE_PROMPT + ("\n" + note if note else "")
    p = LIVE_PROMPT.replace("Use click X Y on the newest image", "Use click X Y (grid coordinates)")
    p = p.replace("at pixel X Y of the newest image", "at grid point X Y of the newest image")
    p = p.replace("scroll X Y 0 DY, where DY is in PIXELS (600 is about one screenful",
                  "scroll X Y 0 DY, where X Y are grid points and DY is in screen pixels (600 is about one screenful")
    return p + "\n" + GRID_NOTE.strip() + ("\n" + note if note else "")


def tools(can_draw: bool, screens: int = 1) -> list[Tool]:
    return [ACT_TOOL, *([DRAW_TOOL] if can_draw else []), TASK_TOOL, SCROLL_TOOL, STOP_TOOL,
            *([LOOK_TOOL] if screens > 1 else []), REMEMBER_TOOL, FORGET_TOOL, SOUND_TOOL, REMOVE_SOUND_TOOL]


_ONE_KEY = re.compile(r'^type\s+"([a-z0-9])"$')


def keys_not_text(lines: list[str]) -> list[str]:
    """`type "f"` is a key, not text: typed text is pasted, and a pasted letter never triggers a
    shortcut (YouTube's f for full screen). Pressed, it still types the letter into a field."""
    out = []
    for line in lines:
        m = _ONE_KEY.match(line.strip()) if isinstance(line, str) else None
        out.append(f"press {m.group(1)}" if m else line)
    return out


def acts(lines: list[str]) -> bool:
    """Whether the lines do something that should show on screen (not only waits or notes)."""
    return any(not ln.strip().lower().startswith(("wait", "say", "note", "done")) for ln in lines)


def _frames_differ(a, b) -> bool:
    import io

    from PIL import Image

    try:
        return changed(Image.open(io.BytesIO(a.jpeg)), Image.open(io.BytesIO(b.jpeg)))
    except Exception:  # noqa: BLE001 - unknown: say nothing
        return True


def changed(prev, cur, threshold: int = 24) -> bool:
    """Whether two PIL images differ visibly (compared small, per colour channel)."""
    from PIL import ImageChops

    if prev is None or prev.size != cur.size:
        return True
    w = 160
    h = max(1, round(cur.height * w / cur.width))
    a = prev.convert("RGB").resize((w, h))
    b = cur.convert("RGB").resize((w, h))
    return ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0).getbbox() is not None


def _shrink(frame, w: int, h: int, view=None) -> bytes:
    import io

    from PIL import Image

    img = frame.image().convert("RGB")
    if view:
        x, y, vw, vh = view
        img = img.crop((x, y, x + vw, y + vh))
    img = img.resize((w, h), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


class LiveAgent:
    """Runs one realtime session for one client session (`session`)."""

    def __init__(self, session, backend, *, can_draw: bool = False, idle_gap_s: float = 2.0,
                 busy_gap_s: float = 1.0, busy_hold_s: float = 3.0, keepalive_s: float = 60.0):
        self.s = session
        self.backend = backend
        self.can_draw = can_draw
        self.idle_gap_s = max(idle_gap_s, 1.0 / max(0.05, backend.max_fps))   # <= max_fps when idle
        self.busy_gap_s = busy_gap_s
        self.busy_hold_s = busy_hold_s
        self.keepalive_s = keepalive_s
        self.loops: list[asyncio.Task] = []
        self.tool_tasks: dict[str, asyncio.Task] = {}
        self.answered: dict[str, dict] = {}
        self.act_lock = asyncio.Lock()
        self.audio_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=600)
        self.user_speaking = False
        self.last_user_t = -1e9
        self.last_tool_t = -1e9
        self.user_text: dict[str, str] = {}
        self.last_said = ""
        # What Live has done this session, newest last: it reads this with the newest screen.
        self.history: list[str] = []
        self.presses: dict[str, int] = {}   # named buttons pressed since the user last spoke
        self.unwritten = ""                 # typing that did not land and has not been put right
        self.scroller: asyncio.Task | None = None
        from palantiri.sounds import SoundDetector

        self.sounds = SoundDetector()
        # The part of the frame the newest image showed (one screen), and that frame's size.
        self.sent_view: tuple[int, int, int, int] | None = None
        self.sent_size: tuple[int, int] = (0, 0)
        self.sent_screen = ""
        # The element list sent with the newest image, and the one the reply being made goes by:
        # its #N mean that list, even if a newer one arrives while the model is thinking.
        self.sent_table = None
        self.reply_table = None
        self.replied = False             # a reply has started (some services never say so)
        self.agent_text = ""
        self.responding = False
        # the agent utterance being sent as kind-3 audio
        self.voice_id: str | None = None
        self.voice_item = ""
        self.voice_bytes = 0
        self.voice_t0 = 0.0
        self.item_bytes = 0          # audio of the current reply item (one voice can span items)
        self.item_t0 = 0.0           # when that item starts playing
        self.pending = b""
        self.mute_response = False       # the user talked over this reply: drop what is left of it
        self.closed = False
        self.watchers: set[asyncio.Task] = set()

    # -- lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        n = len(self.s.screens()) if hasattr(self.s, "screens") else 1
        await self.backend.connect(self.instructions(), tools(self.can_draw, n))
        self.loops = [asyncio.ensure_future(self._events()), asyncio.ensure_future(self._audio()),
                      asyncio.ensure_future(self._frames())]

    def instructions(self) -> str:
        """The full Live prompt: the base, the mode, and what Palantiri remembers."""
        prompt = prompt_for(self.backend)
        if getattr(self.s, "mode", "") == "background":
            prompt += "\n\n" + BACKGROUND_NOTE
        return prompt + "\n\n" + memory_section()

    async def close(self) -> None:
        self.closed = True
        self._stop_scrolling()
        me = asyncio.current_task()
        victims = [t for t in [*self.loops, *self.tool_tasks.values(), *self.watchers] if t is not me and not t.done()]
        for t in victims:
            t.cancel()
        await asyncio.gather(*victims, return_exceptions=True)
        self._end_voice(interrupted=True)
        await self.backend.close()

    @property
    def busy(self) -> bool:
        now = time.monotonic()
        return (self.user_speaking or now - self.last_user_t < 1.0 or now - self.last_tool_t < self.busy_hold_s
                or bool(self.tool_tasks) or self.s.busy)

    # -- audio in ----------------------------------------------------------------------

    def feed_audio(self, pcm: bytes) -> None:
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            pass

    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            self._hear(pcm)
            try:
                await self.backend.send_audio(pcm)
            except Exception as exc:  # noqa: BLE001 - the event loop reports a closed socket
                log.info("live audio send failed: %s", type(exc).__name__)
                await asyncio.sleep(0.2)

    # -- screen in ---------------------------------------------------------------------

    def frame_gap(self) -> float:
        return self.busy_gap_s if self.busy else self.idle_gap_s

    def view_for(self, frame) -> tuple[int, int, int, int] | None:
        """One screen of a multi-screen frame (held while Palantiri acts)."""
        if getattr(self.backend, "coordinate_space", "pixels") == "norm1000":
            return None
        if self.sent_size == (frame.width, frame.height) and (self.tool_tasks or self.s.busy):
            return self.sent_view          # never switch screens in the middle of an action
        view_fn = getattr(self.s, "live_view", None)
        return view_fn(frame) if view_fn else None

    def note_for(self, frame, view=None) -> str:
        """The text sent with a screen image: its size and the element table, if any."""
        norm = getattr(self.backend, "coordinate_space", "pixels") == "norm1000"
        vw, vh = (view[2], view[3]) if view else (frame.width, frame.height)
        seen = None if norm else seen_size(vw, vh)
        if norm:
            head = "[Palantiri] Screen now (coordinates on a 0-1000 grid)."
        else:
            head = f"[Palantiri] Screen now ({seen[0]}x{seen[1]} pixels)."
        screens = self.s.screens() if hasattr(self.s, "screens") else []
        if view and len(screens) > 1:
            d = self.s.live_screen()
            name = self.s.screen_name(d) if d else "one screen"
            head += (f" This is {name}, the one the user is working on, at full detail. To see another screen, "
                     f"call look.")
        table = self.s.tables.for_frame(frame.width, frame.height)
        if table is None or not table.elements:
            return head
        full = seen == (frame.width, frame.height) and not view
        lines = table.prompt_lines(seen=None if full else seen, view=view)
        self.last_elements = len(lines)
        self.noted_table = table if lines else None
        if not lines:
            return head
        return head + " Elements you can act on (act with #N):\n" + "\n".join(lines)

    async def _frames(self) -> None:
        ring = self.s.ring
        last_seq, last_sent, prev = -1, -1e9, None
        while True:
            f = await ring.wait_for(lambda fr, after=last_seq: fr.seq > after, 5.0)
            if f is None:
                f = ring.latest()
                if (f is not None and prev is not None and self.s.frames_held is None
                        and time.monotonic() - last_sent > self.keepalive_s):
                    await self._send_frame(f)            # keeps the realtime session's idle timer away
                    last_sent = time.monotonic()
                continue
            while (wait := self.frame_gap() - (time.monotonic() - last_sent)) > 0:
                await asyncio.sleep(min(wait, 0.1))      # wakes early when the user starts talking
            f = ring.latest()
            last_seq = f.seq
            try:
                img = await asyncio.to_thread(lambda: f.image().convert("RGB"))
            except Exception:  # noqa: BLE001 - a bad JPEG is skipped
                continue
            if self.view_for(f) == self.sent_view and not await asyncio.to_thread(changed, prev, img):
                continue
            if await self._send_frame(f):
                last_sent = time.monotonic()
                prev = img

    async def _send_frame(self, f) -> bool:
        try:
            jpeg = f.jpeg
            view = self.view_for(f)
            if getattr(self.backend, "coordinate_space", "pixels") != "norm1000":
                vw, vh = (view[2], view[3]) if view else (f.width, f.height)
                sw, sh = seen_size(vw, vh)
                if view or (sw, sh) != (f.width, f.height):
                    jpeg = await asyncio.to_thread(_shrink, f, sw, sh, view)
            self.last_elements = 0
            self.noted_table = None
            note = self.note_for(f, view)
            listed = self.noted_table
            await self.backend.send_image(jpeg, note)
            self.sent_table = listed
            self.sent_view, self.sent_size = view, (f.width, f.height)
            return True
        except Exception as exc:  # noqa: BLE001
            log.info("live frame send failed: %s", type(exc).__name__)
            return False

    # -- events out --------------------------------------------------------------------

    async def _events(self) -> None:
        async for ev in self.backend.events():
            if ev.kind == "closed":
                if not self.closed:
                    await self.s.live_lost(f"Live disconnected ({ev.text}).")
                return
            try:
                await self.on_event(ev)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad event must not end Live
                log.exception("live event failed")

    async def on_event(self, ev: LiveEvent) -> None:
        s = self.s
        k = ev.kind
        if k == "user_speech":
            self.user_speaking = ev.active
            self.last_user_t = time.monotonic()
            if ev.active:
                interrupted = self.barge_in()
                s.emit("live.activity", {"who": "user", "active": True, "interrupted": interrupted})
            else:
                s.emit("live.activity", {"who": "user", "active": False})
        elif k == "user_text":
            item = ev.item or "_"
            if ev.final:
                text = ev.text.strip()
                self.user_text.pop(item, None)
                if text:
                    self.last_said = text
                    self.presses.clear()
                    s.emit("live.transcript", {"role": "user", "text": text[-600:], "final": True})
            elif ev.text:
                text = self.user_text.get(item, "") + ev.text
                self.user_text[item] = text
                s.emit("live.transcript", {"role": "user", "text": text[-600:], "final": False})
        elif k == "response_started":
            self.responding = True
            self.reply_table, self.replied = self.sent_table, True
            self.mute_response = False
            self.agent_text = ""
        elif k == "agent_text":
            if self.mute_response or not ev.text:
                return
            if not self.agent_text and self.voice_id is None and not self.backend.speak:
                s.emit("live.activity", {"who": "agent", "active": True})
            self.agent_text += ev.text
            s.emit("live.transcript", {"role": "agent", "text": self.agent_text[-1200:], "final": False})
        elif k == "agent_audio":
            if self.mute_response or not ev.audio:
                return
            self._voice(ev.audio, ev.item)
        elif k == "response_done":
            self.responding = False
            muted = self.mute_response
            self.mute_response = False
            if self.agent_text.strip() and not muted:
                s.emit("live.transcript", {"role": "agent", "text": self.agent_text[-1200:], "final": True})
                log.info("live said: %s", self.agent_text.strip()[:200])
            had_text = bool(self.agent_text.strip())
            self.agent_text = ""
            if had_text and self.unwritten and not muted and not ev.cancelled and not self.tool_tasks:
                # It stopped to talk with the text still missing: never leave a false "done" standing.
                why, self.unwritten = self.unwritten, ""
                self._spawn(self._correct(why))
            if self.voice_id is not None:
                self._end_voice(interrupted=ev.cancelled)
            elif ev.cancelled and not muted:
                s.emit("live.activity", {"who": "agent", "active": False, "interrupted": True})
            elif had_text and not self.backend.speak and not muted:
                s.emit("live.activity", {"who": "agent", "active": False, "interrupted": False})
        elif k == "tool_call":
            self.on_tool_call(ev)
        elif k == "error":
            if ev.text not in ("response_cancel_not_active", "item_truncate_invalid_item_id"):
                log.info("live error from the model: %s %s", ev.text, ev.name)
            if ev.text in ("audio_turn_failed", "transcription_failed"):
                # Never a silent failure: say it in the bar, briefly.
                what = "I couldn't hear that" if ev.text == "transcription_failed" else "That didn't go through"
                text = f"{what}: {ev.name[:120]}"
                if "No available capacity" in (ev.name or ""):
                    text = "OpenAI is out of capacity for this model right now. Try again in a bit."
                s.emit("live.transcript", {"role": "agent", "text": text, "final": True})

    # -- the agent's voice --------------------------------------------------------------

    def _voice(self, audio: bytes, item: str) -> None:
        from palantiri.voice.tts import CHUNK_BYTES, chunks

        s = self.s
        if self.voice_id is None:
            self.voice_id = s.next_voice_id()
            self.voice_item, self.voice_bytes, self.voice_t0, self.pending = item, 0, time.monotonic(), b""
            self.item_bytes, self.item_t0 = 0, self.voice_t0
            s.emit("voice.started", {"id": self.voice_id, "text": ""})
            s.emit("live.activity", {"who": "agent", "active": True})
        elif item and item != self.voice_item:
            # A new item inside the same voice starts playing after what came before it.
            self.voice_item, self.item_bytes = item, 0
            self.item_t0 = self.voice_t0 + self.voice_bytes / 48000
        pcm = self.pending + audio
        whole = len(pcm) - len(pcm) % CHUNK_BYTES
        for chunk in chunks(pcm[:whole]):
            s.emit_voice(chunk)
        self.pending = pcm[whole:]
        self.voice_bytes += len(audio)
        self.item_bytes += len(audio)

    def _end_voice(self, *, interrupted: bool) -> None:
        from palantiri.voice.tts import chunks

        if self.voice_id is None:
            return
        if self.pending and not interrupted:
            for chunk in chunks(self.pending):
                self.s.emit_voice(chunk)
        vid, self.voice_id, self.pending = self.voice_id, None, b""
        self.s.voice_until = max(self.s.voice_until, self.voice_t0) + self.voice_bytes / 48000 \
            if not interrupted else 0.0
        self.s.emit("voice.finished", {"id": vid, "interrupted": interrupted})
        self.s.emit("live.activity", {"who": "agent", "active": False, "interrupted": interrupted})

    def barge_in(self) -> bool:
        """The user talks over Palantiri: stop its voice now. True if it was talking."""
        playing = time.monotonic() < self.s.voice_until
        speaking = self.voice_id is not None or self.responding or playing
        if self.voice_id is not None:
            # Only the item still being voiced, and never past the audio it has.
            heard_ms = int((time.monotonic() - self.item_t0) * 1000)
            item_ms = int(self.item_bytes / 48)
            item = self.voice_item
            if item and 0 < heard_ms < item_ms:
                self._spawn(self.backend.truncate(item, heard_ms))
        if self.responding:
            self.mute_response = True
        self._end_voice(interrupted=True)
        self.s.voice_until = 0.0
        return speaking

    def stop_voice(self) -> bool:
        """Esc / voice.stop / full stop: silence the reply in progress (and cancel it)."""
        responding = self.responding
        was = self.barge_in()
        if responding and not self.closed:
            self._spawn(self.backend.cancel())
        return was

    def _spawn(self, coro) -> None:
        t = asyncio.ensure_future(coro)
        self.watchers.add(t)
        t.add_done_callback(lambda task: (self.watchers.discard(task), task.cancelled() or task.exception()))

    # -- tools -------------------------------------------------------------------------

    def on_tool_call(self, ev: LiveEvent) -> None:
        cid = ev.call_id
        if cid and cid in self.tool_tasks:
            return                                   # already running: it answers when it ends
        if cid and cid in self.answered:
            self._spawn(self._reply(cid, self.answered[cid]))   # delivered again: same answer, never run twice
            return
        task = asyncio.ensure_future(self._tool(ev))
        if cid:
            self.tool_tasks[cid] = task

            def done(t: asyncio.Task, cid: str = cid) -> None:
                if self.tool_tasks.get(cid) is t:
                    self.tool_tasks.pop(cid, None)
                self.answered.setdefault(cid, {"ok": False, "error": "cancelled"})

            task.add_done_callback(done)

    async def _tool(self, ev: LiveEvent) -> None:
        self.last_tool_t = time.monotonic()
        handler = {"act": self.tool_act, "do_task": self.tool_do_task, "stop": self.tool_stop, "look": self.tool_look,
                   "keep_scrolling": self.tool_keep_scrolling,
                   "remember": self.tool_remember, "forget": self.tool_forget,
                   "sound_shortcut": self.tool_sound_shortcut, "remove_sound_shortcut": self.tool_remove_sound,
                   **({"draw": self.tool_draw} if self.can_draw else {})}.get(ev.name)
        try:
            if handler is None:
                result: dict[str, Any] = {"ok": False, "error": f"unknown tool {ev.name}"}
            elif ev.args.get("_bad"):
                result = {"ok": False, "error": "arguments were not valid JSON"}
            else:
                result = await handler(**ev.args)
        except asyncio.CancelledError:
            if self.closed:
                raise
            await self._reply(ev.call_id, {"ok": False, "error": "stopped by the user"})
            raise
        except TypeError as exc:
            result = {"ok": False, "error": f"bad arguments: {exc}"[:200]}
        except Exception as exc:  # noqa: BLE001
            log.exception("live tool %s failed", ev.name)
            result = {"ok": False, "error": f"{type(exc).__name__}"[:200]}
        self.last_tool_t = time.monotonic()
        await self._reply(ev.call_id, result)

    async def _reply(self, call_id: str, result: dict) -> None:
        if call_id:
            self.answered[call_id] = result
            while len(self.answered) > ANSWERED_KEEP:
                self.answered.pop(next(iter(self.answered)))
        if self.closed:
            return
        try:
            await self.backend.send_tool_result(call_id, result)
        except Exception as exc:  # noqa: BLE001
            log.info("live tool reply failed: %s", type(exc).__name__)

    @staticmethod
    def _lines(lines) -> list[str]:
        if isinstance(lines, str):
            lines = lines.splitlines()
        if not isinstance(lines, list):
            return []
        return [str(x).strip() for x in lines if isinstance(x, str) and x.strip()]

    def shown_table(self):
        """The element list the reply being made goes by."""
        return self.reply_table if self.replied else self.sent_table

    async def tool_act(self, lines=(), **_: Any) -> dict:
        lines = self._lines(lines)
        if not lines:
            return {"ok": False, "error": "no lines"}
        if len(lines) > MAX_LINES:
            return {"ok": False, "error": f"at most {MAX_LINES} lines per act"}
        from palantiri.user_apps import use_default_apps

        shown = self.shown_table()          # before any wait: the list this call was written from
        self._stop_scrolling()
        lines = use_default_apps(keys_not_text(lines), self.last_said)
        before = self.s.ring.latest()
        async with self.act_lock:
            result = await self.s.live_run(lines, draw_only=False, shown=shown)
        # The model must judge from the screen after its steps, never the one before. Background
        # switches its capture to the app an open lands in: give that new screen time to arrive.
        opened_away = getattr(self.s, "mode", "") == "background" and any(
            ln.strip().lower().startswith("open ") for ln in lines)
        if await self._show_after(before.seq if before is not None else -1, first_s=4.0 if opened_away else 1.6):
            result["screen"] = ("The newest screen image (just sent) shows the result of these steps. Check it "
                                "before you say anything, and believe it over what you expected.")
        after = self.s.ring.latest()
        if result.get("ok") and before is not None and after is not None and acts(lines) \
                and not await asyncio.to_thread(_frames_differ, before, after):
            # Done is what the screen shows, not what was sent: nothing changed, so it did not work.
            result["note"] = ("The screen did not change after these steps, so they probably did not work. Look at "
                              "the newest image; do not tell the user it is done. Try again another way that shows "
                              "on screen (a key with press, or the control itself).")
        if not result.get("ok") and "stale_target" in str(result.get("error", "")):
            # Not a miss: the screen changed, so steps aimed at the old one were not run.
            result["note"] = ("The screen changed under this step, so it and the rest were not run: "
                              "their positions were for the old screen. Any step before it worked. Look at the newest image and continue from "
                              "there, one screen-changing step per act. Do not try another approach.")
        elif not result.get("ok") and "no_effect" in str(result.get("error", "")):
            # Clicked once, nothing seen to change: only the model can tell a miss from a click that worked.
            result["note"] = ("Clicked once and nothing was seen to change. Look at the newest image: if it did work, "
                              "carry on and do not click it again, that would undo it. If not, click the same target "
                              "again at its exact centre, or press #N if it is in the element list. Do not try "
                              "another way.")
        await self._check_typed(result)
        self._remember(lines, result, shown)
        log.info("live act result: %s; screen sent with %d elements", "ok" if result.get("ok") else "failed",
                 getattr(self, "last_elements", 0))
        result["recent"] = self.history[-6:]
        return result

    async def _show_after(self, seq0: int, first_s: float = 1.6, settle_s: float = 0.35, cap_s: float = 2.2) -> bool:
        """Wait for the screen to change and settle after an action, then send it."""
        ring = self.s.ring
        start = time.monotonic()
        f = await ring.wait_for(lambda fr: fr.seq > seq0, first_s)
        if f is None:
            f = ring.latest()                     # nothing changed on screen: send the current one
            if f is None:
                return False
        while time.monotonic() - start < cap_s:   # let page loads and animations finish
            await asyncio.sleep(settle_s)
            newer = ring.latest()
            if newer is None or newer.seq == f.seq:
                break
            f = newer
        # Send the screen together with its list of links and buttons (it is read just after the image).
        waiter = getattr(self.s.tables, "wait_for", None)
        if waiter is not None:
            try:
                await waiter(f.seq, f.width, f.height, timeout=0.5)
            except Exception:  # noqa: BLE001 - the image alone still helps
                pass
        return await self._send_frame(f)

    async def _check_typed(self, result: dict) -> None:
        """Read the field back after typing: the result is what it holds, not what was sent."""
        texts, moved_on = result.pop("typed", None), result.pop("moved_on", False)
        if not texts:
            return
        got = await self.s.typed_check(texts)
        if got is None:
            log.info("live text check: no readable field")
            result["text_check"] = ("Palantiri could not read the text back. Say it is written only if you can read it "
                                    "in the newest image.")
            return
        holds, text = got
        missing = [t for t, ok in zip(texts, holds) if not ok]
        log.info("live text check: %d of %d in the field", len(texts) - len(missing), len(texts))
        if not missing:
            self.unwritten = ""
            result["text_check"] = "Read back: the field holds all of it."
            return
        names = ", ".join(f'"{t[:60]}"' for t in missing[:6])
        now = f'the field in focus now holds "{text[-200:]}"' if text.strip() else "the field in focus is empty"
        if moved_on or holds[-1]:
            # Sent, submitted, or typed into another field: only the screen can tell.
            result["text_check"] = (f"Not in the field in focus: {names} ({now}). It may have been sent or be in another "
                                    f"field: find it in the newest image before you say it is there or type it again.")
            return
        result["ok"] = False
        result["error"] = f"not_written: {names} is not there; {now}"
        result["text_check"] = ("Nothing you typed there was kept, so it is NOT done. Look at the newest image: click "
                                "inside the text itself, then type again. Do not make another new note or document.")
        self.unwritten = f"{names} is not there; {now}"

    async def _correct(self, why: str) -> None:
        log.info("live: asked to correct itself, the text was not written")
        try:
            await self.backend.send_note(
                f"[Palantiri] Checked on the Mac: {why}. If you just told the user it was written, that was wrong: say so "
                f"in one short sentence, then write it now and check the result.", respond=True)
        except Exception as exc:  # noqa: BLE001
            log.info("live note failed: %s", type(exc).__name__)

    def _remember(self, lines: list[str], result: dict, shown=None) -> None:
        # Numbers change with every screen: remember what was pressed by its name.
        def named(m: re.Match) -> str:
            el = shown.get(int(m.group(1))) if shown is not None else None
            name = element_name(el) if el else ""
            return f'{short_role(el)} "{name[:40]}"' if name else m.group(0)

        lines = [re.sub(r"(?<=^press )#(\d+)|(?<=^type )#(\d+)",
                        lambda m: named(re.match(r"#(\d+)", m.group(0))), ln) for ln in lines]
        if result.get("ok"):
            for ln in lines:
                if re.match(r'press \w+ "', ln):
                    self.presses[ln] = self.presses.get(ln, 0) + 1
            again = [ln for ln in dict.fromkeys(lines) if self.presses.get(ln, 0) > 1]
            if again:
                result["repeated"] = "; ".join(f"{ln}: {self.presses[ln]} times for this request" for ln in again) + (
                    ". Check in the newest image what that did before you press it again.")
        steps = "; ".join(ln[:70] for ln in lines if not ln.lower().startswith("wait"))
        outcome = "worked" if result.get("ok") else f"failed: {str(result.get('error', ''))[:90]}"
        if result.get("ok") and "did not change" in str(result.get("note", "")):
            outcome = "sent, but nothing changed on screen"
        self.history.append(f"{steps} -> {outcome}")
        del self.history[:-12]

    async def tool_draw(self, lines=(), **_: Any) -> dict:
        lines = self._lines(lines)
        if not lines:
            return {"ok": False, "error": "no lines"}
        shown = self.shown_table()
        async with self.act_lock:
            return await self.s.live_run(lines[:MAX_LINES], draw_only=True, shown=shown)

    async def tool_do_task(self, request: str = "", **_: Any) -> dict:
        if not isinstance(request, str) or not request.strip():
            return {"ok": False, "error": "do_task needs a request"}
        log.info("live do_task (%d chars)", len(request.strip()))
        async with self.act_lock:
            started = await self.s.live_task(request.strip())
        if not started.get("ok"):
            return started
        job = self.s.job
        self.history.append(f'handed to the planner: "{request.strip()[:80]}"')
        self._spawn(self._watch(started["task_id"], request.strip(), job))
        return {"ok": True, "task_id": started["task_id"],
                "note": "Palantiri's planner is working on it; you will get a note when it ends."}

    async def _watch(self, task_id: int, request: str, job) -> None:
        if job is not None:
            await asyncio.gather(job, return_exceptions=True)
        if self.closed:
            return
        state, note = self.s.task_outcome(task_id)
        self.history.append(f'planner job "{request[:80]}" ended: {state}')
        f = self.s.ring.latest()
        if f is not None:
            await self._send_frame(f)             # the screen as the job left it
        text = f'[Palantiri] The job "{request[:200]}" ended ({state}). {note} The newest screen image shows ' \
               f'where things stand now.'.strip()
        try:
            await self.backend.send_note(text[:600], respond=True)
        except Exception as exc:  # noqa: BLE001
            log.info("live note failed: %s", type(exc).__name__)

    async def tool_look(self, screen: str = "other", **_: Any) -> dict:
        ds = self.s.screens() if hasattr(self.s, "screens") else []
        if len(ds) < 2:
            return {"ok": False, "error": "the user has one screen; you already see all of it"}
        cur = self.s.live_screen()
        want = str(screen).strip().lower()
        if want.isdigit() and 1 <= int(want) <= len(ds):
            d = ds[int(want) - 1]
        elif want == "main":
            d = ds[0]
        else:
            d = next((x for x in ds if cur is None or x.id != cur.id), ds[0])
        self.s.pin_live_screen(d.id)
        f = self.s.ring.latest()
        if f is not None:
            await self._send_frame(f)
        return {"ok": True, "now_showing": self.s.screen_name(d)}

    async def typed(self, text: str) -> None:
        """The user typed to Live instead of speaking: same conversation, same agent."""
        self.stop_voice()                     # like talking over it
        self.last_said = text
        self.s.emit("live.transcript", {"role": "user", "text": text[-600:], "final": True})
        await self.backend.send_note(text, respond=True)

    # -- sound shortcuts --------------------------------------------------------------------

    def _hear(self, pcm: bytes) -> None:
        """Watch the mic for snaps and claps (never Palantiri's own voice)."""
        try:
            if self.voice_id is not None or time.monotonic() < self.s.voice_until:
                self.sounds.mute(0.3)
            pattern = self.sounds.feed(pcm)
        except Exception:  # noqa: BLE001 - hearing must never stop Live
            return
        if pattern is not None:
            self._spawn(self._on_sound(pattern.kind, pattern.count))

    async def _on_sound(self, kind: str, count: int) -> None:
        from palantiri import sounds

        sc = sounds.find(kind, count)
        log.info("live: heard %d %ss%s", count, kind, " (a shortcut)" if sc else "")
        if sc is None or self.closed:
            return
        verb = "snapped their fingers" if sc["sound"] == "snap" else "clapped"
        self.history.append(f"sound shortcut: {sounds.describe(sc)} -> {sc['action']}")
        self.s.emit("live.transcript", {"role": "user", "text": f"({sounds.describe(sc)})", "final": True})
        await self.backend.send_note(
            f'[Palantiri] The user just {verb} {count} times: their shortcut for "{sc["action"]}". Do it now, '
            f"without asking, then say a few words.", respond=True)

    async def tool_sound_shortcut(self, sound: str = "", count: int = 0, action: str = "", **_: Any) -> dict:
        from palantiri import sounds

        row = sounds.add(sound, count, action)
        if isinstance(row, str):
            return {"ok": False, "error": row}
        await self._refresh_instructions()
        return {"ok": True, "saved": f"{sounds.describe(row)}: {row['action']}",
                "note": "Saved for every future session. Confirm in a few words."}

    async def tool_remove_sound(self, sound: str = "", count: int | None = None, **_: Any) -> dict:
        from palantiri import sounds

        gone = sounds.remove(sound, count)
        if gone:
            await self._refresh_instructions()
        return {"ok": bool(gone), "removed": [f"{sounds.describe(r)}: {r['action']}" for r in gone],
                **({} if gone else {"error": "no sound shortcut like that"})}

    async def tool_remember(self, note: str = "", **_: Any) -> dict:
        from palantiri import memory

        row = memory.add(note)
        if row is None:
            return {"ok": False, "error": "nothing to remember"}
        log.info("live: saved a memory note (%d chars)", len(row["text"]))
        await self._refresh_instructions()
        return {"ok": True, "saved": row["text"], "note": "Saved for every future session. Confirm in a few words."}

    async def tool_forget(self, what: str = "", **_: Any) -> dict:
        from palantiri import memory

        gone = memory.forget(what)
        if gone:
            await self._refresh_instructions()
        return {"ok": bool(gone), "forgot": [r["text"] for r in gone],
                **({} if gone else {"error": "no saved note matches that"})}

    async def _refresh_instructions(self) -> None:
        update = getattr(self.backend, "update_instructions", None)
        if update is None:
            return
        try:
            await update(self.instructions())
        except Exception as exc:  # noqa: BLE001 - the session still knows from the tool result
            log.info("live instructions update failed: %s", type(exc).__name__)

    def _stop_scrolling(self) -> bool:
        t, self.scroller = self.scroller, None
        if t is not None and not t.done():
            t.cancel()
            return True
        return False

    async def tool_keep_scrolling(self, direction: str = "down", speed: str = "normal", **_: Any) -> dict:
        self._stop_scrolling()
        step, gap = SCROLL_SPEEDS.get(str(speed).lower(), SCROLL_SPEEDS["normal"])
        dy = -step if str(direction).lower() == "up" else step
        self.scroller = asyncio.ensure_future(self._scroll_loop(dy, gap, str(direction).lower()))
        self.history.append(f"started scrolling {direction} ({speed})")
        return {"ok": True, "note": f"Scrolling {direction} now and it keeps going by itself until the page ends, "
                                    f"stop is called, or you act. Do not scroll with act meanwhile."}

    async def _scroll_loop(self, dy: int, gap: float, direction: str) -> None:
        from PIL import ImageChops

        still = 0
        failures = 0
        prev = None
        try:
            while not self.closed:
                f = self.s.ring.latest()
                if f is None:
                    await asyncio.sleep(gap)
                    continue
                view = self.sent_view if self.sent_size == (f.width, f.height) else None
                x0, y0, vw, vh = view or (0, 0, f.width, f.height)
                cx, cy = x0 + vw // 2, y0 + int(vh * 0.55)
                res = await self.s.live_run([f"scroll {cx} {cy} 0 {dy}"], draw_only=False, frame_pixels=True,
                                            quiet=True)
                if not res.get("ok"):
                    failures += 1
                    if failures < 3:                          # a blip: try the next step
                        await asyncio.sleep(gap)
                        continue
                    why = str(res.get("error") or "the scroll did not run")[:160]
                    log.info("live: keep_scrolling stopped: %s", why)
                    self.history.append(f"scrolling {direction} stopped: {why}")
                    await self.backend.send_note(
                        f"[Palantiri] Scrolling {direction} stopped: it could not scroll ({why}). Tell the user "
                        f"briefly, or scroll another way (press space or cmd+down on web pages).", respond=True)
                    break
                failures = 0
                await asyncio.sleep(gap)
                cur = self.s.ring.latest()
                if cur is not None and prev is not None:
                    try:
                        a, b = prev.image().convert("L"), cur.image().convert("L")
                        same = a.size == b.size and ImageChops.difference(a, b).getbbox() is None
                    except Exception:  # noqa: BLE001
                        same = False
                    still = still + 1 if same else 0
                prev = cur
                if still >= 2:                                  # the page stopped moving: its end
                    self.history.append(f"scrolling {direction} reached the end of the page")
                    await self.backend.send_note(
                        f"[Palantiri] Scrolling {direction} reached the end of the page and stopped.", respond=True)
                    break
        except asyncio.CancelledError:
            pass

    async def tool_stop(self, **_: Any) -> dict:
        self._stop_scrolling()
        me = asyncio.current_task()
        for t in list(self.tool_tasks.values()):
            if t is not me and not t.done():
                t.cancel()
        await self.s.full_stop()
        return {"ok": True}

