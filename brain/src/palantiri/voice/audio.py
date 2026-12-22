"""PCM16 helpers: levels, silence check, resampling and WAV files."""

from __future__ import annotations

import io
import math
import os
import wave
from array import array

SILENCE_DBFS = -55.0
WINDOW_MS = 30


def _samples(pcm: bytes) -> array:
    a = array("h")
    a.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    return a


def level_db(pcm: bytes) -> float:
    """Block level in dBFS; -120 for silence or no samples."""
    s = _samples(pcm)
    if not s:
        return -120.0
    mean = sum(v * v for v in s) / len(s)
    if mean <= 0:
        return -120.0
    return 20.0 * math.log10(math.sqrt(mean) / 32768.0)


def window_bytes(rate: int, ms: int = WINDOW_MS) -> int:
    return max(2, int(rate * ms / 1000) * 2)


def heard_speech(pcm: bytes, rate: int) -> bool:
    """True if any 30 ms window is louder than the silence level."""
    step = window_bytes(rate)
    for i in range(0, len(pcm), step):
        if level_db(pcm[i:i + step]) > SILENCE_DBFS:
            return True
    return False


def _trunc(v: float) -> int:
    return int(v)  # toward zero


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Mono PCM16 resampling (decimation, 3:2, or linear interpolation)."""
    if src == dst:
        return pcm
    if len(pcm) % 2:
        raise ValueError("PCM16 audio must contain whole samples")
    if src <= 0 or dst <= 0:
        raise ValueError("sample rates must be positive")
    s = _samples(pcm)
    n = len(s) * dst // src
    out = array("h")
    if src > dst and src % dst == 0:
        step = src // dst
        out.extend(s[i * step] for i in range(n))
    elif 2 * src == 3 * dst:
        i = 0
        while len(out) < n:
            out.append(s[i])
            if len(out) >= n:
                break
            if i + 2 < len(s):
                out.append(_trunc((s[i + 1] + s[i + 2]) / 2))
            else:
                break
            i += 3
    else:
        for i in range(n):
            pos = i * src / dst
            j = int(pos)
            frac = pos - j
            a = s[j] if j < len(s) else 0
            b = s[j + 1] if j + 1 < len(s) else a
            v = _trunc(a + (b - a) * frac)
            out.append(max(-32768, min(32767, v)))
    return out.tobytes()


def wav_bytes(pcm: bytes, rate: int) -> bytes:
    if rate <= 0:
        raise ValueError("WAV sample rate must be positive")
    if len(pcm) % 2:
        raise ValueError("PCM16 audio must contain whole samples")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def write_wav(path: str, pcm: bytes, rate: int) -> None:
    data = wav_bytes(pcm, rate)  # validates before touching the file
    with open(path, "wb") as f:
        f.write(data)


def _expand(path: str) -> str:
    if path == "~" or path.startswith("~/") or path.startswith("~" + os.sep):
        return os.path.expanduser(path)
    return path


def read_wav(path: str) -> tuple[bytes, int]:
    real = _expand(path)
    if not os.path.exists(real):
        raise FileNotFoundError(f"no such WAV file: {path}")
    with wave.open(real, "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit PCM WAV is supported")
        ch, rate, frames = w.getnchannels(), w.getframerate(), w.getnframes()
        data = w.readframes(frames)
        if len(data) < frames * ch * 2:
            raise ValueError("truncated PCM WAV: audio ends before the declared frame count")
        if w.readframes(1):
            raise ValueError("incomplete final frame in PCM WAV")
    if ch == 1:
        return data, rate
    s = _samples(data)
    mono = array("h", (sum(s[i:i + ch]) // ch for i in range(0, len(s), ch)))
    return mono.tobytes(), rate
