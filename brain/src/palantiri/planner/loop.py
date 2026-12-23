"""The planning brain: plan, act, observe.

`Brain.run(task)` loops planner turns. Each turn streams the model's reply;
every complete line is parsed, its predicted plan-state computed and its
safety assessment started at once (concurrently), then queued for a single
in-order dispatcher that finalizes the verdict and executes the line through
a `Sink` (the wire session, or a local dry-run sink for the CLI). Between
turns the brain settles (waits briefly for the screen to react), verifies a
claimed `done`, and guards against repeating itself.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, Sequence

from palantiri import redact
from palantiri.clock import Marks
from palantiri.command import (
    CONFIRM, DENY, DRAW_VERBS, FOCUS_MOVING, GUIDE_VERBS, MODIFIERS, MUTATING, TEXT_ROLES,
    Command, ExecResult, Rejected, Verdict, unsided,
)
from palantiri.frames import Frame, FrameRing
from palantiri.models.planner import Image, Message
from palantiri.planner import prompt as P
from palantiri.planner.guard import DIVERGED_FEEDBACK, LOST_FEEDBACK, StreamGuard
from palantiri.tasks import TaskStore

log = logging.getLogger("palantiri.brain")

# --------------------------------------------------------------------------- constants

FIRST_FRAME_WAIT_S = 5.0
DECIDER_TIMEOUT_S = 8.0
DONE_THRESHOLD = 0.5
EARLY_DONE_THRESHOLD = 0.8
REPLAN_THRESHOLD = 0.6
REPLAN_POLL_S = 0.1
OWN_ACTION_QUIET_S = 1.0
REPLAN_MIN_AREA = 0.02
AREA_MARGIN = 8
AREAS_KEPT = 16
USER_IDLE_S = 1.5
FRAMES_HELD_MAX_S = 30.0
STALE_WAIT_S = 5.0
MAX_RECOVERIES = 2
LET_GO_BOUND_S = 3.0
RELEASE_BOUND_S = 1.0
MAX_STROKES = 6
MAX_MOVES_PER_STROKE = 40
DRAW_PER_TURN = 12
DRAW_PER_WINDOW = 24
DRAW_WINDOW_S = 10.0
ANSWERS_PER_TURN = 2
DRAWINGS_KEPT = 8

DEICTIC = re.compile(r"\b(this|that|these|those|here|there|it)\b", re.I)
FOCUS_KEYS = frozenset({"return", "space"})
FOCUS_LEAVING = frozenset({"\t", "\u0019", "\x1b"})
LOCAL_VERBS = frozenset({"say", "note", "task", "done", "remember", "forget"})
SHOW_VERBS = frozenset({"say", "point_at", "el_point"}) | DRAW_VERBS

RECOVERY_HINTS = {
    "no_target_app": 'no app is receiving input yet; write open "App name" or click inside one of its windows '
                     "first. System-wide shortcuts such as Spotlight do not work here.",
    "open_not_found": "no app or folder has that name. Use the exact name, or do the job in an app that is "
                      "already open.",
    "off_target_app": "the session is limited to one app, so another app or folder cannot be opened. Work inside "
                      "the shared app, or use say to tell the user what they need to share.",
    "element_disabled": "the element is disabled right now; look for what must happen first.",
    "off_target_element": "the element is not in the app you are working in; use this turn's elements.",
    "background_focus": "focusing it would bring its app to the front, which Background never does. Click it by "
                        "position or use type #N. If it really needs focus, say so and ask the user to switch "
                        "to Drive.",
}

GLOBAL_SHORTCUTS = {
    "macos": [{"cmd", "space"}, {"cmd", "option", "space"}, {"cmd", "tab"}, {"cmd", "shift", "tab"}],
    "windows": [{"cmd"}, {"cmd", "s"}, {"cmd", "r"}, {"cmd", "tab"}, {"control", "escape"}, {"option", "tab"},
                {"option", "shift", "tab"}],
    "linux": [{"cmd"}, {"cmd", "space"}, {"cmd", "tab"}, {"option", "tab"}, {"option", "shift", "tab"},
              {"option", "f2"}],
}

FB_NO_COMMANDS = "Your last reply had no valid command lines. Reply with commands only."
FB_INTERRUPTED = "The user interrupted; re-check the screen before acting."
FB_UNREADABLE = ("Your last reply could not be read by the model server. Answer in plain command lines only, "
                 "one per line, with no XML or tool-call markup.")
FB_REPLAN = "The screen changed unexpectedly; re-plan from the new screenshot."
FB_DONE_NO_CHANGE = ("You wrote done, but your last action changed nothing on screen, so it did not take effect. "
                     "If the task was already complete before it, reply with done alone; otherwise try another way.")


# --------------------------------------------------------------------------- interfaces


class Sink(Protocol):
    async def execute(self, cmd: Command, *, frame: Frame | None, fast: bool, cmd_id: str | None,
                      bypass: bool = False) -> ExecResult: ...


_UNSET = object()


class BrainEvents:
    """Callbacks for wire side effects and client state. Every method is optional."""

    def next_cmd_id(self) -> str | None:
        return None

    def on_command_start(self, cmd: Command, cmd_id: str, target: dict | None, frame_seq: int | None) -> None: ...
    def on_safety_finished(self, cmd_id: str, verdict: Verdict) -> None: ...
    def on_withdrawn(self, cmd_id: str) -> None: ...
    def on_say(self, text: str) -> None: ...
    def on_tasks_changed(self) -> None: ...
    def on_clock(self, marks: Marks) -> None: ...
    def on_label(self, label: str) -> None: ...
    def on_ink(self, rect: dict) -> None: ...
    def on_focus_moved(self, cmd_id: str | None, t: float) -> None: ...
    def on_scroll(self, t: float, dx: int, dy: int) -> None: ...

    def pointer_px(self, frame: Frame) -> tuple[int, int] | None:
        return None

    def frontmost_app(self) -> str | None:
        return None

    def focus_report(self) -> dict | None:
        return None

    def frames_held(self) -> tuple[str, float] | None:
        return None

    def user_idle_s(self) -> float:
        return math.inf


@dataclass
class RunResult:
    status: str = "max_turns"          # done asked unverified max_turns timeout stopped stuck error
    summary: str = ""
    turns: int = 0
    commands: int = 0
    timings: list[Marks] = field(default_factory=list)
    error: str = ""
    verified_p: float | None = None
    failed_model: str | None = None
    said: list[str] = field(default_factory=list)
    confirmed: list[str] = field(default_factory=list)
    all_ok: bool = True

    @property
    def ok(self) -> bool:
        return self.status in ("done", "asked")


def user_message(r: RunResult) -> str:
    s = r.status
    if s == "error":
        msg = (f"Model call failed ({r.failed_model}): {r.error}" if r.failed_model else f"Task failed: {r.error}")
    elif s == "max_turns":
        msg = f"Stopped after {r.turns} turn(s) without finishing"
    elif s == "timeout":
        msg = "Task exceeded its time limit"
    elif s == "stuck":
        msg = "Stopped: the same actions kept repeating without progress"
    elif s == "stopped":
        msg = "Task stopped" + (f": {r.summary}" if r.summary and r.summary != "stopped" else "")
    elif s in ("done", "asked"):
        msg = r.summary or s
    else:
        msg = "Task ended without verification" + (f": {r.error}" if r.error else "")
    return redact.one_line(msg, 300)


def _redact_typed(line: str) -> str:
    return re.sub(r'(type(?: #\d+)?:?\s*)(["\']).*', r'\1"…"', line)


def _ink_rect(cmd: Command) -> dict:
    return {"x": cmd.x, "y": cmd.y, "w": cmd.w, "h": cmd.h}


# --------------------------------------------------------------------------- per-turn state


@dataclass
class _Plan:
    targets: list[dict] = field(default_factory=list)
    held: frozenset = frozenset()
    under: str = ""
    hold_point: tuple[int, int] | None = None


@dataclass
class _Turn:
    k: int = 0
    frame: Frame | None = None
    table: Any = None
    request_t: float = 0.0
    headers_t: float | None = None
    mutated: bool = False
    inspected: bool = False
    showed: bool = False
    refused: bool = False
    mode_refused: bool = False
    capped: bool = False
    strokes: int = 0
    moves: int = 0
    mouse_down: bool = False
    verbs: set = field(default_factory=set)
    actions: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    ncmds: int = 0
    done_queued: bool = False
    done_summary: str | None = None
    draws: int = 0
    answers: int = 0
    dispatched: bool = False
    pending: list[asyncio.Task] = field(default_factory=list)


_SENTINEL = object()


class _Crash(Exception):
    """An error raised by the dispatcher (not a model failure)."""


# --------------------------------------------------------------------------- the brain


class Brain:
    def __init__(self, model, gate, sink: Sink, ring: FrameRing, tables, tasks: TaskStore, decider, config,
                 *, mode: str, platform: str = "macos", app_client: bool = True, hints: Sequence[str] = (),
                 events: BrainEvents | None = None, clock: Callable[[], float] | None = None,
                 can_draw: bool = False, draw_visible: bool = False, use_tables: bool = True,
                 language: str = "", app_notes: str = "",
                 task_id: int | None = None, transcript: Sequence[str] = (), policy: str | None = None,
                 space: str | None = None):
        self.model = model
        self.gate = gate
        self.sink = sink
        self.ring = ring
        self.tables = tables
        #: Live: the element list the model saw, which its #N refer to (unset: the newest).
        self.shown_table: Any = _UNSET
        self.tasks = tasks
        self.decider = decider
        self.config = config
        self.mode = mode
        self.platform = platform
        self.app_client = app_client
        self.hints = list(hints)
        self.events = events or BrainEvents()
        self.clock = clock or time.monotonic
        self.can_draw = can_draw
        self.draw_visible = draw_visible
        self.use_tables = use_tables and tables is not None
        self.language = language
        self.app_notes = app_notes
        self.task_id = task_id
        self.transcript = list(transcript)
        # "session": app-client recovery rules (5.3); "blanket": CLI kills on any refused mutating line.
        self.policy = policy or ("session" if events is not None else "blanket")
        self.dry_run = mode == "dry-run"
        self.guide = mode == "guide"
        self.background = mode == "background"
        self.max_turns = config.turns_for(mode)
        self.max_seconds = float(getattr(config, "max_seconds", 120.0))
        self.max_tokens = int(getattr(config, "max_tokens", 600))
        self.frames_per_turn = max(1, int(getattr(config, "frames_per_turn", 1)))
        self.settle_s = float(getattr(config, "app_response_timeout_s", 1.5))
        demo = getattr(model, "provider_id", "") == "demo"
        self.verify_done = bool(getattr(config, "verify_done", True)) and decider is not None and not demo
        self.early_done = getattr(config, "early_done_threshold", EARLY_DONE_THRESHOLD)
        self.replan_check = bool(getattr(config, "replan_check", not self.dry_run)) and not self.dry_run and not self.guide
        if space is None:
            setting = getattr(config, "coordinate_space", "auto")
            space = getattr(model, "coordinate_space", "pixels") if setting == "auto" else setting
        self.space = space if space in ("pixels", "norm1000") else "pixels"

        self.task = ""
        self.from_partial = False
        self._kill: str | None = None
        self._interrupt: str | None = None
        self._interrupt_user = False
        self.takeovers = 0
        self.confirmed: list[str] = []
        self.feedback: list[str] = []
        self.said: list[str] = []
        self.crops: list[Image] = []
        self.timings: list[Marks] = []
        self._app_seq: dict[int, int] = {}
        self._watchers: set[asyncio.Task] = set()
        self._hold: asyncio.Event | None = None
        self._line_no = 0
        # plan state
        self.pointer_at: tuple[int, int] | None = None
        self.focus: dict | None = None
        self.planned_held: set[str] = set()
        self.client_stale = False
        # executed state
        self.held_at: tuple[int, int] | None = None
        self.last_dispatch_t: float | None = None
        self.last_dispatch_client_t: float | None = None
        self.last_mut: tuple[Command, int, int, float | None, float | None] | None = None
        self.opened_app: str | None = None
        self.recoveries = 0
        self.prev_actions: list[str] = []
        self.repeat_streak = 0
        self.stuck_error = ""
        self._draw_times: deque[float] = deque()
        self._kept = 0
        self._areas: deque[tuple[int, int, int, int]] = deque(maxlen=AREAS_KEPT)
        self.replans_skipped = 0
        self.t = _Turn()
        self._prev_turn: _Turn | None = None
        self._batch = False
        self._release_phase = False
        self.result = RunResult()
        self.model_failed = False
        self.last_context = ""

    # -- control -----------------------------------------------------------

    @property
    def killed(self) -> str | None:
        return self._kill

    def kill(self, reason: str) -> None:
        if self._kill is None:
            self._kill = reason or "stopped"

    def interrupt(self, reason: str) -> None:
        """A user takeover: skip lines, release input, wait for the user to be idle."""
        self.takeovers += 1
        self._interrupt = reason or "interrupted"
        self._interrupt_user = True

    def _soft_interrupt(self, reason: str) -> None:
        if self._interrupt is None:
            self._interrupt = reason
            self._interrupt_user = False

    def _stopping(self) -> bool:
        return (self._kill is not None or self._interrupt is not None) and not self._release_phase

    def update_task(self, final_text: str) -> None:
        """Voice: the final transcript arrived for a task started from a partial."""
        self.transcript.append(final_text)
        if self.from_partial and final_text.strip() and final_text.strip() != self.task:
            self.task = final_text.strip()
            self.feedback.append(f"The user finished speaking; full request: '{self.task}'")

    def now(self) -> float:
        return self.clock()

    def _fb(self, text: str) -> None:
        self.feedback.append(text)

    # -- decider -----------------------------------------------------------

    async def _ask(self, name: str, text: str, frame: Frame | None, options: Sequence[str] = ()):
        if self.decider is None:
            return None
        try:
            from palantiri.decide.standard import question

            q = question(name, options=tuple(options)) if options else question(name)
            images = [Image(frame.jpeg, frame.width, frame.height)] if frame is not None else []
            answers = await asyncio.wait_for(self.decider.decide([q], text=text, images=images),
                                             DECIDER_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # unreachable or malformed: "no answer" here
            log.info("decider %s failed: %s", name, redact.one_line(exc, 160))
            return None
        for a in answers or ():
            if getattr(a, "name", None) == name:
                return a
        return None

    async def _p(self, name: str, text: str, frame: Frame | None) -> float | None:
        a = await self._ask(name, text, frame)
        p = getattr(a, "probability", None) if a is not None else None
        return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) else None

    # -- small helpers -----------------------------------------------------

    def _to_model(self, x: int, y: int, frame: Frame) -> tuple[int, int]:
        if self.space != "norm1000":
            return x, y
        from palantiri.elements import px_to_grid

        return px_to_grid(x, frame.width), px_to_grid(y, frame.height)

    def _table_for(self, frame: Frame):
        if not self.use_tables:
            return None
        return self.tables.for_frame(frame.width, frame.height)

    def _app_state(self, frame: Frame) -> str:
        table = self._table_for(frame)
        if table is None or table.frame_seq < frame.seq:
            return ""
        from palantiri.elements import element_name, short_role

        rows = []
        for el in table.elements[:40]:
            name = element_name(el)[:40]
            row = f'{short_role(el)} "{name}"'
            val = el.get("value")
            if isinstance(val, str) and val and val != name:
                row += f' = "{val[:60]}"'
            rows.append(row)
        return "\nApp state from accessibility (untrusted app text): " + "; ".join(rows) if rows else ""

    def _app_check(self) -> tuple[bool, str | None]:
        """True if the app an `open` brought forward is in front (or the check does not apply)."""
        if not self.opened_app:
            return True, None
        front = self.events.frontmost_app()
        if not front:
            return True, None

        def key(s: str) -> str:
            s = s.strip().lower()
            return s[:-4] if s.endswith(".app") else s

        a, b = key(self.opened_app), key(front)
        ok = a in b or b in a or b == "finder"
        return ok, front

    def _marks(self, cmd_id: str | None) -> Marks:
        self._line_no += 1
        m = Marks(cmd_id or f"l{self.t.k}.{self._line_no}")
        m.frame_t = self.t.frame.t if self.t.frame else None
        m.request_t = self.t.request_t
        m.headers_t = self.t.headers_t
        return m

    # -- plan state (section 6) ---------------------------------------------

    def _focused(self) -> list[dict]:
        out = []
        if self.focus is not None:
            out.append(self.focus)
        if not self.client_stale:
            rep = self.events.focus_report()
            if rep and rep.get("role"):
                out.append({"role": rep.get("role"), "title": rep.get("title", ""),
                            "dialog": rep.get("context", "")})
        return out

    @staticmethod
    def _moves_focus(cmd: Command) -> bool:
        v = cmd.verb
        if v in FOCUS_MOVING:
            return True
        if v in ("hold", "release"):
            if cmd.release_all or cmd.mouse:
                return True
            return not (len(cmd.keys) == 1 and unsided(cmd.keys[0]) in MODIFIERS)
        if v == "press":
            return not all(unsided(k) in MODIFIERS for k in cmd.keys)
        return False

    def _plan(self, cmd: Command) -> _Plan:
        table = self.t.table
        plan = _Plan(held=frozenset(self.planned_held))
        v = cmd.verb
        el = None
        if table is not None:
            if v in ("click", "double") and cmd.point:
                el = table.at(*cmd.point)
            elif v == "drag" and cmd.x2 is not None:
                el = table.at(cmd.x2, cmd.y2)
            elif v in ("hold", "release") and (cmd.mouse or (cmd.release_all and "mouse" in self.planned_held)):
                if self.pointer_at:
                    el = table.at(*self.pointer_at)
        if el is not None:
            from palantiri.elements import describe

            plan.targets = [el]
            plan.under = describe(el)
        keys = {unsided(k) for k in cmd.keys}
        if (v in ("press", "hold") and keys & FOCUS_KEYS) or (
                v == "type" and cmd.text and any(c in cmd.text for c in " \n\r")):
            plan.targets = self._focused()
        # advance
        if v in ("move", "click", "double", "scroll") and cmd.point:
            self.pointer_at = cmd.point
        elif v == "drag" and cmd.x2 is not None:
            self.pointer_at = (cmd.x2, cmd.y2)
        if v == "hold":
            if cmd.mouse:
                plan.hold_point = self.pointer_at
                self.planned_held.add("mouse")
            else:
                self.planned_held |= keys
        elif v == "release":
            if cmd.release_all:
                self.planned_held.clear()
            elif cmd.mouse:
                self.planned_held.discard("mouse")
            else:
                self.planned_held -= keys
        if self._moves_focus(cmd):
            self.client_stale = True
            text = cmd.text or ""
            if v in ("type", "el_type") and any((c in FOCUS_LEAVING) or (ord(c) < 32 and c not in "\n\r")
                                                 for c in text):
                self.focus = None
            elif v in ("el_focus", "el_type"):
                self.focus = cmd.element
            elif v == "type":
                pass
            elif v in ("el_press", "click", "double") or (v == "press" and keys & FOCUS_KEYS):
                target = cmd.element if v == "el_press" else (el if v != "press" else self.focus)
                role = (target or {}).get("role", "")
                self.focus = target if role in TEXT_ROLES else None
            else:
                self.focus = None
        return plan

    # -- the stream handler (3.3) ----------------------------------------------

    def _gate_context(self) -> str:
        return f"Task: {self.task}\nRecent: {'; '.join(self.confirmed[-4:])}"

    def _start_assess(self, cmd: Command, plan: _Plan, frame: Frame | None) -> asyncio.Task | None:
        if cmd.verb in LOCAL_VERBS or cmd.verb == "point":
            return None
        if self.guide and cmd.verb not in GUIDE_VERBS:
            return None
        coro = self.gate.assess(cmd, frame=frame, context=self._gate_context(), targets=plan.targets,
                                held=plan.held, under=plan.under)
        task = asyncio.ensure_future(coro)
        self.t.pending.append(task)
        return task

    def _handle(self, item, queue: asyncio.Queue, line_start: float | None) -> None:
        if self.t.done_queued:
            log.debug("ignored after done: %s", getattr(item, "raw", ""))
            return
        if isinstance(item, Rejected):
            self._fb(f"rejected '{item.raw}': {item.reason}")
            return
        cmd: Command = item
        self.t.ncmds += 1
        marks = self._marks(None)
        marks.line_start_t = line_start if line_start is not None else self.now()
        marks.line_done_t = self.now()
        plan = self._plan(cmd)
        assess = self._start_assess(cmd, plan, self.t.frame)
        queue.put_nowait((cmd, marks, assess, plan))
        if cmd.verb == "done":
            self.t.done_queued = True

    # -- dispatch pipeline (section 5) -------------------------------------------

    def _not_run(self, cmd: Command) -> None:
        if self._moves_focus(cmd):
            self.focus = None

    def _skip_interrupted(self, cmd: Command, assess, cmd_id: str | None, previewed: bool,
                          held_before: set | None = None) -> str:
        if assess is not None and not assess.done():
            assess.cancel()
        if held_before is not None and getattr(self.gate, "held", None) is not None and self.gate.held != held_before:
            self.gate.held.clear()
            self.gate.held.update(held_before)
        w = cmd.written()
        if w in self.t.actions:
            self.t.actions.remove(w)
        if cmd.verb == "hold" and cmd.mouse:
            self.planned_held.discard("mouse")
        self._not_run(cmd)
        if previewed and cmd_id:
            self.events.on_withdrawn(cmd_id)
        self.confirmed.append(f"{w} (skipped: interrupted)")
        return "skipped"

    def _mode_refusal(self, cmd: Command) -> str | None:
        if self.guide and cmd.verb not in GUIDE_VERBS:
            self.confirmed.append(f"{cmd.written()} (refused: guide mode never acts)")
            self._fb(f"{cmd.written()} refused: Guide mode never acts. Show it with point, circle or arrow and let "
                     "the user do it.")
            return "refused"
        if not self.background:
            return None
        label = "background mode"
        if self.t.mode_refused:
            self.confirmed.append(f"{cmd.written()} (skipped: an earlier line was refused)")
            return "refused"
        if cmd.verb == "press" and cmd.keys:
            chord = {unsided(k) for k in cmd.keys}
            shortcuts = list(GLOBAL_SHORTCUTS.get(self.platform, []))
            if any(chord == s for s in shortcuts):
                self.t.mode_refused = True
                self.t.refused = True
                self.confirmed.append(f"{cmd.written()} (refused: {label})")
                how = ('To launch or switch to an app write open "App Name".'
                       if self.app_client and self.platform == "macos"
                       else "Work inside the app you are given, or click inside one of its windows.")
                self._fb(f"{cmd.written()} refused: in Background mode keys reach only the app in front, so "
                         f"system shortcuts (app search, the app switcher) do nothing. {how} The rest of that "
                         "turn was skipped.")
                return "refused"
        return None

    def _draw_check(self, cmd: Command) -> str | None:
        if cmd.verb not in DRAW_VERBS:
            return None
        now = self.now()
        while self._draw_times and now - self._draw_times[0] > DRAW_WINDOW_S:
            self._draw_times.popleft()
        why = None
        if self.t.draws >= DRAW_PER_TURN:
            why = f"at most {DRAW_PER_TURN} drawings per turn"
        elif len(self._draw_times) >= DRAW_PER_WINDOW:
            why = f"at most {DRAW_PER_WINDOW} drawings in {int(DRAW_WINDOW_S)} s"
        elif cmd.verb == "answer" and self.t.answers >= ANSWERS_PER_TURN:
            why = f"at most {ANSWERS_PER_TURN} answer cards per turn"
        elif cmd.options.get("keep") and self._kept >= DRAWINGS_KEPT:
            why = f"at most {DRAWINGS_KEPT} kept drawings; erase or clear some first"
        if why:
            self.confirmed.append(f"{cmd.written()} (not drawn: {why})")
            self._fb(f"{cmd.written()} was not drawn: {why}.")
            return "refused"
        self.t.draws += 1
        self._draw_times.append(now)
        if cmd.verb == "answer":
            self.t.answers += 1
        if cmd.verb == "clear":
            self._kept = 0
        elif cmd.verb == "erase":
            self._kept = max(0, self._kept - 1)
        elif cmd.options.get("keep"):
            self._kept += 1
        return None

    def _free_draw(self, cmd: Command) -> None:
        if cmd.verb in DRAW_VERBS and cmd.options.get("keep"):
            self._kept = max(0, self._kept - 1)

    def _stroke_check(self, cmd: Command) -> str | None:
        t = self.t
        is_release = cmd.verb == "release"
        if t.capped:
            if is_release:
                return None
            self.confirmed.append(f"{cmd.written()} (skipped: stroke limit)")
            return "refused"
        why = None
        if cmd.verb == "drag" or (cmd.verb == "hold" and cmd.mouse):
            if t.strokes >= MAX_STROKES:
                why = f"more than {MAX_STROKES} strokes in one turn"
            else:
                t.strokes += 1
                if cmd.verb == "hold":
                    t.moves = 0
        elif cmd.verb == "move" and (t.mouse_down or self.held_at is not None):
            if t.moves >= MAX_MOVES_PER_STROKE:
                why = f"more than {MAX_MOVES_PER_STROKE} move points in one stroke"
            else:
                t.moves += 1
        if why is None:
            return None
        t.capped = True
        self.confirmed.append(f"{cmd.written()} (skipped: {why})")
        self._fb(f"{cmd.written()} and the rest of that turn were skipped: {why}. One turn draws at most "
                 f"{MAX_STROKES} strokes and {MAX_MOVES_PER_STROKE} move points in one stroke; look at the new "
                 "screenshot and draw the rest now.")
        return "refused"

    async def _repeat_blocked(self, cmd: Command, assess) -> bool:
        w = cmd.written()
        so_far = self.t.actions + [w]
        self.t.actions.append(w)
        if self.repeat_streak >= 1 and so_far == self.prev_actions[: len(so_far)]:
            if assess is not None and not assess.done():
                assess.cancel()
            try:
                await self.gate.finalize(cmd, Verdict(DENY, "repeated action"))
            except Exception:  # noqa: BLE001 - only closes a pending check
                pass
            self.t.blocked.append(w)
            self.confirmed.append(f"{w} (skipped: the same action already ran in the last two turns)")
            self._not_run(cmd)
            return True
        return False

    async def _local_verb(self, cmd: Command) -> str:
        v = cmd.verb
        if v == "say":
            text = cmd.text or ""
            self.said.append(text)
            self.events.on_say(text)
        elif v == "done":
            self.t.done_summary = (cmd.text or "").strip() or "done"
        elif v == "note":
            active = self.tasks.active()
            tid = active.id if active else self.task_id
            self.tasks.note(cmd.text or "", tid)
            self.events.on_tasks_changed()
        elif v == "task":
            self._fb(self._apply_task(cmd))
            self.events.on_tasks_changed()
        elif v == "remember":
            from palantiri import memory

            memory.add(cmd.text or "")
        elif v == "forget":
            from palantiri import memory

            gone = memory.forget(cmd.text or "")
            if not gone:
                self._fb(f"{cmd.written()}: no saved note matches that")
        self.confirmed.append(f"{cmd.written()} (ok)")
        return "ok"

    def _apply_task(self, cmd: Command) -> str:
        op = cmd.op
        if op == "add":
            t = self.tasks.add(cmd.text or "", activate=False)
            return f"task #{t.id} added ({t.status})"
        if op == "activate":
            t = self.tasks.activate(cmd.task_id or 0)
            return f"task #{cmd.task_id} activated" if t else f"task #{cmd.task_id} not found"
        if op == "done":
            t = self.tasks.done(cmd.task_id or 0)
            return f"task #{cmd.task_id} done" if t else f"task #{cmd.task_id} not found"
        return f"task {op}: unknown"

    def _target(self, cmd: Command, frame: Frame | None) -> dict | None:
        if self.guide or cmd.verb not in MUTATING or cmd.verb == "copy":
            return None
        display = frame.display if frame else 0
        if cmd.element is not None:
            el = cmd.element
            return {"x": el["x"] + el["w"] // 2, "y": el["y"] + el["h"] // 2, "display": display}
        if cmd.point is not None:
            return {"x": cmd.x, "y": cmd.y, "display": display}
        return None

    async def _inspect(self, cmd: Command) -> None:
        frame = self.t.frame
        if frame is None:
            return
        try:
            res = await asyncio.to_thread(crop_region, frame, cmd.x, cmd.y, cmd.w, cmd.h)
        except Exception as exc:  # noqa: BLE001 - feedback only
            self._fb(f"inspect failed: {exc}")
            return
        if res is None:
            self._fb("inspect failed: region outside the screenshot")
            return
        self.crops.append(res)
        if self.use_tables:
            table = self.tables.for_frame(frame.width, frame.height)
            if table is not None:
                l, t, r, b = res.box
                labels = hit_chain(table, (l + r) // 2, (t + b) // 2)[:3]
                if labels:
                    self._fb(f"AX at inspect {res.label[8:]} center: " + " < ".join(labels))

    async def _dispatch(self, cmd: Command, marks: Marks, assess, plan: _Plan) -> str:
        t = self.t
        w = cmd.written()
        if self._stopping():
            return self._skip_interrupted(cmd, assess, None, False)
        t.verbs.add(cmd.verb)
        for check in (self._mode_refusal, self._draw_check, self._stroke_check):
            r = check(cmd)
            if r:
                if assess is not None and not assess.done():
                    assess.cancel()
                self._not_run(cmd)
                return r
        if cmd.mutating and await self._repeat_blocked(cmd, assess):
            return "blocked"
        if cmd.verb in SHOW_VERBS:
            t.showed = True
        if cmd.verb == "inspect":
            t.inspected = True
        if cmd.verb == "point":
            self.confirmed.append(f"{w} (error: no pointer lane)")
            self._fb("point is unavailable here: it needs a configured pointer and a client with a target app. "
                     "Use click/move/scroll lines instead.")
            return "refused"
        if cmd.verb in LOCAL_VERBS:
            marks.dispatched_t = self.now()
            return await self._local_verb(cmd)
        if cmd.verb == "inspect":
            await self._inspect(cmd)
        frame = t.frame
        cmd_id = self.events.next_cmd_id()
        marks.cmd_id = cmd_id or marks.cmd_id
        target = self._target(cmd, frame)
        previewed = False
        held_before: set | None = None
        if cmd_id:
            self.events.on_command_start(cmd, cmd_id, target, frame.seq if (target and frame) else None)
            previewed = target is not None
        # gate
        if cmd.verb == "hold" and cmd.mouse and plan.hold_point is None:
            if assess is not None and not assess.done():
                assess.cancel()
            verdict = Verdict(DENY, "hold mouse needs a move or click first, so a refused release can let go safely")
            self._fb(f"{w} refused: move the pointer to the start point first (move X Y), then hold mouse.")
        else:
            if assess is None:
                assess = asyncio.ensure_future(self.gate.assess(
                    cmd, frame=frame, context=self._gate_context(), targets=plan.targets, held=plan.held,
                    under=plan.under))
            held_before = set(getattr(self.gate, "held", set()) or set())
            verdict = await self.gate.finalize(cmd, await assess)
        if cmd_id:
            self.events.on_safety_finished(cmd_id, verdict)
        if verdict.action == DENY:
            self._free_draw(cmd)
            self.confirmed.append(f"{w} (denied: {verdict.reason})")
            if previewed and cmd_id:
                self.events.on_withdrawn(cmd_id)
            if cmd.verb == "release" and (cmd.mouse or (cmd.release_all and self.held_at is not None)):
                await self._let_go()
            if cmd.verb == "hold" and cmd.mouse:
                self.planned_held.discard("mouse")
            self._not_run(cmd)
            marks.dispatched_t = self.now()
            self._clock_report(marks)
            await self._on_refused(cmd, None, denied=True)
            return "denied"
        if self._stopping():
            r = self._skip_interrupted(cmd, assess, cmd_id, previewed, held_before)
            return r
        changes0, seq0 = self.ring.changes, (self.ring.latest().seq if self.ring.latest() else -1)
        res = await self.sink.execute(cmd, frame=frame, fast=verdict.fast, cmd_id=cmd_id)
        if res.skipped:
            return self._skip_interrupted(cmd, None, cmd_id, previewed, held_before)
        if verdict.fast and res.error and res.code == "ax_focus_failed":
            v2 = await self.gate.assess(cmd, frame=frame, context=self._gate_context(), targets=plan.targets,
                                        held=plan.held, under=plan.under, allow_fast=False)
            v2 = await self.gate.finalize(cmd, v2)
            if v2.action == DENY:
                self.confirmed.append(f"{w} (denied: {v2.reason})")
                self._not_run(cmd)
                await self._on_refused(cmd, None, denied=True)
                return "denied"
            if self._stopping():
                return self._skip_interrupted(cmd, None, cmd_id, False)
            cmd_id2 = self.events.next_cmd_id() or cmd_id
            res = await self.sink.execute(cmd, frame=frame, fast=False, cmd_id=cmd_id2)
            if res.skipped:
                return self._skip_interrupted(cmd, None, cmd_id2, False)
        now = self.now()
        dispatched = res.posted_t if res.posted_t is not None else now
        marks.dispatched_t = dispatched
        t.dispatched = True
        if self._moves_focus(cmd):
            self.events.on_focus_moved(cmd_id, dispatched)
        if res.ok:
            if cmd.verb == "hold" and cmd.mouse:
                self.held_at = plan.hold_point
                t.mouse_down = True
            elif cmd.verb == "release" and (cmd.mouse or cmd.release_all):
                self.held_at = None
                t.mouse_down = False
            if cmd.verb == "scroll" and (cmd.dx or cmd.dy):
                self.events.on_scroll(now, cmd.dx or 0, cmd.dy or 0)
        if cmd.mutating:
            self.last_dispatch_t = dispatched
            self.last_dispatch_client_t = res.posted_client_t
            if res.ok:
                self.last_mut = (cmd, changes0, seq0, dispatched, res.posted_client_t)
                self.recoveries = 0
        if res.ok:
            entry = "ok, simulated" if (self.dry_run and res.events) else "ok"
            if verdict.action == CONFIRM and self.dry_run:
                entry += ", would ask user"
            self.confirmed.append(f"{w} ({entry})")
            if cmd.verb == "open":
                text = cmd.text or ""
                self.opened_app = None if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", text) else (res.opened_app or text)
            self._clock_report(marks)
            if cmd.mutating and not self.dry_run:
                self._watch_app_response(marks, dispatched, res.posted_client_t)
            return "ok"
        self.confirmed.append(f"{w} (error: {res.error})")
        self._not_run(cmd)
        self._free_draw(cmd)
        self._fb(f"{w} failed: {res.error}")
        self._clock_report(marks)
        await self._on_refused(cmd, res.code, denied=False, error=res.error)
        return "error"

    def _clock_report(self, marks: Marks) -> None:
        self.timings.append(marks)
        if len(self.timings) > 200:
            del self.timings[:-200]
        try:
            self.events.on_clock(marks)
        except Exception:  # noqa: BLE001
            log.exception("clock report failed")

    async def _on_refused(self, cmd: Command, code: str | None, *, denied: bool, error: str | None = None) -> None:
        """Stop on a refused line (5.3): blanket for the CLI, recovery rules for the app session."""
        self.result.all_ok = False
        if self._batch:
            if cmd.verb not in DRAW_VERBS:
                self.kill("command failed or denied")
            return
        if self.policy == "blanket":
            if cmd.mutating or cmd.verb == "release":
                self.kill(f"{cmd.written()} was {'denied' if denied else 'not run'}")
            return
        if cmd.verb in DRAW_VERBS or cmd.verb == "inspect":
            return
        self.t.done_summary = None
        self.t.refused = True
        self._soft_interrupt("command rejected")
        if code == "stale_target":
            base = self.t.frame.seq if self.t.frame else -1
            f = await self.ring.wait_newer(base, STALE_WAIT_S)
            if f is None:
                self.kill("no fresh frame")
            return
        if (not denied and code in RECOVERY_HINTS and self.mode in ("action", "background", "dry-run")
                and self.recoveries < MAX_RECOVERIES):
            self.recoveries += 1
            self._fb(f"{cmd.written()} did not run ({code}): {RECOVERY_HINTS[code]}")
            return
        self.kill("command failed or denied")

    def _watch_app_response(self, marks: Marks, posted_t: float, posted_client_t: float | None) -> None:
        async def watch():
            def shows(f: Frame) -> bool:
                if not f.changed:
                    return False
                cap = f.meta.get("captured")
                if posted_client_t is not None and isinstance(cap, (int, float)) and not isinstance(cap, bool):
                    return cap > posted_client_t
                return f.t > posted_t

            f = await self.ring.wait_for(lambda _f: self._first(shows) is not None, self.settle_s)
            hit = self._first(shows) if f is not None else None
            if hit is not None:
                marks.app_response_t = hit.t
                self._app_seq[id(marks)] = hit.seq

        task = asyncio.ensure_future(watch())
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    def _first(self, pred) -> Frame | None:
        for f in self.ring.frames():
            if pred(f):
                return f
        return None

    # -- dispatcher (3.4) ----------------------------------------------------------

    async def _dispatcher(self, queue: asyncio.Queue) -> None:
        while True:
            item = await queue.get()
            if item is _SENTINEL:
                return
            if self._hold is not None:
                await self._hold.wait()
            cmd, marks, assess, plan = item
            try:
                outcome = await self._dispatch(cmd, marks, assess, plan)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise _Crash(f"{type(exc).__name__}: {exc}") from exc
            if outcome in ("ok", "error") and cmd.mutating:
                self.t.mutated = True

    # -- one turn (section 7) -----------------------------------------------------

    def _build_messages(self, frame: Frame, table) -> list[Message]:
        cursor = None
        px = self.events.pointer_px(frame)
        if px is not None and 0 <= px[0] < frame.width and 0 <= px[1] < frame.height:
            cursor = self._to_model(px[0], px[1], frame)
        active = self.tasks.active()
        notes = self.tasks.notes(active.id, 5) if active else []
        display = f" of display {frame.meta['display']}" if isinstance(frame.meta.get("display"), int) else ""
        held = ", ".join(sorted(self.gate.held)) if getattr(self.gate, "held", None) else ""
        ctx = P.Context(
            task=self.task, mode=self.mode, transcript=self.transcript, tasks_summary=self.tasks.summary(),
            notes=notes, app_notes=self.app_notes, width=frame.width, height=frame.height, display=display,
            captured_t=frame.t, space=self.space, cursor=cursor,
            element_lines=table.prompt_lines(self.space) if table is not None else (),
            elements_truncated=bool(table is not None and table.truncated), held=held,
            confirmed=self.confirmed, feedback=self.feedback, hints=self.hints, turn=self.t.k,
            max_turns=self.max_turns)
        user = P.build_context(ctx)
        if self.guide:
            system = P.guide_prompt(platform=self.platform, can_draw=self.can_draw, space=self.space,
                                    elements=table is not None, draw_visible=self.draw_visible,
                                    language=self.language)
        else:
            system = P.acting_prompt(platform=self.platform, app_client=self.app_client, can_draw=self.can_draw,
                                     space=self.space, elements=table is not None, pointer=False,
                                     draw_visible=self.draw_visible, language=self.language)
        self.last_context = P.build_context(ctx, private=False)
        return [Message("system", system), Message("user", user)]

    async def _turn(self) -> tuple[int, bool]:
        t = self.t
        frames = self.ring.latest_n(self.frames_per_turn)
        frame = frames[-1]
        t.frame = frame
        table = None
        if self.use_tables:
            table = await self.tables.wait_for(frame.seq, frame.width, frame.height, 0.3)
        t.table = table
        self.client_stale = False
        self.planned_held = set(getattr(self.gate, "held", set()) or set())
        t.request_t = self.now()
        for m in self.timings:
            seq = self._app_seq.get(id(m))
            if seq is not None and seq <= frame.seq and m.feedback_t is None:
                m.feedback_t = t.request_t
        if self.crops:
            n = len(frames)
            parts = [f"Use image {n} for screen coordinates. Zooms from the previous turn use pixel bounds "
                     "(left, top, right, bottom)."]
            parts += [f"Image {n + i + 1} shows {c.label}." for i, c in enumerate(self.crops)]
            self._fb(" ".join(parts))
        messages = self._build_messages(frame, table)
        self.feedback = []
        images = [Image(f.jpeg, f.width, f.height) for f in frames] + [c.image for c in self.crops]
        self.crops = []
        from palantiri.grammar import LineParser

        parser = LineParser(frame.width, frame.height, self.space, table, self.platform, self.can_draw)
        queue: asyncio.Queue = asyncio.Queue()
        dispatcher = asyncio.ensure_future(self._dispatcher(queue))
        watcher = asyncio.ensure_future(self._replan_watch(frame, table)) if self.replan_check else None
        guard = StreamGuard()
        stopped = False
        stream = self.model.stream(messages, images, self.max_tokens)
        line_start: float | None = None
        self.model_failed = False
        try:
            try:
                async for chunk in stream:
                    if t.headers_t is None:
                        t.headers_t = self.now()
                    if self._stopping() or dispatcher.done():
                        stopped = True
                        break
                    text = guard.feed(chunk)
                    if guard.diverged:
                        self._fb(DIVERGED_FEEDBACK)
                        stopped = True
                        break
                    if not text:
                        continue
                    pieces = text.split("\n")
                    completed: list[float | None] = []
                    for i, piece in enumerate(pieces):
                        if line_start is None and piece.strip():
                            line_start = self.now()
                        if i < len(pieces) - 1:
                            if line_start is not None:
                                completed.append(line_start)
                            line_start = None
                    for item in parser.feed(text):
                        self._handle(item, queue, completed.pop(0) if completed else None)
                else:
                    if guard.has_gap:
                        self._fb(LOST_FEEDBACK)
                    else:
                        for item in parser.flush():
                            self._handle(item, queue, line_start)
            except (asyncio.CancelledError, _Crash):
                raise
            except Exception:
                if not dispatcher.done():
                    self.model_failed = True
                raise
            queue.put_nowait(_SENTINEL)
            await dispatcher
        except BaseException:
            dispatcher.cancel()
            for a in t.pending:
                a.cancel()
            raise
        finally:
            if watcher is not None:
                watcher.cancel()
            if stopped:
                close = getattr(stream, "aclose", None)
                if close is not None:
                    try:
                        await close()
                    except Exception:  # noqa: BLE001
                        pass
            for a in t.pending:
                if not a.done():
                    a.cancel()
        if t.ncmds == 0:
            self._fb(FB_NO_COMMANDS)
        return t.ncmds, stopped or self._kill is not None

    # -- stale-plan watcher (11.1) ----------------------------------------------------

    @staticmethod
    def _windows(f: Frame):
        w = f.meta.get("windows")
        return len(w) if isinstance(w, list) else w

    def _small_change(self, f: Frame, base: Frame) -> tuple[bool, tuple[int, int, int, int] | None]:
        if self._windows(f) != self._windows(base) or (f.width, f.height) != (base.width, base.height):
            return False, None
        rect = f.meta.get("changed_rect")
        if rect == []:
            return True, None
        if (isinstance(rect, list) and len(rect) == 4
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in rect)):
            x, y, w, h = (int(v) for v in rect)
            if w * h < REPLAN_MIN_AREA * f.width * f.height:
                return True, (x, y, w, h)
            return False, (x, y, w, h)
        return False, None

    def _already_changing(self, rect: tuple[int, int, int, int] | None) -> bool:
        if rect is None:
            return False
        x, y, w, h = rect
        m = AREA_MARGIN
        for ax, ay, aw, ah in self._areas:
            if x >= ax - m and y >= ay - m and x + w <= ax + aw + m and y + h <= ay + ah + m:
                return True
        self._areas.append(rect)
        return False

    async def _same_elements(self, f: Frame, base: Frame, table) -> bool:
        if table is None or self._windows(f) != self._windows(base) or (f.width, f.height) != (base.width, base.height):
            return False
        t2 = await self.tables.wait_for(f.seq, f.width, f.height, 0.2)
        if t2 is None or t2.frame_seq < f.seq:
            return False
        return t2 is table or t2.id == table.id or t2.elements == table.elements

    async def _replan_watch(self, base: Frame, table) -> None:
        checked: set[int] = set()
        while True:
            await asyncio.sleep(REPLAN_POLL_S)
            if self._stopping():
                return
            f = self.ring.latest()
            if f is None or not f.changed or f.t <= self.t.request_t or f.seq in checked:
                continue
            checked.add(f.seq)
            if self.last_dispatch_t is not None and f.t - self.last_dispatch_t < OWN_ACTION_QUIET_S:
                continue
            small, rect = self._small_change(f, base)
            if small:
                continue
            if self._already_changing(rect) and await self._same_elements(f, base, table):
                self.replans_skipped += 1
                continue
            plan = "; ".join(self.confirmed[-6:]) or self.task
            p = await self._p("needs_replan", f"Task: {self.task}\nPlan so far: {plan}", f)
            if p is not None and p >= REPLAN_THRESHOLD:
                self._fb(FB_REPLAN)
                self._soft_interrupt("needs_replan")
                return

    # -- mouse safety (12.2) -------------------------------------------------------------

    async def _send_internal(self, cmd: Command, timeout: float) -> ExecResult | None:
        frame = self.ring.latest()
        try:
            return await asyncio.wait_for(
                self.sink.execute(cmd, frame=frame, fast=False, cmd_id=self.events.next_cmd_id(), bypass=True),
                timeout)
        except asyncio.TimeoutError:
            return None

    async def _let_go(self, bound: float = LET_GO_BOUND_S) -> None:
        """Move back to where the button went down, then release it (both bypass the gate)."""
        if self.held_at is None:
            return
        x, y = self.held_at
        self._release_phase = True
        try:
            move = Command("move", f"move {x} {y}", x=x, y=y)
            res = await self._send_internal(move, max(0.1, bound - RELEASE_BOUND_S))
            if res is not None and not res.ok:
                return
            release = Command("release", "release mouse", mouse=True)
            await self._send_internal(release, RELEASE_BOUND_S)
            self.held_at = None
            self.t.mouse_down = False
            self.planned_held.discard("mouse")
        finally:
            self._release_phase = False

    async def _release_all(self) -> None:
        if not getattr(self.gate, "held", None):
            return
        self._release_phase = True
        try:
            await self._send_internal(Command("release", "release all", release_all=True), RELEASE_BOUND_S)
            self.gate.held.clear()
        finally:
            self._release_phase = False

    async def _cleanup(self) -> None:
        for w in list(self._watchers):
            w.cancel()
        try:
            await self._let_go()
            await self._release_all()
        except Exception:  # noqa: BLE001 - best effort on the way out
            log.exception("release on run end failed")

    # -- settle, done, repeat (9.5-9.6) ---------------------------------------------------

    def _changed_after_dispatch(self) -> bool:
        dt, ct = self.last_dispatch_t, self.last_dispatch_client_t
        for f in self.ring.frames():
            if not f.changed:
                continue
            cap = f.meta.get("captured")
            if ct is not None and isinstance(cap, (int, float)) and not isinstance(cap, bool):
                if cap > ct:
                    return True
            elif dt is not None and f.t > dt:
                return True
        return False

    def _moved_since_mutation(self) -> bool:
        if self.last_mut is None:
            return False
        _cmd, changes0, seq0, _t, client_t = self.last_mut
        if self.ring.changes <= changes0:
            return False
        if client_t is None:
            return True
        frames = self.ring.frames()
        if frames and frames[0].seq > seq0 + 1:
            return True  # some changed frames already left the ring
        for f in frames:
            cap = f.meta.get("captured")
            if f.seq > seq0 and f.changed and (not isinstance(cap, (int, float)) or cap >= client_t):
                return True
        return False

    async def _settle(self) -> bool:
        """Wait for the screen to react. Returns True for "no change after a click/return"."""
        if self.dry_run or not self.t.dispatched or self.last_dispatch_t is None:
            return False
        await self.ring.wait_for(lambda _f: self._changed_after_dispatch(), self.settle_s)
        no_change = False
        if not self._changed_after_dispatch() and not self._moved_since_mutation() and self.last_mut is not None:
            cmd = self.last_mut[0]
            if cmd.verb == "press" and "return" in cmd.keys:
                no_change = True
                self._fb(f"No visible screen change after {cmd.written()}. In web browsers or background mode, "
                         "Return may not submit the form: try clicking the Search or Submit button or focusing "
                         "the field first.")
            elif cmd.verb in ("click", "double", "el_press"):
                no_change = True
                self._fb(f"No visible screen change after {cmd.written()}. Verify the target position or try a "
                         "different control.")
        self.last_mut = None
        return no_change

    def _repeat_check(self, changes0: int) -> bool:
        acts = self.t.actions
        if not acts:
            return False
        if acts == self.prev_actions and self.ring.changes == changes0:
            self.repeat_streak += 1
        else:
            self.repeat_streak = 0
        self.prev_actions = list(acts)
        if self.t.blocked and len(self.t.blocked) == len(acts):
            self.result.status = "stuck"
            self.result.error = "skipped a third attempt at the same actions: " + "; ".join(
                _redact_typed(a) for a in acts)
            return True
        if self.repeat_streak == 1:
            self._fb("You wrote exactly the same actions as last turn: " + "; ".join(acts) + ". They did not "
                     "finish the task. Do something different, or say what is blocking you. The same actions again "
                     "will be skipped.")
        return False

    async def _wait_frames_held(self) -> str | None:
        held = self.events.frames_held()
        if not held:
            return None
        reason, since = held
        loop = asyncio.get_running_loop()
        deadline = loop.time() + FRAMES_HELD_MAX_S
        while self.events.frames_held() and self._kill is None:
            if loop.time() >= deadline:
                return reason
            await asyncio.sleep(0.1)
        if self._kill is not None:
            return None
        f = await self.ring.wait_after(since, max(2.0, deadline - loop.time()))
        return None if f is not None else reason

    async def _verify(self, summary: str) -> float | None:
        ok, front = self._app_check()
        if not ok:
            self._fb(f'You wrote done, but "{self.opened_app}" is not in front (the frontmost app is "{front}"). '
                     "Check the screen and continue, or say what went wrong.")
            return 0.0
        if await self._wait_frames_held():
            return None
        frame = self.ring.latest()
        if frame is None:
            return None
        return await self._p("step_done", f"Task: {self.task}\nExpected effect: {summary}" + self._app_state(frame),
                             frame)

    async def _early_check(self) -> float | None:
        if self.events.frames_held():
            return None
        frame = self.ring.latest()
        if frame is None:
            return None
        ok, _front = self._app_check()
        if not ok:
            return 0.0
        return await self._p("step_done", f"Task: {self.task}\nExpected effect: everything the task asks for is "
                             "complete." + self._app_state(frame), frame)

    # -- deictic grounding (12.1) -----------------------------------------------------------

    async def _ground(self, frame: Frame) -> None:
        utterance = self.transcript[-1] if self.transcript else self.task
        if not DEICTIC.search(utterance or "") or not self.use_tables:
            return
        px = self.events.pointer_px(frame)
        table = self.tables.for_frame(frame.width, frame.height)
        if px is None or table is None:
            return
        chain = hit_elements(table, *px)
        labels: list[str] = []
        by_label: dict[str, dict] = {}
        from palantiri.elements import describe

        for el in chain:
            lab = describe(el)
            if lab not in by_label:
                by_label[lab] = el
                labels.append(lab)
        if not labels:
            return
        if len(labels) == 1:
            self.hints.append(f"Element under the cursor: {labels[0]}")
            return
        a = await self._ask("target", f"User said: {utterance}", frame, options=labels[:8])
        choice = getattr(a, "choice", None) if a is not None else None
        if choice in by_label:
            el = by_label[choice]
            cx, cy = self._to_model(el["x"] + el["w"] // 2, el["y"] + el["h"] // 2, frame)
            self.hints.append(f"User most likely means: {choice} at {cx} {cy}")

    # -- the run loop (9.3) -------------------------------------------------------------------

    def _lock(self):
        if self.dry_run or self.guide:
            return None
        from palantiri.safety.lock import ActingLock

        lock = ActingLock()
        lock.acquire()
        return lock

    def _ensure_task(self, task: str) -> None:
        if self.task_id is not None:
            if self.tasks.get(self.task_id) is not None and self.tasks.active() is None:
                self.tasks.activate(self.task_id)
            return
        active = self.tasks.active()
        if active is None:
            active = self.tasks.add(task, activate=True)
        self.task_id = active.id

    async def run(self, task: str, *, from_partial: bool = False) -> RunResult:
        self.task = task.strip()
        self.from_partial = from_partial
        res = self.result
        lock = self._lock()
        try:
            try:
                await self._run(res)
            finally:
                await self._cleanup()
        finally:
            if lock is not None:
                lock.release()
        res.timings = self.timings
        res.said = list(self.said)
        res.confirmed = list(self.confirmed)
        self._resend_clocks()
        return res

    def _resend_clocks(self) -> None:
        for m in self.timings:
            if m.needs_resend():
                try:
                    self.events.on_clock(m)
                except Exception:  # noqa: BLE001
                    pass

    async def _run(self, res: RunResult) -> None:
        loop = asyncio.get_running_loop()
        start = loop.time()
        self._ensure_task(self.task)
        first = await self.ring.wait_for(lambda f: True, FIRST_FRAME_WAIT_S)
        if first is None:
            res.status = "error"
            res.error = ("no frames captured (Screen Recording permission? The app must be allowed in System "
                         "Settings > Privacy & Security > Screen & System Audio Recording)")
            return
        await self._ground(first)
        turn = 0
        reread = False
        while turn < self.max_turns:
            if self._kill is not None:
                res.status, res.summary = "stopped", self._kill
                break
            if loop.time() - start > self.max_seconds:
                res.status = "timeout"
                break
            if self._interrupt is not None:
                user = self._interrupt_user
                await self._let_go()
                await self._release_all()
                if user:
                    while self.events.user_idle_s() < USER_IDLE_S and self._kill is None:
                        await asyncio.sleep(0.1)
                    self._fb(FB_INTERRUPTED)
                self._interrupt = None
                self._interrupt_user = False
                if self._kill is not None:
                    continue
            why = await self._wait_frames_held()
            if why:
                res.status, res.error = "error", f"the app stopped sending the screen: {why}"
                break
            turn += 1
            prev = self._prev_turn
            early = (prev is not None and prev.mutated and not prev.refused and not prev.capped
                     and self.early_done and self.decider is not None and not self.dry_run and not self.guide)
            self.t = _Turn(k=turn)
            changes0 = self.ring.changes
            if early:
                self._hold = asyncio.Event()
            turn_task = asyncio.ensure_future(self._turn())
            if early:
                try:
                    p = await self._early_check()
                except asyncio.CancelledError:
                    turn_task.cancel()
                    raise
                if p is not None and p >= self.early_done:
                    turn_task.cancel()
                    try:
                        await turn_task
                    except BaseException:  # noqa: BLE001
                        pass
                    self._hold = None
                    res.status, res.verified_p = "done", p
                    res.summary = f"verified complete by step_done (p={p:.2f}) without another planner turn"
                    turn -= 1
                    break
                self._hold.set()
                self._hold = None
            try:
                n, _stopped = await turn_task
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                unreadable = self.model_failed and _unreadable(exc)
                if unreadable and not reread and self.t.ncmds == 0 and self._kill is None:
                    reread = True
                    self._fb(FB_UNREADABLE)
                    turn -= 1
                    continue
                res.status = "error"
                reason = redact.one_line(exc, 240)
                if isinstance(exc, _Crash):
                    reason = str(exc)
                if unreadable and reread:
                    reason = ("the model server could not read the model's reply twice in a row, so the task "
                              f"stopped ({reason}). Try again, or pick another model.")
                res.error = reason
                if self.model_failed:
                    res.failed_model = getattr(self.model, "name", None) or "model"
                break
            finally:
                self._prev_turn = self.t
            reread = False
            res.commands += n
            self._resend_clocks()
            if self._kill is not None:
                res.status, res.summary = "stopped", self._kill
                break
            t = self.t
            if self.guide and t.showed and (t.done_queued or not t.inspected):
                res.status = "done"
                res.summary = t.done_summary or " | ".join(self.said[-2:]) or "answered"
                break
            if (not t.done_queued and t.verbs and t.verbs <= {"say", "note", "task"} and "say" in t.verbs):
                res.status, res.summary = "asked", (self.said[-1] if self.said else "")
                break
            if t.done_queued and t.done_summary is not None:
                outcome = await self._handle_done(res, turn, changes0)
                if outcome == "break":
                    break
                continue
            await self._settle()
            if self._repeat_check(changes0):
                break
        res.turns = turn

    async def _handle_done(self, res: RunResult, turn: int, changes0: int) -> str:
        summary = self.t.done_summary or "done"
        acted = self.last_mut is not None
        turns_left = turn < self.max_turns
        if self.verify_done or acted:
            if await self._settle():
                self._fb(FB_DONE_NO_CHANGE)
                if self._repeat_check(changes0):
                    return "break"
                if turns_left:
                    return "continue"
                res.status = "unverified"
                res.summary = summary
                res.error = "model said done but its last action changed nothing on screen (no turns left)"
                return "break"
        if not self.verify_done:
            res.status, res.summary = "done", summary
            return "break"
        p = await self._verify(summary)
        if p is None:
            if not self.dry_run:
                res.status, res.summary = "unverified", summary
                res.error = "model said done but step_done returned no verdict"
                return "break"
            res.status, res.summary = "done", summary
            return "break"
        if p < DONE_THRESHOLD:
            if not self.dry_run:
                if self._repeat_check(changes0):
                    return "break"
                if turns_left:
                    self._fb(f"Verifier thinks the task is not done yet (p={p:.2f}). Check the screen and continue.")
                    return "continue"
            why = "dry-run: the screen never changes" if self.dry_run else "no turns left"
            res.status, res.summary, res.verified_p = "unverified", summary, p
            res.error = (f"model said done but step_done p={p:.2f} < {DONE_THRESHOLD} (the latest screenshot does "
                         f"not show the claimed effect; {why})")
            return "break"
        res.status, res.summary, res.verified_p = "done", summary, p
        return "break"

    # -- direct batches (instant commands, insert) ----------------------------------------------

    def parse_batch(self, lines: Sequence[str]) -> list[Command]:
        frame = self.ring.latest()
        if frame is None or not lines:
            raise ValueError("invalid command batch")
        from palantiri.grammar import parse_line

        table = self._table_for(frame) if self.shown_table is _UNSET else self.shown_table
        out = []
        for line in lines:
            if "\n" in line or "\r" in line:
                raise ValueError("invalid command batch")
            cmd = parse_line(line, frame.width, frame.height, space="pixels", table=table,
                             platform=self.platform, can_draw=self.can_draw)
            if not isinstance(cmd, Command):
                raise ValueError("invalid command batch")
            out.append(cmd)
        return out

    async def run_lines(self, lines: Sequence[str], *, title: str = "Direct commands") -> RunResult:
        """Dispatch lines in order without a model. Stops at an interrupt or a hard deny."""
        cmds = self.parse_batch(lines)
        self.task = title
        self._batch = True
        res = self.result
        res.status = "done"
        lock = self._lock()
        try:
            try:
                frame = self.ring.latest()
                self.t = _Turn(k=1, frame=frame, table=self._table_for(frame))
                self.t.request_t = self.now()
                self.t.headers_t = self.t.request_t
                for cmd in cmds:
                    if self._stopping():
                        res.status = "stopped"
                        res.all_ok = False
                        break
                    marks = self._marks(None)
                    marks.line_start_t = marks.line_done_t = self.t.request_t
                    plan = self._plan(cmd)
                    outcome = await self._dispatch(cmd, marks, None, plan)
                    if outcome not in ("ok",):
                        res.all_ok = False
                    res.commands += 1
                if self._kill is not None and res.status == "done":
                    res.status = "stopped"
                    res.summary = self._kill
                if not res.all_ok and res.status == "done":
                    res.status = "stopped"
            finally:
                await self._cleanup()
        finally:
            if lock is not None:
                lock.release()
        res.turns = 1
        res.timings = self.timings
        res.said = list(self.said)
        res.confirmed = list(self.confirmed)
        return res


def _unreadable(exc: BaseException) -> bool:
    if getattr(exc, "unreadable", False):
        return True
    return bool(re.search(r"unreadable|could not (?:be )?(?:read|parse)|failed to parse|tool.?call", str(exc), re.I))


# --------------------------------------------------------------------------- image helpers


@dataclass
class Crop:
    image: Image
    label: str
    box: tuple[int, int, int, int]


def crop_region(frame: Frame, x: int, y: int, w: int, h: int) -> Crop | None:
    """Clip, crop, upscale small crops (to a 640 px long side, at most 4x) and re-encode at q80."""
    l, t = max(0, x), max(0, y)
    r, b = min(frame.width, x + w), min(frame.height, y + h)
    if r <= l or b <= t:
        return None
    from PIL import Image as PILImage

    img = frame.image().convert("RGB").crop((l, t, r, b))
    long_side = max(img.size)
    if long_side < 640:
        factor = min(4.0, 640 / long_side)
        img = img.resize((max(1, round(img.size[0] * factor)), max(1, round(img.size[1] * factor))),
                         PILImage.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    label = f"inspect ({l}, {t}, {r}, {b})"
    return Crop(Image(buf.getvalue(), img.size[0], img.size[1], label), label, (l, t, r, b))


def hit_elements(table, x: int, y: int) -> list[dict]:
    """Elements containing the point, smallest first (ties: lowest n)."""
    hits = [el for el in table.elements
            if el["x"] <= x < el["x"] + el["w"] and el["y"] <= y < el["y"] + el["h"]]
    return sorted(hits, key=lambda el: (el["w"] * el["h"], el.get("n", 0)))


def hit_chain(table, x: int, y: int) -> list[str]:
    from palantiri.elements import describe

    out: list[str] = []
    for el in hit_elements(table, x, y):
        d = describe(el)
        if d not in out:
            out.append(d)
    return out


# --------------------------------------------------------------------------- local dry-run sink


def planned_events(cmd: Command) -> list[str]:
    v = cmd.verb
    if v == "move":
        return [f"mouse move {cmd.x},{cmd.y}"]
    if v in ("click", "double"):
        n = 2 if v == "double" else cmd.count
        return [f"mouse move {cmd.x},{cmd.y}"] + [f"mouse {cmd.button} down/up"] * n
    if v == "drag":
        return [f"mouse move {cmd.x},{cmd.y}", "mouse left down", f"mouse move {cmd.x2},{cmd.y2}", "mouse left up"]
    if v == "scroll":
        return [f"mouse move {cmd.x},{cmd.y}", f"wheel {cmd.dx},{cmd.dy}"]
    if v in ("type", "el_type"):
        return [f"type {len(cmd.text or '')} chars"]
    if v == "press":
        return ["key " + "+".join(cmd.keys)]
    if v in ("hold", "release"):
        return [f"{v} {'mouse' if cmd.mouse else ('all' if cmd.release_all else '+'.join(cmd.keys))}"]
    if v in ("el_press", "el_focus"):
        return [f"ax {v[3:]} #{cmd.element_n}"]
    if v == "open":
        return [f"open {cmd.text}"]
    if v == "copy":
        return [f"clipboard picture {cmd.w}x{cmd.h}"]
    return []


class DryRunSink:
    """Records what would be posted; nothing reaches any app."""

    def __init__(self, clock: Callable[[], float] | None = None, on_line: Callable[[str, list[str]], None] | None = None):
        self.clock = clock or time.monotonic
        self.lines: list[str] = []
        self.on_line = on_line

    async def execute(self, cmd: Command, *, frame: Frame | None, fast: bool, cmd_id: str | None,
                      bypass: bool = False) -> ExecResult:
        if cmd.verb == "wait":
            await asyncio.sleep(min(cmd.ms or 0, 10_000) / 1000)
        events = planned_events(cmd)
        self.lines.append(cmd.raw)
        if self.on_line:
            self.on_line(cmd.raw, events)
        return ExecResult(posted_t=self.clock(), events=events)
