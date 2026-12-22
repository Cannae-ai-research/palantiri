"""Claude Code, Codex and Pi as planner models, against stand-in CLIs."""

from __future__ import annotations

import json
import os
import stat
import sys
import textwrap

import pytest

from palantiri.models import cli_agents
from palantiri.models.planner import Image, Message, MissingTool, PlannerModel, ProviderError

JPEG = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"


def _script(tmp_path, name: str, body: str) -> str:
    """A fake CLI: a Python script that records its argv/stdin/env and prints `body`."""
    path = tmp_path / name
    record = tmp_path / f"{name}.record.json"
    path.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        data = sys.stdin.read() if not sys.stdin.isatty() else ""
        images = [a for a in sys.argv if a.endswith('.jpg') or a.startswith('@')]
        seen = {{p.lstrip('@'): os.path.exists(p.lstrip('@')) for p in images}}
        json.dump({{"argv": sys.argv[1:], "stdin": data, "cwd": os.getcwd(),
                   "env": {{k: v for k, v in os.environ.items() if k.startswith(("CLAUDE", "PALANTIRI_OWNER"))}},
                   "images_exist": seen}}, open({str(record)!r}, "w"))
        sys.stdout.write({body!r})
        sys.stdout.flush()
        """))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def _record(tmp_path, name):
    return json.loads((tmp_path / f"{name}.record.json").read_text())


async def _collect(model: PlannerModel, images=()):
    msgs = [Message("system", "You write command lines only."), Message("user", "Task: open Notes")]
    return [p async for p in model.stream(msgs, images)]


def _lines(*objs) -> str:
    return "".join(json.dumps(o) + "\n" for o in objs)


@pytest.fixture(autouse=True)
def _private_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()


async def test_claude_code_streams_text_deltas_and_sends_the_screenshot(tmp_path, monkeypatch):
    out = _lines(
        {"type": "system", "subtype": "init"},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                           "delta": {"type": "text_delta", "text": "open \"Notes\"\n"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                           "delta": {"type": "text_delta", "text": "done \"ok\"\n"}}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "IGNORED"}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": "x"},
    )
    monkeypatch.setenv("PALANTIRI_CLAUDE_BIN", _script(tmp_path, "claude", out))
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent")
    monkeypatch.setenv("PALANTIRI_OWNER_TOKEN", "secret-token-value-123456")
    model = PlannerModel("claude-code:sonnet")
    pieces = await _collect(model, [Image(JPEG, 1280, 800)])
    assert "".join(pieces) == 'open "Notes"\ndone "ok"\n'
    rec = _record(tmp_path, "claude")
    assert rec["argv"][:2] == ["-p", "--output-format"]
    assert "--tools" in rec["argv"] and rec["argv"][rec["argv"].index("--tools") + 1] == ""
    assert rec["argv"][rec["argv"].index("--model") + 1] == "sonnet"
    assert rec["argv"][rec["argv"].index("--system-prompt") + 1] == "You write command lines only."
    sent = json.loads(rec["stdin"])
    content = sent["message"]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"
    assert content[-1] == {"type": "text", "text": "Task: open Notes"}
    # A parent Claude Code session's variables and Palantiri's token never reach the CLI.
    assert rec["env"] == {}
    assert rec["cwd"].endswith("agent-workdir")
    assert model.timing.first_token_at is not None


async def test_claude_code_not_signed_in_is_a_friendly_error(tmp_path, monkeypatch):
    out = _lines({"type": "result", "subtype": "success", "is_error": True,
                  "result": "Not logged in · Please run /login"})
    monkeypatch.setenv("PALANTIRI_CLAUDE_BIN", _script(tmp_path, "claude", out))
    with pytest.raises(ProviderError, match="Claude Code is not signed in"):
        await _collect(PlannerModel("claude-code"))


async def test_codex_yields_completed_agent_message_and_attaches_image_files(tmp_path, monkeypatch):
    monkeypatch.setenv("PALANTIRI_CODEX_TRANSPORT", "exec")  # the `codex exec` fallback
    out = _lines(
        {"type": "thread.started"},
        {"type": "item.completed", "item": {"id": "r1", "type": "reasoning", "text": "think"}},
        {"type": "item.completed", "item": {"id": "m1", "type": "agent_message",
                                            "text": "click 10 20\ndone \"ok\""}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
    )
    monkeypatch.setenv("PALANTIRI_CODEX_BIN", _script(tmp_path, "codex", out))
    pieces = await _collect(PlannerModel("codex"), [Image(JPEG, 100, 100)])
    assert "".join(pieces) == 'click 10 20\ndone "ok"\n'
    rec = _record(tmp_path, "codex")
    argv = rec["argv"]
    assert argv[:2] == ["exec", "--json"] and "--ephemeral" in argv
    assert argv[argv.index("-s") + 1] == "read-only"
    image = argv[argv.index("-i") + 1]
    assert rec["images_exist"][image] is True
    assert not os.path.exists(image)  # deleted after the call
    assert argv[-1].startswith("You write command lines only.") and argv[-1].endswith("Task: open Notes")


async def test_codex_turn_failed_reports_login(tmp_path, monkeypatch):
    monkeypatch.setenv("PALANTIRI_CODEX_TRANSPORT", "exec")  # the `codex exec` fallback
    out = _lines({"type": "turn.failed", "error": {"message": "401 Unauthorized: run codex login"}})
    monkeypatch.setenv("PALANTIRI_CODEX_BIN", _script(tmp_path, "codex", out))
    with pytest.raises(ProviderError, match="Codex is not signed in"):
        await _collect(PlannerModel("codex"))


async def test_pi_streams_text_deltas_with_tools_off(tmp_path, monkeypatch):
    out = _lines(
        {"type": "session", "version": 3},
        {"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "hm"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "scroll 5 5 0 120\n"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "done \"ok\"\n"}},
        {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}},
    )
    monkeypatch.setenv("PALANTIRI_PI_BIN", _script(tmp_path, "pi", out))
    pieces = await _collect(PlannerModel("pi:anthropic/claude-haiku-5-5"), [Image(JPEG, 100, 100)])
    assert "".join(pieces) == 'scroll 5 5 0 120\ndone "ok"\n'
    argv = _record(tmp_path, "pi")["argv"]
    assert "--no-tools" in argv and "--no-session" in argv and "--no-context-files" in argv
    assert argv[argv.index("--model") + 1] == "anthropic/claude-haiku-5-5"
    assert any(a.startswith("@") and a.endswith(".jpg") for a in argv)


async def test_pi_without_models_says_how_to_sign_in(tmp_path, monkeypatch):
    out = _lines({"type": "message_end", "message": {"role": "assistant", "stopReason": "error",
                                                     "errorMessage": "No API key found for the selected model."}})
    monkeypatch.setenv("PALANTIRI_PI_BIN", _script(tmp_path, "pi", out))
    with pytest.raises(ProviderError, match="Pi is not signed in"):
        await _collect(PlannerModel("pi"))


def test_missing_cli_is_reported_as_not_installed(monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setenv("PALANTIRI_CODEX_BIN", "/nonexistent/codex")
    monkeypatch.setattr(cli_agents, "_EXTRA_PATHS", ())
    model = PlannerModel("codex")
    with pytest.raises(MissingTool, match="Codex is not installed"):
        model.check_key()


def test_cli_specs_need_no_model_and_use_pixels():
    for spec in ("claude-code", "codex", "pi"):
        m = PlannerModel(spec)
        assert m.model == "" and m.coordinate_space == "pixels"
