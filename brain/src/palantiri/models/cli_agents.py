"""Agent CLIs as planner models: Claude Code, Codex and Pi.

These use the user's own sign-in for each tool (a Claude plan, a ChatGPT plan,
or whatever Pi is logged into), so no API key goes through Palantiri. Claude
Code and Pi run once per call in print mode with every tool turned off, in an
empty private folder, without saving a session, and stream their reply back
as plain text so command lines still run the moment each one is complete.

Codex runs as one warm `codex app-server` per brain (see codex_server.py), a
fresh thread per call, streaming message deltas; `codex exec` is the fallback
when this Codex has no working app-server (or PALANTIRI_CODEX_TRANSPORT=exec).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Callable, Sequence

#: Where agent CLIs usually live when the app starts the brain with a short PATH.
_EXTRA_PATHS = (
    "~/.local/bin", "~/.claude/local", "~/.npm-global/bin", "~/.bun/bin", "~/.volta/bin",
    "/opt/homebrew/bin", "/usr/local/bin", "~/.cargo/bin",
)
#: Variables a parent Claude Code session sets; a nested CLI must not inherit them.
_PARENT_PREFIXES = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "CLAUDE_PID", "CLAUDE_EFFORT",
                    "CLAUDE_PREVIEW_")
#: Secrets Palantiri holds for other providers; agent CLIs use their own sign-in.
_PALANTIRI_SECRETS = ("PALANTIRI_OWNER_TOKEN",)

TURN_TIMEOUT_S = 90.0
STDERR_LIMIT = 4000


class CliAgentError(RuntimeError):
    """A CLI provider failed. The planner bridge maps it to ProviderError."""


@dataclass(frozen=True)
class CliInfo:
    id: str
    label: str
    binary: str
    install: str
    sign_in: str


CLAUDE_CODE = CliInfo("claude-code", "Claude Code", "claude",
                      "Install Claude Code from claude.com/code",
                      "Open Terminal, run claude and sign in, then try again.")
CODEX = CliInfo("codex", "Codex", "codex",
                "Install Codex (npm install -g @openai/codex)",
                "Open Terminal, run codex login, then try again.")
PI = CliInfo("pi", "Pi", "pi",
             "Install Pi from pi.dev",
             "Open Terminal, run pi and use /login to pick a provider, then try again.")
ALL = {c.id: c for c in (CLAUDE_CODE, CODEX, PI)}


def find_binary(name: str) -> str | None:
    """The CLI's path, looking past a minimal PATH (apps start with very little)."""
    override = os.environ.get(f"PALANTIRI_{name.upper()}_BIN", "").strip()
    if override and os.access(override, os.X_OK):
        return override
    found = shutil.which(name)
    if found:
        return found
    for folder in _EXTRA_PATHS:
        candidate = Path(os.path.expanduser(folder)) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def child_env() -> dict[str, str]:
    """The environment for a CLI: the user's own, minus a parent agent's session."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_PARENT_PREFIXES) and k not in _PALANTIRI_SECRETS}
    # A desktop Claude session points Claude Code at its own local proxy; a
    # nested CLI must talk to its real endpoint with its own sign-in.
    if "CLAUDECODE" in os.environ:
        env.pop("ANTHROPIC_BASE_URL", None)
    extra = [os.path.expanduser(p) for p in _EXTRA_PATHS]
    env["PATH"] = os.pathsep.join([env.get("PATH", ""), *extra]).strip(os.pathsep)
    env.setdefault("LANG", "en_US.UTF-8")
    env["NO_COLOR"] = "1"
    return env


def workdir() -> Path:
    """An empty private folder, so a CLI never reads the user's project files."""
    path = Path(os.path.expanduser("~/.palantiri/agent-workdir"))
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def sign_in_problem(info: CliInfo, text: str) -> str | None:
    """A friendly message when CLI output says it is not signed in."""
    low = text.lower()
    needles = ("not logged in", "please run /login", "no api key found", "no models available",
               "login required", "unauthorized", "401", "authentication", "not authenticated",
               "invalid api key", "please log in", "codex login")
    if any(n in low for n in needles):
        return f"{info.label} is not signed in. {info.sign_in}"
    return None


