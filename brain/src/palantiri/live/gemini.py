"""Gemini Live: the second Live backend, next to OpenAI Realtime.

Same contract as `OpenAIRealtime` (LiveAgent drives either one): mic audio in,
screen frames in, `LiveEvent`s out, tool results back.

* Audio: the app's 24 kHz PCM16 is resampled to the 16 kHz Gemini expects and
  sent as `realtimeInput.audio`. Gemini answers with 24 kHz PCM16, which is
  exactly what kind-3 voice frames carry.
* Screen: `realtimeInput.video` JPEGs, at most 1 per second (Gemini's cap).
  The element table travels as a non-final `clientContent` turn, only between
  replies (a `clientContent` message interrupts a reply).
* Turns: Gemini's own voice activity detection; `interrupted` is the user
  talking over the reply, `turnComplete` ends it. Input and output
  transcriptions become live.transcript.
* Tools: `toolCall.functionCalls` -> tool_call; results go back as
  `toolResponse.functionResponses`.
* Long sessions: context window compression, and session resumption with the
  latest handle when the server sends `goAway` or the socket drops.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import ssl
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from palantiri.live.realtime import LiveEvent, RealtimeError, Tool
from palantiri.voice.audio import resample

log = logging.getLogger("palantiri.live")

DEFAULT_MODEL = "gemini-4-live"
MODELS = ("gemini-4-live", "gemini-3.5-flash-live")
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
IN_RATE = 16_000            # what Gemini Live listens at
APP_RATE = 24_000           # what the app sends (wire.AUDIO_RATE)
HANDLE_TTL_S = 2 * 60 * 60  # a resumption handle is valid for 2 hours
SETUP_TIMEOUT_S = 60.0
MAX_RECONNECTS = 1000
# Gemini's prebuilt voices nearest to Palantiri's OpenAI voice names.
VOICES = {"marin": "Aoede", "cedar": "Charon", "alloy": "Kore", "ash": "Puck", "ballad": "Leda",
          "coral": "Aoede", "echo": "Fenrir", "sage": "Kore", "shimmer": "Zephyr", "verse": "Orus"}


def ws_url(base_url: str = DEFAULT_BASE_URL) -> str:
    """The BidiGenerateContent WebSocket URL for a Gemini REST base URL."""
    parts = urlsplit(base_url or DEFAULT_BASE_URL)
    if parts.scheme in ("ws", "wss") and "BidiGenerateContent" in parts.path:
        return base_url
    scheme = "ws" if parts.scheme in ("http", "ws") else "wss"
    host = parts.netloc or "generativelanguage.googleapis.com"
    segs = [s for s in parts.path.split("/") if s]
    version = segs[0] if segs and segs[0].startswith("v") else "v1beta"
    return f"{scheme}://{host}/ws/google.ai.generativelanguage.{version}.GenerativeService.BidiGenerateContent"


class GeminiLive:
    max_fps = 1.0
    keep_images = 0
    coordinate_space = "norm1000"   # Gemini points on a 0-1000 grid
    vendor = "gemini"

    def __init__(self, model: str = DEFAULT_MODEL, *, api_key: str, base_url: str = DEFAULT_BASE_URL,
                 voice: str = "marin", silence_ms: int | None = 300, speak: bool = True,
                 media_resolution: str | None = "MEDIA_RESOLUTION_LOW"):
        if not api_key:
            raise RealtimeError("no Gemini API key (set GEMINI_API_KEY)")
        self.model = (model or DEFAULT_MODEL).removeprefix("models/")
        self.name = f"gemini-live:{self.model}"
        self._key = api_key
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.voice = VOICES.get(voice, voice if voice and voice[0].isupper() else "Aoede")
        self.silence_ms = silence_ms
        self.speak = speak
        self.media_resolution = media_resolution
        self._ws = None
        self._lock = asyncio.Lock()
        self._instructions = ""
        self._tools: list[Tool] = []
        self._handle: str | None = None
        self._handle_at = 0.0
        self._go_away = False
        self._closed = False
        self._rotating = False
        self.reconnects = 0
        self._last_frame = -1e9
        self._note_sent = ""
        self._names: dict[str, str] = {}      # tool call id -> name (toolResponse needs both)
        # event mapping state
        self._responding = False
        self._turn = 0
        self._user_item = ""
        self._user_text = ""
        self.frames_sent = 0

    # -- setup ---------------------------------------------------------------------

    def url(self) -> str:
        return ws_url(self.base_url)

    def setup_message(self, instructions: str, tools: Sequence[Tool], handle: str | None = None) -> dict:
        gen: dict[str, Any] = {"responseModalities": ["AUDIO"] if self.speak else ["TEXT"]}
        if self.speak:
            gen["speechConfig"] = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}}
        if self.media_resolution:
            gen["mediaResolution"] = self.media_resolution
        setup: dict[str, Any] = {"model": f"models/{self.model}", "generationConfig": gen}
        if instructions:
            setup["systemInstruction"] = {"parts": [{"text": instructions}]}
        if tools:
            setup["tools"] = [{"functionDeclarations": [
                {"name": t.name, "description": t.description,
                 **({"parameters": t.parameters} if t.parameters.get("properties") else {})}
                for t in tools]}]
        if self.speak:
            setup["outputAudioTranscription"] = {}
        setup["inputAudioTranscription"] = {}
        rt: dict[str, Any] = {"activityHandling": "START_OF_ACTIVITY_INTERRUPTS"}
        if self.silence_ms is not None:
            rt["automaticActivityDetection"] = {"silenceDurationMs": int(self.silence_ms)}
        setup["realtimeInputConfig"] = rt
        setup["contextWindowCompression"] = {"slidingWindow": {}}
        setup["sessionResumption"] = {"handle": handle} if handle else {}
        return {"setup": setup}

    def _valid_handle(self) -> str | None:
        if self._handle and time.monotonic() - self._handle_at < HANDLE_TTL_S:
            return self._handle
        return None

    async def _open(self) -> None:
        url = self.url()
        kw: dict[str, Any] = {"additional_headers": {"x-goog-api-key": self._key}, "max_size": 16 << 20,
                              "open_timeout": 10}
        if url.startswith("wss://"):
            try:
                import certifi

                kw["ssl"] = ssl.create_default_context(cafile=certifi.where())
            except ImportError:  # pragma: no cover - certifi comes with httpx
                kw["ssl"] = ssl.create_default_context()
        ws = await connect(url, **kw)
        try:
            await ws.send(json.dumps(self.setup_message(self._instructions, self._tools, self._valid_handle())))
            await self._await_setup(ws)
        except BaseException:
            await ws.close()
            raise
        self._ws = ws
        self._go_away = False
        self._note_sent = ""

    async def _await_setup(self, ws) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + SETUP_TIMEOUT_S
        while True:
            left = end - loop.time()
            if left <= 0:
                raise RealtimeError("Gemini Live setup timed out")
            try:
                raw = await asyncio.wait_for(ws.recv(), left)
            except TimeoutError:
                raise RealtimeError("Gemini Live setup timed out") from None
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd else 1006
                reason = (exc.rcvd.reason if exc.rcvd else "") or ""
                raise RealtimeError(f"Gemini Live closed during setup (code={code}"
                                    + (f", reason={reason[:200]}" if reason else "") + ")") from None
            msg = _decode(raw)
            if msg is None:
                continue
            self._control(msg)
            if "error" in msg:
                err = msg["error"] if isinstance(msg["error"], dict) else {}
                raise RealtimeError(f"Gemini Live setup error: {err.get('status') or err.get('code') or 'unknown'}")
            if "setupComplete" in msg:
                return

    async def connect(self, instructions: str, tools: Sequence[Tool]) -> None:
        self._instructions, self._tools = instructions, list(tools)
        self._closed = False
        await self._open()

    async def set_speak(self, speak: bool) -> None:
        """Gemini fixes the reply modality at setup: reconnect (resuming the session) to change it."""
        if speak == self.speak:
            return
        self.speak = speak
        if self._ws is not None:
            await self._rotate()

    # -- input -------------------------------------------------------------------------

    async def _send(self, payload: dict) -> None:
        if self._ws is None and self._rotating:
            for _ in range(50):                   # a resumption is under way: wait for it
                await asyncio.sleep(0.1)
                if self._ws is not None or self._closed:
                    break
        ws = self._ws
        if ws is None:
            raise RealtimeError("not connected")
        async with self._lock:
            await ws.send(json.dumps(payload))

    async def send_audio(self, pcm: bytes) -> None:
        if not pcm:
            return
        pcm = pcm[: len(pcm) // 2 * 2]
        chunk = resample(pcm, APP_RATE, IN_RATE)
        await self._send({"realtimeInput": {"audio": {"mimeType": f"audio/pcm;rate={IN_RATE}",
                                                      "data": base64.b64encode(chunk).decode()}}})

    async def send_image(self, jpeg: bytes, note: str = "") -> str:
        """One screen frame; a frame sooner than 1 s after the last waits for its slot (Gemini's cap)."""
        wait = 1.0 / self.max_fps - (time.monotonic() - self._last_frame)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_frame = time.monotonic()
        await self._send({"realtimeInput": {"video": {"mimeType": "image/jpeg",
                                                      "data": base64.b64encode(jpeg).decode()}}})
        self.frames_sent += 1
        # The note (size and element table) is context: sent between replies only, and only when it changed.
        if note and note != self._note_sent and not self._responding:
            self._note_sent = note
            await self._send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": note}]}],
                                                "turnComplete": False}})
        return f"frame_{self.frames_sent:06d}"

    async def send_note(self, text: str, *, respond: bool = True) -> None:
        await self._send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}],
                                            "turnComplete": respond}})

    async def send_tool_result(self, call_id: str, result: dict) -> None:
        name = self._names.pop(call_id, "")
        await self._send({"toolResponse": {"functionResponses": [{"id": call_id, "name": name,
                                                                  "response": result}]}})

    async def cancel(self) -> None:
        """Stop the reply being made: an empty clientContent interrupts generation."""
        if self._responding:
            await self._send({"clientContent": {"turns": [], "turnComplete": False}})

    async def truncate(self, item_id: str, audio_end_ms: int) -> None:
        """Gemini tracks what was heard itself (START_OF_ACTIVITY_INTERRUPTS): nothing to send."""
        return

    # -- output ------------------------------------------------------------------------

    def _control(self, msg: dict) -> None:
        upd = msg.get("sessionResumptionUpdate")
        if isinstance(upd, dict) and upd.get("resumable", True):
            handle = upd.get("newHandle")
            if isinstance(handle, str) and handle:
                self._handle, self._handle_at = handle, time.monotonic()
        if isinstance(msg.get("goAway"), dict):
            self._go_away = True

    async def _rotate(self) -> bool:
        """A new socket that resumes the session with the latest handle."""
        if self._closed or self.reconnects >= MAX_RECONNECTS:
            return False
        self._rotating = True
        old, self._ws = self._ws, None
        try:
            if old is not None:
                try:
                    await old.close()
                except Exception:  # noqa: BLE001 - already gone
                    pass
            self.reconnects += 1
            self._responding = False
            await self._open()
            return True
        except Exception as exc:  # noqa: BLE001
            log.info("gemini live resume failed: %s", type(exc).__name__)
            return False
        finally:
            self._rotating = False

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            if self._go_away and self._valid_handle() and not self._responding:
                if not await self._rotate():
                    yield LiveEvent("closed", text="resume failed")
                    return
            ws = self._ws
            if ws is None:
                if self._rotating:
                    await asyncio.sleep(0.05)
                    continue
                return
            try:
                raw = await ws.recv()
            except ConnectionClosed as exc:
                if self._ws is not ws:          # replaced on purpose (set_speak, goAway)
                    continue
                if not self._closed and self._valid_handle() and await self._rotate():
                    continue
                yield LiveEvent("closed", text=f"{exc.rcvd.code if exc.rcvd else 1006}")
                return
            msg = _decode(raw)
            if msg is None:
                continue
            self._control(msg)
            for out in self.parse(msg):
                yield out

    def parse(self, msg: dict) -> list[LiveEvent]:
        """One server message as LiveEvents (in the order LiveAgent expects)."""
        out: list[LiveEvent] = []
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            out.append(LiveEvent("error", text=str(err.get("status") or err.get("code") or "error"),
                                 name=str(err.get("message") or "")[:200]))
            return out
        va = msg.get("voiceActivity")
        if isinstance(va, dict):
            active = str(va.get("type") or va.get("voiceActivityType") or "").endswith("START")
            out += self._user_activity(active)
        sc = msg.get("serverContent")
        if isinstance(sc, dict):
            tx = sc.get("inputTranscription")
            if isinstance(tx, dict) and tx.get("text"):
                if not self._user_item:
                    out += self._user_activity(True)
                self._user_text += str(tx["text"])
                out.append(LiveEvent("user_text", text=str(tx["text"]), item=self._user_item))
                if tx.get("finished"):
                    out += self._user_done()
            if sc.get("interrupted"):
                # The user talked over the reply: Gemini has already stopped it.
                out += self._user_activity(True)
                if self._responding:
                    self._responding = False
                    out.append(LiveEvent("response_done", cancelled=True))
            turn = sc.get("modelTurn")
            if isinstance(turn, dict) and not sc.get("interrupted"):
                for part in turn.get("parts") or []:
                    if not isinstance(part, dict) or part.get("thought"):
                        continue
                    inline = part.get("inlineData")
                    text = part.get("text")
                    if (isinstance(inline, dict) and inline.get("data")) or text:
                        out += self._start_reply()
                    if isinstance(inline, dict) and inline.get("data"):
                        try:
                            audio = base64.b64decode(inline["data"])
                        except (ValueError, TypeError):
                            audio = b""
                        if audio:
                            out.append(LiveEvent("agent_audio", audio=audio, item=f"turn_{self._turn}"))
                    if text and not self.speak:
                        out.append(LiveEvent("agent_text", text=str(text)))
            otx = sc.get("outputTranscription")
            if isinstance(otx, dict) and otx.get("text") and not sc.get("interrupted"):
                out += self._start_reply()
                out.append(LiveEvent("agent_text", text=str(otx["text"])))
            if sc.get("turnComplete") and sc.get("interactionStatus") != "IN_PROGRESS":
                out += self._user_done()
                if self._responding:
                    self._responding = False
                    out.append(LiveEvent("response_done", cancelled=False))
        call = msg.get("toolCall")
        if isinstance(call, dict):
            out += self._user_done()
            for fc in call.get("functionCalls") or []:
                if not isinstance(fc, dict):
                    continue
                cid = str(fc.get("id") or "")
                name = str(fc.get("name") or "")
                args = fc.get("args")
                if args is None:
                    args = {}
                if not isinstance(args, dict):
                    args = {"_bad": True}
                if cid:
                    self._names[cid] = name
                out.append(LiveEvent("tool_call", call_id=cid, name=name, args=args))
        return out

    def _user_activity(self, active: bool) -> list[LiveEvent]:
        if active:
            if self._user_item:
                return []
            self._turn += 1
            self._user_item = f"user_{self._turn}"
            self._user_text = ""
            return [LiveEvent("user_speech", active=True)]
        return self._user_done()

    def _user_done(self) -> list[LiveEvent]:
        if not self._user_item:
            return []
        item, text = self._user_item, self._user_text
        self._user_item, self._user_text = "", ""
        return [LiveEvent("user_speech", active=False), LiveEvent("user_text", text=text, final=True, item=item)]

    def _start_reply(self) -> list[LiveEvent]:
        if self._responding:
            return []
        self._responding = True
        out = self._user_done()
        self._turn += 1
        return [*out, LiveEvent("response_started")]

    async def close(self) -> None:
        self._closed = True
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001 - already gone
                pass


def _decode(raw: Any) -> dict | None:
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return msg if isinstance(msg, dict) else None
