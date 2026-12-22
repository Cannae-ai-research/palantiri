"""Only one agent acts on the computer at a time (spec 1.14).

A run that posts real input takes an exclusive, non-blocking lock on
~/.palantiri/acting.lock. The OS drops the lock when the process exits or
crashes, so there is nothing stale to clean up.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

ACTING = (
    "Another Palantiri agent is acting on this computer. Stop it first (Esc twice, or Stop in the app), "
    "then try again."
)


def default_path() -> Path:
    return Path.home() / ".palantiri" / "acting.lock"


class ActingLockError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code            # "agent_acting" | "acting_lock"
        self.message = message


class ActingLock:
    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path is not None else default_path()
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        try:
            d = self.path.parent
            if not d.exists():
                d.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.chmod(d, 0o700)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            raise ActingLockError(
                "acting_lock",
                f"Palantiri cannot create its acting lock ({reason}), so it will not act. "
                "Check that your home folder is writable, then try again.",
            ) from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise ActingLockError("agent_acting", ACTING) from None
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        self._fd = fd

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> ActingLock:
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()
