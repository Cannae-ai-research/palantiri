"""Google Gemini for the planner: plain text, and Gemini's own computer-use tool.

Both talk to `streamGenerateContent?alt=sse` with httpx and an
`x-goog-api-key` header (GEMINI_API_KEY, else GOOGLE_API_KEY).

* `gemini:<model>` streams the model's text, which is Palantiri command
  lines. Gemini writes points on a 0-1000 grid whatever the prompt says, so
  its coordinate space is norm1000.
* `gemini-computer-use:<model>` turns on the native `computerUse` tool and
  converts each function call (points on a 0-999 grid) into command lines in
  the newest frame's pixels.

Both pick the lowest-latency thinking setting the model accepts and, when a
model refuses that setting with HTTP 400, retry the turn once without it
(and stop sending it from then on).
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import httpx

from palantiri import redact
from palantiri.elements import quote

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-3.1-flash-lite"
COMPUTER_USE_MODEL = "gemini-3.5-flash-lite"
KEY_ENVS = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
NO_KEY = "no Gemini API key (set GEMINI_API_KEY)"
TIMEOUT = httpx.Timeout(60.0, connect=10.0, write=30.0, pool=10.0)


class GeminiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def api_key() -> str:
    for name in KEY_ENVS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def base_url(provider_id: str = "gemini") -> str:
    for pid in (provider_id, "gemini"):
        env = os.environ.get(f"PALANTIRI_{pid.upper().replace('-', '_')}_BASE_URL", "").strip()
        if env:
            return env.rstrip("/")
    return DEFAULT_BASE_URL


def default_thinking(model: str) -> dict | None:
    """The lowest-latency thinking setting for a control loop, from the model id.

    Gemini 4 models take `low` as their lowest level (live, image, speech,
    embedding and decision models take none). Pro models keep their defaults.
    Gemini 2 Flash takes a zero budget; Gemini 3 Flash takes `minimal`,
    except 3.8 and later, which start at `low`.
    """
    m = re.search(r"gemini-(\d+)(?:\.(\d+))?", model)
    major = int(m.group(1)) if m else 2
    minor = int(m.group(2)) if m and m.group(2) is not None else 0
    if major >= 4:
        if any(tag in model for tag in ("live", "image", "tts", "embedding", "decision")):
            return None
        return {"thinkingLevel": "low"}
    if "flash" not in model:
        return None
    if major < 3:
        return {"thinkingBudget": 0}
    if major == 3 and minor >= 8:
        return {"thinkingLevel": "low"}
    return {"thinkingLevel": "minimal"}


# --------------------------------------------------------------------------- HTTP


def error_text(body: bytes, limit: int = 400) -> str:
    """A short, key-free description of an error body."""
    text = body.decode("utf-8", "replace")
    try:
        data: Any = json.loads(text)
    except ValueError:
        data = None
    if data is not None:
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, list) and err and isinstance(err[0], dict):
            err = err[0].get("error", err[0])
        if isinstance(err, dict):
            msg = str(err.get("message") or err.get("type") or err.get("status") or err)
            code = err.get("code", err.get("status"))
            if isinstance(code, (str, int)) and not isinstance(code, bool) and str(code) not in msg:
                msg = f"{msg} ({code})"
            text = msg
        else:
            text = str(err)
    return redact.redact(text.strip(), provider_text=True)[:limit]


class _Pool:
    """One httpx client per event loop, reused across turns (warm TLS)."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def get(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._loop is not loop:
            self._client = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False,
                                             headers={"user-agent": "palantiri"})
            self._loop = loop
        return self._client


_POOL = _Pool()


