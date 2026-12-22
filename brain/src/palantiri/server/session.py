"""One client session over the wire (spec 01).

`Session` owns everything that belongs to one connected app: modes and
consent, the frame ring and element tables, push-to-talk audio, the task
list, the single acting job, confirmation prompts and the per-command
protocol (safety.started/finished, computer.commands, clock.report). The hub
feeds it messages one at a time; long work runs as spawned tasks.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from palantiri import __version__, redact, wire
from palantiri.clock import Marks, SessionClock
from palantiri.command import DENY, GUIDE_VERBS, MUTATING, Command, ExecResult, Verdict
from palantiri.elements import TableStore
from palantiri.frames import Frame, FrameRing
from palantiri.planner import prompt as P
from palantiri.planner.loop import Brain, BrainEvents, RunResult, user_message
from palantiri.server.owner import Owner
from palantiri.tasks import TaskStore
from palantiri.wire import BadEvent

log = logging.getLogger("palantiri.session")

CREATE_TIMEOUT_S = 10.0
ACK_TIMEOUT_S = 30.0
CONFIRM_TIMEOUT_S = 60.0
AX_TIMEOUT_S = 2.0
FRESH_FRAME_S = 5.0
FIRST_FRAME_S = 5.0
FOCUS_LAG_S = 1.2
GUIDE_HISTORY = 6
HISTORY_ROWS = 6
HISTORY_TTL_S = 30 * 60
STALE_AGE_S = 1.5
COPY_NOTICE = "I copied a picture to your clipboard. It replaced what you had copied before."
DEMO_DRY_RUN_ONLY = ("The Demo model is scripted and runs in dry-run only. Switch to Dry-run, or pick a real model "
                     "for Background or Drive.")
CREATE_REFUSED = "invalid session.create or missing consent"
OWNER_ONLY = "this brain serves only the app that started it"
TTS_RESOLVE_S = 5.0


_SNAP_ROLES = {"link", "button", "checkbox", "radiobutton", "menuitem", "menubutton", "popupbutton", "tab",
               "textfield", "textarea", "searchfield", "combobox", "disclosuretriangle", "menubaritem", "image",
               "cell", "row", "slider", "switch"}


def snap_click(x: int, y: int, table, reach: int = 30) -> tuple[int, int] | None:
    """A click on or just beside a clickable element lands on its centre.

    The element the point is inside wins (the smallest, so a button beats the
    row it sits in); else the nearest one within `reach` frame pixels. Big
    areas (page bodies, lists) never pull a click.
    """
    if table is None or not getattr(table, "elements", None):
        return None
    from palantiri.elements import centre

    # Models aim within a few percent of the screen: on a Retina screen 30 pixels is only 15
    # points, so near misses on small buttons never snapped. Reach grows with the screen.
    reach = max(reach, round(0.02 * max(table.width, table.height)))
    limit = 0.12 * max(1, table.width * table.height)
    inside, near = [], []
    for el in table.elements:
        role = str(el.get("role", "")).lower().removeprefix("ax")
        if role not in _SNAP_ROLES or el.get("enabled") is False:
            continue
        ex, ey, ew, eh = int(el["x"]), int(el["y"]), int(el["w"]), int(el["h"])
        if ew <= 0 or eh <= 0 or ew * eh > limit:
            continue
        dx = max(ex - x, 0, x - (ex + ew - 1))
        dy = max(ey - y, 0, y - (ey + eh - 1))
        if dx == 0 and dy == 0:
            inside.append((ew * eh, el))
        elif max(dx, dy) <= reach:
            near.append((dx * dx + dy * dy, el))
    pick = min(inside, key=lambda t: t[0])[1] if inside else (min(near, key=lambda t: t[0])[1] if near else None)
    return centre(pick) if pick is not None else None


def retry_target(x: int, y: int, table, reach: int = 110) -> tuple[int, int] | None:
    """Where to click again after a click at x, y changed nothing: the centre of
    the nearest clickable element (other than one centred right there)."""
    if table is None or not getattr(table, "elements", None):
        return None
    from palantiri.elements import centre

    limit = 0.12 * max(1, table.width * table.height)
    best = None
    for el in table.elements:
        role = str(el.get("role", "")).lower().removeprefix("ax")
        if role not in _SNAP_ROLES or el.get("enabled") is False:
            continue
        ex, ey, ew, eh = int(el["x"]), int(el["y"]), int(el["w"]), int(el["h"])
        if ew <= 0 or eh <= 0 or ew * eh > limit:
            continue
        c = centre(el)
        if abs(c[0] - x) <= 2 and abs(c[1] - y) <= 2:
            continue                                   # that is the spot that just missed
        dx = max(ex - x, 0, x - (ex + ew - 1))
        dy = max(ey - y, 0, y - (ey + eh - 1))
        d = dx * dx + dy * dy
        if max(dx, dy) <= reach and (best is None or d < best[0]):
            best = (d, c)
    return best[1] if best else None


_NO_EFFECT = re.compile(r"^(click|double) (-?\d+) (-?\d+)\b.*\(error: no_effect")


def _verbs(lines: list[str]) -> list[str]:
    """Command lines for the log, without any text the user might type."""
    import re

    return [re.sub(r'"[^"]*"', '"…"', ln)[:60] for ln in lines]


class SessionError(Exception):
    """An `error` event with its own code (not bad_event)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class CreateRefused(Exception):
    def __init__(self, reason: str = CREATE_REFUSED):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Display:
    id: int
    width_pt: float
    height_pt: float
    scale: float
    origin: tuple[float, float]


def _display(obj: Any) -> Display:
    if not isinstance(obj, dict):
        raise CreateRefused()
    did = obj.get("id")
    if isinstance(did, bool) or not isinstance(did, int) or not 0 <= did <= 0xFFFFFFFF:
        raise CreateRefused()
    w, h, s = (wire.finite_number(obj.get(k)) for k in ("width_pt", "height_pt", "scale"))
    origin = obj.get("origin")
    ox = oy = 0.0
    if isinstance(origin, list) and len(origin) == 2:
        ox = wire.finite_number(origin[0]) or 0.0
        oy = wire.finite_number(origin[1]) or 0.0
    return Display(did, max(0.0, w or 0.0), max(0.0, h or 0.0), s if s and s > 0 else 1.0, (ox, oy))


class _NoModel:
    """Stand-in for direct batches: it must never be streamed."""

    provider_id = "none"
    name = "none"
    coordinate_space = "pixels"

    async def stream(self, *a, **k):  # pragma: no cover - guarded
        raise RuntimeError("direct command batches never call a model")
        yield ""


def _clean_focus_text(v: Any, cap: int = 200) -> str:
    return " ".join(str(v).split())[:cap] if isinstance(v, str) else ""


# --------------------------------------------------------------------------- the session


