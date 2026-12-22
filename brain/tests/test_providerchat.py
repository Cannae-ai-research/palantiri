"""Live on chat providers (Anthropic, Bedrock, OpenRouter, DeepSeek, Vercel), turn by turn."""

import asyncio

import pytest

from palantiri.live import providerchat as P
from palantiri.models.types import (ImageBlock, Message, ModelResponse, ProviderDone, TextBlock, ToolResultBlock,
                                    ToolUseBlock)


def test_only_chat_provider_ids_go_this_way():
    assert P.is_provider_live("anthropic:claude-haiku-5-5")
    assert P.is_provider_live("bedrock:us.anthropic.claude-haiku-5-5")
    for realtime_or_cloud in ("gpt-realtime-2.1", "Kimi-K3.1-Pro", "gpt-6.3-astra", "gemini-4-live", "anthropic:"):
        assert not P.is_provider_live(realtime_or_cloud)


def test_history_becomes_adapter_messages():
    chat = [
        {"role": "tool", "tool_call_id": "old", "content": "{}"},          # cut-off start: dropped
        {"role": "user", "content": [{"type": "text", "text": "open youtube"}]},
        {"role": "assistant", "content": "On it.", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "act", "arguments": '{"lines": ["press #2"]}'}},
            {"id": "c2", "type": "function", "function": {"name": "act", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]},
    ]
    msgs = P.to_messages(chat)
    assert [m.role for m in msgs] == ["user", "assistant", "user"]
    calls = [b for b in msgs[1].content if isinstance(b, ToolUseBlock)]
    assert [c.id for c in calls] == ["c1"]                                # c2 never answered: not replayed
    assert isinstance(msgs[2].content[0], ToolResultBlock) and isinstance(msgs[2].content[1], ImageBlock)


class _Adapter:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(message=Message(role="assistant", content=[
            TextBlock(text="Opening it."), ToolUseBlock(id="t1", name="act", input={"lines": ["press #3"]})]))


def test_a_turn_returns_text_and_tool_calls(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    adapter = _Adapter()
    b = P.ProviderChatLive("anthropic:claude-haiku-5-5", transcriber=object(), adapter=adapter)
    b.instructions, b.tools = "Be brief.", [{"type": "function", "function": {
        "name": "act", "description": "act", "parameters": {"type": "object"}}}]
    b.history = [{"role": "user", "content": [{"type": "text", "text": "click the video"}]}]
    msg = asyncio.run(b._call())
    assert msg["content"] == "Opening it." and msg["tool_calls"][0]["function"]["name"] == "act"
    req = adapter.requests[0]
    assert req.model == "claude-haiku-5-5" and req.tools[0].name == "act" and b._audio_out is False


def test_deepseek_gets_no_screenshots(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    b = P.ProviderChatLive("deepseek:deepseek-chat", transcriber=object(), adapter=_Adapter())
    b.history = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    b._image = (b"\xff\xd8jpeg", "")
    assert not any(isinstance(x, ImageBlock) for m in b._turns() for x in m.content)


def test_realtime_live_never_asks_for_a_transcriber(monkeypatch):
    """Realtime and audio models hear the user themselves: Whisper is for the others only."""
    from palantiri.config import Config
    from palantiri.server.session import Session

    async def boom(config=None):
        raise AssertionError("a transcriber was asked for")

    monkeypatch.setattr(P, "transcriber", boom)
    monkeypatch.setenv("PALANTIRI_LIVE_MODEL", "gpt-realtime-2.1")

    async def send(_):
        return None

    s = Session(send, Config())
    asyncio.run(s._live_backend(True))      # whatever it returns (no key here), no transcriber was asked for


def test_chat_provider_live_needs_its_key(monkeypatch):
    from palantiri.config import Config
    from palantiri.server.session import Session

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("PALANTIRI_LIVE_MODEL", "anthropic:claude-haiku-5-5")

    async def send(_):
        return None

    msg = asyncio.run(Session(send, Config())._live_backend(True))
    assert isinstance(msg, str) and "Anthropic" in msg and "key" in msg
