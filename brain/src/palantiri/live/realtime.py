"""OpenAI Realtime: one WebSocket that hears the user, sees the screen and talks back.

Mic audio (24 kHz PCM16, exactly what the app sends) streams in with
`input_audio_buffer.append`; the server's VAD finds the turns, cancels its own
reply when the user talks over it, and answers right away. Screen frames go in
as `input_image` conversation items; only the newest `keep_images` stay in the
conversation, so the context does not fill with old screens. Function calls
come out on `response.output_item.done`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import ssl
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("palantiri.live")

DEFAULT_MODEL = "gpt-realtime-2.1"
MODELS = ("gpt-realtime-2.1", "gpt-realtime-2.1-mini")
TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
AUDIO_RATE = 24_000


class RealtimeError(RuntimeError):
    pass


@dataclass
class LiveEvent:
    """One thing that happened in the realtime session.

    kind: user_speech (active) | user_text (text, final, item) | agent_text (text) |
          agent_audio (audio, item) | response_started | response_done (cancelled) |
          tool_call (call_id, name, args) | error (text) | closed (text)
    """

    kind: str
    text: str = ""
    final: bool = False
    active: bool = False
    cancelled: bool = False
    item: str = ""
    audio: bytes = b""
    call_id: str = ""
    name: str = ""
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]


class OpenAIRealtime:
    max_fps = 0.5            # each image is a separate item, billed on every reply
    keep_images = 2

    def __init__(self, model: str = DEFAULT_MODEL, *, headers: dict[str, str],
                 base_url: str = "https://api.openai.com/v1", vendor: str = "openai", voice: str = "marin",
                 silence_ms: int = 300, speak: bool = True, transcribe: str | None = TRANSCRIBE_MODEL):
        if not headers:
            raise RealtimeError("no API key")
        self.model = model or DEFAULT_MODEL
        self.vendor = vendor
        self.name = f"{'azure' if vendor == 'azure' else 'openai'}-realtime:{self.model}"
        self._headers = dict(headers)
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.voice = voice
        self.silence_ms = silence_ms
        self.speak = speak
        self.transcribe = transcribe
        self._ws = None
        self._lock = asyncio.Lock()
        self._images: list[str] = []
        self._seq = 0
        self.frames_sent = 0

    # -- setup ---------------------------------------------------------------------

    def url(self) -> str:
        base = self.base_url
        if base.startswith("https://"):
            base = "wss://" + base[len("https://"):]
        elif base.startswith("http://"):
            base = "ws://" + base[len("http://"):]
        return f"{base}/realtime?{urlencode({'model': self.model})}"

    def modalities(self) -> list[str]:
        return ["audio"] if self.speak else ["text"]

    def session_update(self, instructions: str, tools: Sequence[Tool]) -> dict:
        audio_in: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": AUDIO_RATE},
            "turn_detection": {"type": "server_vad", "silence_duration_ms": self.silence_ms,
                               "create_response": True, "interrupt_response": True},
        }
        if self.transcribe:
            audio_in["transcription"] = {"model": self.transcribe}
        session: dict[str, Any] = {
            "type": "realtime",
            "instructions": instructions,
            "output_modalities": self.modalities(),
            "audio": {"input": audio_in,
                      "output": {"format": {"type": "audio/pcm", "rate": AUDIO_RATE}, "voice": self.voice}},
            "tools": [{"type": "function", "name": t.name, "description": t.description,
                       "parameters": t.parameters} for t in tools],
            "tool_choice": "auto",
        }
        return {"type": "session.update", "session": session}

    async def connect(self, instructions: str, tools: Sequence[Tool]) -> None:
        url = self.url()
        kw: dict[str, Any] = {"additional_headers": dict(self._headers),
                              "max_size": 16 << 20, "open_timeout": 10}
        if url.startswith("wss://"):
            try:
                import certifi

                kw["ssl"] = ssl.create_default_context(cafile=certifi.where())
            except ImportError:  # pragma: no cover - certifi comes with httpx
                kw["ssl"] = ssl.create_default_context()
        self._ws = await connect(url, **kw)
        self._images.clear()
        await self._send(self.session_update(instructions, tools))

    async def update_instructions(self, instructions: str) -> None:
        """New instructions for the running session (e.g. a memory was saved)."""
        await self._send({"type": "session.update", "session": {"type": "realtime", "instructions": instructions}})

    async def set_speak(self, speak: bool) -> None:
        if speak == self.speak:
            return
        self.speak = speak
        await self._send({"type": "session.update",
                          "session": {"type": "realtime", "output_modalities": self.modalities()}})

    # -- input -------------------------------------------------------------------------

    async def _send(self, payload: dict) -> None:
        ws = self._ws
        if ws is None:
            raise RealtimeError("not connected")
        async with self._lock:
            await ws.send(json.dumps(payload))

    async def send_audio(self, pcm: bytes) -> None:
        await self._send({"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()})

    async def send_image(self, jpeg: bytes, note: str = "") -> str:
        """Add one screen image (with an optional note before it); drop the oldest beyond `keep_images`."""
        self._seq += 1
        item_id = f"scr_{self._seq:06d}"
        content: list[dict[str, Any]] = []
        if note:
            content.append({"type": "input_text", "text": note})
        content.append({"type": "input_image",
                        "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()})
        await self._send({"type": "conversation.item.create",
                          "item": {"id": item_id, "type": "message", "role": "user", "content": content}})
        self._images.append(item_id)
        while len(self._images) > self.keep_images:
            old = self._images.pop(0)
            await self._send({"type": "conversation.item.delete", "item_id": old})
        self.frames_sent += 1
        return item_id

    async def send_note(self, text: str, *, respond: bool = True) -> None:
        """A text message from Palantiri itself (not the user); `respond` asks for a reply."""
        await self._send({"type": "conversation.item.create",
                          "item": {"type": "message", "role": "user",
                                   "content": [{"type": "input_text", "text": text}]}})
        if respond:
            await self._respond()

    async def send_tool_result(self, call_id: str, result: dict) -> None:
        await self._send({"type": "conversation.item.create",
                          "item": {"type": "function_call_output", "call_id": call_id,
                                   "output": json.dumps(result)}})
        await self._respond()

    async def _respond(self) -> None:
        """Ask for a reply now, or as soon as the one in progress ends: the model takes
        one response at a time, and a request made meanwhile is refused and lost."""
        if getattr(self, "_active", False):
            self._owed = True
            return
        self._owed = False
        await self._send({"type": "response.create"})

    async def cancel(self) -> None:
        """Stop the reply being made (harmless when there is none)."""
        await self._send({"type": "response.cancel"})

    async def truncate(self, item_id: str, audio_end_ms: int) -> None:
        """Tell the model the user heard only the first `audio_end_ms` of its reply."""
        await self._send({"type": "conversation.item.truncate", "item_id": item_id, "content_index": 0,
                          "audio_end_ms": max(0, int(audio_end_ms))})

    # -- output ------------------------------------------------------------------------

    async def events(self) -> AsyncIterator[LiveEvent]:
        ws = self._ws
        if ws is None:
            return
        while True:
            try:
                raw = await ws.recv()
            except ConnectionClosed as exc:
                yield LiveEvent("closed", text=f"{exc.rcvd.code if exc.rcvd else 1006}")
                return
            try:
                ev = json.loads(raw)
                kind = ev.get("type") if isinstance(ev, dict) else None
                if kind == "response.created":
                    self._active = True
                elif kind == "response.done":
                    self._active = False
                    if getattr(self, "_owed", False):
                        await self._respond()            # the reply held back while one was running
                elif kind == "error" and ((ev.get("error") or {}).get("code")
                                          == "conversation_already_has_active_response"):
                    # A reply started just before ours was asked for: ask again when it ends.
                    self._active = True
                    self._owed = True
            except (TypeError, ValueError):
                continue
            out = self.parse(ev)
            if out is not None:
                yield out

    @staticmethod
    def parse(ev: dict) -> LiveEvent | None:
        kind = ev.get("type", "")
        if kind == "response.output_audio.delta":
            try:
                audio = base64.b64decode(ev.get("delta") or "")
            except (ValueError, TypeError):
                return None
            return LiveEvent("agent_audio", audio=audio, item=str(ev.get("item_id") or ""))
        if kind in ("response.output_audio_transcript.delta", "response.output_text.delta"):
            return LiveEvent("agent_text", text=str(ev.get("delta") or ""))
        if kind == "conversation.item.input_audio_transcription.delta":
            return LiveEvent("user_text", text=str(ev.get("delta") or ""), item=str(ev.get("item_id") or ""))
        if kind == "conversation.item.input_audio_transcription.completed":
            return LiveEvent("user_text", text=str(ev.get("transcript") or ""), final=True,
                             item=str(ev.get("item_id") or ""))
        if kind == "input_audio_buffer.speech_started":
            return LiveEvent("user_speech", active=True)
        if kind == "input_audio_buffer.speech_stopped":
            return LiveEvent("user_speech", active=False)
        if kind == "response.created":
            return LiveEvent("response_started")
        if kind == "response.output_item.done":
            item = ev.get("item") or {}
            # A call cut off by the user still ends its argument stream: only completed calls run.
            if item.get("type") != "function_call" or item.get("status", "completed") != "completed":
                return None
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = None
            if not isinstance(args, dict):
                args = {"_bad": True}
            return LiveEvent("tool_call", call_id=str(item.get("call_id") or ""), name=str(item.get("name") or ""),
                             args=args)
        if kind == "response.done":
            resp = ev.get("response") or {}
            return LiveEvent("response_done", cancelled=resp.get("status") == "cancelled")
        if kind == "error":
            err = ev.get("error") or {}
            return LiveEvent("error", text=str(err.get("code") or err.get("type") or "error"),
                             name=str(err.get("message") or "")[:200])
        return None

    async def close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001 - already gone
                pass