async def sse_json(url: str, headers: dict[str, str], payload: dict, timing: Any = None) -> AsyncIterator[dict]:
    """POST `payload` and yield each SSE `data:` JSON object.

    HTTP errors raise GeminiError("HTTP <status> from <host>: <text>").
    """
    client = _POOL.get()
    host = httpx.URL(url).host
    try:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if timing is not None and getattr(timing, "headers_at", None) is None:
                timing.headers_at = time.monotonic()
            if resp.status_code >= 400:
                body = await resp.aread()
                status = resp.status_code
                raise GeminiError(f"HTTP {status} from {host}: {error_text(body)}", status=status,
                                  retryable=status in (408, 409, 429) or status >= 500)
            pending: list[str] = []

            def flush() -> dict | None:
                if not pending:
                    return None
                raw = "\n".join(pending)
                pending.clear()
                try:
                    value = json.loads(raw)
                except ValueError:
                    return None
                return value if isinstance(value, dict) else None

            async for line in resp.aiter_lines():
                if not line.strip():
                    ev = flush()
                    if ev is not None:
                        yield ev
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                if not pending:
                    # Servers that skip the blank separator: a whole JSON line goes at once.
                    try:
                        value = json.loads(data)
                    except json.JSONDecodeError as exc:
                        if exc.pos != len(data):
                            continue          # junk, skipped
                        pending.append(data)  # truncated: wait for the rest
                        continue
                    if isinstance(value, dict):
                        yield value
                    continue
                pending.append(data)
            ev = flush()
            if ev is not None:
                yield ev
    except httpx.TimeoutException as exc:
        raise GeminiError(f"Gemini did not answer in time ({type(exc).__name__})", retryable=True) from None
    except httpx.TransportError as exc:
        raise GeminiError(f"cannot reach {host} ({type(exc).__name__})", retryable=True) from None


def _image_part(jpeg: bytes, camel: bool) -> dict:
    data = base64.b64encode(jpeg).decode()
    if camel:
        return {"inlineData": {"mimeType": "image/jpeg", "data": data}}
    return {"inline_data": {"mime_type": "image/jpeg", "data": data}}


def contents_for(messages: Sequence[Any], images: Sequence[Any], *, camel: bool = False) -> tuple[list[dict], str]:
    """(contents, system text). Images go first in the last user turn."""
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    contents: list[dict] = []
    for m in messages:
        if m.role == "system":
            continue
        role = "model" if m.role == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": m.content}] if m.content else []})
    if images:
        if not contents or contents[-1]["role"] != "user":
            contents.append({"role": "user", "parts": []})
        contents[-1]["parts"] = [*(_image_part(i.jpeg, camel) for i in images), *contents[-1]["parts"]]
    contents = [c for c in contents if c["parts"]]
    return contents, system


def build_payload(messages: Sequence[Any], images: Sequence[Any], max_tokens: int, thinking: dict | None) -> dict:
    contents, system = contents_for(messages, images)
    gen: dict[str, Any] = {"maxOutputTokens": max_tokens, "temperature": 0.2}
    if thinking:
        gen["thinkingConfig"] = dict(thinking)
    payload: dict[str, Any] = {"contents": contents, "generationConfig": gen}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return payload


def _drop_thinking(payload: dict, exc: GeminiError) -> bool:
    """A 400 may mean the model refuses the thinking setting: drop it for one retry."""
    if not str(exc).startswith("HTTP 400 from "):
        return False
    return payload.get("generationConfig", {}).pop("thinkingConfig", None) is not None


def _stream_error(ev: dict, what: str = "Gemini") -> GeminiError:
    err = ev["error"] if isinstance(ev.get("error"), dict) else {}
    status = err.get("status") or err.get("code") or "unknown"
    detail = redact.redact(str(err.get("message") or ""), provider_text=True)[:200]
    return GeminiError(f"{what} error: {status}" + (f": {detail}" if detail else ""))


def _usage(ev: dict, timing: Any) -> None:
    usage = ev.get("usageMetadata")
    if isinstance(usage, Mapping) and timing is not None:
        if usage.get("promptTokenCount") is not None:
            timing.input_tokens = usage.get("promptTokenCount")
        if usage.get("candidatesTokenCount") is not None:
            timing.output_tokens = usage.get("candidatesTokenCount")


def _first_token(timing: Any) -> None:
    if timing is not None and getattr(timing, "first_token_at", None) is None:
        timing.first_token_at = time.monotonic()


