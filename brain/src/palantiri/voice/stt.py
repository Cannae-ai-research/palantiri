"""Speech-to-text backends.

* `openai:<model>`, `groq:<model>`, `openai-compatible:<model>`: an
  OpenAI-style `/audio/transcriptions` endpoint.
* `whisper-local[:model]`: a whisper server on a loopback IP; audio never
  leaves the Mac (hostnames, even "localhost", are refused).
* `fake:<text>`: scripted, for tests.
* `auto` (the default): OpenAI `gpt-4o-mini-transcribe`; without
  OPENAI_API_KEY a request fails with `MissingSTTKey` (the app then uses the
  Mac's own speech recognition when it can, or the user types).
"""

from __future__ import annotations

import ipaddress
import json
import os
import threading
from urllib.parse import urlsplit

import httpx

from palantiri import redact
from palantiri.voice.audio import resample, wav_bytes

DEFAULT_SPEC = "openai:gpt-4o-mini-transcribe"
BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openai-compatible": "http://localhost:8000/v1",
    "whisper-local": "http://127.0.0.1:8178/v1",
}
KEY_ENVS = {
    "openai": ("OPENAI_API_KEY",),
    "groq": ("GROQ_API_KEY",),
    "openai-compatible": ("OPENAI_COMPATIBLE_API_KEY",),
}
VENDOR_LABELS = {"openai": "OpenAI", "azure": "Azure OpenAI", "groq": "Groq", "deepseek": "DeepSeek", "gemini": "Gemini",
                 "openai-compatible": "OpenAI-compatible server", "whisper-local": "local Whisper"}


class STTError(RuntimeError):
    pass


class MissingSTTKey(STTError):
    def __init__(self, vendor: str, model: str):
        super().__init__(f"no API key for STT {vendor}:{model}")
        self.vendor = vendor
        self.vendor_label = VENDOR_LABELS.get(vendor, vendor)


class AudioTooLong(STTError):
    def __init__(self, seconds: int, limit: int, vendor: str):
        label = VENDOR_LABELS.get(vendor, vendor)
        super().__init__(f"{label} speech-to-text takes at most {limit} s at a time; this was {seconds} s, "
                         "so nothing was sent")
        self.seconds, self.limit, self.vendor_label = seconds, limit, label


class LocalURLError(STTError):
    pass


def _env_base(vendor: str) -> str:
    env = os.environ.get(f"PALANTIRI_{vendor.upper().replace('-', '_')}_BASE_URL", "").strip()
    return (env or BASE_URLS.get(vendor, "")).rstrip("/")


def safe_error_text(resp: httpx.Response) -> str:
    code = resp.status_code
    text = ""
    try:
        body = resp.json()
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("type") or err.get("status") or "")
        elif isinstance(err, str):
            text = err
    except (ValueError, json.JSONDecodeError):
        text = ""
    text = redact.one_line(text, 200) if text else ""
    if str(code) not in text:
        text = f"{text} ({code})".strip()
    return text[:200]


def _form(model: str, language: str) -> dict[str, str]:
    data = {"model": model, "response_format": "json"}
    if language:
        data["language"] = language
    return data


class OpenAICompatibleSTT:
    def __init__(self, vendor: str, model: str, *, language: str = "", base_url: str | None = None,
                 key: str | None = None, timeout: float = 30.0, headers: dict[str, str] | None = None):
        self.vendor, self.model, self.language = vendor, model, language
        self._headers = headers
        self.name = f"{vendor}:{model}"
        self.base_url = (base_url or _env_base(vendor)).rstrip("/")
        if key is None:
            key = next((os.environ[e].strip() for e in KEY_ENVS.get(vendor, ()) if os.environ.get(e, "").strip()), "")
        self._key = key
        self.timeout = timeout
        self.local = False

    @property
    def key_missing(self) -> bool:
        return not self._headers and not self._key and self.vendor != "openai-compatible"

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if self.key_missing:
            raise MissingSTTKey(self.vendor, self.model)
        if self._headers is not None:
            headers = dict(self._headers)
        else:
            headers = {"authorization": f"Bearer {self._key}"} if self._key else {}
        files = {"file": ("audio.wav", wav_bytes(pcm, rate), "audio/wav")}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(f"{self.base_url}/audio/transcriptions", data=_form(self.model, self.language),
                                     files=files, headers=headers)
        if resp.status_code >= 400:
            raise STTError(f"STT HTTP {resp.status_code}: {safe_error_text(resp)}")
        try:
            text = resp.json().get("text", "")
        except (ValueError, AttributeError):
            text = ""
        return (text or "").strip()


