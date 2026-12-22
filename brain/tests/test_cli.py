import json
import socket

import pytest

from brain_helpers import jpeg
from palantiri import cli


def test_version(capsys):
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.strip().startswith("palantiri ")


def test_no_abbreviations():
    with pytest.raises(SystemExit):
        cli.main(["run", "--tex", "hi"])


def test_providers_json(capsys):
    assert cli.main(["providers", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    ids = {p["id"] for p in data}
    assert ids == {"anthropic", "openai", "gemini", "openrouter", "deepseek", "vercel", "azure", "foundry",
                   "bedrock", "claude-code", "codex", "pi", "gemini-computer-use", "demo"}
    assert {p["group"] for p in data} == {"cloud", "resource", "agent", "plus"}
    gemini = next(p for p in data if p["id"] == "gemini")
    assert gemini["settings"][0]["env"] == "GEMINI_API_KEY" and gemini["label"] == "Google Gemini"


def test_run_needs_text(capsys):
    assert cli.main(["run"]) == 2
    assert "nothing to do" in capsys.readouterr().err


def test_run_refuses_live(capsys):
    assert cli.main(["run", "--live", "--text", "hi"]) == 2


def test_run_demo_dry_run(tmp_path, capsys, monkeypatch):
    img = tmp_path / "shot.jpg"
    img.write_bytes(jpeg(1600, 1000))
    monkeypatch.chdir(tmp_path)
    code = cli.main(["run", "--provider", "demo", "--decider", "local", "--text", "say hello",
                     "--frame", str(img), "--runs-dir", str(tmp_path / "runs")])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "mode=dry-run (nothing is injected)" in out
    assert "-> click" in out and "result: done" in out
    logs = list((tmp_path / "runs").glob("*.jsonl"))
    assert len(logs) == 1
    recs = [json.loads(l) for l in logs[0].read_text().splitlines()]
    assert recs[0]["type"] == "session" and recs[-1]["type"] == "run_done"
    assert oct(logs[0].stat().st_mode & 0o777) == "0o600"


def test_run_missing_key(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    img = tmp_path / "shot.jpg"
    img.write_bytes(jpeg(100, 100))
    code = cli.main(["run", "--provider", "anthropic:claude-haiku-5-5", "--text", "hi", "--frame", str(img),
                     "--runs-dir", str(tmp_path / "runs")])
    assert code == 2
    assert "No key for Anthropic" in capsys.readouterr().err


def test_doctor_always_zero(capsys, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert cli.main(["doctor", "--provider", "openrouter:google/gemini-3.1-flash-lite"]) == 0
    out = capsys.readouterr().out
    assert "doctor" in out and "Provider keys" in out and "OPENROUTER_API_KEY" in out and "To fix" in out


def test_serve_notes_switch_decider(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from palantiri.config import Config

    cfg = Config()
    cfg.decider = "openai:gpt-6-luna"
    cfg.provider = "demo"
    notes = cli.serve_notes(cfg)
    assert cfg.decider == "local" and any("offline local checker" in n for n in notes)


def test_serve_port_in_use(capsys):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    port = s.getsockname()[1]
    try:
        code = cli.main(["serve", "--port", str(port), "--provider", "demo", "--decider", "local"])
    finally:
        s.close()
    assert code == 2
    assert f"port {port} is already in use" in capsys.readouterr().err


def test_python_origin_recognises_the_app_bundle(monkeypatch):
    import sys

    from palantiri import cli

    monkeypatch.setattr(sys, "prefix", "/Applications/Palantiri.app/Contents/Resources/brain/python")
    monkeypatch.setattr(sys, "base_prefix", sys.prefix)
    assert cli.python_origin() == "bundled in Palantiri.app"