class Session:
    def __init__(self, send: Callable[[Any], Awaitable[None]], config, *, owner: Owner | None = None,
                 model_factory: Callable[[str], Any] | None = None,
                 decider_factory: Callable[[str, Any], Any] | None = None,
                 stt_factory: Callable[..., Any] | None = None,
                 gate_factory: Callable[..., Any] | None = None,
                 tts_factory: Callable[[str], Any] | None = None,
                 live_factory: Callable[..., Any] | None = None):
        self._send = send
        self.config = config
        self.owner = owner or Owner(None)
        self.model_factory = model_factory
        self.decider_factory = decider_factory
        self.stt_factory = stt_factory
        self.gate_factory = gate_factory
        self.tts_factory = tts_factory
        self.live_factory = live_factory
        self.clock = SessionClock()
        self.id = wire.new_session_id()
        self.ring = FrameRing(getattr(config, "ring_size", 8))
        self.tables = TableStore()
        self.tasks = TaskStore()
        from palantiri.safety.typed_line import TypedLine

        self.typed_line = TypedLine()
        self._out: asyncio.Queue = asyncio.Queue()
        self._writer: asyncio.Task | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self.serial = 0
        self.current_cmd_id: str | None = None
        self.gating_cmd_id: str | None = None
        self.label: str | None = None
        self.ready = False
        # create-time state
        self.mode = wire.DEFAULT_MODE
        self.allowed: set[str] = {wire.DEFAULT_MODE}
        self.is_owner = False
        self.capabilities: set[str] = set()
        self.displays: dict[int, Display] = {}
        self.primary: Display | None = None
        self.target_app: str | None = None
        self.capture = "screen"
        self.platform = "macos"
        self.confirmations = bool(getattr(config, "confirmations", True))
        self.app_notes_on = bool(getattr(config, "app_notes", True))
        self.client_name = ""
        # client state
        self.state: dict[str, Any] = {}
        self.state_t = 0.0
        self.frames_held: tuple[str, float] | None = None
        self.focus_move: tuple[float, int] = (0.0, 0)
        self.request_pointer: tuple[float, float] | None = None
        self.memory = ""
        self.history: list[P.HistoryRow] = []
        self.guide_history: list[tuple[str, str]] = []
        self.draw_notes: list[str] = []
        self.last_scroll: tuple[float, int, int] | None = None
        # work
        self.job: asyncio.Task | None = None
        self.transcribing: asyncio.Task | None = None
        self.stopping = False
        self.fresh_after: float | None = None
        self.brain: Brain | None = None
        self.gate = None
        self.current_task: int | None = None
        self.stopped: set[int] = set()
        self._published: dict[int, tuple] = {}
        self._notes_seen = 0
        self.copied = False
        # media
        self.audio = bytearray()
        self.overflow = False
        self.early = None
        self._stt = None
        self._last_seq: int | None = None
        self._last_jpeg: bytes | None = None
        self._last_dims: tuple[int, int] | None = None
        self.ax_windows: list | None = None
        self._decider = None
        self.warmup: asyncio.Task | None = None
        self._warm_model = None
        # voice out (OpenAI speech): `speaker` is None when there is no speech model
        self.speak = False
        self.speaker = None
        self._tts = None
        self._tts_checked = False
        self._voice_seq = 0
        self._voice_ids = 0
        self._voice_chosen = False             # the client picked a voice (create or voice.set)
        self.voice_until = 0.0                 # monotonic time the client finishes playing Live speech
        self.voice_tasks: set[int] = set()     # tasks the user asked for by voice
        # Live mode: one OpenAI Realtime session (palantiri/live/)
        self.live = False
        self.live_agent = None
        self.live_speak = False
        self._live_starting = False

    # -- outbound ------------------------------------------------------------

    def start(self) -> None:
        if self._writer is None:
            self._writer = asyncio.ensure_future(self._write_loop())

    async def _write_loop(self) -> None:
        while True:
            msg = await self._out.get()
            if msg is None:
                return
            try:
                await self._send(msg)
            except Exception:  # noqa: BLE001 - a closed socket ends the session elsewhere
                log.debug("send failed", exc_info=True)

    def emit(self, type_: str, data: dict[str, Any]) -> None:
        self._out.put_nowait(wire.envelope(type_, data, self.id, self.clock.now()))

    def emit_binary(self, blob: bytes) -> None:
        self._out.put_nowait(blob)

    async def flush(self) -> None:
        while not self._out.empty():
            await asyncio.sleep(0)
        await asyncio.sleep(0)

    def error(self, code: str, message: str) -> None:
        self.emit("error", {"code": code, "message": message})

    def bad_event(self) -> None:
        self.error("bad_event", wire.GENERIC_BAD_EVENT)

    def set_label(self, label: str, force: bool = False) -> None:
        if label in (wire.PAUSED, wire.LISTENING) and self.gate is not None:
            self.gate.held.clear()
        if label != self.label or force:
            self.label = label
            self.emit("computer.label.updated", {"label": label})

    async def request(self, key: str, type_: str, data: dict, timeout: float):
        fut = asyncio.get_running_loop().create_future()
        self._pending[key] = fut
        try:
            self.emit(type_, data)
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            self._pending.pop(key, None)

    def _resolve(self, key: str, value: Any) -> bool:
        fut = self._pending.get(key)
        if fut is None or fut.done():
            return False
        fut.set_result(value)
        return True

    # -- handshake (5.1, 7.2) ----------------------------------------------------

    async def prepare(self) -> None:
        """Before session.create: find the speech model (OpenAI, or the user's
        Azure OpenAI tts deployment), so session.created can say voice_out."""
        if self.tts_factory is not None or self._tts_checked:
            return
        self._tts_checked = True
        try:
            from palantiri.voice.tts import make_tts

            tts = await asyncio.wait_for(make_tts(getattr(self.config, "tts", "auto"), self.config), TTS_RESOLVE_S)
            self._tts = tts if tts is not None and tts.available() else None
        except Exception as exc:  # noqa: BLE001 - no voice = the client speaks with the system voice
            log.info("text to speech unavailable: %s", redact.one_line(exc, 120))
            self._tts = None

    def open(self, first: Any) -> None:
        """Validate the first message; raise CreateRefused (close 1008) on failure."""
        if not isinstance(first, str):
            raise CreateRefused()
        try:
            type_, data = wire.parse_envelope(first)
        except BadEvent:
            raise CreateRefused() from None
        if type_ != "session.create":
            raise CreateRefused()
        brain_proof = self.owner.check(data)
        if self.owner.required and brain_proof is None:
            raise CreateRefused(OWNER_ONLY)
        self.is_owner = brain_proof is not None
        modes, displays = data.get("modes", []), data.get("displays", [])
        if not isinstance(modes, list) or not isinstance(displays, list):
            raise CreateRefused()
        self.displays = {}
        for i, d in enumerate(displays):
            disp = _display(d) if i == 0 else (_display(d) if isinstance(d, dict) else None)
            if disp is not None:
                self.displays.setdefault(disp.id, disp)
                if i == 0:
                    self.primary = disp
        self.allowed = {m for m in modes if m in wire.MODES} | {wire.DEFAULT_MODE}
        target = data.get("target_app")
        if target is not None:
            if not wire.is_printable(target, 256, allow_empty=True):
                raise CreateRefused()
            target = target.strip() or None
        self.target_app = target
        capture = data.get("capture")
        if capture is None:
            capture = "app" if self.target_app else "screen"
        if capture not in ("screen", "app"):
            raise CreateRefused()
        self.capture = capture
        platform = data.get("platform", "macos")
        if platform not in wire.PLATFORMS:
            raise CreateRefused()
        self.platform = platform
        caps = data.get("capabilities", [])
        self.capabilities = {c for c in caps if isinstance(c, str) and c in wire.CAPABILITIES} if isinstance(
            caps, list) else set()
        conf = data.get("confirmations")
        if conf is True:
            self.confirmations = True
        elif conf is False and self.is_owner:
            self.confirmations = False
        if data.get("app_notes") is False:
            self.app_notes_on = False
        client = data.get("client")
        self.client_name = client[:128] if isinstance(client, str) else ""
        mode = data.get("mode", wire.DEFAULT_MODE)
        try:
            self.check_mode(mode)
        except BadEvent:
            raise CreateRefused() from None
        self.mode = mode
        self._open_voice(data)
        self.ready = True
        created: dict[str, Any] = {
            "session": self.id, "brain": f"palantiri/{__version__}",
            "provider": getattr(self.config, "provider", None), "decider": getattr(self.config, "decider", None),
            "voice_local": self._stt_local(), "voice_out": self.speaker is not None,
        }
        if self.speaker is not None:
            from palantiri.voice.tts import voice_list

            created.update(voices=voice_list(), voice=self.speaker.voice, speak=self.speak)
        if "routines" in self.capabilities:
            created["routines"] = True
        if brain_proof is not None:
            created["owner_proof"] = brain_proof
        self.emit("session.created", created)
        self.set_label(wire.LISTENING, force=True)
        if self.model_factory is None:
            try:
                self.warmup = asyncio.get_running_loop().create_task(self._warm_planner())
            except RuntimeError:
                self.warmup = None          # opened outside an event loop (tests): no warm-up

    async def _warm_planner(self) -> None:
        """Get the planner ready before the first request (Codex starts its app-server; others: nothing)."""
        try:
            self._warm_model = self._model(self.config.provider)
            await self._warm_model.warm()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the first task simply starts cold
            log.debug("planner warm-up failed", exc_info=True)

    def _open_voice(self, data: dict) -> None:
        """Voice out at create time: a bad voice or speed falls back to the
        defaults instead of refusing the session."""
        from palantiri.voice.tts import DEFAULT_VOICE, VOICE_IDS, Speaker, clamp_speed

        tts = self._get_tts()
        if tts is None:
            return
        voice = data.get("voice")
        self._voice_chosen = voice in VOICE_IDS
        if voice not in VOICE_IDS:
            voice = getattr(self.config, "tts_voice", DEFAULT_VOICE)
            voice = voice if voice in VOICE_IDS else DEFAULT_VOICE
        speed = wire.finite_number(data.get("speed"))
        if speed is None or isinstance(data.get("speed"), bool):
            speed = getattr(self.config, "tts_speed", 1.0)
        self.speaker = Speaker(tts, self.emit, self.emit_voice, voice=voice, speed=clamp_speed(speed))
        self.speak = data.get("speak") is True

    def _get_tts(self):
        """The text-to-speech engine, or None when it is off or there is no speech model
        (found by `prepare`, or made by the test factory)."""
        if not self._tts_checked:
            self._tts_checked = True
            try:
                tts = self.tts_factory(getattr(self.config, "tts", "auto")) if self.tts_factory else None
                self._tts = tts if tts is not None and tts.available() else None
            except Exception as exc:  # noqa: BLE001 - no voice = the client speaks with the system voice
                log.info("text to speech unavailable: %s", redact.one_line(exc, 120))
                self._tts = None
        return self._tts

    def _stt_local(self) -> bool:
        from palantiri.voice.stt import is_local_spec

        return is_local_spec(getattr(self.config, "stt", ""))

    @property
    def private_capture(self) -> bool:
        return bool(self.target_app) and self.capture == "app"

    def check_mode(self, mode: Any) -> None:
        if mode not in wire.MODES or mode not in self.allowed:
            raise BadEvent("mode unavailable on this client")

    @property
    def busy(self) -> bool:
        return self.stopping or (self.job is not None and not self.job.done())

    # -- inbound ------------------------------------------------------------------

    async def handle_text(self, text: str) -> None:
        try:
            type_, data = wire.parse_envelope(text)
            handler = self._handlers().get(type_)
            if handler is None:
                raise BadEvent(f"unknown event {type_}")
            await handler(data)
        except SessionError as exc:
            self.error(exc.code, exc.message)
        except (BadEvent, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError,
                SyntaxError, OSError) as exc:
            log.info("bad event: %s", redact.one_line(exc, 200))
            self.bad_event()

    async def handle_binary(self, blob: bytes) -> None:
        try:
            media = wire.unpack_media(blob)
            if media.kind == wire.KIND_FRAME:
                await self._on_frame(media)
            elif media.kind == wire.KIND_AUDIO:
                if self.live and self.live_agent is not None:
                    if len(media.payload) % 2:
                        raise BadEvent("odd audio length")
                    self.live_agent.feed_audio(media.payload)
                else:
                    self._on_audio(media)
            else:
                raise BadEvent("unknown media kind")
        except (BadEvent, ValueError, OSError) as exc:
            log.info("bad media: %s", redact.one_line(exc, 200))
            self.bad_event()

    def _handlers(self) -> dict[str, Callable[[dict], Awaitable[None]]]:
        return {
            "input.text.append": self._on_text, "input.audio.end": self._on_audio_end,
            "computer.command.results": self._on_results, "computer.input.nack": self._on_nack,
            "task.activate": self._on_task_event("activate"), "task.dismiss": self._on_task_event("dismiss"),
            "task.finish": self._on_task_event("finish"), "confirm.reply": self._on_confirm_reply,
            "client.state": self._on_client_state, "media.frame.meta": self._on_frame_meta,
            "ax.result": self._on_ax_result, "ax.elements": self._on_ax_elements, "memory.set": self._on_memory, "input.typing": self._on_typing, "live.say": self._on_live_say,
            "answer.insert": self._on_insert, "draw.event": self._on_draw_event, "live.start": self._on_live_start,
            "live.stop": self._on_live_stop, "routines.set": self._on_routines, "session.create": self._on_recreate,
            "voice.set": self._on_voice_set, "voice.stop": self._on_voice_stop,
        }

    async def _on_recreate(self, data: dict) -> None:
        raise BadEvent("session already created")

    # -- frames (3.1, 3.2) ----------------------------------------------------------

    async def _on_frame(self, media: wire.Media) -> None:
        if self._last_seq is not None and media.seq <= self._last_seq:
            raise BadEvent("frame seq must increase")
        if media.payload == self._last_jpeg and self._last_dims:
            dims = self._last_dims
        else:
            dims = wire.jpeg_size(media.payload)
            if dims is None or dims[0] * dims[1] > wire.MAX_FRAME_PIXELS:
                raise BadEvent("frame too large or not a JPEG")
        self._last_seq = media.seq
        self._last_jpeg, self._last_dims = media.payload, dims
        display = self.primary.id if self.primary else 0
        frame = Frame(media.payload, dims[0], dims[1], self.clock.now(), media.seq,
                      meta={"client_ts": media.ts, "display": display})
        self.ring.push(frame)

    async def _on_frame_meta(self, data: dict) -> None:
        seq = data.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise BadEvent("seq")
        if "display" in data:
            d = data["display"]
            if isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 0xFFFFFFFF:
                raise BadEvent("display")
        frame = self.ring.find(seq)
        if frame is None:
            return
        for k in ("display", "scale", "changed_rect", "region", "windows"):
            if k in data:
                frame.meta[k] = data[k]
        cap = data.get("captured")
        n = wire.finite_number(cap)
        cts = frame.client_ts
        if n is not None and (cts is None or n <= cts):
            frame.meta["captured"] = n
        self.ring.wake()

    # -- audio (3.4, 5.3) -------------------------------------------------------------

    def _get_stt(self):
        if self._stt is None:
            from palantiri.voice.stt import make_stt
            from palantiri.voice.transcript import normalize_language

            lang = normalize_language(getattr(self.config, "stt_language", ""))
            if self.stt_factory is not None:
                self._stt = self.stt_factory(getattr(self.config, "stt", ""), language=lang)
            else:
                self._stt = make_stt(getattr(self.config, "stt", ""), language=lang, config=self.config)
        return self._stt

    def _drop_audio(self) -> None:
        self.audio = bytearray()
        if self.early is not None:
            self.early.cancel()
            self.early = None

    def _on_audio(self, media: wire.Media) -> None:
        if len(media.payload) % 2:
            self._drop_audio()
            raise BadEvent("odd audio length")
        if self.overflow:
            return
        if len(self.audio) + len(media.payload) > wire.AUDIO_MAX_BYTES:
            self._drop_audio()
            self.overflow = True
            return
        self.audio += media.payload
        if self.early is None and len(self.audio) == len(media.payload):
            try:
                from palantiri.voice.stt import early_enabled
                from palantiri.voice.vad import EarlyTranscriber

                if early_enabled(getattr(self.config, "stt", ""), getattr(self.config, "stt_early", "auto")):
                    self.early = EarlyTranscriber(self._get_stt(), wire.AUDIO_RATE)
            except Exception:  # noqa: BLE001 - transcribe at release instead
                self.early = None
        if self.early is not None:
            self.early.feed(media.payload, lambda: bytes(self.audio))

    async def _on_audio_end(self, data: dict) -> None:
        if self.live:
            return  # Live mode ends utterances itself (VAD)
        if self.overflow:
            self.overflow = False
            self._drop_audio()
            self.error("audio", "That push to talk ran past 120 s, so nothing was sent. Say it in shorter parts, "
                                "or type it.")
            return
        if self.transcribing is not None and not self.transcribing.done():
            self._drop_audio()
            self.error("audio_busy", "Still transcribing, try again")
            return
        if not self.audio:
            self.error("audio_empty", "No audio: hold the talk keys")
            return
        self.request_pointer = wire.point(data.get("pointer"))
        pcm, early = bytes(self.audio), self.early
        self.audio, self.early = bytearray(), None
        self.transcribing = asyncio.ensure_future(self._transcribe(pcm, early))

    async def _transcribe(self, pcm: bytes, early) -> None:
        from palantiri.voice import stt as S
        from palantiri.voice.audio import heard_speech
        from palantiri.voice.transcript import clean, is_stop

        text = ""
        recognised = False
        stop = False
        try:
            if early is not None:
                text = await early.take() or ""
            if not text:
                text = await self._get_stt().transcribe(pcm, wire.AUDIO_RATE) if heard_speech(
                    pcm, wire.AUDIO_RATE) else ""
            text = clean(text)
            log.info("transcribed %d bytes of audio into %d chars", len(pcm), len(text))
            if not text:
                self.error("audio", "No speech heard")
                return
            recognised = True
            if is_stop(text):
                stop = True
                await self.full_stop()
                return
            self.start_task(text, user=True, voice=True)
        except asyncio.CancelledError:
            raise
        except S.MissingSTTKey as exc:
            self.error("audio", _missing_stt_message(exc))
        except S.AudioTooLong as exc:
            self.error("audio", f"That was {exc.seconds} s of speech; {exc.vendor_label} transcribes at most "
                                f"{exc.limit} s at a time. Nothing was sent. Say it in shorter parts, or type it.")
        except SessionError as exc:
            self.error(exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001
            if recognised:
                msg = "Heard stop. Could not stop the task." if stop else "Speech recognized. Task did not start."
                if isinstance(exc, BadEvent):
                    self.bad_event()
                    return
                self.error("audio", msg)
            else:
                log.info("transcription failed: %s", redact.one_line(exc, 200))
                self.error("audio", S.user_message(exc))

    # -- results, confirmations, nack ----------------------------------------------------

    async def _on_results(self, data: dict) -> None:
        results = data.get("results")
        if not isinstance(results, list):
            raise BadEvent("results")
        for r in results:
            if not isinstance(r, dict) or not isinstance(r.get("cmd_id"), str):
                raise BadEvent("result")
            if r["cmd_id"] == self.current_cmd_id:
                self._resolve(r["cmd_id"], r)

    async def _on_confirm_reply(self, data: dict) -> None:
        cid = data.get("confirm_id")
        if not isinstance(cid, str) or not isinstance(data.get("approved"), bool):
            raise BadEvent("confirm.reply")
        if cid == self.current_cmd_id or cid.startswith("c_"):
            return
        self._resolve(cid, data.get("approved") is True)

    async def _ask(self, cmd: Command, verdict: Verdict, summary: str) -> bool:
        if not self.confirmations:
            return False
        confirm_id = uuid.uuid4().hex
        self.set_label(wire.WAITING)
        reply = await self.request(confirm_id, "confirm.request", {
            "confirm_id": confirm_id, "cmd_id": self.gating_cmd_id, "summary": summary,
            "countdown_s": CONFIRM_TIMEOUT_S}, CONFIRM_TIMEOUT_S)
        self.set_label(wire.WORKING)
        return reply is True

    async def _on_nack(self, data: dict) -> None:
        scope = data.get("scope")
        if scope not in ("user-input", "escape", "permission"):
            raise BadEvent("scope")
        if not isinstance(data.get("cmd_ids"), list) or not isinstance(data.get("released"), list):
            raise BadEvent("nack")
        await self.full_stop()

    # -- client state (5.8) -----------------------------------------------------------------

    async def _on_client_state(self, data: dict) -> None:
        held = data.get("held")
        if not isinstance(held, list) or not all(isinstance(h, str) for h in held):
            raise BadEvent("held")
        if "frames_held" in data:
            fh = data["frames_held"]
            if not wire.is_printable(fh, 200):
                raise BadEvent("frames_held")
            if self.frames_held is None or self.frames_held[0] != fh:
                since = self.frames_held[1] if self.frames_held else self.clock.now()
                self.frames_held = (fh, since)
        else:
            self.frames_held = None
        self.state.pop("ax_focus", None)
        self.state.update(data)
        self.state_t = time.monotonic()
        self._state_clock = self.clock.now()

    def focus_report(self) -> dict | None:
        rep = self.state.get("ax_focus")
        if not isinstance(rep, dict):
            return None
        role = _clean_focus_text(rep.get("role"), 64)
        if not role:
            return None
        moved_t, moved_serial = self.focus_move
        arrived = getattr(self, "_state_clock", 0.0)
        after = wire.cmd_serial(rep.get("after_cmd"))
        if moved_serial:
            if arrived - moved_t < FOCUS_LAG_S:
                return None
            if after < moved_serial:
                return None
        if after > self.serial:
            return None
        return {"role": role, "title": _clean_focus_text(rep.get("title")),
                "context": _clean_focus_text(rep.get("context"))}

    def pointer_px(self, frame: Frame, pointer: tuple[float, float] | None = None) -> tuple[int, int] | None:
        if pointer is None:
            pointer = wire.point(self.state.get("pointer"))
        if pointer is None:
            return None
        from palantiri.instant import map_pointer

        region = frame.meta.get("region")
        if isinstance(region, list) and len(region) == 4 and all(wire.finite_number(v) is not None for v in region):
            origin, size = (float(region[0]), float(region[1])), (float(region[2]), float(region[3]))
        else:
            disp = self.displays.get(frame.display) or self.primary
            if disp is None:
                return None
            origin, size = disp.origin, (disp.width_pt, disp.height_pt)
        return map_pointer(pointer[0], pointer[1], origin, size, frame.width, frame.height)

    def frontmost_app(self) -> str | None:
        app = self.state.get("frontmost_app")
        return app if isinstance(app, str) and app else None

    # -- tables, memory, misc --------------------------------------------------------------

    async def _on_live_say(self, data: dict) -> None:
        """Typed into Live: the words join the live conversation as if spoken."""
        text = data.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise BadEvent("live.say needs text")
        agent = self.live_agent
        if agent is None:
            raise BadEvent("Live is off")
        await agent.typed(text.strip())

    async def _on_typing(self, data: dict) -> None:
        """A keystroke: Live's ear ignores the clicks it makes (never a finger snap)."""
        agent = self.live_agent
        if agent is not None:
            agent.sounds.typing()

    async def _on_ax_elements(self, data: dict) -> None:
        # The front app's controls (or the shared app's in Private mode).
        self.tables.accept(data)

    async def _on_ax_result(self, data: dict) -> None:
        qid = data.get("query_id")
        if not isinstance(qid, str) or not isinstance(data.get("elements"), list):
            raise BadEvent("ax.result")
        windows = data.get("windows")
        result = {
            "app": data.get("app") if isinstance(data.get("app"), str) else None,
            "elements": [e for e in data["elements"] if isinstance(e, dict)],
            "windows": [w for w in windows if isinstance(w, list)] if isinstance(windows, list) else None,
            "frame": data.get("frame"),
        }
        if result["windows"] is not None:
            self.ax_windows = result["windows"]
        self._resolve(qid, result)

    async def ax_query(self) -> dict | None:
        if "ax.query" not in self.capabilities:
            return None
        qid = "ax_" + uuid.uuid4().hex
        return await self.request(qid, "ax.query", {"query_id": qid, "app": self.target_app}, AX_TIMEOUT_S)

    async def _on_memory(self, data: dict) -> None:
        text = data.get("text")
        if not isinstance(text, str) or len(text) > 2000:
            raise BadEvent("memory")
        self.memory = text.strip()
        if not self.memory:
            self.history.clear()

    async def _on_draw_event(self, data: dict) -> None:
        kind = data.get("kind")
        ids = data.get("ids", [])
        by = data.get("by", "user")
        import re

        if kind not in ("cleared", "dismissed", "moved", "paused", "resumed") or by not in ("user", "client") or (
                not isinstance(ids, list) or len(ids) > 32
                or not all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,24}", i) for i in ids)):
            raise BadEvent("draw.event")
        names = ", ".join(f"@{i}" for i in ids) or "your drawings"
        line = {
            "cleared": "The user cleared your drawings. Do not draw them again unless asked.",
            "dismissed": f"The user dismissed {names}. Do not draw it again unless asked.",
            "moved": f"{names} moved with its window or element: the screen changed, look again before clicking.",
            "paused": "The user paused drawing; answer with say.",
            "resumed": "Drawing is back on.",
        }[kind]
        if self.brain is not None and self.busy:
            self.brain.feedback.append(line)
        elif line not in self.draw_notes:
            self.draw_notes = (self.draw_notes + [line])[-4:]

    # -- voice out ------------------------------------------------------------------------

    def emit_voice(self, chunk: bytes) -> None:
        """One 100 ms PCM16 chunk of Palantiri's speech as binary kind 3."""
        self._voice_seq = (self._voice_seq + 1) & 0xFFFFFFFF
        self.emit_binary(wire.pack_media(wire.KIND_VOICE, self.clock.now(), self._voice_seq, chunk))

    def next_voice_id(self) -> str:
        self._voice_ids += 1
        return f"lv_{self._voice_ids}"

    def say(self, text: str) -> None:
        """A `say` line: shown by the client, and spoken when speak is on."""
        self.emit("say", {"text": text})
        self.speak_text(text)

    def speak_text(self, text: str) -> None:
        """Speak without a `say` event. In Live mode the realtime model does the
        talking, so the planner's lines are only shown."""
        if not text or not text.strip() or self.live:
            return
        if self.speak and self.speaker is not None:
            self.speaker.say(text)

    def stop_speaking(self) -> bool:
        """Cancel speech now (spoken replies and the Live model's voice); True if Palantiri was speaking."""
        was = self.speaker.cancel() if self.speaker is not None else False
        if self.live_agent is not None:
            was = self.live_agent.stop_voice() or was
        return was

    def _set_speak(self, on: bool) -> None:
        self.speak = on and self.speaker is not None
        if not self.speak and self.speaker is not None:
            self.speaker.cancel()

    async def _on_voice_set(self, data: dict) -> None:
        from palantiri.voice.tts import VOICE_IDS, clamp_speed

        speak, voice, speed = data.get("speak"), data.get("voice"), data.get("speed")
        if speak is not None and not isinstance(speak, bool):
            raise BadEvent("speak")
        if voice is not None and voice not in VOICE_IDS:
            raise BadEvent("voice")
        if speed is not None and (isinstance(speed, bool) or wire.finite_number(speed) is None):
            raise BadEvent("speed")
        if voice is not None:
            self._voice_chosen = True
        if self.speaker is not None:
            if voice is not None:
                self.speaker.voice = voice
            if speed is not None:
                self.speaker.speed = clamp_speed(speed)
        if speak is not None:
            self._set_speak(speak)

    async def _on_voice_stop(self, data: dict) -> None:
        self.stop_speaking()

    # -- Live mode (OpenAI Realtime or Gemini Live) ----------------------------------------------------------

    def _live_state(self, on: bool, provider: str | None = None, error: str | None = None) -> None:
        data: dict[str, Any] = {"on": on, "provider": provider, "fps": None, "audio_rate": wire.AUDIO_RATE,
                                "speak": self.live_speak if on else self.speak}
        if on and self.live_agent is not None:
            data["fps"] = self.live_agent.backend.max_fps
        if error:
            data["error"] = error
        self.emit("live.state", data)

    def _live_voice(self) -> str:
        from palantiri.voice.tts import DEFAULT_VOICE, VOICE_IDS

        if self._voice_chosen and self.speaker is not None:
            return self.speaker.voice
        voice = getattr(self.config, "live_voice", DEFAULT_VOICE)
        return voice if voice in VOICE_IDS else DEFAULT_VOICE

    def _chat_model(self, cep, chosen: str) -> bool:
        """Whether the chosen Live model is a chat model on the endpoint (listed there)."""
        from palantiri.voice import endpoint as E

        if cep.vendor != "azure":
            return True
        rows = E._cache_rows(cep.base_url.removesuffix("/openai/v1"), cep.headers.get("api-key", ""))
        return rows is None or any(n == chosen for n, _ in rows)

    async def _typed_live_backend(self, spec: str):
        """Live for the Text page: the Text model (``provider:model``) through Palantiri's own
        adapters, with written replies. None when that provider has no adapter (Gemini, agent
        tools, Demo): Live then starts as usual."""
        from palantiri.live import providerchat
        from palantiri.models import cli_agents
        from palantiri.models.planner import GEMINI_IDS, MissingKey

        provider = spec.partition(":")[0].strip().lower()
        if not spec.partition(":")[2].strip() or provider in GEMINI_IDS or provider in cli_agents.ALL \
                or provider == "demo":
            return None
        try:
            backend = providerchat.ProviderChatLive(spec, transcriber=None, speak=False)
            backend.check()
        except MissingKey:
            from palantiri.models.catalog import BY_ID

            return f"{BY_ID[provider].label if provider in BY_ID else provider} needs its key. Add it in Settings › Models."
        except (ValueError, KeyError) as exc:
            return str(exc)
        return backend

    async def _provider_live_backend(self, spec: str, speak: bool):
        """Live with a chat provider (Anthropic, Bedrock, OpenRouter, DeepSeek, Vercel), turn
        by turn: the user's words are written down, the model sees the screen and acts, and
        its reply is written."""
        from palantiri.live import providerchat
        from palantiri.models.catalog import BY_ID
        from palantiri.models.planner import MissingKey

        try:
            backend = providerchat.ProviderChatLive(
                spec, transcriber=None, voice=self._live_voice(), speak=speak,
                silence_ms=max(500, int(getattr(self.config, "live_silence_ms", 300)) * 2))
            backend.check()
        except MissingKey:
            return f"Live with {BY_ID[spec.partition(':')[0]].label} needs its key. Add it in Settings › Models."
        except ValueError as exc:
            return str(exc)
        stt = await providerchat.transcriber(self.config)
        if stt is None:
            return providerchat.NO_TRANSCRIBER
        backend.transcriber = stt
        return backend

    async def _live_backend(self, speak: bool):
        """The realtime backend, or a user-facing error string."""
        from palantiri.live.realtime import OpenAIRealtime
        from palantiri.voice import endpoint as E

        if self.live_factory is not None:
            return self.live_factory(self, speak)
        from palantiri.live.providerchat import is_provider_live

        if is_provider_live(E.live_preferred(self.config)):
            return await self._provider_live_backend(E.live_preferred(self.config), speak)
        if E.live_vendor() == "gemini":
            from palantiri.live.gemini import GeminiLive
            from palantiri.models.gemini import base_url

            key = E.gemini_key()
            if not key:
                return E.GEMINI_NO_KEY
            return GeminiLive(E.gemini_live_model(self.config), api_key=key, base_url=base_url(),
                              voice=self._live_voice(), silence_ms=int(getattr(self.config, "live_silence_ms", 300)),
                              speak=speak)
        chosen = E.live_preferred(self.config)
        cep = E.chat_endpoint(self.config) if chosen else None
        if cep is not None:
            from palantiri.live.audiochat import AudioChatLive, audio_api, hears_audio, is_realtime

            realtime_deployment = False
            if cep.vendor == "azure":
                try:
                    rows = await E.azure_deployments(cep.base_url.removesuffix("/openai/v1"), cep.headers["api-key"])
                    realtime_deployment = any(n == chosen and is_realtime(m or n) for n, m in rows)
                except Exception:  # noqa: BLE001 - unknown: the audio check below decides
                    pass
            silence = max(500, int(getattr(self.config, "live_silence_ms", 300)) * 2)
            looks_realtime = realtime_deployment or is_realtime(chosen)
            if looks_realtime and not realtime_deployment and cep.vendor == "openai":
                # A realtime-looking name the realtime connection refuses (gpt-live-1.2) is a chat
                # model: it runs turn by turn like the others. Real realtime models pass this check.
                from palantiri.live.audiochat import realtime_ok

                looks_realtime = await realtime_ok(cep.base_url, cep.headers, chosen)
            if not looks_realtime:
                if await hears_audio(cep.base_url, cep.headers, chosen):
                    # A chat model that hears audio (e.g. GPT 6.3 Astra): Live turn by turn.
                    return AudioChatLive(chosen, base_url=cep.base_url, headers=cep.headers, vendor=cep.vendor,
                                         voice=self._live_voice(), speak=speak, silence_ms=silence,
                                         api=audio_api(cep.base_url, chosen))
                if self._chat_model(cep, chosen):
                    # Any other model: the user's words are written down in the cloud first.
                    stt = await E.live_transcriber(cep, self.config)
                    if stt is None:
                        return E.NO_TRANSCRIBER
                    return AudioChatLive(chosen, base_url=cep.base_url, headers=cep.headers, vendor=cep.vendor,
                                         voice=self._live_voice(), speak=speak, silence_ms=silence,
                                         transcriber=stt)
        ep = await E.resolve("realtime", self.config)
        if isinstance(ep, E.NoEndpoint):
            if ep.reason == "azure_none":
                return E.AZURE_NO_REALTIME
            if ep.reason == "azure_auth":
                return E.AZURE_REFUSED
            if ep.reason == "azure_error":
                return f"Could not reach your Azure OpenAI resource ({ep.detail}). Check the Live endpoint in " \
                       "Settings › Models."
            return E.NO_KEY
        transcribe = E.TRANSCRIBE_DEFAULT if ep.vendor == "openai" else await E.azure_transcriber(ep)
        return OpenAIRealtime(ep.model, headers=ep.headers, base_url=ep.base_url, vendor=ep.vendor,
                              voice=self._live_voice(), silence_ms=int(getattr(self.config, "live_silence_ms", 300)),
                              speak=speak, transcribe=transcribe)

    async def _on_live_start(self, data: dict) -> None:
        speak = data.get("speak")
        if speak is not None and not isinstance(speak, bool):
            raise BadEvent("speak")
        if speak is not None:
            self._set_speak(speak)
        want = speak if speak is not None else self.speak
        if self.live and self.live_agent is not None:
            if want != self.live_speak:
                self.live_speak = want
                try:
                    await self.live_agent.backend.set_speak(want)
                except Exception:  # noqa: BLE001 - the event loop reports a lost connection
                    pass
            self._live_state(True, provider=self.live_agent.backend.name)
            return
        if self._live_starting:
            return
        self._live_starting = True
        try:
            # Typed on the Text page: the model picked there answers, in writing.
            typed = data.get("model")
            backend = await self._typed_live_backend(typed) if isinstance(typed, str) and typed.strip() else None
            if backend is None:
                backend = await self._live_backend(want)
            if isinstance(backend, str):
                self._live_state(False, error=backend)
                return
            from palantiri.live.agent import LiveAgent

            agent = LiveAgent(self, backend, can_draw="draw" in self.capabilities)
            try:
                await agent.start()
            except Exception as exc:  # noqa: BLE001 - reported in live.state
                await agent.close()
                self._live_state(False, error=_live_connect_error(exc, backend))
                return
            self._drop_audio()
            self.overflow = False
            self.live, self.live_agent, self.live_speak = True, agent, want
            log.info("live on: %s", backend.name)
            self._live_state(True, provider=backend.name)
        finally:
            self._live_starting = False

    async def _on_live_stop(self, data: dict) -> None:
        await self._end_live()
        self._live_state(False)

    async def _end_live(self) -> None:
        self.live = False
        agent, self.live_agent = self.live_agent, None
        if agent is not None:
            await agent.close()

    async def live_lost(self, message: str) -> None:
        """The realtime connection ended on its own (called from the agent's event loop)."""
        agent, self.live_agent = self.live_agent, None
        self.live = False
        if agent is not None:
            await agent.close()
        self._live_state(False, error=message)

    # -- Live looks at one screen at a time, at full detail ------------------------------

    def screens(self) -> list[Display]:
        """Connected displays, main first."""
        ds = list(self.displays.values())
        main = self.primary.id if self.primary else None
        return sorted(ds, key=lambda d: (d.id != main, d.origin))

    def live_screen(self) -> Display | None:
        """The screen Live should look at: one it chose (look), else the one with the
        front app's window, else the one with the pointer. None with a single screen."""
        ds = self.screens()
        if len(ds) < 2:
            return None

        def at(x: float, y: float) -> Display | None:
            return next((d for d in ds if d.origin[0] <= x < d.origin[0] + d.width_pt
                         and d.origin[1] <= y < d.origin[1] + d.height_pt), None)

        pin = getattr(self, "_live_pin", None)
        if pin and time.monotonic() < pin[1] and (d := next((d for d in ds if d.id == pin[0]), None)):
            return d
        win = self.state.get("front_window")
        if isinstance(win, list) and len(win) == 4 and all(wire.finite_number(v) is not None for v in win):
            if d := at(float(win[0]) + float(win[2]) / 2, float(win[1]) + min(float(win[3]) / 2, 60)):
                return d
        p = wire.point(self.state.get("pointer"))
        if p is not None and (d := at(p[0], p[1])):
            return d
        return ds[0]

    def pin_live_screen(self, display_id: int, seconds: float = 45.0) -> None:
        self._live_pin = (display_id, time.monotonic() + seconds)

    def live_view(self, frame) -> tuple[int, int, int, int] | None:
        """The live screen's part of `frame`, in frame pixels (None: the whole frame)."""
        if self.mode == "background":
            return None                      # the frame already is the work app's own window
        d = self.live_screen()
        region = frame.meta.get("region") if frame is not None else None
        if d is None or not (isinstance(region, list) and len(region) == 4):
            return None
        rx, ry, rw, rh = (float(v) for v in region)
        if rw <= 0 or rh <= 0:
            return None
        kx, ky = frame.width / rw, frame.height / rh
        x0 = max(0, round((d.origin[0] - rx) * kx))
        y0 = max(0, round((d.origin[1] - ry) * ky))
        x1 = min(frame.width, round((d.origin[0] + d.width_pt - rx) * kx))
        y1 = min(frame.height, round((d.origin[1] + d.height_pt - ry) * ky))
        if x1 - x0 < 32 or y1 - y0 < 32 or (x1 - x0, y1 - y0) == (frame.width, frame.height):
            return None
        return (x0, y0, x1 - x0, y1 - y0)

    def screen_name(self, d: Display) -> str:
        ds = self.screens()
        n = next((i for i, x in enumerate(ds, 1) if x.id == d.id), 1)
        kind = "main" if self.primary and d.id == self.primary.id else "other"
        return f"screen {n} of {len(ds)} ({kind})"

    async def live_run(self, lines: list[str], *, draw_only: bool, frame_pixels: bool = False,
                       quiet: bool = False) -> dict:
        """Run the Live model's `act` (or `draw`) lines through the safety-gated direct batch."""
        from palantiri.command import DRAW_VERBS, Rejected
        from palantiri.grammar import parse_line

        if self.mode == "guide" and not draw_only:
            return {"ok": False, "error": "Guide mode never acts: draw instead, or ask the user to switch modes"}
        frame = self.ring.latest() or await self.ring.wait_for(lambda f: True, FIRST_FRAME_S)
        if frame is None:
            return {"ok": False, "error": "no screen yet: Palantiri needs Screen Recording to act"}
        table = self.tables.for_frame(frame.width, frame.height)
        can_draw = "draw" in self.capabilities
        # Gemini Live thinks in a 0-1000 grid; OpenAI Realtime in pixels of the image it saw.
        space = getattr(getattr(self.live_agent, "backend", None), "coordinate_space", "pixels")
        canonical: list[str] = []
        for i, line in enumerate(lines, 1):
            if "\n" in line or "\r" in line:
                return {"ok": False, "error": f"line {i}: one command per item"}
            from palantiri.live.agent import seen_size

            agent = self.live_agent
            # The exact part of the screen the model last saw, so its X Y mean what it meant.
            view = (agent.sent_view if agent is not None and agent.sent_size == (frame.width, frame.height)
                    else self.live_view(frame)) if space == "pixels" and not frame_pixels else None
            vw, vh = (view[2], view[3]) if view else (frame.width, frame.height)
            seen = seen_size(vw, vh) if space == "pixels" and not frame_pixels else None
            cmd = parse_line(line, frame.width, frame.height, space="pixels" if frame_pixels else space, table=table, platform=self.platform,
                             can_draw=can_draw, seen=seen, view=view)
            if not isinstance(cmd, Command):
                why = cmd.reason if isinstance(cmd, Rejected) else "not a command"
                return {"ok": False, "error": f"line {i} {line[:80]!r}: {why}"}
            if draw_only and cmd.verb not in DRAW_VERBS:
                return {"ok": False, "error": f"line {i}: draw takes drawing lines only; use act to act"}
            raw = cmd.raw
            if cmd.verb in ("click", "double") and cmd.x is not None and cmd.y is not None and not draw_only:
                snapped = snap_click(cmd.x, cmd.y, table)
                if snapped and snapped != (cmd.x, cmd.y):
                    toks = raw.split(" ")
                    nums = [i for i, t in enumerate(toks) if t.lstrip("-").isdigit()][:2]
                    if len(nums) == 2:
                        toks[nums[0]], toks[nums[1]] = str(snapped[0]), str(snapped[1])
                        raw = " ".join(toks)
            canonical.append(raw)            # in frame pixels, whatever space the model wrote
        lines = canonical                    # always frame pixels from here on
        replaced = False
        if self.busy:
            await self.full_stop(notify=False)       # the user's newest request wins
            replaced = True
        brain = self._build_brain(_NoModel(), self.mode, None, planned=False, tables=True)
        self.brain = brain
        job = asyncio.ensure_future(self._live_job(brain, lines, "Draw" if draw_only else "Live"))
        self.job = job
        try:
            result: RunResult = await job
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise
            return {"ok": False, "error": "stopped"}
        if not draw_only and not (result.status == "done" and result.all_ok):
            result = await self._retry_missed_click(lines, result, table, draw_only)
        out: dict[str, Any] = {"ok": result.status == "done" and result.all_ok, "done": list(result.confirmed)}
        if out["ok"] and not draw_only and result.confirmed and all(c.endswith("simulated)") for c in result.confirmed):
            # Nothing really happened: never let the model tell the user it did.
            out = {"ok": False, "done": list(result.confirmed),
                   "error": "Palantiri is in Dry run mode, so nothing was done on screen. Tell the user in a few "
                            "words to switch to Background in Palantiri's panel."}
        if not out["ok"]:
            bad = next((c for c in result.confirmed if not c.endswith(("(ok)", "simulated)"))), None)
            out["error"] = out.get("error") or bad or result.summary or f"stopped ({result.status})"
        if not quiet:
            why = re.sub(r'"[^"]*"', '"…"', str(out.get("error") or result.summary))[:160]
            log.info("live %s: %s -> %s", "draw" if draw_only else "act",
                     " | ".join(_verbs(lines)), "ok" if out["ok"] else f"failed ({result.status}): {why}")
        if replaced:
            out["note"] = "stopped the job that was running first"
        return out

    async def _retry_missed_click(self, lines: list[str], result: RunResult, table, draw_only: bool) -> RunResult:
        """A click that changed nothing is made again at the right spot, the nearest
        real target, and the steps after it go on; the record shows both tries."""
        for i, entry in enumerate(result.confirmed):
            m = _NO_EFFECT.match(entry)
            if not m:
                continue
            alt = retry_target(int(m.group(2)), int(m.group(3)), table)
            if alt is None or i >= len(lines):
                return result
            retry = [f"{m.group(1)} {alt[0]} {alt[1]}", *lines[i + 1:]]
            log.info("live: click changed nothing; clicking the nearest target instead")
            brain = self._build_brain(_NoModel(), self.mode, None, planned=False, tables=True)
            self.brain = brain
            job = asyncio.ensure_future(self._live_job(brain, retry, "Live"))
            self.job = job
            again: RunResult = await job
            again.confirmed = [*result.confirmed[:i],
                               f"{entry.split(' (error')[0]} (missed: nothing changed; clicked the nearest target)",
                               *again.confirmed]
            return again
        return result

    async def _live_job(self, brain: Brain, lines: list[str], title: str) -> RunResult:
        try:
            await self._wait_fresh()
            return await brain.run_lines(lines, title=title)
        finally:
            self.set_label(wire.LISTENING)

    async def live_task(self, request: str) -> dict:
        """The Live model's `do_task`: a planner job that replaces any running one."""
        if self.busy:
            await self.full_stop(notify=False)
        self.request_pointer = None
        try:
            tid = self.start_task(request, user=True)
        except SessionError as exc:
            return {"ok": False, "error": exc.message}
        except BadEvent as exc:
            return {"ok": False, "error": str(exc) or "could not start"}
        return {"ok": True, "task_id": tid}

    def task_outcome(self, task_id: int) -> tuple[str, str]:
        task = self.tasks.get(task_id)
        if task is None:
            return "gone", ""
        state = "stopped" if task_id in self.stopped else task.status
        notes = self.tasks.notes(task_id, 1)
        return state, (notes[-1] if notes else "")

    async def _on_routines(self, data: dict) -> None:
        if "routines" not in self.capabilities or not isinstance(data.get("routines"), list):
            raise BadEvent("routines")

    # -- task list (8.2) --------------------------------------------------------------------

    def publish_tasks(self) -> None:
        for note in self.tasks.notes_since(self._notes_seen):
            if note.task_id is not None:
                self._published.pop(note.task_id, None)
        self._notes_seen = self.tasks.note_count()
        for t in self.tasks.all():
            stopped = t.id in self.stopped
            version = (t.status, stopped, t.user)
            if self._published.get(t.id) == version:
                continue
            self._published[t.id] = version
            self.emit("task.updated", {
                "task_id": t.id, "state": "stopped" if stopped else t.status, "title": t.title,
                "notes": self.tasks.notes(t.id, 10), "origin": "user" if t.user else "model"})

    def _on_task_event(self, kind: str):
        async def handler(data: dict) -> None:
            raw = data.get("task_id")
            if isinstance(raw, bool):
                raise BadEvent("task_id")
            try:
                tid = int(raw)
            except (TypeError, ValueError):
                raise BadEvent("task_id") from None
            task = self.tasks.get(tid)
            if task is None:
                raise BadEvent("unknown task")
            if tid == self.current_task or (kind == "activate" and self.busy):
                await self.full_stop()
            if kind == "activate":
                self.start_task(task.title, user=task.user, key=tid)
            elif kind == "dismiss":
                self.tasks.done(tid)
                self.stopped.add(tid)
                self.publish_tasks()
            else:
                self.tasks.done(tid)
                self.stopped.discard(tid)
                self.publish_tasks()

        return handler

    # -- starting work (8.1) ------------------------------------------------------------------

    async def _on_text(self, data: dict) -> None:
        text = data.get("text")
        if not isinstance(text, str):
            raise BadEvent("text")
        for flag in ("replay", "routine_only"):
            if flag in data and not isinstance(data[flag], bool):
                raise BadEvent(flag)
        if data.get("routine_only"):
            raise BadEvent("unknown routine")
        self.request_pointer = wire.point(data.get("pointer"))
        self.start_task(text, user=not data.get("replay", False))

    def _model(self, spec: str):
        if self.model_factory is not None:
            return self.model_factory(spec)
        from palantiri.models.planner import PlannerModel

        return PlannerModel(spec)

    def decider(self):
        if self._decider is None:
            spec = getattr(self.config, "decider", "local") or "local"
            try:
                if self.decider_factory is not None:
                    self._decider = self.decider_factory(spec, self.config)
                else:
                    from palantiri.decide import make_decider

                    self._decider = make_decider(spec, self.config)
            except Exception as exc:  # noqa: BLE001
                log.info("decider %s unavailable (%s); using the offline checker", spec, redact.one_line(exc, 120))
                from palantiri.decide import LocalDecider

                self._decider = LocalDecider()
        return self._decider

    def start_task(self, text: str, *, user: bool, key: int | None = None, mode: str | None = None,
                   provider: str | None = None, voice: bool = False) -> int:
        if self.busy:
            raise BadEvent("busy, stop the active task first")
        if not isinstance(text, str) or not text.strip():
            raise BadEvent("empty task")
        text = text.strip()
        mode = mode or self.mode
        self.check_mode(mode)
        if user and not self.live:
            self.stop_speaking()   # a new request cuts off the previous reply (Live: the model's words stay)
        if key is None and provider is None and user:
            intent = self._instant_intent(text)
            if intent is not None:
                return self._start_instant(intent, text, mode)
        model = self._model(provider or self.config.provider)
        check = getattr(model, "check_key", None)
        if check is not None:
            from palantiri.models.planner import MissingKey

            try:
                check()
            except MissingKey as exc:
                raise SessionError("missing_key", str(exc)) from None
        if getattr(model, "provider_id", "") == "demo" and not (
                mode in ("dry-run", "guide") or (mode == "background" and self.target_app)):
            raise SessionError("dry_run_only", DEMO_DRY_RUN_ONLY)
        old_mode = self.mode
        self.mode = mode
        try:
            if key is not None:
                task = self.tasks.activate(key)
            else:
                task = self.tasks.add(text, activate=True, user=user)
            if user and task is not None:
                task.user = True
            brain = self._build_brain(model, mode, task.id, planned=True)
        except Exception:
            self.mode = old_mode
            raise
        self.stopped.discard(task.id)
        self.current_task = task.id
        self.brain = brain
        if voice:
            self.voice_tasks.add(task.id)
        self.job = asyncio.ensure_future(self._job(brain, task.id, text, mode, user))
        return task.id

    def _instant_intent(self, text: str):
        try:
            from palantiri import instant
        except ImportError:
            return None
        app = self.target_app or self.frontmost_app()
        try:
            apps = None
            if self.platform == "macos":
                from palantiri.user_apps import installed_apps

                apps = installed_apps() or None
            return instant.match(text, app=app, platform=self.platform, last_scroll=self.last_scroll,
                                 now=time.monotonic(), apps=apps)
        except Exception:  # noqa: BLE001 - an instant bug must never block planning
            log.exception("instant matcher failed")
            return None

    def _hints(self, mode: str, planned: bool) -> list[str]:
        hints: list[str] = []
        if mode == "background" and self.platform == "macos":
            hints.append(P.background_hint())
        hints.extend(self.draw_notes)
        self.draw_notes = []
        hint = P.client_state_hint(self.state)
        if hint:
            hints.append(hint)
        if planned:
            from palantiri import memory

            saved = "\n".join(x for x in (memory.block(), self.memory) if x)
            if saved:
                hints.append(P.memory_hint(saved))
            if mode != "guide":
                now = time.monotonic()
                rows = [r for r in self.history if r.mode == mode and now - r.at < HISTORY_TTL_S][-HISTORY_ROWS:]
                hints.append(P.history_hint(rows))
        if mode == "guide":
            hints.append(P.guide_history_hint(self.guide_history))
        if self.speak and not self.live:
            hints.append(P.voice_hint())
        return [h for h in hints if h]

    def _app_notes(self) -> str:
        if not self.app_notes_on:
            return ""
        app = self.target_app or self.frontmost_app()
        if not app:
            return ""
        try:
            from palantiri.app_notes import AppNotes

            found = AppNotes(self.config.data_path()).notes_for(app)
        except Exception:  # noqa: BLE001 - unreadable notes = no notes
            return ""
        if not found:
            return ""
        name, notes = found
        return P.app_notes_block(name, notes)

    def _build_brain(self, model, mode: str, task_id: int, *, planned: bool, tables: bool = False) -> Brain:
        decider = self.decider()
        kw = dict(platform=self.platform, threshold=self.config.risk_threshold, timeout_s=self.config.risk_timeout_s,
                  risk_check=self.config.risk_check, fast_path=self.config.risk_fast_path,
                  confirmations=self.confirmations, dry_run=mode == "dry-run", ask=self._ask,
                  typed_line=self.typed_line, client_held=lambda: self.state.get("held"))
        if self.gate_factory is not None:
            gate = self.gate_factory(decider, **kw)
        else:
            from palantiri.safety.gate import Gate

            gate = Gate(decider, **kw)
        self.gate = gate
        from palantiri.voice.transcript import normalize_language

        try:
            language = normalize_language(getattr(self.config, "stt_language", ""))
        except ValueError:
            language = ""
        return Brain(
            model, gate, WireSink(self, mode, getattr(model, "provider_id", "") == "demo"), self.ring,
            self.tables, self.tasks, decider, self.config, mode=mode, platform=self.platform, app_client=True,
            hints=self._hints(mode, planned), events=WireEvents(self), clock=self.clock.now,
            can_draw="draw" in self.capabilities, draw_visible="draw.visible" in self.capabilities,
            use_tables=bool(self.target_app) or tables,
            language=language, app_notes=self._app_notes() if planned else "", task_id=task_id, policy="session")

    async def _wait_fresh(self) -> None:
        if self.fresh_after is None:
            return
        f = await self.ring.wait_after(self.fresh_after, FRESH_FRAME_S)
        if f is None:
            raise RuntimeError("waiting for a fresh frame")
        self.fresh_after = None

    def _frames_held_msg(self) -> str | None:
        if self.frames_held is None:
            return None
        return f"held: the app is not sending the screen ({self.frames_held[0]}); wait until it does"

    async def _job(self, brain: Brain, task_id: int, text: str, mode: str, user: bool) -> None:
        self.publish_tasks()
        self.set_label(wire.THINKING)
        result: RunResult | None = None
        try:
            async with asyncio.timeout(self.config.max_seconds):
                await self._wait_fresh()
                result = await brain.run(text)
            self._remember(text, mode, user, result)
            if result.status == "done" and task_id in self.voice_tasks and not result.said:
                self.speak_text(_spoken_summary(result.summary))
            if result.status in ("done", "asked"):
                self.tasks.note(result.summary or result.status, task_id)
            else:
                msg = user_message(result)
                note = f"Not verified: {result.summary}" if result.status == "unverified" else msg
                self.tasks.note(note, task_id)
                self.stopped.add(task_id)
                self.error(result.status, msg)
        except TimeoutError:
            brain.kill("timeout")
            self.stopped.add(task_id)
            self.error("timeout", "Task exceeded its time limit")
        except asyncio.CancelledError:
            self.stopped.add(task_id)
            self.tasks.done(task_id)
            if self.current_task == task_id:
                self.current_task = None
            self.publish_tasks()
            self.set_label(wire.LISTENING)
            raise
        except Exception as exc:  # noqa: BLE001
            self._job_exception(exc, task_id)
        finally:
            self.voice_tasks.discard(task_id)
            self.tasks.done(task_id)
            if self.current_task == task_id:
                self.current_task = None
            self.publish_tasks()
            self.set_label(wire.LISTENING)

    def _job_exception(self, exc: BaseException, task_id: int) -> None:
        self.stopped.add(task_id)
        code = getattr(exc, "code", None)
        if code in ("agent_acting", "acting_lock"):
            self.error(code, str(exc))
            return
        log.exception("task failed")
        self.error("task", redact.one_line(f"Task failed: {exc}", 300))

    def _remember(self, text: str, mode: str, user: bool, result: RunResult) -> None:
        if mode == "guide":
            shown = "; ".join(result.confirmed)[:600] or "(nothing)"
            self.guide_history = (self.guide_history + [(text[:300], shown)])[-GUIDE_HISTORY:]
            return
        outcome = result.summary or " | ".join(result.said[-2:]) or result.status
        if result.status != "done":
            outcome = f"not finished ({result.status}); {outcome}"
        self.history = (self.history + [P.HistoryRow(text[:300], outcome[:400], user, mode, time.monotonic())])[-20:]

    # -- instant commands (8.6) ------------------------------------------------------------

    def _start_instant(self, intent, text: str, mode: str) -> int:
        task = self.tasks.add(text, activate=True, user=True)
        self.stopped.discard(task.id)
        self.current_task = task.id
        old_mode, self.mode = self.mode, mode
        try:
            brain = self._build_brain(_NoModel(), mode, task.id, planned=False)
        except Exception:
            self.mode = old_mode
            raise
        self.brain = brain
        self.job = asyncio.ensure_future(self._instant_job(brain, intent, task.id, text))
        return task.id

    async def _instant_job(self, brain: Brain, intent, task_id: int, title: str) -> None:
        from palantiri import instant

        self.publish_tasks()
        try:
            async with asyncio.timeout(self.config.max_seconds):
                await self._wait_fresh()
                frame = self.ring.latest() or await self.ring.wait_for(lambda f: True, FIRST_FRAME_S)
                if frame is None:
                    self.stopped.add(task_id)
                    self.error("instant", "No screen frame yet: Palantiri needs Screen Recording to act.")
                    return
                ptr = self.pointer_px(frame, self.request_pointer) if self.request_pointer else None
                try:
                    lines = instant.plan(intent, frame.width, frame.height, ptr)
                except instant.InstantError as exc:
                    self.stopped.add(task_id)
                    self.error("instant", instant.failure_message(title[:80], str(exc)))
                    return
                self.publish_tasks()
                result = await brain.run_lines(lines, title=title)
            ok = [c for c in result.confirmed if c.endswith("(ok)") or c.endswith("simulated)")
                  or c.endswith("would ask user)")]
            if ok:
                self.tasks.note("instant: " + "; ".join(ok), task_id)
            if not (result.status == "done" and result.all_ok and len(ok) == len(lines)):
                self.stopped.add(task_id)
                self.error("instant", instant.failure_message(title[:80], self._why(result)))
        except TimeoutError:
            self.stopped.add(task_id)
            self.error("timeout", "Task exceeded its time limit")
        except asyncio.CancelledError:
            self.stopped.add(task_id)
            raise
        except Exception as exc:  # noqa: BLE001
            self._job_exception(exc, task_id)
        finally:
            self.tasks.done(task_id)
            if self.current_task == task_id:
                self.current_task = None
            self.publish_tasks()
            self.set_label(wire.LISTENING)

    @staticmethod
    def _why(result: RunResult) -> str:
        from palantiri import instant

        for c in result.confirmed:
            if "(error: " in c:
                return instant.friendly_reason(c.split("(error: ", 1)[1].rstrip(")"))
            if "(denied: " in c:
                return instant.friendly_reason(None, denied=True)
            if "(refused: guide" in c:
                return instant.friendly_reason("guide_mode")
        return "stopped"

    # -- answer.insert (5.12) --------------------------------------------------------------

    async def _on_insert(self, data: dict) -> None:
        import unicodedata

        from palantiri.grammar import MAX_TYPE, quote

        text = data.get("text")
        if not isinstance(text, str):
            raise BadEvent("insert")
        words = ["".join(c for c in w if unicodedata.category(c) not in ("Cc", "Cf")) for w in text.split()]
        clean = " ".join(w for w in words if w)
        if not clean or len(clean) > MAX_TYPE:
            raise BadEvent("insert")
        if self.busy:
            raise BadEvent("busy")
        self.check_mode(self.mode)
        brain = self._build_brain(_NoModel(), self.mode, None, planned=False)
        self.brain = brain
        self.job = asyncio.ensure_future(self._insert_job(brain, f"type {quote(clean)}"))

    async def _insert_job(self, brain: Brain, line: str) -> None:
        try:
            await self._wait_fresh()
            result = await brain.run_lines([line], title="Insert answer")
            if not (result.status == "done" and result.all_ok):
                self.error("insert", "Insert did not run")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", None)
            if code in ("agent_acting", "acting_lock"):
                self.error(code, str(exc))
            self.error("insert", "Insert did not run")
        finally:
            self.set_label(wire.LISTENING)

    # -- stopping (9.3) -------------------------------------------------------------------------

    async def full_stop(self, notify: bool = True) -> None:
        self.stopping = True
        try:
            self.stop_speaking()
            self._drop_audio()
            self.overflow = False
            self.fresh_after = self.clock.now()
            if self.brain is not None:
                self.brain.kill("stopped")
            me = asyncio.current_task()
            victims = [t for t in (self.transcribing, self.job) if t is not None and not t.done() and t is not me]
            for t in victims:
                t.cancel()
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_result(None)
            if victims:
                await asyncio.gather(*victims, return_exceptions=True)
            if self.current_task is not None:
                self.stopped.add(self.current_task)
                self.tasks.done(self.current_task)
                self.current_task = None
        finally:
            self.stopping = False
        if notify:
            self.set_label(wire.PAUSED)
            self.publish_tasks()

    async def close(self) -> None:
        if self.warmup is not None:
            self.warmup.cancel()
        try:
            await self._end_live()
            await self.full_stop(notify=False)
        finally:
            self._out.put_nowait(None)
            if self._writer is not None:
                try:
                    await asyncio.wait_for(self._writer, 1.0)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                    self._writer.cancel()


# --------------------------------------------------------------------------- brain bridges


class WireEvents(BrainEvents):
    def __init__(self, session: Session):
        self.s = session

    def next_cmd_id(self) -> str:
        self.s.serial += 1
        return wire.cmd_id(self.s.serial)

    def on_command_start(self, cmd, cmd_id, target, frame_seq) -> None:
        self.s.gating_cmd_id = cmd_id
        data: dict[str, Any] = {"cmd_id": cmd_id}
        if target is not None:
            data["target"] = target
            if frame_seq is not None:
                data["frame_seq"] = frame_seq
        self.s.emit("computer.safety.started", data)

    def on_safety_finished(self, cmd_id, verdict: Verdict) -> None:
        outcome = "block" if verdict.action == DENY else verdict.action
        self.s.emit("computer.safety.finished", {"cmd_id": cmd_id, "risk": verdict.risk, "outcome": outcome,
                                                 "reason": verdict.reason or None})

    def on_withdrawn(self, cmd_id) -> None:
        self.s.emit("computer.safety.finished", {"cmd_id": cmd_id, "withdrawn": True})

    def on_say(self, text: str) -> None:
        self.s.say(text)

    def on_tasks_changed(self) -> None:
        self.s.publish_tasks()

    def on_clock(self, marks: Marks) -> None:
        if marks.cmd_id.startswith("c_"):
            self.s.emit("clock.report", marks.report())

    def on_focus_moved(self, cmd_id, t) -> None:
        self.s.focus_move = (t, wire.cmd_serial(cmd_id))

    def on_scroll(self, t, dx, dy) -> None:
        self.s.last_scroll = (time.monotonic(), dx, dy)

    def pointer_px(self, frame):
        return self.s.pointer_px(frame)

    def frontmost_app(self):
        return self.s.frontmost_app()

    def focus_report(self):
        return self.s.focus_report()

    def frames_held(self):
        return self.s.frames_held


class WireSink:
    """Sends one gated line to the client and waits for its acknowledgement."""

    def __init__(self, session: Session, mode: str, scripted: bool):
        self.s = session
        self.mode = mode
        self.scripted = scripted

    async def _stale(self, cmd: Command, frame: Frame | None) -> bool:
        if frame is None or cmd.point is None or cmd.element is not None or cmd.verb in ("inspect", "scroll"):
            return False                     # a scroll moves whatever is there, changed screen or not
        newest = self.s.ring.latest()
        if newest is None or newest is frame or newest.seq == frame.seq:
            return False
        if self.s.clock.now() - frame.t <= STALE_AGE_S:
            return False
        if (newest.width, newest.height) != (frame.width, frame.height) or newest.display != frame.display:
            return True
        if newest.jpeg == frame.jpeg:
            return False
        xs = [cmd.x] + ([cmd.x2] if cmd.x2 is not None else [])
        ys = [cmd.y] + ([cmd.y2] if cmd.y2 is not None else [])
        box = (min(xs) - 8, min(ys) - 8, max(xs) + 9, max(ys) + 9)
        return await asyncio.to_thread(frame.region_differs, newest, *box)

    async def execute(self, cmd: Command, *, frame: Frame | None, fast: bool, cmd_id: str | None,
                      bypass: bool = False) -> ExecResult:
        s = self.s
        mode = s.mode
        if self.scripted and cmd.mutating and not (mode in ("dry-run", "guide")
                                                   or (mode == "background" and s.target_app)):
            return ExecResult(error="dry_run_only")
        if mode == "guide" and cmd.verb not in GUIDE_VERBS:
            return ExecResult(error="guide_mode: Guide never acts")
        if cmd.verb == "task":
            s.publish_tasks()
        if mode not in s.allowed:
            return ExecResult(error="mode_unavailable")
        if not bypass and await self._stale(cmd, frame):
            return ExecResult(error="stale_target")
        item: dict[str, Any] = {"cmd_id": cmd_id, "line": cmd.raw, "mode": mode}
        if frame is not None:
            item["seq"] = item["frame_seq"] = frame.seq
        if cmd.verb == "inspect":
            s.emit("ink.draw", {"shape": "rect", "params": {"x": cmd.x, "y": cmd.y, "w": cmd.w, "h": cmd.h},
                                "color": "#4285ff", "ttl_ms": 1200})
        if cmd.verb in MUTATING and cmd.verb != "copy" and mode != "guide":
            if cmd.element is not None:
                el = cmd.element
                item["target"] = {"x": el["x"] + el["w"] // 2, "y": el["y"] + el["h"] // 2,
                                  "display": frame.display if frame else 0}
            elif cmd.point is not None:
                item["target"] = {"x": cmd.x, "y": cmd.y, "display": frame.display if frame else 0}
        if cmd.verb == "copy":
            if frame is None:
                return ExecResult(error="bad_command: nothing to copy in that region")
            png = await asyncio.to_thread(_crop_png, frame, cmd.x, cmd.y, cmd.w, cmd.h)
            if png is None:
                return ExecResult(error="bad_command: nothing to copy in that region")
            item["image"] = png
        if cmd.element is not None and cmd.element_n is not None:
            if not cmd.table:
                return ExecResult(error="bad_command: no element table")
            item["element"] = {"table": cmd.table, "n": cmd.element_n}
            if fast:
                item["ax_only"] = True
        if cmd_id is None:
            return ExecResult(error="bad_command: no command id")
        s.set_label(wire.WORKING)
        if not bypass and (s.stopping or (s.brain is not None and s.brain._stopping())):
            return ExecResult(skipped=True, error="stopped_before_send")
        s.current_cmd_id = cmd_id
        reply = await s.request(cmd_id, "computer.commands", {"cmds": [item]}, ACK_TIMEOUT_S)
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            err = reply.get("error") if isinstance(reply, dict) else None
            return ExecResult(error=err if isinstance(err, str) and err else "no acknowledgement")
        newest = s.ring.latest()
        at = wire.finite_number(reply.get("at"))
        posted = newest.client_to_brain(at) if (newest is not None and at is not None) else s.clock.now()
        observed = reply.get("observed") if isinstance(reply.get("observed"), dict) else {}
        planned = observed.get("planned") if isinstance(observed.get("planned"), list) else []
        res = ExecResult(posted_t=posted, posted_client_t=at, events=[str(p) for p in planned],
                         opened_app=None)
        if cmd.verb == "copy" and mode != "dry-run" and not s.copied:
            s.copied = True
            s.say(COPY_NOTICE)
        return res


def _live_connect_error(exc: BaseException, backend) -> str:
    from palantiri.voice.endpoint import AZURE_REFUSED

    status = getattr(getattr(exc, "response", None), "status_code", None)
    if getattr(backend, "vendor", "") == "gemini":
        if status in (401, 403):
            return "Google refused the Gemini key. Check it in Settings › Models."
        if status == 404:
            return f"The Gemini Live model {getattr(backend, 'model', '')} was not found."
        log.info("live connect failed: %s", redact.one_line(exc, 200))
        text = redact.one_line(exc, 160)
        detail = f"HTTP {status}" if status else (text if "Gemini" in text else type(exc).__name__)
        return f"Live could not connect to Gemini ({detail})."
    azure = getattr(backend, "vendor", "") == "azure"
    if status in (401, 403):
        return AZURE_REFUSED if azure else "OpenAI refused the key. Check it in Settings › Models."
    if status == 404:
        return (f"The Live model {getattr(backend, 'model', '')} was not found"
                + (" on your Azure resource. Check the deployment name in Settings › Models." if azure else "."))
    where = "your Azure OpenAI resource" if azure else "OpenAI"
    detail = f"HTTP {status}" if status else type(exc).__name__
    log.info("live connect failed: %s", redact.one_line(exc, 200))
    return f"Live could not connect to {where} ({detail})."


def _missing_stt_message(exc) -> str:
    if getattr(exc, "vendor", "") == "azure":
        return ("Your Azure OpenAI resource has no transcribe model. Deploy gpt-4o-mini-transcribe in Azure AI "
                "Foundry, or type.")
    return "No key for OpenAI speech to text. Add it in Settings › Models. You can still type."


def _spoken_summary(summary: str) -> str:
    """What to say when a voice task ends done without a `say` line."""
    s = (summary or "").strip()
    if s == "answered":
        return ""
    if not s or s == "done" or s.startswith("verified complete by"):
        return "Done."
    return s


def _crop_png(frame: Frame, x: int, y: int, w: int, h: int) -> dict | None:
    l, t = max(0, x), max(0, y)
    r, b = min(frame.width, x + w), min(frame.height, y + h)
    if r - l < 2 or b - t < 2:
        return None
    img = frame.image().convert("RGB").crop((l, t, r, b))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return {"png": base64.b64encode(buf.getvalue()).decode(), "width": r - l, "height": b - t}
