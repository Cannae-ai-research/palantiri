"""Codex as a warm planner: one persistent `codex app-server` per brain.

`codex exec` pays several seconds of process start on every planner turn and
hands over the agent's message only when it is complete. Instead the brain
keeps one `codex app-server` running (JSON-RPC over stdio, one JSON object per
line) and gives every planner call its own fresh thread:

    -> initialize {clientInfo}                 <- result
    -> initialized                             (notification)
    -> account/read {}                         <- {account, requiresOpenaiAuth}
    -> thread/start {baseInstructions, sandbox: read-only, approvalPolicy: never,
                     ephemeral, cwd, model?}   <- {thread: {id}}   (started ahead: a spare)
    -> turn/start {threadId, input: [image..., instructions + prompt], effort: low}
    <- item/agentMessage/delta ...  item/completed ...  turn/completed

Deltas are yielded the moment they arrive, so each command line can run as
soon as it is complete. The server starts lazily on the first call (or from
`warm()` when a session opens), restarts cleanly if it dies, and every turn
has a deadline. Codex runs locked down: tools, apps, plugins, browser and
computer use, web search and every MCP server are turned off for this
process, the sandbox is read-only, nothing is ever approved, threads are not
saved, and the working folder is an empty private one. Screenshots go inline
as data URLs, never to disk.

If this Codex has no working app-server, `AppServerUnavailable` tells the
caller to fall back to `codex exec` for a while.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import collections
import json
import os
import signal
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from palantiri.models import cli_agents as ca

#: How long the server may take to answer `initialize` (a cold start).
START_TIMEOUT_S = 10.0
#: How long `codex exec` stays the transport after the app-server failed to start.
UNAVAILABLE_COOLDOWN_S = 300.0
#: Codex features turned off for the planner, when this Codex has them (an
#: unknown `--disable` name makes Codex refuse to start, so the list is checked).
DISABLE_FEATURES = (
    "shell_tool", "unified_exec", "apps", "plugins", "browser_use", "browser_use_external",
    "computer_use", "in_app_browser", "image_generation", "view_image", "multi_agent",
    "multi_agent_v2", "memories", "hooks", "goals", "sleep_tool", "tool_suggest",
    "web_search_request", "web_search_cached", "standalone_web_search",
    "skill_mcp_dependency_install", "remote_control",
)
#: Codex's own system prompt is replaced: the planner's instructions come in the message.
BASE_INSTRUCTIONS = ("You are the planning model inside Palantiri, a desktop assistant. Follow the instructions "
                     "in the user's message exactly and answer with plain text only. You have no tools.")
_APPROVALS_V2 = ("item/commandExecution/requestApproval", "item/fileChange/requestApproval")
_APPROVALS_V1 = ("execCommandApproval", "applyPatchApproval")


class AppServerUnavailable(Exception):
    """This Codex cannot run `codex app-server`; use `codex exec` instead."""


class ServerGone(ca.CliAgentError):
    """The app-server process stopped."""


class RequestTimeout(ca.CliAgentError):
    """A request got no answer in time."""


async def _quick(argv: list[str], timeout: float = 10.0) -> str | None:
    """Stdout of a short Codex subcommand, or None when it fails."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(ca.workdir()), env=ca.child_env(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        _killpg(proc.pid)
        return None
    return out.decode("utf-8", "replace") if proc.returncode == 0 else None


async def launch_argv(binary: str) -> list[str]:
    """The locked-down `codex app-server` command line for this Codex."""
    features_out = await _quick([binary, "features", "list"])
    known = {line.split()[0] for line in (features_out or "").splitlines() if line.split()}
    flags = [x for name in DISABLE_FEATURES if name in known for x in ("--disable", name)]
    # The MCP servers left once plugins are off (a plugin's own servers are gone
    # with it, and overriding one that is not configured makes Codex refuse).
    mcp_out = await _quick([binary, *flags, "mcp", "list", "--json"])
    # No notify hook either: it would run another program after every turn.
    argv = [binary, "app-server", *flags, "-c", 'web_search="disabled"', "-c", "notify=[]"]
    try:
        servers = json.loads(mcp_out) if mcp_out else []
    except ValueError:
        servers = []
    for server in servers if isinstance(servers, list) else []:
        if not isinstance(server, dict) or server.get("enabled") is False:
            continue
        name = str(server.get("name") or "")
        if name and all(c.isalnum() or c in "_-" for c in name):
            argv += ["-c", f"mcp_servers.{name}.enabled=false"]
    return argv