def _reset(timing: Any) -> None:
    if timing is not None:
        timing.headers_at = timing.first_token_at = None


# --------------------------------------------------------------------------- gemini:


class GeminiChat:
    """`gemini:<model>`: text out, norm1000 points."""

    coordinate_space = "norm1000"

    def __init__(self, model: str, provider_id: str = "gemini"):
        self.model = (model or DEFAULT_MODEL).removeprefix("models/")
        self.provider_id = provider_id
        self.thinking = default_thinking(self.model)

    def url(self) -> str:
        return f"{base_url(self.provider_id)}/models/{self.model}:streamGenerateContent?alt=sse"

    async def stream(self, messages: Sequence[Any], images: Sequence[Any] = (), max_tokens: int = 600,
                     timing: Any = None) -> AsyncIterator[str]:
        key = api_key()
        if not key:
            raise GeminiError(NO_KEY)
        headers = {"x-goog-api-key": key, "content-type": "application/json"}
        payload = build_payload(messages, images, max_tokens, self.thinking)
        retried = False
        while True:
            yielded = False
            try:
                async for ev in sse_json(self.url(), headers, payload, timing):
                    if "error" in ev:
                        raise _stream_error(ev)
                    for cand in ev.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            text = part.get("text")
                            if text and not part.get("thought"):
                                _first_token(timing)
                                if not yielded:
                                    yielded = not retried or not text.isspace()
                                yield text
                    _usage(ev, timing)
            except GeminiError as exc:
                if not yielded and _drop_thinking(payload, exc):
                    retried = True
                    _reset(timing)
                    continue
                raise
            if retried and yielded:
                self.thinking = None
            return


# --------------------------------------------------------------------------- gemini-computer-use:

GRID = 1000
DEFAULT_SCROLL = 300
MAX_TYPE = 2000
MAX_WAIT_MS = 10_000
SEARCH_URL = "https://www.google.com"
EMPTY_TURN = "Inspect the screen and choose the next action."
# Gemini's X11 / Playwright / W3C key names, as Palantiri names them.
_KEYS = {
    "control_l": "control", "control_r": "rightcontrol", "ctrl_l": "control", "ctrl_r": "rightcontrol",
    "shift_l": "shift", "shift_r": "rightshift", "alt_l": "option", "alt_r": "rightoption",
    "option_l": "option", "option_r": "rightoption", "super_l": "cmd", "super_r": "rightcmd",
    "meta_l": "cmd", "meta_r": "rightcmd", "command_l": "cmd", "command_r": "rightcmd",
    "caps_lock": "capslock", "arrow_left": "left", "arrow_right": "right", "arrow_up": "up",
    "arrow_down": "down", "kp_enter": "return", "linefeed": "return", "prior": "pageup", "next": "pagedown",
    "bracketleft": "[", "bracketright": "]", "apostrophe": "'", "audio_raise_volume": "volumeup",
    "audio_lower_volume": "volumedown", "audio_mute": "mute",
    # X11's Delete deletes forward; BackSpace is the Mac's delete key.
    "delete": "forwarddelete",
}


def say(text: str) -> str:
    return f"say {quote(' '.join(text.split()) or 'action noted')}"


