"""Live on models that hear audio natively but are not realtime models.

Some chat models take audio as input (for example GPT 6.3 Astra, or the
gpt-*-audio models) through the ordinary chat API, but cannot run the realtime
WebSocket protocol. `AudioChatLive` gives them the same Live: speech is found on
this Mac (`EnergyVAD`), each finished utterance goes to the model as audio with
the newest screen, and the model answers and acts with the same tools. It
yields the same `LiveEvent`s as `OpenAIRealtime`, so `LiveAgent` drives it
unchanged. Replies come after the user stops talking instead of while they talk.

`supports_audio` finds out whether a model takes audio input with one tiny
request (a quarter second of silence) and remembers the answer on this Mac.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import time
import wave
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

import httpx

from palantiri.live.realtime import LiveEvent, Tool
from palantiri.voice.vad import EnergyVAD

log = logging.getLogger("palantiri.live")

RATE = 24_000
MAX_STEPS = 8                  # model calls per turn (each tool round is one)
KEEP_AUDIO = 2                 # recent spoken turns kept as audio; older ones become a placeholder
NOT_CHAT = ("realtime", "tts", "transcribe", "whisper", "embedding", "dall-e", "image", "sora", "moderation",
            "search", "instruct", "davinci", "babbage")


def wav(pcm: bytes, rate: int = RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


_REALTIME = __import__("re").compile(r"realtime|(^|[-_ .])live([-_ .]|$)")


def is_realtime(model: str) -> bool:
    """Realtime (WebSocket) models: gpt-realtime-*, gpt-live-*, *-live, ... by name."""
    return bool(_REALTIME.search((model or "").lower()))


# -- does a model hear audio? -------------------------------------------------------------

def _cache_path() -> Path:
    override = os.environ.get("PALANTIRI_AUDIO_MODELS_FILE")
    if override:
        return Path(override).expanduser()
    mem = os.environ.get("PALANTIRI_MEMORY_FILE")
    base = Path(mem).expanduser().parent if mem else Path.home() / "Library" / "Application Support" / "Palantiri"
    return base / "audio-models.json"


def _cache() -> dict[str, Any]:
    try:
        data = json.loads(_cache_path().read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(key: str, ok: bool, api: str = "chat", soon: bool = False) -> None:
    data = _cache()
    data[key] = {"audio": ok, "t": time.time(), "api": api, **({"soon": True} if soon else {})}
    p = _cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except OSError:
        pass


def _key(base_url: str, model: str) -> str:
    return f"{base_url.rstrip('/')}|{model}"


def audio_api(base_url: str, model: str) -> str:
    """Which API the model hears audio through: "chat" (Chat Completions) or "responses"."""
    known = _cache().get(_key(base_url, model))
    return str(known.get("api") or "chat") if isinstance(known, dict) else "chat"


async def supports_audio(client: httpx.AsyncClient, base_url: str, headers: dict[str, str], model: str,
                         *, max_age_s: float = 7 * 86400) -> bool | None:
    """True / False once known (a week; a day for "not available yet"), None when it could not be told.
    Tries the Chat Completions API, then the Responses API (newer models hear audio there)."""
    key = _key(base_url, model)
    known = _cache().get(key)
    if isinstance(known, dict):
        age = time.time() - float(known.get("t") or 0)
        if age < (86400 if known.get("soon") else max_age_s):
            return bool(known.get("audio"))
    base = base_url.rstrip("/")
    silence = base64.b64encode(wav(b"\x00\x00" * (RATE // 4))).decode()
    chat = {"model": model, "max_completion_tokens": 16, "messages": [{"role": "user", "content": [
        {"type": "text", "text": "Reply with OK."},
        {"type": "input_audio", "input_audio": {"data": silence, "format": "wav"}}]}]}
    resp = {"model": model, "max_output_tokens": 16, "input": [{"role": "user", "content": [
        {"type": "input_text", "text": "Reply with OK."},
        {"type": "input_audio", "input_audio": {"data": silence, "format": "wav"}}]}]}
    try:
        r = await client.post(f"{base}/chat/completions", json=chat, headers=headers, timeout=15)
        if r.status_code == 200:
            _remember(key, True, "chat")
            return True
        if r.status_code not in (400, 404, 415, 422):
            return None                       # throttled, auth or server trouble: try again later
        r = await client.post(f"{base}/responses", json=resp, headers=headers, timeout=15)
    except httpx.HTTPError:
        return None
    if r.status_code == 200:
        _remember(key, True, "responses")
        return True
    if r.status_code in (400, 404, 415, 422):
        # "audio_input_unavailable": the model hears audio but not here yet; check again tomorrow.
        _remember(key, False, soon="audio_input_unavailable" in r.text)
        return False
    return None


async def realtime_ok(base_url: str, headers: dict[str, str], model: str, *, max_age_s: float = 7 * 86400) -> bool:
    """Whether the realtime connection accepts this model (a test connection, remembered)."""
    key = "rt2|" + _key(base_url, model)   # rt2: the first message is checked too (rt| was the handshake only)
    known = _cache().get(key)
    if isinstance(known, dict) and time.time() - float(known.get("t") or 0) < max_age_s:
        return bool(known.get("audio"))
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus

    base = base_url.rstrip("/")
    url = ("wss://" + base[8:] if base.startswith("https://") else base) + f"/realtime?model={model}"
    kw: dict[str, Any] = {"additional_headers": dict(headers), "open_timeout": 8}
    if url.startswith("wss://"):
        import ssl

        try:
            import certifi

            kw["ssl"] = ssl.create_default_context(cafile=certifi.where())
        except ImportError:  # pragma: no cover
            kw["ssl"] = ssl.create_default_context()
    from websockets.exceptions import ConnectionClosed

    try:
        ws = await connect(url, **kw)
        try:
            # OpenAI accepts any name, then sends an error (invalid_model) and closes.
            first = await asyncio.wait_for(ws.recv(), 5)
            event = json.loads(first) if isinstance(first, str) else {}
            ok = event.get("type") != "error"
        except ConnectionClosed:
            ok = False
        except asyncio.TimeoutError:
            ok = True                    # no word either way: the connection itself worked
        finally:
            await ws.close()
    except InvalidStatus:
        ok = False                       # refused: not a realtime model here
    except Exception:  # noqa: BLE001 - network trouble: assume it works, check again next time
        return True
    _remember(key, ok)
    return ok


async def hears_audio(base_url: str, headers: dict[str, str], model: str) -> bool:
    """Whether Live should run this model turn by turn: it is not a realtime model
    (by name or by its deployment's model) and it was confirmed to take audio."""
    if is_realtime(model):
        return False
    async with httpx.AsyncClient() as client:
        return bool(await supports_audio(client, base_url, headers, model))


async def audio_models(base_url: str, headers: dict[str, str], candidates: Sequence[str]) -> list[str]:
    """The candidates that take audio input, in order (checked a few at a time)."""
    names = [m for m in dict.fromkeys(candidates) if m and not any(w in m.lower() for w in NOT_CHAT)]
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient() as client:
        async def check(m: str) -> bool:
            async with sem:
                return bool(await supports_audio(client, base_url, headers, m))
        found = await asyncio.gather(*(check(m) for m in names[:40]), return_exceptions=True)
    return [m for m, ok in zip(names, found) if ok is True]


# -- writing down what was said, for models that do not hear audio -------------------------

TRANSCRIBE_PROMPT = ("You are a transcriber. Write down exactly what the speaker says, word for word, in the "
                     "language they speak, with normal punctuation. Output only their words: no quotes, no "
                     "comments, no answer. If there is no speech, output nothing.")


class RealtimeTranscriber:
    """Speech to text through a realtime model (e.g. gpt-realtime-2.1), for a resource
    with no transcription deployment. One connection is kept open; each utterance is
    an out-of-band response, so nothing piles up in a conversation."""

    def __init__(self, deployment: str, *, base_url: str, headers: dict[str, str]):
        self.deployment = deployment
        base = base_url.rstrip("/")
        base = "wss://" + base[len("https://"):] if base.startswith("https://") else base
        self.url = f"{base}/realtime?model={deployment}"
        self.headers = dict(headers)
        self.name = f"realtime-transcriber:{deployment}"
        self._ws = None
        self._lock = asyncio.Lock()

    async def _open(self):
        from websockets.asyncio.client import connect

        kw: dict[str, Any] = {"additional_headers": self.headers, "max_size": 16 << 20, "open_timeout": 10}
        if self.url.startswith("wss://"):
            import ssl

            try:
                import certifi

                kw["ssl"] = ssl.create_default_context(cafile=certifi.where())
            except ImportError:  # pragma: no cover
                kw["ssl"] = ssl.create_default_context()
        ws = await connect(self.url, **kw)
        await ws.send(json.dumps({"type": "session.update", "session": {
            "type": "realtime", "output_modalities": ["text"], "instructions": TRANSCRIBE_PROMPT,
            "audio": {"input": {"format": {"type": "audio/pcm", "rate": RATE}, "turn_detection": None}}}}))
        return ws

    async def transcribe(self, pcm: bytes, rate: int = RATE) -> str:
        async with self._lock:
            for attempt in range(2):
                try:
                    if self._ws is None:
                        self._ws = await self._open()
                    return await self._once(pcm)
                except Exception:  # noqa: BLE001 - a dropped connection: open a new one, once
                    if self._ws is not None:
                        try:
                            await self._ws.close()
                        except Exception:  # noqa: BLE001
                            pass
                    self._ws = None
                    if attempt:
                        raise
        return ""

    async def _once(self, pcm: bytes) -> str:
        ws = self._ws
        await ws.send(json.dumps({"type": "response.create", "response": {
            "conversation": "none", "output_modalities": ["text"], "instructions": TRANSCRIBE_PROMPT,
            "input": [{"type": "message", "role": "user",
                       "content": [{"type": "input_audio", "audio": base64.b64encode(pcm).decode()}]}]}}))
        out: list[str] = []
        while True:
            ev = json.loads(await asyncio.wait_for(ws.recv(), 20))
            kind = ev.get("type", "")
            if kind in ("response.output_text.delta", "response.text.delta", "response.output_audio_transcript.delta"):
                out.append(str(ev.get("delta") or ""))
            elif kind == "response.done":
                return "".join(out).strip()
            elif kind == "error":
                raise RuntimeError(str((ev.get("error") or {}).get("message") or "transcriber error")[:160])

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass
            self._ws = None


# -- Live on such a model --------------------------------------------------------------------

class AudioChatLive:
    """A Live backend over the chat API for audio-capable, non-realtime models."""

    max_fps = 0.5
    coordinate_space = "pixels"

    def __init__(self, model: str, *, base_url: str, headers: dict[str, str], vendor: str = "openai",
                 voice: str = "marin", speak: bool = True, silence_ms: int = 600, transport=None,
                 api: str = "chat", transcriber=None):
        self.model = model
        self.vendor = vendor
        self.base_url = base_url.rstrip("/")
        self._headers = dict(headers)
        self.name = f"{'azure' if vendor == 'azure' else 'openai'}-audio:{model}"
        self.voice = voice
        self.speak = speak
        self.vad = EnergyVAD(rate=RATE, hangover_ms=max(300, silence_ms))
        self.instructions = ""
        self.tools: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self._image: tuple[bytes, str] | None = None
        self._q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._turn: asyncio.Task | None = None
        self._results: dict[str, dict] = {}
        self._waiting: set[str] = set()
        self._results_in = asyncio.Event()
        self._audio_out: bool | None = None   # None: not tried; False: the model cannot speak
        self._client: httpx.AsyncClient | None = None
        self._transport = transport               # tests: a fake model server
        self.api = api                            # "chat" | "responses"
        # A model that does not hear audio gets the user's words as text, written
        # down first by `transcriber` (a cloud speech-to-text model).
        self.transcriber = transcriber
        if transcriber is not None:
            self.name = f"{'azure' if vendor == 'azure' else 'openai'}-chat:{model}"
        self._previous: str | None = None         # Responses API: the conversation so far, on the server
        self._fresh: list[dict[str, Any]] = []    # Responses API: input items not yet sent
        self._quick: bool | None = None           # Responses API: minimal reasoning accepted?
        self._seq = 0
        self.frames_sent = 0

    # -- setup -----------------------------------------------------------------------------

    async def connect(self, instructions: str, tools: Sequence[Tool]) -> None:
        self.instructions = instructions
        self.tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                        "parameters": t.parameters}} for t in tools]
        self._client = httpx.AsyncClient(timeout=60, transport=self._transport)
        warm = getattr(self.transcriber, "warm", None)
        if warm is not None:
            self._warming = asyncio.ensure_future(warm())    # load the transcriber before the first words

    async def update_instructions(self, instructions: str) -> None:
        self.instructions = instructions

    async def set_speak(self, speak: bool) -> None:
        self.speak = speak

    async def close(self) -> None:
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        close = getattr(self.transcriber, "close", None)
        if close is not None:
            try:
                await close()
            except Exception:  # noqa: BLE001
                pass
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        await self._q.put(LiveEvent("closed", text="1000"))

    # -- input ------------------------------------------------------------------------------

    async def send_audio(self, pcm: bytes) -> None:
        for ev in self.vad.feed(pcm, emit_speech=False):
            if ev.kind == "start":
                await self._q.put(LiveEvent("user_speech", active=True))
                await self.cancel()                       # talking over it stops the reply
            elif ev.kind == "end":
                await self._q.put(LiveEvent("user_speech", active=False))
                if self.transcriber is not None:
                    self._hearing = asyncio.ensure_future(self._transcribe_then_start(ev.pcm))
                else:
                    data = base64.b64encode(wav(ev.pcm)).decode()
                    self._start([{"type": "input_audio", "input_audio": {"data": data, "format": "wav"}}])

    async def _transcribe_then_start(self, pcm: bytes) -> None:
        try:
            text = (await self.transcriber.transcribe(pcm, RATE)).strip()
        except Exception as exc:  # noqa: BLE001 - reported; Live carries on
            log.info("live transcription failed: %s", str(exc)[:160])
            await self._q.put(LiveEvent("error", text="transcription_failed", name=str(exc)[:160]))
            return
        if not text:
            return                                        # a noise, not words
        await self._q.put(LiveEvent("user_text", text=text, final=True, item=f"u{self._seq}"))
        self._start([{"type": "text", "text": text}])

    async def send_image(self, jpeg: bytes, note: str = "") -> str:
        self._image = (jpeg, note)                         # only the newest screen goes with a request
        self._seq += 1
        self.frames_sent += 1
        return f"scr_{self._seq:06d}"

    async def send_note(self, text: str, *, respond: bool = True) -> None:
        content = [{"type": "text", "text": text}]
        if respond:
            self._start(content)
        else:
            self.history.append({"role": "user", "content": content})

    async def send_tool_result(self, call_id: str, result: dict) -> None:
        self._results[call_id] = result
        if self._waiting and self._waiting <= set(self._results):
            self._results_in.set()

    async def cancel(self) -> None:
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()

    async def truncate(self, item_id: str, audio_end_ms: int) -> None:
        return None                                        # replies are whole messages here

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self._q.get()
            yield ev
            if ev.kind == "closed":
                return

    # -- a turn ----------------------------------------------------------------------------

    def _start(self, content: list[dict[str, Any]]) -> None:
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        self.history.append({"role": "user", "content": content})
        if self.api == "responses":
            parts = [{"type": "input_text", "text": p["text"]} if p.get("type") == "text" else p for p in content]
            self._fresh.append({"role": "user", "content": parts})
        self._forget_old_audio()
        self._turn = asyncio.ensure_future(self._run())

    def _forget_old_audio(self) -> None:
        spoken = [m for m in self.history if m["role"] == "user" and isinstance(m.get("content"), list)
                  and any(p.get("type") == "input_audio" for p in m["content"])]
        for m in spoken[:-KEEP_AUDIO]:
            m["content"] = [{"type": "text", "text": "(an earlier spoken request)"}]

    def _messages(self) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = [{"role": "system", "content": self.instructions}, *self.history[-40:]]
        if self._image is not None:
            jpeg, note = self._image
            msgs.append({"role": "user", "content": [
                {"type": "text", "text": note or "[Palantiri] The screen now."},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}]})
        return msgs

    async def _respond_call(self) -> dict[str, Any]:
        """One Responses API call; returns a chat-shaped message (content, tool_calls)."""
        assert self._client is not None
        items = list(self._fresh)
        self._fresh = []
        if self._image is not None:
            jpeg, note = self._image
            items.append({"role": "user", "content": [
                {"type": "input_text", "text": note or "[Palantiri] The screen now."},
                {"type": "input_image", "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}]})
        body: dict[str, Any] = {"model": self.model, "instructions": self.instructions, "input": items,
                                "tools": [{"type": "function", **t["function"]} for t in self.tools]}
        if self._previous:
            body["previous_response_id"] = self._previous
        if self._quick is not False:
            body["reasoning"] = {"effort": "minimal"}       # Live answers fast; refused: the model's default
        r = await self._client.post(f"{self.base_url}/responses", json=body, headers=self._headers)
        if r.status_code == 400 and "reasoning" in body and "reasoning" in r.text:
            self._quick = False
            body.pop("reasoning")
            r = await self._client.post(f"{self.base_url}/responses", json=body, headers=self._headers)
        elif r.status_code == 200 and self._quick is None and "reasoning" in body:
            self._quick = True
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code}: {r.text[:800]}")
        data = r.json()
        self._previous = data.get("id") or self._previous
        text, calls = [], []
        for out in data.get("output") or []:
            if out.get("type") == "message":
                text += [c.get("text", "") for c in out.get("content") or [] if c.get("type") == "output_text"]
            elif out.get("type") == "function_call":
                calls.append({"id": out.get("call_id", ""), "type": "function",
                              "function": {"name": out.get("name", ""), "arguments": out.get("arguments") or "{}"}})
        return {"content": "".join(text).strip() or None, **({"tool_calls": calls} if calls else {})}

    async def _call(self) -> dict[str, Any]:
        if self.api == "responses":
            return await self._respond_call()
        try:
            return await self._chat_call()
        except RuntimeError as exc:
            if "/v1/responses" not in str(exc) and "/responses" not in str(exc):
                raise
            # The model needs the Responses API for tools (e.g. GPT 6.3 Astra): switch, and stay.
            log.info("live: %s needs the Responses API; switching", self.model)
            self.api = "responses"
            self._previous = None
            self._fresh = [self._as_response_item(m) for m in self.history if m["role"] == "user"][-6:]
            return await self._respond_call()

    @staticmethod
    def _as_response_item(m: dict[str, Any]) -> dict[str, Any]:
        parts = m.get("content")
        if isinstance(parts, str):
            parts = [{"type": "text", "text": parts}]
        return {"role": "user", "content": [{"type": "input_text", "text": p["text"]} if p.get("type") == "text"
                                            else p for p in parts or []]}

    async def _chat_call(self) -> dict[str, Any]:
        assert self._client is not None
        body: dict[str, Any] = {"model": self.model, "messages": self._messages(), "tools": self.tools,
                                "tool_choice": "auto"}
        want_audio = self.speak and self._audio_out is not False
        if want_audio:
            body["modalities"] = ["text", "audio"]
            body["audio"] = {"voice": self.voice, "format": "pcm16"}
        r = await self._client.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers)
        if r.status_code == 400 and want_audio and ("modalit" in r.text or "audio" in r.text):
            self._audio_out = False                         # it hears but cannot speak: written replies
            body.pop("modalities", None)
            body.pop("audio", None)
            r = await self._client.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers)
        elif want_audio and r.status_code == 200:
            self._audio_out = True
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code}: {r.text[:800]}")
        return (r.json().get("choices") or [{}])[0].get("message") or {}

    async def _run(self) -> None:
        await self._q.put(LiveEvent("response_started"))
        cancelled = False
        try:
            for _ in range(MAX_STEPS):
                msg = await self._call()
                audio = msg.get("audio") or {}
                text = (msg.get("content") or audio.get("transcript") or "").strip()
                item = str(audio.get("id") or f"msg_{self._seq}")
                if text:
                    await self._q.put(LiveEvent("agent_text", text=text))
                if audio.get("data"):
                    await self._q.put(LiveEvent("agent_audio", audio=base64.b64decode(audio["data"]), item=item))
                calls = msg.get("tool_calls") or []
                self.history.append({"role": "assistant", "content": text or None,
                                     **({"tool_calls": calls} if calls else {})})
                if not calls:
                    break
                self._results, self._waiting = {}, {c.get("id", "") for c in calls}
                self._results_in.clear()
                for c in calls:
                    fn = c.get("function") or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        args = {"_bad": True}
                    await self._q.put(LiveEvent("tool_call", call_id=c.get("id", ""), name=fn.get("name", ""),
                                                args=args if isinstance(args, dict) else {"_bad": True}))
                await asyncio.wait_for(self._results_in.wait(), 180)
                for c in calls:
                    cid = c.get("id", "")
                    out = json.dumps(self._results.get(cid, {"ok": False}))
                    self.history.append({"role": "tool", "tool_call_id": cid, "content": out})
                    if self.api == "responses":
                        self._fresh.append({"type": "function_call_output", "call_id": cid, "output": out})
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 - a failed turn is reported, Live carries on
            log.info("audio live turn failed: %s", str(exc)[:200])
            await self._q.put(LiveEvent("error", text="audio_turn_failed", name=str(exc)[:200]))
        finally:
            await self._q.put(LiveEvent("response_done", cancelled=cancelled))
