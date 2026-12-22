"""Text-to-speech: Palantiri's spoken voice for replies outside Live mode.

`OpenAITTS` streams OpenAI speech (`POST /v1/audio/speech`, model
`gpt-4o-mini-tts`, `response_format: pcm` = 24 kHz PCM16 mono): the first
audio arrives a fraction of a second after the request, and is forwarded as
it streams. `FakeTTS` is the scripted double. (Live mode speaks with the
OpenAI Realtime model itself, see palantiri/live/.)

`Speaker` (one per session) turns `say` lines into the wire protocol:
`voice.started`, 100 ms binary kind-3 chunks, `voice.finished`.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import httpx

log = logging.getLogger("palantiri.tts")

SAMPLE_RATE = 24_000
CHUNK_BYTES = 4800            # 100 ms of PCM16 mono at 24 kHz
TTS_MODEL = "gpt-4o-mini-tts"
DEFAULT_VOICE = "marin"
SPEED_MIN, SPEED_MAX = 0.5, 2.0
MAX_INPUT = 4000              # the speech endpoint takes at most 4096 characters per request
STYLE = ("Speak as Palantiri, a calm, warm and friendly assistant: natural, conversational and unhurried, "
         "like a helpful person sitting next to the user.")

# (id, label): OpenAI's voices (the same set the Realtime model speaks with).
VOICES: list[tuple[str, str]] = [
    ("marin", "Marin (warm, natural)"),
    ("cedar", "Cedar (deep, natural)"),
    ("alloy", "Alloy (neutral)"),
    ("ash", "Ash (clear, male)"),
    ("ballad", "Ballad (soft, expressive)"),
    ("coral", "Coral (bright, female)"),
    ("echo", "Echo (calm, male)"),
    ("sage", "Sage (gentle, female)"),
    ("shimmer", "Shimmer (light, female)"),
    ("verse", "Verse (lively)"),
]
VOICE_IDS = frozenset(v for v, _ in VOICES)


def voice_list() -> list[dict[str, str]]:
    """The voices as sent in `session.created.voices`."""
    return [{"id": v, "label": label} for v, label in VOICES]


def clamp_speed(value: float) -> float:
    return max(SPEED_MIN, min(SPEED_MAX, float(value)))


# --------------------------------------------------------------------------- text and audio helpers

_URL = re.compile(r"https?://\S+|www\.\S+")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MARKS = re.compile(r"[*_`#>|~]+")
_SENTENCE = re.compile(r"(?<=[.!?…。！？])[\"')\]]*\s+")


def speakable(text: str) -> str:
    """What to say aloud: markdown marks and raw URLs dropped, whitespace folded."""
    if not isinstance(text, str):
        return ""
    s = _MD_LINK.sub(r"\1", text)
    s = _URL.sub(" the link ", s)
    s = _MARKS.sub(" ", s)
    s = re.sub(r"^\s*[-•]\s+", "", s, flags=re.MULTILINE)   # bullet marks
    return " ".join(s.split())


def sentences(text: str, max_chars: int = 300) -> list[str]:
    """Split into sentences (long ones are cut at commas or spaces), so the
    first one is synthesised and heard while the rest are still being made."""
    out: list[str] = []
    for part in _SENTENCE.split(text.strip()):
        part = part.strip()
        while len(part) > max_chars:
            cut = part.rfind(", ", 0, max_chars)
            cut = cut + 1 if cut > max_chars // 3 else part.rfind(" ", 0, max_chars)
            if cut <= 0:
                cut = max_chars
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            out.append(part)
    return out


def chunks(pcm: bytes, size: int = CHUNK_BYTES) -> list[bytes]:
    """Fixed-size chunks; the last is padded with silence to a full chunk."""
    out = [pcm[i:i + size] for i in range(0, len(pcm), size)]
    if out and len(out[-1]) < size:
        out[-1] = out[-1] + b"\x00" * (size - len(out[-1]))
    return out


# --------------------------------------------------------------------------- engines


def blocks(text: str, max_chars: int = MAX_INPUT) -> list[str]:
    """Whole sentences grouped into requests of at most `max_chars`."""
    out: list[str] = []
    for sentence in sentences(text, max_chars):
        if out and len(out[-1]) + 1 + len(sentence) <= max_chars:
            out[-1] += " " + sentence
        else:
            out.append(sentence)
    return out


class TTSError(RuntimeError):
    pass


class OpenAITTS:
    """OpenAI speech, streamed as raw 24 kHz PCM16."""

    name = "openai"

    def __init__(self, headers: dict[str, str], *, base_url: str = "https://api.openai.com/v1",
                 model: str = TTS_MODEL, vendor: str = "openai", timeout: float = 30.0, transport=None):
        self._headers = dict(headers)
        self._transport = transport
        self.vendor = vendor
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.model = model
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self._headers)

    def payload(self, text: str, voice: str, speed: float) -> dict:
        body = {"model": self.model, "input": text, "voice": voice if voice in VOICE_IDS else DEFAULT_VOICE,
                "response_format": "pcm"}
        if self.vendor == "openai" or "4o" in self.model or "gpt" in self.model:
            body["instructions"] = STYLE      # tts-1 models take no style instructions
        if abs(speed - 1.0) > 1e-3:
            body["speed"] = clamp_speed(speed)
        return body

    async def stream(self, text: str, voice: str = DEFAULT_VOICE, speed: float = 1.0) -> AsyncIterator[bytes]:
        """PCM16 audio as it arrives. Closing the iterator (or cancelling its
        consumer) closes the HTTP stream at once."""
        headers = self._headers
        timeout = httpx.Timeout(self.timeout, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            for block in blocks(text):
                async with client.stream("POST", f"{self.base_url}/audio/speech", headers=headers,
                                         json=self.payload(block, voice, speed)) as resp:
                    if resp.status_code >= 400:
                        await resp.aread()
                        from palantiri.voice.stt import safe_error_text

                        raise TTSError(f"speech HTTP {resp.status_code}: {safe_error_text(resp)}")
                    async for data in resp.aiter_bytes():
                        if data:
                            yield data


class FakeTTS:
    """Scripted engine for tests: `pcm` bytes per sentence, optional delay."""

    name = "fake"

    def __init__(self, pcm: bytes = b"\x01\x00" * 2400, delay: float = 0.0, ok: bool = True):
        self.pcm = pcm
        self.delay = delay
        self.ok = ok
        self.spoken: list[tuple[str, str, float]] = []

    def available(self) -> bool:
        return self.ok

    async def stream(self, text: str, voice: str = DEFAULT_VOICE, speed: float = 1.0) -> AsyncIterator[bytes]:
        for sentence in sentences(text):
            await asyncio.sleep(self.delay)
            self.spoken.append((sentence, voice, speed))
            yield self.pcm


async def make_tts(spec: str, config=None):
    """`auto`/`openai` -> OpenAITTS on OpenAI (with OPENAI_API_KEY) or on the
    user's Azure OpenAI tts deployment; None when neither is there or for
    `off`; `fake` -> FakeTTS."""
    s = (spec or "auto").strip().lower()
    if s in ("off", "none", "system"):
        return None
    if s == "fake":
        return FakeTTS()
    if s in ("auto", "openai"):
        from palantiri.voice.endpoint import Endpoint, resolve

        ep = await resolve("tts", config)
        if not isinstance(ep, Endpoint):
            return None
        return OpenAITTS(ep.headers, base_url=ep.base_url, model=ep.model, vendor=ep.vendor)
    raise ValueError(f"unknown text-to-speech engine {spec!r}: use auto, openai or off")


# --------------------------------------------------------------------------- the speaker


@dataclass
class _Line:
    id: str
    text: str


class Speaker:
    """Speaks lines one after another over the wire; `cancel()` stops at once.

    `emit(type, data)` sends a JSON event and `emit_voice(chunk)` one 100 ms
    PCM16 chunk (the session wraps it as binary kind 3). `on_line(active)` is
    told when a line starts and ends (Live mode uses it for live.activity).
    """

    def __init__(self, tts, emit: Callable[[str, dict], None], emit_voice: Callable[[bytes], None], *,
                 voice: str = DEFAULT_VOICE, speed: float = 1.0,
                 on_line: Callable[[bool, bool], None] | None = None):
        self.tts = tts
        self.emit = emit
        self.emit_voice = emit_voice
        self.voice = voice
        self.speed = speed
        self.on_line = on_line
        self._queue: list[_Line] = []
        self._task: asyncio.Task | None = None
        self._current: _Line | None = None
        self._ids = itertools.count(1)
        self.play_until = 0.0      # monotonic time the client finishes playing what was sent

    @property
    def generating(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def speaking(self) -> bool:
        """Still making speech, or the client is still playing it."""
        return self.generating or time.monotonic() < self.play_until

    def say(self, text: str) -> str | None:
        """Queue one line; returns its utterance id (None if nothing to say)."""
        text = speakable(text)
        if not text:
            return None
        line = _Line(f"v_{next(self._ids)}", text)
        self._queue.append(line)
        if not self.generating:
            self._task = asyncio.ensure_future(self._run())
        return line.id

    async def _run(self) -> None:
        while self._queue:
            line = self._current = self._queue.pop(0)
            self.emit("voice.started", {"id": line.id, "text": line.text})
            logging.getLogger("palantiri.voice").info("speaking %s (%d chars)", line.id, len(line.text))
            if self.on_line is not None:
                self.on_line(True, False)
            interrupted = True
            pending = b""
            try:
                async for pcm in self.tts.stream(line.text, self.voice, self.speed):
                    pending = self._send(pending + pcm, final=False)
                self._send(pending, final=True)
                interrupted = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a broken voice must never break the task
                log.warning("speech failed: %s: %s", type(exc).__name__, str(exc)[:200])
                self._queue.clear()
                self.emit("error", {"code": "voice_out", "message": "Could not speak that reply."})
            finally:
                self._current = None
                if interrupted:
                    self.play_until = 0.0
                self.emit("voice.finished", {"id": line.id, "interrupted": interrupted})
                logging.getLogger("palantiri.voice").info("spoke %s interrupted=%s", line.id, interrupted)
                if self.on_line is not None:
                    self.on_line(False, interrupted)

    def _send(self, pcm: bytes, *, final: bool) -> bytes:
        """Send whole 100 ms chunks (the last one padded when `final`); returns the rest."""
        whole = len(pcm) if final else len(pcm) - len(pcm) % CHUNK_BYTES
        if whole <= 0:
            return pcm
        for chunk in chunks(pcm[:whole]):
            self.emit_voice(chunk)
        now = time.monotonic()
        self.play_until = max(self.play_until, now) + whole / 2 / SAMPLE_RATE
        return pcm[whole:]

    def cancel(self) -> bool:
        """Stop speaking now and drop queued lines. True if anything was
        being made or played (the client should stop playback)."""
        was = self.speaking
        self._queue.clear()
        self.play_until = 0.0
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
        return was

    async def wait(self) -> None:
        """Until queued lines are made (tests)."""
        while self.generating:
            task = self._task
            try:
                await asyncio.shield(task)
            except BaseException:  # noqa: BLE001, S110 - settle only
                pass