@dataclass
class _Timing:
    headers: Callable[[], None]
    first_token: Callable[[], None]


class CliAgent:
    """Runs one agent CLI per planner call and yields its reply as it streams."""

    def __init__(self, info: CliInfo, model: str):
        self.info = info
        self.model = model

    # --------------------------------------------------------------- public

    def check(self) -> None:
        if find_binary(self.info.binary) is None:
            raise CliAgentError(f"{self.info.label} is not installed. {self.info.install}, or pick another model.")

    async def warm(self) -> None:
        """Get ready for the first call (Codex: start its app-server). Never raises."""
        if self.info is not CODEX:
            return
        binary = find_binary(self.info.binary)
        if binary is None:
            return
        from palantiri.models import codex_server
        await codex_server.warm(binary, self.model)

    async def stream(self, system: str, prompt: str, images: Sequence[tuple[bytes, int, int]],
                     timing: _Timing) -> AsyncIterator[str]:
        self.check()
        if self.info is CODEX:
            from palantiri.models import codex_server
            binary = find_binary(self.info.binary) or self.info.binary
            if codex_server.usable(binary):
                try:
                    async for piece in codex_server.stream(binary, system, prompt, images, self.model, timing):
                        yield piece
                    return
                except codex_server.AppServerUnavailable:
                    codex_server.mark_unavailable(binary)  # fall back to `codex exec` for a while
        tmp = tempfile.mkdtemp(prefix="palantiri-frames-")
        os.chmod(tmp, 0o700)
        try:
            paths = []
            for i, (jpeg, _w, _h) in enumerate(images):
                p = Path(tmp) / f"screen-{i + 1}.jpg"
                p.write_bytes(jpeg)
                paths.append(str(p))
            argv, stdin = self._command(system, prompt, images, paths)
            async for piece in self._run(argv, stdin, timing):
                yield piece
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # --------------------------------------------------------------- commands

    def _command(self, system: str, prompt: str, images, paths) -> tuple[list[str], bytes | None]:
        binary = find_binary(self.info.binary) or self.info.binary
        if self.info is CLAUDE_CODE:
            argv = [binary, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                    "--input-format", "stream-json", "--tools", "", "--strict-mcp-config",
                    "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence", "--disable-slash-commands",
                    "--max-turns", "1"]
            if system:
                argv += ["--system-prompt", system]
            if self.model:
                argv += ["--model", self.model]
            content: list[dict] = [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.b64encode(jpeg).decode("ascii")}}
                for jpeg, _w, _h in images
            ]
            content.append({"type": "text", "text": prompt or "(continue)"})
            record = {"type": "user", "message": {"role": "user", "content": content}}
            return argv, (json.dumps(record) + "\n").encode()
        if self.info is CODEX:
            argv = [binary, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-s", "read-only",
                    "-c", 'model_reasoning_effort="low"']
            if self.model:
                argv += ["-m", self.model]
            for p in paths:
                argv += ["-i", p]
            # Codex has no system prompt flag: the instructions lead the prompt.
            text = (system + "\n\n" if system else "") + (prompt or "(continue)")
            argv += ["--", text]
            return argv, None
        # Pi
        argv = [binary, "-p", "--mode", "json", "--no-tools", "--no-session", "--no-extensions", "--no-skills",
                "--no-context-files", "--no-mcp", "--no-prompt-templates", "--no-approve", "--thinking", "off"]
        if system:
            argv += ["--system-prompt", system]
        if self.model:
            argv += ["--model", self.model]
        argv += ["--", *[f"@{p}" for p in paths], prompt or "(continue)"]
        return argv, None

    # --------------------------------------------------------------- process

    async def _run(self, argv: list[str], stdin: bytes | None, timing: _Timing) -> AsyncIterator[str]:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(workdir()), env=child_env(),
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024, start_new_session=True,
        )
        stderr_task = asyncio.create_task(proc.stderr.read(64 * 1024)) if proc.stderr else None
        deadline = time.monotonic() + TURN_TIMEOUT_S
        parser = _PARSERS[self.info.id]()
        yielded = False
        try:
            if stdin is not None and proc.stdin is not None:
                proc.stdin.write(stdin)
                await proc.stdin.drain()
                proc.stdin.close()
            assert proc.stdout is not None
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CliAgentError(f"{self.info.label} took longer than {int(TURN_TIMEOUT_S)} s to answer.")
                line = await asyncio.wait_for(proc.stdout.readline(), remaining)
                if not line:
                    break
                timing.headers()
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                for piece in parser.feed(obj):
                    if piece:
                        timing.first_token()
                        yielded = True
                        yield piece
            await asyncio.wait_for(proc.wait(), 5)
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, 15)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except asyncio.TimeoutError:
                    try:
                        os.killpg(proc.pid, 9)
                    except (ProcessLookupError, PermissionError):
                        pass
        err = b""
        if stderr_task is not None:
            try:
                err = await asyncio.wait_for(stderr_task, 1)
            except (asyncio.TimeoutError, Exception):
                err = b""
        problem = parser.error or ""
        err_text = err.decode("utf-8", "replace")[:STDERR_LIMIT]
        friendly = sign_in_problem(self.info, problem + "\n" + err_text)
        if friendly:
            raise CliAgentError(friendly)
        if problem:
            raise CliAgentError(f"{self.info.label}: {problem[:300]}")
        if proc.returncode not in (0, None) and not yielded:
            tail = err_text.strip().splitlines()[-1:] or [f"exit code {proc.returncode}"]
            raise CliAgentError(f"{self.info.label} failed: {tail[0][:300]}")


