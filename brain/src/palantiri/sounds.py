"""Sound shortcuts: finger snaps and claps that make Palantiri do something.

The user ties a pattern ("3 snaps", "2 claps") to an action by voice ("every
time I snap three times, open YouTube"); Live saves it here. While Live is on,
`SoundDetector` watches the microphone audio (24 kHz PCM16 mono, on this Mac)
for short, sharp sounds and reports a finished pattern; Live then does the
action. Speech, music and Palantiri's own voice are ignored.

Shortcuts live in one private file next to the memory file
(``PALANTIRI_SOUNDS_FILE`` overrides it).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

KINDS = ("snap", "clap")
MAX_COUNT = 6
MAX_SHORTCUTS = 30
_lock = threading.Lock()

# -- the store ---------------------------------------------------------------------------


def path() -> Path:
    override = os.environ.get("PALANTIRI_SOUNDS_FILE")
    if override:
        return Path(override).expanduser()
    mem = os.environ.get("PALANTIRI_MEMORY_FILE")
    base = Path(mem).expanduser().parent if mem else Path.home() / "Library" / "Application Support" / "Palantiri"
    return base / "sounds.json"


def _kind(sound: object) -> str | None:
    s = str(sound or "").strip().lower()
    if s.startswith("snap") or "finger" in s:
        return "snap"
    if s.startswith("clap") or "hand" in s:
        return "clap"
    return None


def shortcuts() -> list[dict[str, Any]]:
    """Every shortcut: {sound, count, action, created}."""
    with _lock:
        return _read()


def _read() -> list[dict[str, Any]]:
    try:
        data = json.loads(path().read_text("utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for r in (data.get("shortcuts") if isinstance(data, dict) else None) or []:
        if not isinstance(r, dict):
            continue
        kind, count, action = _kind(r.get("sound")), r.get("count"), str(r.get("action") or "").strip()
        if kind and isinstance(count, int) and 2 <= count <= MAX_COUNT and action:
            out.append({"sound": kind, "count": count, "action": action[:300],
                        "created": float(r.get("created") or 0)})
    return out[-MAX_SHORTCUTS:]


def _write(rows: list[dict[str, Any]]) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".sounds-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "shortcuts": rows[-MAX_SHORTCUTS:]}, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add(sound: object, count: object, action: object) -> dict[str, Any] | str:
    """Save (or replace) the shortcut for a pattern. Returns it, or why it was refused."""
    kind = _kind(sound)
    if kind is None:
        return "the sound must be snaps or claps"
    try:
        n = int(count)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "count must be a number"
    if not 2 <= n <= MAX_COUNT:
        return f"use 2 to {MAX_COUNT} {kind}s (one alone happens by accident)"
    act = " ".join(str(action or "").split())[:300]
    if not act:
        return "say what it should do"
    row = {"sound": kind, "count": n, "action": act, "created": time.time()}
    with _lock:
        rows = [r for r in _read() if not (r["sound"] == kind and r["count"] == n)]
        rows.append(row)
        _write(rows)
    return row


def remove(sound: object, count: object = None) -> list[dict[str, Any]]:
    kind = _kind(sound)
    with _lock:
        rows = _read()
        gone = [r for r in rows if r["sound"] == kind and (count is None or r["count"] == _int(count))]
        if gone:
            _write([r for r in rows if r not in gone])
        return gone


def _int(v: object) -> int | None:
    try:
        return int(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def find(kind: str, count: int) -> dict[str, Any] | None:
    """The shortcut for a heard pattern: same sound first, else same count (snaps and
    claps are easy to mix up), else nothing."""
    rows = shortcuts()
    exact = [r for r in rows if r["sound"] == kind and r["count"] == count]
    if exact:
        return exact[-1]
    same = [r for r in rows if r["count"] == count]
    return same[-1] if len(same) == 1 else None


def describe(r: dict[str, Any]) -> str:
    return f"{r['count']} {r['sound']}s"


def block() -> str:
    return "\n".join(f"- {describe(r)}: {r['action']}" for r in shortcuts())


# -- hearing them ----------------------------------------------------------------------------

RATE = 24_000
FRAME = 120                      # 5 ms


@dataclass
class Pattern:
    kind: str                    # snap | clap
    count: int


class SoundDetector:
    """Finds short, sharp sounds (snaps, claps) in mic audio and groups them.

    A hit rises out of the quiet in a few ms, is bright (energy high up the
    spectrum) and dies within ~60 ms; speech and music last longer and are
    ignored. Hits 0.12 to 0.9 s apart form one pattern, reported 0.8 s after
    the last one.
    """

    def __init__(self, rate: int = RATE):
        self.rate = rate
        self.frame = max(1, rate // 200)
        self.t = 0.0                         # seconds of audio seen
        self.floor = 300.0                   # running level of the room (bright part)
        self.buf = np.zeros(0, dtype=np.float32)
        self.prev = 0.0
        self.hit: dict[str, Any] | None = None   # a hit being measured
        self.hits: list[tuple[float, str]] = []   # this pattern's hits
        self.last_hit = -10.0
        self.quiet_until = 0.0
        self.typed_at = -10.0

    def typing(self, seconds: float = 1.2) -> None:
        """The user pressed a key: drop the sounds just heard (key clicks) and
        ignore new ones for a moment."""
        self.hits = [(t, k) for t, k in self.hits if t < self.t - 1.0]
        self.hit = None
        self.quiet_until = max(self.quiet_until, self.t + seconds)
        self.typed_at = self.t

    def mute(self, seconds: float = 0.4) -> None:
        """Ignore sounds for a moment (the user or Palantiri is talking)."""
        self.quiet_until = max(self.quiet_until, self.t + seconds)
        self.hit = None

    def feed(self, pcm: bytes) -> Pattern | None:
        samples = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2").astype(np.float32)
        if samples.size:
            self.buf = np.concatenate([self.buf, samples])
        out = None
        f = self.frame
        while self.buf.size >= f + 1:
            chunk, self.buf = self.buf[: f + 1], self.buf[f:]
            self.t += f / self.rate
            out = self._frame(chunk) or out
        return out or self._finish()

    def _frame(self, chunk: np.ndarray) -> Pattern | None:
        bright = float(np.sqrt(np.mean(np.diff(chunk) ** 2)))     # high-passed level
        level = float(np.sqrt(np.mean(chunk[1:] ** 2))) + 1e-6
        if self.t < self.quiet_until:
            self.floor = 0.98 * self.floor + 0.02 * bright
            self.prev = bright
            return None
        h = self.hit
        if h is None:
            onset = bright > max(self.floor * 7, 1200) and bright > self.prev * 3
            if onset and self.t - self.last_hit > 0.11:
                self.hit = {"start": self.t, "peak": bright, "ratio": bright / level, "frames": 1}
            else:
                self.floor = 0.97 * self.floor + 0.03 * min(bright, self.floor * 3 + 50)
        else:
            h["frames"] += 1
            if bright > h["peak"]:
                h["peak"], h["ratio"] = bright, bright / level
            if bright < h["peak"] * 0.18:                         # it died away: a hit
                self.hit = None
                kind = "snap" if h["ratio"] > 1.15 else "clap"
                self.hits.append((h["start"], kind))
                self.last_hit = h["start"]
            elif h["frames"] * self.frame / self.rate > 0.09:     # it lasted: speech, music, a bump
                self.hit = None
                self.mute(0.25)
        self.prev = bright
        return None

    def _finish(self) -> Pattern | None:
        if not self.hits or self.hit is not None or self.t - self.last_hit < 0.8:
            return None
        hits, self.hits = self.hits, []
        times = [t for t, _ in hits]
        gaps = [b - a for a, b in zip(times, times[1:])]
        if any(g > 0.9 for g in gaps) or len(hits) < 2 or len(hits) > MAX_COUNT:
            return None
        if times[-1] > self.typed_at - 0.3 and times[0] < self.typed_at + 1.2:
            return None                       # keys were pressed around these sounds
        # Snaps and claps keep an even beat; typing does not.
        if len(gaps) >= 2 and (min(gaps) < 0.2 or max(gaps) / max(min(gaps), 1e-3) > 1.7):
            return None
        kinds = [k for _, k in hits]
        kind = max(set(kinds), key=kinds.count)
        return Pattern(kind, len(hits))