def check_local_url(url: str) -> str:
    """Return the cleaned base URL, or raise LocalURLError in plain words."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        raise LocalURLError(f"the local speech-to-text URL {url!r} is not a valid URL") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LocalURLError("the local speech-to-text URL must be http:// or https:// with a host")
    if "@" in parts.netloc:
        raise LocalURLError("the local speech-to-text URL must not contain a user name or password")
    try:
        ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        raise LocalURLError(f"the local speech-to-text URL must use a loopback IP such as 127.0.0.1, "
                            f"not the name {parts.hostname!r}") from None
    if not ip.is_loopback:
        raise LocalURLError(f"{parts.hostname} is not on this Mac; local speech-to-text must use 127.0.0.1 or ::1")
    return url.strip().rstrip("/")


class WhisperLocalSTT:
    local = True
    key_missing = False

    def __init__(self, model: str = "", *, language: str = "", base_url: str | None = None):
        self.model = model or "whisper-1"
        self.language = language
        self.name = f"whisper-local:{self.model}"
        self.base_url = check_local_url(base_url or _env_base("whisper-local"))

    def _client(self, total: float, connect: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(total, connect=connect), trust_env=False,
                                 follow_redirects=False)

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        audio = resample(pcm, rate, 16000)
        files = {"file": ("audio.wav", wav_bytes(audio, 16000), "audio/wav")}
        try:
            async with self._client(60.0, 2.0) as client:
                resp = await client.post(f"{self.base_url}/audio/transcriptions",
                                         data=_form(self.model, self.language), files=files)
        except httpx.TransportError as exc:
            raise STTError(f"no local speech-to-text server answers at {self.base_url} ({type(exc).__name__}). "
                           "Start it (whisper.cpp server on 127.0.0.1:8178) or run: palantiri doctor") from exc
        if 300 <= resp.status_code < 400:
            raise STTError(f"local speech-to-text answered with a redirect (HTTP {resp.status_code}); refused")
        if resp.status_code >= 400:
            raise STTError(f"local STT HTTP {resp.status_code}: {safe_error_text(resp)}")
        try:
            text = resp.json().get("text", "")
        except (ValueError, AttributeError):
            text = ""
        return (text or "").strip()

    async def probe(self) -> str:
        for url in (f"{self.base_url}/models", f"{urlsplit(self.base_url)._replace(path='').geturl()}/"):
            try:
                async with self._client(1.0, 1.0) as client:
                    resp = await client.get(url)
            except httpx.TransportError:
                return f"not running ({self.base_url})"
            if 300 <= resp.status_code < 400:
                return f"REFUSED: {url} redirects elsewhere"
            if resp.status_code < 400:
                return f"answers at {self.base_url}"
            last = resp.status_code
        return f"answers at {self.base_url} (HTTP {last} on GET; transcription not checked)"


WHISPER_REPO = "mlx-community/whisper-small-mlx"


def whisper_folder() -> str:
    """Where the downloaded Whisper Small lives: PALANTIRI_WHISPER_MODEL, else the
    folder the app downloads it to. Empty when it is not downloaded."""
    for d in (os.environ.get("PALANTIRI_WHISPER_MODEL", "").strip(),
              os.path.expanduser("~/Library/Application Support/Palantiri/Whisper/whisper-small")):
        if d and os.path.isfile(os.path.join(d, "weights.npz")) and os.path.isfile(os.path.join(d, "config.json")):
            return d
    return ""


def import_mlx_whisper():
    """mlx_whisper, loaded without numba and scipy when they are absent (the app's
    bundled brain leaves them out: 200 MB for word timestamps, which Palantiri never
    asks for). Only `mlx_whisper.timing` needs them, so it gets a stand-in."""
    import importlib.util
    import sys
    import types

    if "mlx_whisper.timing" not in sys.modules and (
            importlib.util.find_spec("numba") is None or importlib.util.find_spec("scipy") is None):
        stub = types.ModuleType("mlx_whisper.timing")

        def add_word_timestamps(*_a, **_k):
            raise RuntimeError("word timestamps are not available in this build")

        stub.add_word_timestamps = add_word_timestamps
        sys.modules["mlx_whisper.timing"] = stub
    import mlx_whisper

    return mlx_whisper


class WhisperSmallSTT:
    """Whisper Small (244M parameters) on this Mac, through Apple's MLX: fast on
    Apple Silicon, many languages, nothing leaves the Mac. Used only once the user
    has downloaded it (onboarding or Settings); never fetched behind their back."""

    name = "local:whisper-small"
    local = True

    def __init__(self, model: str | None = None, *, language: str = ""):
        self.model = model or whisper_folder() or WHISPER_REPO
        self.language = language or None
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        if not whisper_folder():
            return False                                   # not downloaded: never fetch it silently
        try:
            import_mlx_whisper()
        except Exception:  # noqa: BLE001 - not on Apple Silicon, or not installed
            return False
        return True

    def _run(self, audio) -> str:
        mlx_whisper = import_mlx_whisper()

        with self._lock:                                   # one at a time: MLX is not re-entrant
            r = mlx_whisper.transcribe(audio, path_or_hf_repo=self.model, language=self.language, fp16=True,
                                       condition_on_previous_text=False, verbose=None)
        return str(r.get("text") or "").strip()

    @staticmethod
    def _to16k(pcm: bytes, rate: int):
        import numpy as np

        x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2").astype(np.float32) / 32768.0
        if rate != 16000 and x.size:
            x = np.interp(np.arange(0, x.size, rate / 16000), np.arange(x.size), x).astype(np.float32)
        return x

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        import asyncio

        return await asyncio.to_thread(self._run, self._to16k(pcm, rate))

    async def warm(self) -> None:
        """Load the model before the first words, so they are not waited on."""
        import asyncio

        await asyncio.to_thread(self._run, self._to16k(b"\x00\x00" * 8000, 16000))


class FakeSTT:
    local = True
    key_missing = False

    def __init__(self, text: str):
        self.text = text
        self.name = f"fake:{text}"
        self.calls = 0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.calls += 1
        words = self.text.split()
        if not words:
            return ""
        seconds = len(pcm) / 2 / rate
        n = max(1, min(len(words), int(seconds * 3)))
        return " ".join(words[:n])


class AutoSTT:
    """`auto`: OpenAI gpt-4o-mini-transcribe with OPENAI_API_KEY, else the user's
    Azure OpenAI transcribe deployment, else MissingSTTKey."""

    local = False
    key_missing = False
    name = "auto"

    def __init__(self, *, language: str = "", config=None):
        self.language = language
        self.config = config

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        from palantiri.voice.endpoint import Endpoint, resolve

        ep = await resolve("transcribe", self.config)
        if not isinstance(ep, Endpoint):
            raise MissingSTTKey("azure" if ep.vendor == "azure" else "openai", "gpt-4o-mini-transcribe")
        self.name = f"{ep.vendor}:{ep.model}"
        inner = OpenAICompatibleSTT(ep.vendor, ep.model, language=self.language, base_url=ep.base_url,
                                    headers=ep.headers)
        return await inner.transcribe(pcm, rate)


def resolve_spec(spec: str) -> str:
    """`auto` (or empty) means OpenAI transcription."""
    s = (spec or "").strip()
    return DEFAULT_SPEC if s.lower() in ("", "auto") else s


def make_stt(spec: str, *, language: str = "", config=None):
    if (spec or "").strip().lower() in ("", "auto"):
        return AutoSTT(language=language, config=config)
    vendor, _, model = resolve_spec(spec).partition(":")
    vendor = vendor.strip().lower()
    if vendor == "fake":
        return FakeSTT(model)
    if vendor == "whisper-local":
        return WhisperLocalSTT(model, language=language)
    if vendor in ("openai", "groq", "openai-compatible"):
        if not model:
            raise ValueError(f"speech-to-text spec {spec!r} needs a model")
        return OpenAICompatibleSTT(vendor, model, language=language)
    raise ValueError(f"unknown speech-to-text vendor {vendor!r}: use openai, groq, openai-compatible, "
                     "whisper-local or fake")


def is_local_spec(spec: str) -> bool:
    vendor = resolve_spec(spec).split(":", 1)[0].strip().lower()
    return vendor in ("whisper-local", "whisper", "parakeet", "canary", "fake")


def early_enabled(spec: str, setting: str) -> bool:
    s = (setting or "auto").strip().lower()
    if s not in ("auto", "on", "off"):
        raise ValueError("stt_early must be auto, on or off")
    if s == "off":
        return False
    if s == "on":
        return True
    vendor = (spec or "").split(":", 1)[0].strip().lower()
    return vendor in ("whisper-local", "whisper", "parakeet", "canary")


def failure_reason(exc: BaseException) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "no server answered"
    if isinstance(exc, httpx.TransportError):
        return "network error"
    cause = exc.__cause__
    if isinstance(cause, httpx.TransportError):
        return failure_reason(cause)
    msg = str(exc)
    import re

    m = re.search(r"HTTP (\d{3})", msg)
    if m:
        return f"HTTP {m.group(1)}"
    if "no API key" in msg:
        return "no API key"
    return type(exc).__name__


def user_message(exc: BaseException) -> str:
    """Short push-to-talk message for a transcription failure (never provider text)."""
    reason = failure_reason(exc)
    if reason.startswith("HTTP "):
        return f"Transcription failed ({reason})."
    if reason == "timed out":
        return "Speech service timed out. Try again."
    if reason == "no server answered":
        return "Cannot reach the speech service."
    if reason == "network error":
        return "Speech service connection failed."
    return "Transcription failed. Try typing."