# --------------------------------------------------------------------------- parsers


class _ClaudeParser:
    """`claude -p --output-format stream-json --include-partial-messages`."""

    def __init__(self) -> None:
        self.error: str | None = None
        self._streamed = False

    def feed(self, obj: dict) -> list[str]:
        kind = obj.get("type")
        if kind == "stream_event":
            event = obj.get("event") or {}
            if event.get("type") == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                    self._streamed = True
                    return [delta["text"]]
            return []
        if kind == "assistant" and not self._streamed:
            # Older CLIs without partial messages: take the whole message.
            content = (obj.get("message") or {}).get("content") or []
            return [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        if kind == "result" and obj.get("is_error"):
            self.error = str(obj.get("result") or obj.get("subtype") or "error")
        return []


class _CodexParser:
    """`codex exec --json` (the fallback): agent messages arrive whole when completed."""

    def __init__(self) -> None:
        self.error: str | None = None
        self._seen: dict[str, str] = {}

    def feed(self, obj: dict) -> list[str]:
        kind = obj.get("type")
        if kind in ("item.updated", "item.completed"):
            item = obj.get("item") or {}
            if item.get("type") == "agent_message":
                text = str(item.get("text") or "")
                key = str(item.get("id") or "")
                before = self._seen.get(key, "")
                if text.startswith(before) and len(text) > len(before):
                    self._seen[key] = text
                    piece = text[len(before):]
                    return [piece + ("\n" if kind == "item.completed" and not text.endswith("\n") else "")]
                if kind == "item.completed" and not before:
                    self._seen[key] = text
                    return [text + ("" if text.endswith("\n") else "\n")]
            elif item.get("type") == "error":
                self.error = str(item.get("message") or "error")
            return []
        if kind == "turn.failed":
            self.error = str((obj.get("error") or {}).get("message") or "turn failed")
        elif kind == "error":
            self.error = str(obj.get("message") or "error")
        return []


class _PiParser:
    """`pi -p --mode json`: assistant text deltas inside message_update events."""

    def __init__(self) -> None:
        self.error: str | None = None

    def feed(self, obj: dict) -> list[str]:
        kind = obj.get("type")
        if kind == "message_update":
            inner = obj.get("assistantMessageEvent") or {}
            if inner.get("type") == "text_delta" and inner.get("delta"):
                return [str(inner["delta"])]
            return []
        if kind == "message_end":
            msg = obj.get("message") or {}
            if msg.get("role") == "assistant" and msg.get("stopReason") == "error":
                self.error = str(msg.get("errorMessage") or "model error")
        elif kind in ("error", "extension_error"):
            self.error = str(obj.get("message") or obj.get("error") or "error")
        return []


_PARSERS = {"claude-code": _ClaudeParser, "codex": _CodexParser, "pi": _PiParser}
