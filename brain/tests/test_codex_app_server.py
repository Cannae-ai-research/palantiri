"""Codex as a warm `codex app-server`, against a stand-in server speaking JSON-RPC over stdio."""

from __future__ import annotations

import asyncio
import base64
import json
import stat
import sys
import textwrap

import pytest

from palantiri.models import cli_agents, codex_server
from palantiri.models.planner import Image, Message, PlannerModel, ProviderError

JPEG = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"

FAKE = r'''
import json, os, sys, time
STATE = os.environ["FAKE_CODEX_STATE"]
MODE = os.environ.get("FAKE_CODEX_MODE", "ok")
args = sys.argv[1:]

def log(kind, obj):
    with open(os.path.join(STATE, "log.jsonl"), "a") as f:
        f.write(json.dumps({"kind": kind, "obj": obj}) + "\n")

if args[:1] == ["exec"]:
    log("exec", args)
    for o in ({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "done \"exec\""}},
              {"type": "turn.completed"}):
        print(json.dumps(o))
    sys.exit(0)
if args[:2] == ["features", "list"]:
    print("shell_tool    stable  true\napps   stable  true\nsome_other_feature  stable true")
    sys.exit(0)
if args[-3:] == ["mcp", "list", "--json"]:
    log("mcp", args)
    print(json.dumps([{"name": "node_repl", "enabled": True}, {"name": "already_off", "enabled": False}]))
    sys.exit(0)
if "app-server" not in args:
    sys.exit(3)
if MODE == "no_app_server":
    sys.stderr.write("error: unrecognized subcommand 'app-server'\n")
    sys.exit(2)

log("start", {"argv": args, "cwd": os.getcwd(),
              "env": {k: v for k, v in os.environ.items() if k.startswith(("CLAUDE", "PALANTIRI_OWNER"))}})

def send(o):
    sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()

def wait_for(name, timeout=10):
    end = time.time() + timeout
    while not os.path.exists(os.path.join(STATE, name)) and time.time() < end:
        time.sleep(0.01)

threads = 0
for line in sys.stdin:
    msg = json.loads(line)
    log("in", msg)
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        send({"id": rid, "result": {"userAgent": "fake"}})
    elif method == "account/read":
        signed_out = MODE == "signed_out"
        send({"id": rid, "result": {"account": None if signed_out else {"type": "chatgpt", "planType": "plus"},
                                    "requiresOpenaiAuth": True}})
    elif method == "thread/start":
        threads += 1
        send({"id": rid, "result": {"thread": {"id": f"t{threads}"}}})
    elif method == "turn/start":
        tid = params["threadId"]
        if MODE == "crash_once" and not os.path.exists(os.path.join(STATE, "crashed")):
            open(os.path.join(STATE, "crashed"), "w").close()
            sys.stderr.write("boom: the fake server fell over\n"); sys.stderr.flush()
            os._exit(1)
        send({"id": rid, "result": {"turn": {"id": "u1"}}})
        send({"method": "turn/started", "params": {"threadId": tid, "turn": {"id": "u1"}}})
        if MODE == "hang":
            continue
        if MODE == "turn_failed_401":
            send({"method": "turn/completed", "params": {"threadId": tid, "turn": {
                "id": "u1", "status": "failed", "error": {"message": "401 Unauthorized"}}}})
            continue
        send({"method": "item/agentMessage/delta", "params": {"threadId": tid, "turnId": "u1", "itemId": "m1",
                                                              "delta": "click 10 20\n"}})
        if MODE == "crash_mid":
            os._exit(1)
        if MODE == "stream_gate":
            wait_for("go")  # the test lets the rest come only after it saw the first line
        # Codex asking for a tool: the client must refuse it.
        send({"id": 900, "method": "item/commandExecution/requestApproval",
              "params": {"threadId": tid, "turnId": "u1", "itemId": "c1", "command": "rm -rf /"}})
        send({"method": "item/agentMessage/delta", "params": {"threadId": tid, "turnId": "u1", "itemId": "m1",
                                                              "delta": "done \"ok\""}})
        send({"method": "item/completed", "params": {"threadId": tid, "turnId": "u1", "item": {
            "type": "agentMessage", "id": "m1", "text": "click 10 20\ndone \"ok\""}}})
        send({"method": "turn/completed", "params": {"threadId": tid, "turn": {"id": "u1", "status": "completed"}}})
'''


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FAKE_CODEX_STATE", str(state))
    monkeypatch.delenv("PALANTIRI_CODEX_TRANSPORT", raising=False)
    path = tmp_path / "codex"
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(FAKE))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PALANTIRI_CODEX_BIN", str(path))
    codex_server.shutdown()
    yield state
    codex_server.shutdown()


