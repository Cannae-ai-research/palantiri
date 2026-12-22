"""Screen frames as the brain sees them, and the ring that holds the newest."""

from __future__ import annotations

import asyncio
import io
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class Frame:
    jpeg: bytes
    width: int
    height: int
    t: float                 # brain clock when it arrived
    seq: int
    changed: bool = True
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def client_ts(self) -> float | None:
        v = self.meta.get("client_ts")
        return float(v) if isinstance(v, (int, float)) else None

    @property
    def display(self) -> int:
        v = self.meta.get("display")
        return int(v) if isinstance(v, int) else 0

    def client_to_brain(self, at: float) -> float:
        """Map a client clock time to the brain clock using this frame's offset."""
        cts = self.client_ts
        return at if cts is None else at + (self.t - cts)

    def image(self):
        from PIL import Image

        return Image.open(io.BytesIO(self.jpeg))

    def region_differs(self, other: "Frame", x0: int, y0: int, x1: int, y1: int) -> bool:
        """True if the pixels in [x0,x1)x[y0,y1) differ between two same-size frames."""
        if self.jpeg == other.jpeg:
            return False
        if (self.width, self.height) != (other.width, other.height):
            return True
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(self.width, x1), min(self.height, y1)
        if x1 <= x0 or y1 <= y0:
            return False
        try:
            a = self.image().convert("L").crop((x0, y0, x1, y1))
            b = other.image().convert("L").crop((x0, y0, x1, y1))
        except Exception:
            return True
        from PIL import ImageChops

        diff = ImageChops.difference(a, b)
        # JPEG noise: ignore tiny differences.
        return diff.getextrema()[1] > 24


class FrameRing:
    """Bounded FIFO of the newest frames. Thread safe; wakes async waiters."""

    def __init__(self, capacity: int = 8, clock=time.monotonic):
        self._frames: deque[Frame] = deque(maxlen=max(1, capacity))
        self._lock = threading.Lock()
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._clock = clock
        self.changes = 0          # goes up once per frame pushed with changed=True
        self.pushed = 0

    def push(self, frame: Frame) -> None:
        with self._lock:
            prev = self._frames[-1] if self._frames else None
            frame.changed = prev is None or prev.jpeg != frame.jpeg
            self._frames.append(frame)
            self.pushed += 1
            if frame.changed:
                self.changes += 1
        self.wake()

    def wake(self) -> None:
        with self._lock:
            waiters = list(self._waiters)
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def latest(self) -> Frame | None:
        with self._lock:
            return self._frames[-1] if self._frames else None

    def find(self, seq: int) -> Frame | None:
        with self._lock:
            for f in reversed(self._frames):
                if f.seq == seq:
                    return f
        return None

    def frames(self) -> list[Frame]:
        with self._lock:
            return list(self._frames)

    def latest_n(self, n: int) -> list[Frame]:
        with self._lock:
            return list(self._frames)[-max(1, n):]

    async def wait_for(self, predicate, timeout: float) -> Frame | None:
        """Wait until the newest frame satisfies predicate(frame), or time out."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        event = asyncio.Event()
        entry = (loop, event)
        with self._lock:
            self._waiters.append(entry)
        try:
            while True:
                f = self.latest()
                if f is not None and predicate(f):
                    return f
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                event.clear()
                try:
                    await asyncio.wait_for(event.wait(), remaining)
                except asyncio.TimeoutError:
                    f = self.latest()
                    return f if f is not None and predicate(f) else None
        finally:
            with self._lock:
                if entry in self._waiters:
                    self._waiters.remove(entry)

    async def wait_newer(self, seq: int, timeout: float) -> Frame | None:
        return await self.wait_for(lambda f: f.seq > seq, timeout)

    async def wait_after(self, t: float, timeout: float) -> Frame | None:
        return await self.wait_for(lambda f: f.t > t, timeout)

    def first_showing(self, posted_brain_t: float, acked_brain_t: float) -> Frame | None:
        """The earliest changed frame that shows an input posted at a given time.

        With a `captured` time, a frame counts if it was captured after the
        post; without one, only frames that arrived after the ack count.
        """
        with self._lock:
            frames = list(self._frames)
        for f in frames:
            if not f.changed:
                continue
            captured = f.meta.get("captured")
            if isinstance(captured, (int, float)) and not isinstance(captured, bool):
                if f.client_to_brain(float(captured)) > posted_brain_t:
                    return f
            elif f.t > acked_brain_t:
                return f
        return None
