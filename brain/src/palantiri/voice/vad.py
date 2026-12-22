"""Energy voice-activity detection and early transcription.

`EnergyVAD` is a pure per-chunk state machine with an adaptive noise floor
(hands-free mode). `EarlyTranscriber` starts speech-to-text as soon as the
speaker pauses, so push-to-talk release finds the transcript ready.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Callable

from palantiri.voice.audio import SILENCE_DBFS, level_db, window_bytes


@dataclass(slots=True)
class VadEvent:
    kind: str          # start | speech | end
    t: float
    pcm: bytes = b""


class EnergyVAD:
    def __init__(self, rate: int = 16000, *, margin_db: float = 12.0, min_db: float = -45.0,
                 start_ms: int = 90, hangover_ms: int = 500, noise_escape_ms: int = 750,
                 noise_escape_db: float = 10.0, noise_steady_db: float = 6.0,
                 max_utterance_s: float = 20.0, noise_db: float = -60.0):
        self.rate = rate
        self.margin_db, self.min_db = margin_db, min_db
        self.start_ms, self.hangover_ms = start_ms, hangover_ms
        self.noise_escape_ms, self.noise_escape_db = noise_escape_ms, noise_escape_db
        self.noise_steady_db = noise_steady_db
        self.max_utterance_s = max_utterance_s
        self.noise_db = noise_db
        self.voiced_samples = 0
        self.silent_samples = 0
        self.steady_samples = 0
        self.steady_lo = 0.0
        self.steady_hi = 0.0
        self.peak_db = -120.0
        self.active = False
        self._buffer = bytearray()
        self._preroll: list[bytes] = []
        self.total_samples = 0

    @property
    def t(self) -> float:
        return self.total_samples / self.rate

    def utterance(self) -> bytes:
        return bytes(self._buffer) if self.active else b""

    def _steady(self, db: float, samples: int) -> None:
        if db > self.peak_db - self.noise_escape_db:
            self.steady_samples = 0
            return
        lo, hi = min(self.steady_lo, db), max(self.steady_hi, db)
        if self.steady_samples > 0 and hi - lo <= self.noise_steady_db:
            self.steady_lo, self.steady_hi = lo, hi
            self.steady_samples += samples
        else:
            self.steady_lo = self.steady_hi = db
            self.steady_samples = samples

    def feed(self, chunk: bytes, emit_speech: bool = True) -> list[VadEvent]:
        if not chunk:
            return []
        samples = len(chunk) // 2
        self.total_samples += samples
        db = level_db(chunk)
        voiced = db > max(self.min_db, self.noise_db + self.margin_db)
        if not voiced and not self.active:
            self.noise_db = 0.95 * self.noise_db + 0.05 * db
        events: list[VadEvent] = []
        if not self.active:
            self._preroll.append(bytes(chunk))
            if len(self._preroll) > 10:
                self._preroll = self._preroll[-10:]
            if voiced:
                self.voiced_samples += samples
                self.peak_db = max(self.peak_db, db)
            else:
                self.voiced_samples = 0
                self.peak_db = -120.0
            if self.voiced_samples * 1000 >= self.start_ms * self.rate:
                self.active = True
                self.silent_samples = 0
                self.steady_samples = 0
                self._buffer = bytearray(b"".join(self._preroll))
                events.append(VadEvent("start", self.t))
            return events
        self._buffer += chunk
        if voiced:
            self.peak_db = max(self.peak_db, db)
            self.silent_samples = 0
            self._steady(db, samples)
        else:
            self.silent_samples += samples
        if emit_speech:
            events.append(VadEvent("speech", self.t, bytes(self._buffer)))
        escaped = self.noise_escape_ms > 0 and self.steady_samples * 1000 >= self.noise_escape_ms * self.rate
        if escaped:
            self.noise_db = max(self.noise_db, self.steady_hi)
        too_long = len(self._buffer) / 2 / self.rate >= self.max_utterance_s
        if self.silent_samples * 1000 >= self.hangover_ms * self.rate or escaped or too_long:
            events.append(VadEvent("end", self.t, bytes(self._buffer)))
            self._close()
        return events

    def _close(self) -> None:
        self.active = False
        self.voiced_samples = 0
        self.steady_samples = 0
        self.peak_db = -120.0
        self._buffer = bytearray()
        self._preroll = []

    def flush(self) -> list[VadEvent]:
        if self.active and self._buffer:
            ev = VadEvent("end", self.t, bytes(self._buffer))
            self._close()
            return [ev]
        return []


# --------------------------------------------------------------------------- early STT


@dataclass
class EarlyStats:
    started: int = 0
    used: int = 0
    discarded: int = 0
    wait_ms: float = 0.0


class EarlyTranscriber:
    """Transcribe in the end-of-speech pause; `take()` at release."""

    def __init__(self, stt, rate: int, *, pause_ms: int = 250, margin_db: float = 12.0,
                 min_db: float = -45.0, after_margin_db: float = 6.0,
                 after_min_db: float = SILENCE_DBFS + 3, noise_db: float = -60.0):
        self.stt = stt
        self.rate = rate
        self.pause_ms = pause_ms
        self.margin_db, self.min_db = margin_db, min_db
        self.after_margin_db, self.after_min_db = after_margin_db, after_min_db
        self.noise_db = noise_db
        self.heard = False
        self.silent_samples = 0
        self.snapshot_len: int | None = None
        self.valid = False
        self.task: asyncio.Task | None = None
        self._rest = b""
        self._win = window_bytes(rate)
        self.stats = EarlyStats()

    def _classify(self, db: float) -> str:
        if db > max(self.min_db, self.noise_db + self.margin_db):
            return "voice"
        sound = db > max(self.after_min_db, self.noise_db + self.after_margin_db)
        if not self.heard or not sound:
            self.noise_db = 0.95 * self.noise_db + 0.05 * db
        return "sound" if sound else "quiet"

    def feed(self, chunk: bytes, audio: bytes | Callable[[], bytes]) -> None:
        data = self._rest + chunk
        n = len(data) - len(data) % self._win
        self._rest = data[n:]
        for i in range(0, n, self._win):
            kind = self._classify(level_db(data[i:i + self._win]))
            if kind == "quiet" or (kind == "sound" and not self.heard):
                self.silent_samples += self._win // 2
                continue
            if kind == "voice":
                self.heard = True
            self.silent_samples = 0
            if self.snapshot_len is not None and self.valid:
                self.valid = False
                self.stats.discarded += 1
        if (self.heard and self.silent_samples * 1000 >= self.pause_ms * self.rate and not self.valid
                and (self.task is None or self.task.done())):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            snap = audio() if callable(audio) else bytes(audio)
            self.snapshot_len = len(snap)
            self.valid = True
            self.stats.started += 1
            if self.task is not None and self.task.done() and not self.task.cancelled():
                self.task.exception()
            self.task = loop.create_task(self.stt.transcribe(snap, self.rate))

    async def take(self) -> str | None:
        task, valid = self.task, self.valid
        self.task, self.valid, self.snapshot_len = None, False, None
        if task is None:
            return None
        if not valid:
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - settle only
                pass
            return None
        t0 = time.monotonic()
        try:
            text = await task
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        if not isinstance(text, str) or not text.strip():
            return None
        self.stats.used += 1
        self.stats.wait_ms = (time.monotonic() - t0) * 1000
        return text

    def cancel(self) -> None:
        task, self.task = self.task, None
        self.valid, self.snapshot_len = False, None
        if task is None:
            return
        if task.done():
            if not task.cancelled():
                task.exception()
        else:
            task.cancel()
