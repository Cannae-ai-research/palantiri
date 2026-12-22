"""The client-brain wire format: JSON envelopes and binary media packets."""

from __future__ import annotations

import json
import math
import struct
import uuid
from dataclasses import dataclass
from typing import Any

PATH = "/v1/session"
DEFAULT_PORT = 8765
MAX_MESSAGE = 8 << 20

MODES = ("dry-run", "action", "background", "guide")
DEFAULT_MODE = "dry-run"
PLATFORMS = ("macos", "windows", "linux")
CAPABILITIES = ("ax.query", "ax.elements", "live", "voice.out", "draw", "draw.visible", "routines")

# Binary media: kind (u8), ts (f64), seq (u32), big endian, then payload.
MEDIA_HEADER = struct.Struct(">BdI")
KIND_FRAME = 1
KIND_AUDIO = 2
KIND_VOICE = 3

AUDIO_RATE = 24_000
AUDIO_MAX_SECONDS = 120
AUDIO_MAX_BYTES = AUDIO_RATE * 2 * AUDIO_MAX_SECONDS
MAX_FRAME_PIXELS = 16_000_000

CLIENT_EVENTS = frozenset({
    "session.create", "input.text.append", "input.audio.end", "computer.command.results",
    "computer.input.nack", "task.activate", "task.dismiss", "task.finish", "confirm.reply",
    "client.state", "media.frame.meta", "live.start", "live.stop", "ax.result", "ax.elements",
    "memory.set", "answer.insert", "draw.event", "routines.set", "voice.set", "voice.stop",
})
BRAIN_EVENTS = frozenset({
    "session.created", "computer.label.updated", "computer.commands", "computer.safety.started",
    "computer.safety.finished", "confirm.request", "ink.draw", "say", "task.updated", "clock.report",
    "error", "live.state", "live.transcript", "live.activity", "ax.query", "voice.started", "voice.finished",
})

# Status labels shown by the client.
LISTENING = "Listening"
THINKING = "Thinking"
WORKING = "Working"
WAITING = "Waiting for you"
PAUSED = "Paused"

GENERIC_BAD_EVENT = "Invalid event or busy session"


class BadEvent(ValueError):
    """A client event that fails validation. Reported as `bad_event`."""


def new_event_id() -> str:
    return "evt_" + uuid.uuid4().hex


def new_session_id() -> str:
    return "s_" + uuid.uuid4().hex


def cmd_id(serial: int) -> str:
    return f"c_{serial:012d}"


def cmd_serial(value: object) -> int:
    """The serial in `c_000000000007`, or 0 when it is not one."""
    if isinstance(value, str) and value.startswith("c_") and value[2:].isdigit():
        return int(value[2:])
    return 0


def dumps(obj: Any) -> str:
    return json.dumps(obj, allow_nan=False, separators=(",", ":"), ensure_ascii=False)


def envelope(type_: str, data: dict[str, Any], session: str, ts: float) -> str:
    return dumps({"type": type_, "id": new_event_id(), "session": session, "ts": round(ts, 6), "data": data})


def parse_envelope(text: str) -> tuple[str, dict[str, Any]]:
    try:
        obj = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise BadEvent("not json") from exc
    if not isinstance(obj, dict):
        raise BadEvent("not an object")
    type_ = obj.get("type")
    data = obj.get("data")
    if not isinstance(type_, str) or not isinstance(data, dict):
        raise BadEvent("missing type or data")
    return type_, data


@dataclass(frozen=True, slots=True)
class Media:
    kind: int
    ts: float
    seq: int
    payload: bytes


def pack_media(kind: int, ts: float, seq: int, payload: bytes) -> bytes:
    return MEDIA_HEADER.pack(kind, ts, seq) + payload


def unpack_media(blob: bytes) -> Media:
    if len(blob) < MEDIA_HEADER.size:
        raise BadEvent("short media packet")
    kind, ts, seq = MEDIA_HEADER.unpack_from(blob)
    if not math.isfinite(ts) or ts < 0:
        raise BadEvent("bad media ts")
    return Media(kind, ts, seq, bytes(blob[MEDIA_HEADER.size:]))


def is_printable(value: object, max_len: int, *, allow_empty: bool = False) -> bool:
    if not isinstance(value, str) or len(value) > max_len:
        return False
    if not value and not allow_empty:
        return False
    return value.isprintable()


def finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def point(value: object) -> tuple[float, float] | None:
    if not isinstance(value, dict):
        return None
    x, y = finite_number(value.get("x")), finite_number(value.get("y"))
    if x is None or y is None:
        return None
    return x, y


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from a JPEG's SOF marker, without decoding pixels."""
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xFF:
            i += 1
            continue
        length = (data[i + 2] << 8) | data[i + 3]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h = (data[i + 5] << 8) | data[i + 6]
            w = (data[i + 7] << 8) | data[i + 8]
            return (w, h) if w and h else None
        i += 2 + length
    return None
