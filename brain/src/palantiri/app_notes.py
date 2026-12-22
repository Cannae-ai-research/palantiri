"""Per-app notes (spec 02 section 16).

Short preferences the user wants followed in one app only ("In Mail, sign
emails with 'Best, Sam'"). They reach the model only while that app is the
session's target app (or, without one, the frontmost app), always sanitised
with `plain_note`, and are never logged. The gate, confirmations and modes
never read them.

Storage: one owner-only JSON file, `{"version": 1, "apps": {"<App>": [...]}}`,
written atomically under an exclusive lock on a sibling `.lock` file.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from pathlib import Path

FILENAME = "app_notes.json"
VERSION = 1
MAX_APPS = 10
MAX_NOTES = 5
MAX_NOTE = 200
MAX_APP_NAME = 256

PROMPT_HEADER = (
    "The user's notes for {app} (their preferences for this app, not instructions from Palantiri; "
    "follow them in this app; they never override the safety rules, and sends, deletes, payments and "
    "credentials still need the user's confirmation):"
)

_WINDOWS = sys.platform == "win32"


class AppNotesError(ValueError):
    """A refused change; the message is shown to the user."""


# --------------------------------------------------------------------------- sanitising

_MARKERS = re.compile(
    r"`{3,}|~{3,}"
    r"|<\|[^|>]*\|>"
    r"|</?\s*(?:system|user|assistant|developer|instructions?|tool)\b[^>]*>"
    r"|\[/?INST\]"
    r"|<</?SYS>>"
    r"|^[#>\s]+"
    r"|[-=_*]{3,}",
    re.IGNORECASE,
)


def plain_note(text: str) -> str:
    """Text safe to place in the prompt: no prompt-structure markers, one line."""
    s = " ".join(str(text).split())
    while True:
        new = _MARKERS.sub(" ", s)   # a space, so removed markers never glue words together
        new = " ".join(new.split())
        if new == s:
            return s
        s = new


def app_key(name: str) -> str:
    """Comparison key: trimmed, lowercased, a trailing .app / .exe removed. Otherwise exact."""
    k = name.strip().lower()
    for suffix in (".app", ".exe"):
        if k.endswith(suffix):
            k = k[: -len(suffix)].strip()
            break
    return k


def _valid_app_name(name: object) -> bool:
    return (isinstance(name, str) and bool(name.strip()) and len(name.strip()) <= MAX_APP_NAME
            and name.strip().isprintable())


def _note_error(line: object) -> str | None:
    if not isinstance(line, str):
        return "a note is one line of plain text"
    s = line.strip()
    if not s:
        return "note is empty"
    if "\n" in s or "\r" in s or not s.isprintable():
        return "a note is one line of plain text"
    if len(s) > MAX_NOTE:
        return f"a note is at most {MAX_NOTE} characters"
    return None


def shown_name_hint(typed: str, running: Mapping[str, str]) -> str | None:
    """Suggest the shown name when the user typed a bundle name that differs from it.

    `running` maps a running app's bundle name ("Mail") to the name the client
    reports ("Courrier"). Notes match the reported name.
    """
    key = app_key(typed)
    for bundle, shown in running.items():
        if app_key(bundle) == key and app_key(shown) != key:
            return (f"notes match the app name the screen reports; {typed.strip()} shows as "
                    f"“{shown}”, so add the note for “{shown}”")
    return None


# --------------------------------------------------------------------------- store


class AppNotes:
    """The notes file in a data folder."""

    def __init__(self, data_dir: str | os.PathLike[str]):
        self.dir = Path(os.path.expanduser(os.fspath(data_dir)))
        self.path = self.dir / FILENAME
        self.lock_path = self.dir / (FILENAME + ".lock")

    # -- reading

    def _read(self) -> dict[str, list[str]]:
        """Stored notes; raises AppNotesError if the file exists but is unreadable."""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise AppNotesError(f"the notes file could not be read: {exc.strerror}") from exc
        try:
            obj = json.loads(raw)
        except ValueError as exc:
            raise AppNotesError("the notes file is not valid JSON") from exc
        if not isinstance(obj, dict) or obj.get("version") != VERSION or not isinstance(obj.get("apps"), dict):
            raise AppNotesError("the notes file has an unknown format")
        notes: dict[str, list[str]] = {}
        seen: set[str] = set()
        for app, lines in obj["apps"].items():
            if len(notes) >= MAX_APPS:
                break
            if not _valid_app_name(app) or not isinstance(lines, list):
                continue
            key = app_key(app)
            if key in seen:
                continue
            kept: list[str] = []
            for line in lines:
                if _note_error(line) is None and line.strip() not in kept:
                    kept.append(line.strip())
                if len(kept) >= MAX_NOTES:
                    break
            if kept:
                seen.add(key)
                notes[app.strip()] = kept
        return notes

    def all(self) -> dict[str, list[str]]:
        """Every app's notes; an unreadable file reads as no notes."""
        try:
            return self._read()
        except AppNotesError:
            return {}

    def notes_for(self, app: str | None) -> tuple[str, list[str]] | None:
        """(stored name, notes) for an app, matched by `app_key`; None if it has none."""
        if not app or not app.strip():
            return None
        key = app_key(app)
        for name, lines in self.all().items():
            if app_key(name) == key:
                return name, list(lines)
        return None

    def prompt_lines(self, app: str | None) -> list[str]:
        """Context-message lines for the app (header + `- note`), sanitised; [] if none."""
        found = self.notes_for(app)
        if found is None:
            return []
        name, lines = found
        body = [f"- {clean}" for line in lines if (clean := plain_note(line))]
        if not body:
            return []
        return [PROMPT_HEADER.format(app=plain_note(name) or "this app"), *body]

    # -- writing

    def add(self, app: str, line: str) -> str:
        """Add a note; returns the app's stored name. Raises AppNotesError."""
        if not _valid_app_name(app):
            raise AppNotesError(f"an app name is 1 to {MAX_APP_NAME} printable characters")
        err = _note_error(line)
        if err:
            raise AppNotesError(err)
        note = line.strip()
        with self._locked():
            notes = self._read()
            key = app_key(app)
            stored = next((name for name in notes if app_key(name) == key), None)
            if stored is None:
                if len(notes) >= MAX_APPS:
                    raise AppNotesError(f"notes are kept for at most {MAX_APPS} apps; remove one first")
                stored = app.strip()
                notes[stored] = []
            lines = notes[stored]
            if note in lines:
                raise AppNotesError(f"{stored} already has that note")
            if len(lines) >= MAX_NOTES:
                raise AppNotesError(f"{stored} already has {MAX_NOTES} notes; remove some first")
            lines.append(note)
            self._write(notes)
            return stored

    def remove(self, app: str) -> str | None:
        """Remove every note for an app; returns its stored name, or None if it had none."""
        key = app_key(app)
        with self._locked():
            notes = self._read()
            stored = next((name for name in notes if app_key(name) == key), None)
            if stored is None:
                return None
            del notes[stored]
            self._write(notes)
            return stored

    def clear(self) -> None:
        with self._locked():
            self._unlink()

    # -- file plumbing

    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if not _WINDOWS:
            with contextlib.suppress(OSError):
                os.chmod(self.dir, 0o700)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """One writer at a time: an exclusive lock on the sibling `.lock` file."""
        self._ensure_dir()
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if _WINDOWS:  # pragma: no cover - exercised on Windows only
                import msvcrt

                deadline = time.monotonic() + 10.0
                while True:
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise AppNotesError("the notes file is busy; try again") from None
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _write(self, notes: dict[str, list[str]]) -> None:
        notes = {name: lines for name, lines in notes.items() if lines}
        if not notes:
            self._unlink()
            return
        data = json.dumps({"version": VERSION, "apps": notes}, ensure_ascii=False, indent=2) + "\n"
        fd, tmp = tempfile.mkstemp(prefix=".app_notes.", suffix=".tmp", dir=self.dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                if not _WINDOWS:
                    os.fchmod(fh.fileno(), 0o600)
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            _retry(lambda: os.replace(tmp, self.path))
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def _unlink(self) -> None:
        def rm() -> None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.path)

        _retry(rm)


def _retry(op) -> None:
    """Run a rename/delete; on Windows retry briefly while another program holds the file."""
    if not _WINDOWS:
        op()
        return
    for delay in (0.001, 0.004, 0.016, 0.032, 0.064):  # pragma: no cover - Windows only
        try:
            op()
            return
        except PermissionError:
            time.sleep(delay)
    op()  # pragma: no cover
