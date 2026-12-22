"""Stream guard: pass each part of the model's reply on exactly once.

Transports may re-send chunks, deliver them out of order, or restart a reply
from the beginning. Providers that can do that emit positioned deltas
(`text`, `offset`, `attempt`); plain strings carry no position and pass
through unchanged (a model may legitimately write the same line twice).
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_PENDING = 256

DIVERGED_FEEDBACK = ("Your reply started over with different lines after some had already run. "
                     "Look at the new screenshot and plan from there.")
LOST_FEEDBACK = "Part of your reply was lost in transit; the lines after it did not run."


@dataclass(frozen=True, slots=True)
class Positioned:
    text: str
    offset: int
    attempt: int = 0


class StreamGuard:
    def __init__(self) -> None:
        self.text = ""
        self.attempt = 0
        self.got = ""
        self.pending: dict[int, str] = {}
        self.repeats = 0
        self.reordered = 0
        self.restarts = 0
        self.diverged: str | None = None

    def _diverge(self, why: str) -> str:
        self.diverged = why
        return ""

    def _attach(self, offset: int, text: str) -> bool:
        """Attach a chunk that starts at or before the end of `got`. False = diverged."""
        overlap = self.got[offset:]
        if text[: len(overlap)] != overlap:
            self._diverge("the same part of the reply arrived with different text")
            return False
        self.got += text[len(overlap):]
        return True

    def feed(self, chunk) -> str:
        if self.diverged:
            return ""
        if isinstance(chunk, str):
            self.got += chunk
            return self._emit()
        text = getattr(chunk, "text", "") or ""
        offset = getattr(chunk, "offset", None)
        attempt = getattr(chunk, "attempt", 0) or 0
        if offset is None:
            self.got += text
            return self._emit()
        if attempt < self.attempt:
            self.repeats += 1
            return ""
        if attempt > self.attempt:
            self.attempt = attempt
            self.restarts += 1
            self.got = ""
            self.pending = {}
        if offset < 0:
            return self._diverge("negative offset")
        end = offset + len(text)
        if end <= len(self.got):
            if self.got[offset:end] != text:
                return self._diverge("the same part of the reply arrived with different text")
            self.repeats += 1
            return ""
        if offset > len(self.got):
            have = self.pending.get(offset)
            if have is not None:
                if have != text:
                    return self._diverge("the same part of the reply arrived with different text")
                self.repeats += 1
                return ""
            if len(self.pending) >= MAX_PENDING:
                return self._diverge("too many chunks out of order")
            self.pending[offset] = text
            self.reordered += 1
            return ""
        if not self._attach(offset, text):
            return ""
        progressed = True
        while progressed and self.pending:
            progressed = False
            for off in sorted(self.pending):
                if off <= len(self.got):
                    piece = self.pending.pop(off)
                    if off + len(piece) > len(self.got) and not self._attach(off, piece):
                        return ""
                    if off + len(piece) <= len(self.got) and self.got[off:off + len(piece)] != piece:
                        return self._diverge("the same part of the reply arrived with different text")
                    progressed = True
                    break
        return self._emit()

    def _emit(self) -> str:
        if len(self.got) <= len(self.text):
            if not self.text.startswith(self.got):
                return self._diverge("the model started its reply over with different lines")
            return ""
        if not self.got.startswith(self.text):
            return self._diverge("the model started its reply over with different lines")
        new = self.got[len(self.text):]
        self.text = self.got
        return new

    @property
    def has_gap(self) -> bool:
        return bool(self.pending)
