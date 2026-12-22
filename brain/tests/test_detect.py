"""Provider detection: candidates from credentials, then a live one-word probe."""

from __future__ import annotations

import json

import pytest

from palantiri.models import cli_agents, detect
from test_cli_agents import _lines, _script


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "FOUNDRY_API_KEY",
                "FOUNDRY_ENDPOINT", "AZURE_OPENAI_ENDPOINT", "AWS_REGION", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                "AI_GATEWAY_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(cli_agents, "_EXTRA_PATHS", ())
    monkeypatch.setenv("PATH", "/nonexistent")
    for name in ("CLAUDE", "CODEX", "PI"):
        monkeypatch.setenv(f"PALANTIRI_{name}_BIN", "/nonexistent/x")
    monkeypatch.setenv("PALANTIRI_CODEX_TRANSPORT", "exec")  # the stand-in CLIs here are one-shot


def test_candidates_follow_credentials_in_preference_order(tmp_path, monkeypatch):
    monkeypatch.setenv("PALANTIRI_CODEX_BIN", _script(tmp_path, "codex", ""))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key-123456")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key-123456")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test-key-123456")
    ids = [pid for pid, _ in detect.candidates()]
    assert ids[0] == "codex"
    assert ids.index("anthropic") < ids.index("openrouter")
    assert ids.index("anthropic") < ids.index("gemini") < ids.index("openrouter")
    assert ids[-1] == "gemini-computer-use"          # GOOGLE_API_KEY counts as a Gemini key
    assert "ollama" not in ids
    assert "demo" not in ids and "claude-code" not in ids
    # A provider whose only required setting is missing is not a candidate.
    assert "foundry" not in ids


def test_nothing_configured_finds_nothing():
    assert detect.candidates() == []


async def test_probe_reports_working_and_signed_out_clis(tmp_path, monkeypatch):
    ok = _lines({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": "OK"}})
    signed_out = _lines({"type": "result", "is_error": True, "result": "Not logged in · Please run /login"})
    monkeypatch.setenv("PALANTIRI_CODEX_BIN", _script(tmp_path, "codex", ok))
    monkeypatch.setenv("PALANTIRI_CLAUDE_BIN", _script(tmp_path, "claude", signed_out))
    found = {f.id: f for f in await detect.detect()}
    assert found["codex"].works and found["codex"].spec == "codex"
    assert not found["claude-code"].works and "not signed in" in found["claude-code"].detail
    assert json.loads(detect.as_json(list(found.values())))[0]["id"] in ("codex", "claude-code")
