"""The user's lasting memory: short notes Palantiri keeps between sessions.

The user asks for them ("remember that I...", "from now on...", "next time...")
and Live or the planner saves one short note each. They live in one private file
on this Mac (``PALANTIRI_MEMORY_FILE`` overrides the path), go to the user's own
model with each request as context, and are listed and deleted in Settings.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MAX_ITEMS = 100
MAX_TEXT = 300
_lock = threading.Lock()


def path() -> Path:
    override = os.environ.get("PALANTIRI_MEMORY_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / "Palantiri" / "memory.json"


def _clean(text: object) -> str:
    if not isinstance(text, str):
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_TEXT]


def items() -> list[dict[str, Any]]:
    """Every saved note, oldest first: {id, text, created}."""
    with _lock:
        return _read()


def _read() -> list[dict[str, Any]]:
    try:
        data = json.loads(path().read_text("utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("items") if isinstance(data, dict) else None
    out = []
    for r in rows or []:
        if isinstance(r, dict) and isinstance(r.get("id"), str) and _clean(r.get("text")):
            out.append({"id": r["id"], "text": _clean(r["text"]), "created": float(r.get("created") or 0)})
    return out[-MAX_ITEMS:]


def _write(rows: list[dict[str, Any]]) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p.parent, 0o700)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".memory-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "items": rows[-MAX_ITEMS:]}, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _same(a: str, b: str) -> bool:
    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return norm(a) == norm(b)


def add(text: object) -> dict[str, Any] | None:
    """Save one note (a repeat of an existing one is not saved twice)."""
    clean = _clean(text)
    if not clean:
        return None
    with _lock:
        rows = _read()
        for r in rows:
            if _same(r["text"], clean):
                return r
        row = {"id": uuid.uuid4().hex[:10], "text": clean, "created": time.time()}
        rows.append(row)
        _write(rows)
        return row


def forget(what: object) -> list[dict[str, Any]]:
    """Remove notes by id, or every note that contains all the words of `what`."""
    key = _clean(what)
    if not key:
        return []
    words = [w for w in re.findall(r"[a-z0-9]+", key.lower()) if len(w) > 2]
    with _lock:
        rows = _read()
        gone = [r for r in rows if r["id"] == key
                or (words and all(w in r["text"].lower() for w in words))]
        if gone:
            _write([r for r in rows if r not in gone])
        return gone


def clear() -> None:
    with _lock:
        _write([])


def block() -> str:
    """The notes as prompt lines ('' when there are none)."""
    return "\n".join(f"- {r['text']}" for r in items())
