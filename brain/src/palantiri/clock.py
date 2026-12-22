"""Six clocks per action: where the time between seeing and doing goes."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


class SessionClock:
    """Monotonic seconds since the session began."""

    def __init__(self) -> None:
        self._t0 = time.monotonic()

    def now(self) -> float:
        return time.monotonic() - self._t0


@dataclass
class Marks:
    cmd_id: str
    frame_t: float | None = None
    request_t: float | None = None
    headers_t: float | None = None
    line_start_t: float | None = None
    line_done_t: float | None = None
    dispatched_t: float | None = None
    app_response_t: float | None = None
    feedback_t: float | None = None
    reported: tuple[float | None, float | None] | None = field(default=None, repr=False)

    @staticmethod
    def _ms(a: float | None, b: float | None) -> float | None:
        if a is None or b is None:
            return None
        return round((b - a) * 1000, 1)

    def report(self) -> dict:
        return {
            "cmd_id": self.cmd_id,
            "obs": self._ms(self.frame_t, self.request_t),
            "net": self._ms(self.request_t, self.headers_t),
            "inf": self._ms(self.headers_t if self.headers_t is not None else self.request_t, self.line_start_t),
            "line": self._ms(self.line_start_t, self.line_done_t),
            "disp": self._ms(self.line_done_t, self.dispatched_t),
            "app": self._ms(self.dispatched_t, self.app_response_t),
            "fb": self._ms(self.app_response_t, self.feedback_t),
        }

    def total_ms(self) -> float | None:
        return self._ms(self.frame_t, self.dispatched_t)

    def needs_resend(self) -> bool:
        if self.app_response_t is None:
            return False
        pair = (self.app_response_t, self.feedback_t)
        if pair == self.reported:
            return False
        self.reported = pair
        return True