def _log(state, kind=None):
    p = state / "log.jsonl"
    rows = [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []
    return [r["obj"] for r in rows if kind is None or r["kind"] == kind]


def _sent(state, method):
    return [m for m in _log(state, "in") if m.get("method") == method]


MSGS = [Message("system", "You write command lines only."), Message("user", "Task: open Notes")]


async def _collect(model, images=()):
    return [p async for p in model.stream(MSGS, images)]


async def test_streams_deltas_with_screenshot_and_locked_down_thread(_env, monkeypatch):
    state = _env
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent")
    monkeypatch.setenv("PALANTIRI_OWNER_TOKEN", "secret-token-value-123456")
    model = PlannerModel("codex:gpt-test")
    pieces = await _collect(model, [Image(JPEG, 100, 100)])
    assert pieces == ["click 10 20\n", 'done "ok"', "\n"]  # deltas as they came, then the closing newline
    assert model.timing.first_token_at is not None and model.timing.headers_at is not None

    start = _log(state, "start")
    assert len(start) == 1
    argv = start[0]["argv"]
    assert argv[0] == "app-server"
    assert ["--disable", "shell_tool"] == argv[1:3] and "apps" in argv and "some_other_feature" not in argv
    assert "mcp_servers.node_repl.enabled=false" in argv and not any("already_off" in a for a in argv)
    assert "notify=[]" in argv
    assert _log(state, "mcp")[0][:2] == ["--disable", "shell_tool"]  # listed with plugins off
    assert start[0]["env"] == {} and start[0]["cwd"].endswith("agent-workdir")

    thread = _sent(state, "thread/start")[0]["params"]
    assert thread["sandbox"] == "read-only" and thread["approvalPolicy"] == "never"
    assert thread["ephemeral"] is True and thread["model"] == "gpt-test"
    assert thread["cwd"].endswith("agent-workdir")
    turn = _sent(state, "turn/start")[0]["params"]
    image, text = turn["input"]
    assert image == {"type": "image", "url": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()}
    assert text["text"].startswith("You write command lines only.") and text["text"].endswith("Task: open Notes")
    assert turn["effort"] == "low"
    # The tool request was refused, never approved.
    replies = [m for m in _log(state, "in") if m.get("id") == 900]
    assert replies and replies[0]["result"] == {"decision": "cancel"}


async def test_first_line_arrives_before_the_turn_finishes(_env, monkeypatch):
    state = _env
    monkeypatch.setenv("FAKE_CODEX_MODE", "stream_gate")
    stream = PlannerModel("codex").stream(MSGS)
    first = await asyncio.wait_for(stream.__anext__(), 10)
    assert first == "click 10 20\n"
    (state / "go").touch()
    rest = [p async for p in stream]
    assert "".join(rest) == 'done "ok"\n'


async def test_server_stays_warm_and_a_spare_thread_is_ready(_env):
    state = _env
    model = PlannerModel("codex")
    await model.warm()
    assert len(_log(state, "start")) == 1
    for _ in range(3):
        assert "".join(await _collect(model)) == 'click 10 20\ndone "ok"\n'
    assert len(_log(state, "start")) == 1  # one process for every turn
    turns = _sent(state, "turn/start")
    assert len({t["params"]["threadId"] for t in turns}) == 3  # fresh context each call
    assert "model" not in _sent(state, "thread/start")[0]["params"]  # empty model = Codex default


async def test_turn_timeout(_env, monkeypatch):
    state = _env
    monkeypatch.setenv("FAKE_CODEX_MODE", "hang")
    monkeypatch.setattr(cli_agents, "TURN_TIMEOUT_S", 1.0)
    with pytest.raises(ProviderError, match="Codex took longer than 1 s"):
        await _collect(PlannerModel("codex"))
    await asyncio.sleep(0.2)
    assert _sent(state, "turn/interrupt")  # the stuck turn is stopped too


async def test_server_crash_before_answer_restarts_cleanly(_env, monkeypatch):
    state = _env
    monkeypatch.setenv("FAKE_CODEX_MODE", "crash_once")
    assert "".join(await _collect(PlannerModel("codex"))) == 'click 10 20\ndone "ok"\n'
    assert len(_log(state, "start")) == 2


async def test_server_crash_mid_answer_reports_and_next_call_restarts(_env, monkeypatch):
    state = _env
    monkeypatch.setenv("FAKE_CODEX_MODE", "crash_mid")
    model = PlannerModel("codex")
    got: list[str] = []
    with pytest.raises(ProviderError, match="Codex stopped"):
        async for piece in model.stream(MSGS):
            got.append(piece)
    assert got == ["click 10 20\n"]
    monkeypatch.setenv("FAKE_CODEX_MODE", "ok")
    assert "".join(await _collect(model)) == 'click 10 20\ndone "ok"\n'
    assert len(_log(state, "start")) == 2


async def test_not_signed_in_is_a_friendly_error(_env, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "signed_out")
    with pytest.raises(ProviderError, match="Codex is not signed in. Open Terminal, run codex login"):
        await _collect(PlannerModel("codex"))


async def test_turn_failing_with_401_is_a_friendly_error(_env, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "turn_failed_401")
    with pytest.raises(ProviderError, match="Codex is not signed in"):
        await _collect(PlannerModel("codex"))


async def test_falls_back_to_exec_without_an_app_server(_env, monkeypatch):
    state = _env
    monkeypatch.setenv("FAKE_CODEX_MODE", "no_app_server")
    model = PlannerModel("codex")
    await model.warm()  # quietly notes that there is no app-server
    assert "".join(await _collect(model)) == 'done "exec"\n'
    assert "".join(await _collect(model)) == 'done "exec"\n'
    assert len(_log(state, "exec")) == 2