def grid_to_px(value: Any, size: int) -> int:
    """A 0-999 grid coordinate in pixels of an axis `size` long."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"invalid coordinate {value!r}")
    v = max(0.0, min(float(GRID - 1), float(value)))
    return max(0, min(size - 1, int(v / GRID * size)))


def grid_amount(value: Any, size: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"invalid scroll amount {value!r}")
    v = max(0.0, min(float(GRID), abs(float(value))))
    return max(1, round(v / GRID * size))


def gemini_key(raw: Any) -> str | None:
    from palantiri.command import canonical_key

    if not isinstance(raw, str):
        return None
    if raw == " ":
        return "space"
    token = raw.strip().lower()
    if not token:
        return None
    return canonical_key(_KEYS.get(token, token))


def _xy(args: Mapping[str, Any], w: int, h: int, xk: str = "x", yk: str = "y") -> tuple[int, int] | None:
    if xk not in args or yk not in args:
        return None
    try:
        return grid_to_px(args[xk], w), grid_to_px(args[yk], h)
    except ValueError:
        return None


def _unsupported(name: str, args: Mapping[str, Any], detail: str = "") -> list[str]:
    bits = [f"I cannot do the Gemini action {name or 'unknown'}"]
    if detail:
        bits.append(detail)
    intent = args.get("intent")
    if isinstance(intent, str) and intent.strip():
        bits.append(f"intent: {intent.strip()}")
    return [say("; ".join(bits))]


def action_to_lines(name: str, args: Mapping[str, Any] | None, width: int, height: int) -> list[str]:
    """One Gemini computer-use function call as Palantiri command lines (frame pixels).

    Anything unknown or invalid, and safety decisions that block or need a
    confirmation, become a `say` line: nothing is dropped silently.
    """
    action = (name or "").strip().lower()
    a: Mapping[str, Any] = args if isinstance(args, Mapping) else {}
    safety = a.get("safety_decision")
    if isinstance(safety, Mapping):
        decision = str(safety.get("decision", "")).strip().lower()
        why = str(safety.get("explanation") or "").strip()
        if decision == "blocked":
            return [say(f"Gemini blocked {action}" + (f": {why}" if why else ""))]
        if decision == "require_confirmation":
            return [say(f"Gemini wants your confirmation before {action}" + (f": {why}" if why else ""))]

    def point(verb: str) -> list[str]:
        pt = _xy(a, width, height)
        return [verb.format(x=pt[0], y=pt[1])] if pt else _unsupported(action, a, "missing or invalid x/y")

    if action in ("click", "click_at", "left_click"):
        return point("click {x} {y}")
    if action == "double_click":
        return point("double {x} {y}")
    if action == "triple_click":
        return point("click {x} {y} left x3")
    if action == "right_click":
        return point("click {x} {y} right")
    if action == "middle_click":
        return point("click {x} {y} middle")
    if action in ("move", "hover_at", "mouse_move"):
        return point("move {x} {y}")
    if action == "drag_and_drop":
        start = _xy(a, width, height, "start_x", "start_y") or _xy(a, width, height)
        end = _xy(a, width, height, "end_x", "end_y") or _xy(a, width, height, "destination_x", "destination_y")
        if start is None or end is None:
            return _unsupported(action, a, "missing or invalid drag points")
        return [f"drag {start[0]} {start[1]} {end[0]} {end[1]}"]
    if action in ("scroll", "scroll_at", "scroll_document"):
        pt = _xy(a, width, height) or (grid_to_px(500, width), grid_to_px(500, height))
        direction = str(a.get("direction", "down")).strip().lower()
        amount = a.get("magnitude_in_pixels", a.get("magnitude", DEFAULT_SCROLL))
        try:
            if direction in ("down", "up"):
                dx, dy = 0, grid_amount(amount, height) * (1 if direction == "down" else -1)
            elif direction in ("right", "left"):
                dx, dy = grid_amount(amount, width) * (1 if direction == "right" else -1), 0
            else:
                return _unsupported(action, a, f"unknown scroll direction {direction!r}")
        except ValueError as exc:
            return _unsupported(action, a, str(exc))
        return [f"scroll {pt[0]} {pt[1]} {dx} {dy}"]
    if action in ("type", "type_text_at", "type_text"):
        lines: list[str] = []
        if "x" in a and "y" in a:
            pt = _xy(a, width, height)
            if pt is None:
                return _unsupported(action, a, "invalid x/y")
            lines.append(f"click {pt[0]} {pt[1]}")
        if a.get("clear_before_typing"):
            lines += ["press cmd+a", "press delete"]
        text = a.get("text")
        if isinstance(text, str) and text:
            lines += [f"type {quote(text[i:i + MAX_TYPE])}" for i in range(0, len(text), MAX_TYPE)]
        if a.get("press_enter"):
            lines.append("press return")
        return lines or _unsupported(action, a, "nothing to type")
    if action in ("press_key", "key_down", "key_up"):
        key = gemini_key(a.get("key"))
        if key is None:
            return _unsupported(action, a, f"unknown key {a.get('key')!r}")
        verb = {"press_key": "press", "key_down": "hold", "key_up": "release"}[action]
        return [f"{verb} {key}"]
    if action in ("hotkey", "key_combination"):
        raw = a.get("keys")
        parts = [p for p in raw.split("+") if p] if isinstance(raw, str) else (
            [str(p) for p in raw] if isinstance(raw, list) else [])
        keys = [gemini_key(p) for p in parts]
        if not keys or any(k is None for k in keys):
            return _unsupported(action, a, f"unknown keys {raw!r}")
        return ["press " + "+".join(k for k in keys if k)]
    if action in ("wait", "wait_5_seconds"):
        secs = 5 if action == "wait_5_seconds" else a.get("seconds", 1)
        if isinstance(secs, bool) or not isinstance(secs, (int, float)) or not math.isfinite(secs):
            return _unsupported(action, a, f"invalid seconds {secs!r}")
        return [f"wait {max(0, min(MAX_WAIT_MS, round(float(secs) * 1000)))}"]
    if action in ("mouse_down", "mouse_up"):
        button = str(a.get("button", "left")).strip().lower()
        button = button if button in ("left", "right", "middle") else "left"
        lines = []
        if "x" in a or "y" in a:
            pt = _xy(a, width, height)
            if pt is None:
                return _unsupported(action, a, "invalid x/y")
            lines.append(f"move {pt[0]} {pt[1]}")
        lines.append(("hold mouse" + ("" if button == "left" else f" {button}")) if action == "mouse_down"
                     else "release mouse")
        return lines
    if action == "navigate":
        url = a.get("url")
        if isinstance(url, str) and url.strip():
            url = url.strip()
            return [f"open {quote(url if '://' in url else 'https://' + url)}"]
        return _unsupported(action, a, "no url")
    if action == "open_app":
        app = a.get("app_name") or a.get("name")
        if isinstance(app, str) and app.strip():
            return [f"open {quote(app.strip())}"]
        return _unsupported(action, a, "no app name")
    if action in ("search", "open_web_browser"):
        return [f"open {quote(SEARCH_URL)}"]
    if action == "go_back":
        return ["press cmd+["]
    if action == "go_forward":
        return ["press cmd+]"]
    return _unsupported(action, a)


def _command_line(line: str) -> bool:
    """Whether the model wrote a Palantiri command itself (passed through as is)."""
    from palantiri.grammar import BASE_VERBS

    word = line.split(maxsplit=1)[0] if line.split() else ""
    return word in BASE_VERBS


class GeminiComputerUse:
    """`gemini-computer-use:<model>`: Gemini's native computer-use tool, as command lines."""

    coordinate_space = "pixels"   # the 0-999 grid is converted here
    default_size = (1280, 800)

    def __init__(self, model: str, provider_id: str = "gemini-computer-use"):
        self.model = (model or COMPUTER_USE_MODEL).removeprefix("models/")
        self.provider_id = provider_id
        default = default_thinking(self.model)
        self.thinking_level: str | None = default.get("thinkingLevel") if default else None

    def url(self) -> str:
        return f"{base_url(self.provider_id)}/models/{self.model}:streamGenerateContent?alt=sse"

    def payload(self, messages: Sequence[Any], images: Sequence[Any], max_tokens: int) -> dict:
        contents, system = contents_for(messages, images, camel=True)
        if not contents:
            contents = [{"role": "user", "parts": [{"text": EMPTY_TURN}]}]
        gen: dict[str, Any] = {"maxOutputTokens": max_tokens}
        if self.thinking_level:
            gen["thinkingConfig"] = {"thinkingLevel": self.thinking_level}
        payload: dict[str, Any] = {
            "contents": contents,
            "tools": [{"computerUse": {"environment": "ENVIRONMENT_DESKTOP"}}],
            "generationConfig": gen,
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        return payload

    async def stream(self, messages: Sequence[Any], images: Sequence[Any] = (), max_tokens: int = 600,
                     timing: Any = None) -> AsyncIterator[str]:
        key = api_key()
        if not key:
            raise GeminiError(NO_KEY)
        width, height = (images[-1].width, images[-1].height) if images else self.default_size
        headers = {"x-goog-api-key": key, "content-type": "application/json"}
        payload = self.payload(messages, images, max_tokens)
        retried = False
        while True:
            text: list[str] = []
            yielded = called = False

            def prose(final: bool) -> list[str]:
                """Buffered text as lines: commands pass through, prose becomes say (or done at the end)."""
                raw = "".join(text)
                text.clear()
                out, words = [], []
                for line in raw.splitlines():
                    line = line.strip().strip("`").strip()
                    if not line:
                        continue
                    if _command_line(line):
                        if words:
                            out.append(say(" ".join(words)))
                            words = []
                        out.append(line)
                    else:
                        words.append(line)
                if words:
                    summary = " ".join(words)
                    finished = final and not called and not any(o.startswith("done") for o in out)
                    # A reply with no action at all is the model's answer: the task ends with it,
                    # unless it asks the user something.
                    out.append(f"done {quote(summary)}" if finished and not summary.endswith("?") else say(summary))
                return out

            try:
                async for ev in sse_json(self.url(), headers, payload, timing):
                    if "error" in ev:
                        raise _stream_error(ev, "Gemini Computer Use")
                    _usage(ev, timing)
                    for cand in ev.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("thought"):
                                continue
                            fc = part.get("functionCall") or part.get("function_call")
                            if isinstance(fc, Mapping):
                                lines = [*prose(False), *action_to_lines(str(fc.get("name", "")), fc.get("args"),
                                                                         width, height)]
                                called = True
                                for line in lines:
                                    _first_token(timing)
                                    yielded = True
                                    yield line + "\n"
                                continue
                            piece = part.get("text")
                            if isinstance(piece, str) and piece:
                                text.append(piece)
            except GeminiError as exc:
                if not yielded and _drop_thinking(payload, exc):
                    retried = True
                    _reset(timing)
                    continue
                raise
            for line in prose(True):
                _first_token(timing)
                yielded = True
                yield line + "\n"
            if retried and yielded:
                self.thinking_level = None
            return


# --------------------------------------------------------------------------- model lists


async def _models(key: str, timeout: float) -> list[dict]:
    rows: list[dict] = []
    token = ""
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=4.0), follow_redirects=False) as client:
        for _ in range(5):
            params: dict[str, Any] = {"pageSize": 1000}
            if token:
                params["pageToken"] = token
            resp = await client.get(f"{base_url()}/models", headers={"x-goog-api-key": key}, params=params)
            resp.raise_for_status()
            data = resp.json()
            data = data if isinstance(data, dict) else {}
            rows += [r for r in data.get("models") or [] if isinstance(r, dict)]
            token = str(data.get("nextPageToken") or "")
            if not token:
                break
    return rows


def _name(row: dict) -> str:
    return str(row.get("name") or "").removeprefix("models/")


async def list_models(timeout: float = 8.0) -> list[str]:
    """Gemini models that see images and generate content (GET /models), newest names first."""
    key = api_key()
    if not key:
        return []
    out = []
    for row in await _models(key, timeout):
        name = _name(row)
        if not name.startswith("gemini-") or "generateContent" not in (row.get("supportedGenerationMethods") or []):
            continue
        # Speech, image-generation, embedding and live variants cannot plan from a screenshot.
        if any(t in name for t in ("embedding", "tts", "image", "live", "audio")):
            continue
        out.append(name)
    return sorted(dict.fromkeys(out), reverse=True)


async def list_live_models(timeout: float = 8.0) -> list[str]:
    """Gemini models that serve the Live API (bidiGenerateContent)."""
    key = api_key()
    if not key:
        return []
    out = [_name(r) for r in await _models(key, timeout)
           if "bidiGenerateContent" in (r.get("supportedGenerationMethods") or []) and _name(r).startswith("gemini")]
    return sorted(dict.fromkeys(out), reverse=True)
