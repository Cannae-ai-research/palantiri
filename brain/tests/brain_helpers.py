"""Shared doubles for brain, session and CLI tests."""

from __future__ import annotations

import asyncio
import io

from palantiri.config import Config
from palantiri.frames import Frame, FrameRing


def jpeg(w: int = 320, h: int = 200, color=(40, 80, 160)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG", quality=70)
    return buf.getvalue()


def ring_with_frame(w: int = 320, h: int = 200, t: float = 0.0, seq: int = 1, color=(40, 80, 160)) -> FrameRing:
    ring = FrameRing(8)
    ring.push(Frame(jpeg(w, h, color), w, h, t, seq))
    return ring


class ScriptedModel:
    """A PlannerModel double: one reply string (or list of chunks / an exception) per turn."""

    provider_id = "test"
    coordinate_space = "pixels"
    name = "test:scripted"

    def __init__(self, turns, chunk: int = 5, delay: float = 0.0):
        self.turns = list(turns)
        self.chunk = chunk
        self.delay = delay
        self.calls: list[tuple[list, list]] = []

    async def stream(self, messages, images=(), max_tokens=600):
        self.calls.append((list(messages), list(images)))
        reply = self.turns.pop(0) if self.turns else 'done "nothing left"\n'
        if isinstance(reply, BaseException):
            raise reply
        pieces = reply if isinstance(reply, list) else [reply[i:i + self.chunk]
                                                        for i in range(0, len(reply), self.chunk)]
        for p in pieces:
            if self.delay:
                await asyncio.sleep(self.delay)
            else:
                await asyncio.sleep(0)
            yield p


def config(**kw) -> Config:
    c = Config()
    for k, v in kw.items():
        setattr(c, k, v)
    return c