def _killpg(pid: int) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            return
        if sig == signal.SIGTERM:
            time.sleep(0.05)


class CodexAppServer:
    """One running `codex app-server` and the planner turns that share it."""

    def __init__(self, binary: str):
        self.binary = binary
        self.proc: asyncio.subprocess.Process | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.account: dict | None = None
        self.requires_auth = True
        self._pending: dict[int, asyncio.Future] = {}
        self._threads: dict[str, asyncio.Queue] = {}
        self._next = 0
        self._reader: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._stderr = collections.deque(maxlen=40)
        self._start_lock: asyncio.Lock | None = None
        self._write_lock: asyncio.Lock | None = None
        self._spare: dict[str, asyncio.Task] = {}  # model -> a started, unused thread

    # ------------------------------------------------------------ lifecycle

    @property
    def alive(self) -> bool:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        return (self.proc is not None and self.proc.returncode is None and self._reader is not None
                and not self._reader.done() and self.loop is loop)

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr)[-ca.STDERR_LIMIT:]

    async def ensure(self) -> None:
        """Start the server unless it is already running in this event loop."""
        loop = asyncio.get_running_loop()
        if self.loop is not loop:
            self.kill()  # a server from another event loop cannot be used here
            self.loop = loop
            self._start_lock = asyncio.Lock()
            self._write_lock = asyncio.Lock()
        if self.alive:
            return
        assert self._start_lock is not None
        async with self._start_lock:
            if self.alive:
                return
            self.kill()
            self.loop = loop
            await self._start()

    async def _start(self) -> None:
        argv = await launch_argv(self.binary)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv, cwd=str(ca.workdir()), env=ca.child_env(),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=64 * 1024 * 1024, start_new_session=True,
            )
        except OSError as exc:
            raise AppServerUnavailable(str(exc)) from None
        self._stderr.clear()
        self._reader = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._stderr_loop())
        try:
            from palantiri import __version__
        except ImportError:  # pragma: no cover
            __version__ = "0"
        try:
            await self.request("initialize", {"clientInfo": {"name": "palantiri", "title": "Palantiri",
                                                             "version": __version__}}, START_TIMEOUT_S)
            await self._send({"method": "initialized"})
        except ca.CliAgentError as exc:
            friendly = ca.sign_in_problem(ca.CODEX, f"{exc}\n{self.stderr_tail()}")
            self.kill()
            if friendly:
                raise ca.CliAgentError(friendly) from None
            raise AppServerUnavailable(f"{exc} {self.stderr_tail()}".strip()) from None
        await self.read_account()

    async def read_account(self) -> None:
        try:
            acct = await self.request("account/read", {}, 30)
        except ServerGone:
            raise
        except ca.CliAgentError:
            # An older server without account/read: let the turn itself report sign-in problems.
            self.account, self.requires_auth = {}, False
            return
        acct = acct if isinstance(acct, dict) else {}
        self.account = acct.get("account") if isinstance(acct.get("account"), dict) else None
        self.requires_auth = bool(acct.get("requiresOpenaiAuth", True))

    def kill(self) -> None:
        """Stop the server now (sync, safe from any loop or at exit)."""
        proc, self.proc = self.proc, None
        for task in (self._reader, self._stderr_task):
            if task is not None and not task.done():
                try:
                    task.cancel()
                except RuntimeError:  # its loop is closed
                    pass
        self._reader = self._stderr_task = None
        spare, self._spare = self._spare, {}
        for task in spare.values():
            try:
                task.cancel()
            except RuntimeError:
                pass
        pending, threads = self._pending, self._threads
        self._pending, self._threads = {}, {}
        gone = ServerGone("Codex stopped")
        for fut in pending.values():
            if not fut.done():
                try:
                    fut.set_exception(gone)
                except RuntimeError:  # its loop is closed
                    pass
        for q in threads.values():
            try:
                q.put_nowait(None)
            except RuntimeError:
                pass
        self.account = None
        self.requires_auth = True
        if proc is not None:
            if proc.returncode is None:
                _killpg(proc.pid)
            transport = getattr(proc, "_transport", None)
            if transport is not None and self.loop is not None and not self.loop.is_closed():
                try:
                    transport.close()  # now, not when garbage collected after its loop closed
                except RuntimeError:
                    pass

    # ------------------------------------------------------------ JSON-RPC

    async def _send(self, obj: dict) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise ServerGone("Codex is not running")
        assert self._write_lock is not None
        async with self._write_lock:
            try:
                proc.stdin.write((json.dumps(obj, separators=(",", ":")) + "\n").encode())
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError) as exc:
                raise ServerGone(f"Codex closed its input ({exc})") from None

    async def request(self, method: str, params: dict, timeout: float = 60.0) -> Any:
        self._next += 1
        rid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send({"id": rid, "method": method, "params": params})
        try:
            async with asyncio.timeout(timeout):
                msg = await fut
        except TimeoutError:
            self._pending.pop(rid, None)
            raise RequestTimeout(f"Codex did not answer {method} in {timeout:.0f} s") from None
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {"message": str(msg["error"])}
            raise ca.CliAgentError(f"Codex {method} failed: {str(err.get('message') or 'error')[:300]}")
        return msg.get("result")

    def fire(self, method: str, params: dict) -> None:
        """A request whose answer nobody waits for (never holds up cancellation)."""
        if not self.alive:
            return
        try:
            task = asyncio.ensure_future(self.request(method, params, 10))
        except RuntimeError:
            return
        task.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def _reply(self, msg: dict, result: Any = None, error: dict | None = None) -> None:
        body: dict[str, Any] = {"id": msg.get("id")}
        body.update({"error": error} if error is not None else {"result": result})
        try:
            await self._send(body)
        except ServerGone:
            pass

    async def _deny(self, msg: dict) -> None:
        method = msg.get("method")
        if method in _APPROVALS_V2:
            await self._reply(msg, {"decision": "cancel"})
        elif method in _APPROVALS_V1:
            await self._reply(msg, {"decision": "abort"})
        else:
            await self._reply(msg, error={"code": -32601, "message": "not supported by Palantiri"})

    async def _read_loop(self) -> None:
        proc = self.proc
        assert proc is not None and proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" in msg:
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    tid = params.get("threadId")
                    q = self._threads.get(tid) if isinstance(tid, str) else None
                    if q is not None:
                        q.put_nowait(msg)
                    elif "id" in msg:  # a request for no turn of ours: refuse it
                        await self._deny(msg)
                elif "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
        except asyncio.CancelledError:
            if self.proc is proc:  # the event loop is shutting down: the server goes with it
                self.kill()
            raise
        except (ValueError, OSError):
            pass
        if self.proc is proc:
            await self._fail_all()

    async def _fail_all(self) -> None:
        """The server stopped: every waiting request and turn hears it."""
        proc = self.proc
        await asyncio.sleep(0.05)  # let the stderr reader catch the last words
        if self.proc is proc:
            tail = self.stderr_tail().strip().splitlines()[-1:] if self._stderr else []
            gone = ServerGone("Codex stopped" + (f": {tail[0][:300]}" if tail else ""))
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(gone)
            self._pending.clear()
            for q in self._threads.values():
                q.put_nowait(None)

    async def _stderr_loop(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            while line := await proc.stderr.readline():
                self._stderr.append(line.decode("utf-8", "replace").rstrip()[:500])
        except (asyncio.CancelledError, ValueError, OSError):
            pass

    # ------------------------------------------------------------ threads

    async def new_thread(self, model: str, timeout: float) -> str:
        params: dict[str, Any] = {
            "baseInstructions": BASE_INSTRUCTIONS, "sandbox": "read-only", "approvalPolicy": "never",
            "ephemeral": True, "cwd": str(ca.workdir()), "config": {"web_search": "disabled"},
            "serviceName": "palantiri",
        }
        if model:
            params["model"] = model
        started = await self.request("thread/start", params, timeout)
        thread_id = str(((started or {}).get("thread") or {}).get("id") or "")
        if not thread_id:
            raise ca.CliAgentError("Codex thread/start returned no thread id")
        return thread_id

    def prepare_spare(self, model: str) -> None:
        """Start the next call's thread now (thread/start takes most of a second)."""
        if model in self._spare or not self.alive:
            return
        task = asyncio.ensure_future(self.new_thread(model, 30))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._spare[model] = task

    async def take_thread(self, model: str, timeout: float) -> tuple[str, bool]:
        """(thread id, whether it was the spare). Starts the next spare too."""
        task = self._spare.pop(model, None)
        self.prepare_spare(model)
        if task is not None:
            try:
                async with asyncio.timeout(timeout):
                    return await asyncio.shield(task), True
            except ServerGone:
                raise
            except ca.CliAgentError:
                pass  # it could not start: try a fresh one, which reports the real problem
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if not task.cancelled() or (current is not None and current.cancelling()):
                    raise
                raise ServerGone("Codex stopped") from None  # kill() cancelled the spare
        return await self.new_thread(model, timeout), False

    # ------------------------------------------------------------ one planner turn

    async def turn(self, system: str, prompt: str, images: Sequence[tuple[bytes, int, int]], model: str,
                   timing: Any, deadline: float) -> AsyncIterator[str]:
        """Yields the agent's reply as it streams. `deadline` is loop time."""
        loop = asyncio.get_running_loop()

        def left() -> float:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError
            return remaining

        if self.account is None and self.requires_auth:
            await self.read_account()  # signed in since the server started?
            if self.account is None and self.requires_auth:
                raise ca.CliAgentError(f"{ca.CODEX.label} is not signed in. {ca.CODEX.sign_in}")
        queue: asyncio.Queue = asyncio.Queue()
        thread_id = turn_id = ""
        finished = False
        problem = ""
        seen: dict[str, str] = {}  # agent message id -> text yielded so far
        try:
            thread_id, spare = await self.take_thread(model, left())
            self._threads[thread_id] = queue
            items: list[dict] = [
                {"type": "image", "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")}
                for jpeg, _w, _h in images
            ]
            # The planner's instructions lead the message (as with `codex exec`), so
            # every thread is alike and one can be started ahead of time.
            text = (system + "\n\n" if system else "") + (prompt or "(continue)")
            items.append({"type": "text", "text": text, "text_elements": []})
            turn_params = {"threadId": thread_id, "input": items, "effort": "low"}
            try:
                turn = await self.request("turn/start", turn_params, left())
            except (ServerGone, RequestTimeout):
                raise
            except ca.CliAgentError:
                if not spare:
                    raise
                # The spare thread went stale: use a fresh one.
                self._threads.pop(thread_id, None)
                thread_id = await self.new_thread(model, left())
                self._threads[thread_id] = queue
                turn_params["threadId"] = thread_id
                turn = await self.request("turn/start", turn_params, left())
            turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
            timing.headers()
            while True:
                # A deadline per read, never around the yields (they run the caller's code).
                async with asyncio.timeout(left()):
                    msg = await queue.get()
                if msg is None:
                    tail = self.stderr_tail().strip().splitlines()[-1:]
                    raise ServerGone("Codex stopped mid-answer" + (f": {tail[0][:300]}" if tail else ""))
                method = msg.get("method")
                p = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                if "id" in msg:  # Codex asks for a tool or an approval: never granted
                    await self._deny(msg)
                    continue
                if method == "item/agentMessage/delta":
                    delta = str(p.get("delta") or "")
                    if delta:
                        key = str(p.get("itemId") or "")
                        seen[key] = seen.get(key, "") + delta
                        timing.first_token()
                        yield delta
                elif method == "item/completed":
                    item = p.get("item") if isinstance(p.get("item"), dict) else {}
                    if item.get("type") == "agentMessage":
                        key = str(item.get("id") or "")
                        text = str(item.get("text") or "")
                        before = seen.get(key, "")
                        if text.startswith(before):
                            rest = text[len(before):]
                        else:  # the deltas already carried it (or a retry rewrote it)
                            rest = "" if before else text
                        if (before + rest) and not (before + rest).endswith("\n"):
                            rest += "\n"  # the last line is complete: let it run
                        seen[key] = before + rest
                        if rest:
                            timing.first_token()
                            yield rest
                elif method == "error" and not p.get("willRetry"):
                    err = p.get("error") if isinstance(p.get("error"), dict) else {}
                    problem = str(err.get("message") or "error")
                    if err.get("additionalDetails"):
                        problem += f": {err['additionalDetails']}"
                elif method == "turn/completed":
                    finished = True
                    t = p.get("turn") if isinstance(p.get("turn"), dict) else {}
                    if t.get("status") == "failed":
                        err = t.get("error") if isinstance(t.get("error"), dict) else {}
                        problem = str(err.get("message") or problem or "turn failed")
                    break
        except (TimeoutError, RequestTimeout):
            raise ca.CliAgentError(f"{ca.CODEX.label} took longer than {int(ca.TURN_TIMEOUT_S)} s to answer.") from None
        finally:
            if thread_id:
                self._threads.pop(thread_id, None)
                if turn_id and not finished:
                    self.fire("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
                self.fire("thread/unsubscribe", {"threadId": thread_id})
        if problem:
            friendly = ca.sign_in_problem(ca.CODEX, problem)
            raise ca.CliAgentError(friendly or f"{ca.CODEX.label}: {problem[:300]}")


# --------------------------------------------------------------------------- shared servers

_servers: dict[str, CodexAppServer] = {}
_unavailable_until: dict[str, float] = {}


def server(binary: str) -> CodexAppServer:
    if binary not in _servers:
        _servers[binary] = CodexAppServer(binary)
    return _servers[binary]


def usable(binary: str) -> bool:
    """False while `codex exec` is the transport (env override or a failed start)."""
    if os.environ.get("PALANTIRI_CODEX_TRANSPORT", "").strip().lower() == "exec":
        return False
    return time.monotonic() >= _unavailable_until.get(binary, 0.0)


def mark_unavailable(binary: str) -> None:
    _unavailable_until[binary] = time.monotonic() + UNAVAILABLE_COOLDOWN_S


async def stream(binary: str, system: str, prompt: str, images: Sequence[tuple[bytes, int, int]], model: str,
                 timing: Any) -> AsyncIterator[str]:
    """One planner call on the shared server; restarts it once if it had died."""
    deadline = asyncio.get_running_loop().time() + ca.TURN_TIMEOUT_S
    srv = server(binary)
    for attempt in (1, 2):
        yielded = False
        try:
            await srv.ensure()
            async for piece in srv.turn(system, prompt, images, model, timing, deadline):
                yielded = True
                yield piece
            return
        except ServerGone as exc:
            srv.kill()
            if yielded or attempt == 2:
                friendly = ca.sign_in_problem(ca.CODEX, str(exc))
                raise ca.CliAgentError(friendly or str(exc)) from None
            # Nothing reached the caller yet: start a fresh server and try once more.


async def warm(binary: str, model: str = "") -> None:
    """Start the shared server (and a spare thread) now, so the first planner turn
    skips the cold start. Sends nothing about the screen; any failure is left for
    the first turn."""
    if not usable(binary):
        return
    try:
        srv = server(binary)
        await srv.ensure()
        srv.prepare_spare(model)
    except AppServerUnavailable:
        mark_unavailable(binary)
    except (ca.CliAgentError, OSError):
        pass


def shutdown() -> None:
    """Stop every server (tests, and brain exit)."""
    for srv in list(_servers.values()):
        srv.kill()
    _servers.clear()
    _unavailable_until.clear()


atexit.register(shutdown)
