"""Model lists per provider: live from credentials, suggestions otherwise."""

from __future__ import annotations

import httpx
import pytest

from palantiri.models import listing


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch):
    for var in ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "AZURE_OPENAI_ENDPOINT",
                "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_DEPLOYMENT", "FOUNDRY_ENDPOINT", "FOUNDRY_API_KEY"):
        monkeypatch.delenv(var, raising=False)


def _mock(monkeypatch, routes):
    """Serve canned JSON by URL path instead of the network."""
    def handler(request: httpx.Request) -> httpx.Response:
        for fragment, body in routes.items():
            if fragment in str(request.url):
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={})

    real = httpx.AsyncClient

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)

    monkeypatch.setattr(listing.httpx, "AsyncClient", client)


async def test_without_a_key_suggestions_fill_in():
    m = await listing.list_models("anthropic")
    assert m.source == "suggested" and m.models[0] == "claude-opus-5-5"


async def test_cli_suggestions_start_with_the_default():
    m = await listing.list_models("codex")
    assert m.models[0] == "" and "gpt-6.1-sol" in m.models


async def test_anthropic_live_list_keeps_known_order_then_extra(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key-123456")
    _mock(monkeypatch, {"/models": {"data": [{"id": "claude-haiku-5-5"}, {"id": "claude-new-9"},
                                             {"id": "claude-opus-5-5"}]}})
    m = await listing.list_models("anthropic")
    assert m.source == "live"
    assert m.models == ["claude-opus-5-5", "claude-haiku-5-5", "claude-new-9"]


async def test_azure_lists_only_succeeded_deployments(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://res.openai.azure.com/openai/v1")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-test-key-123456")
    _mock(monkeypatch, {"/openai/deployments": {"data": [
        {"id": "gpt-5-prod", "status": "succeeded"}, {"id": "half-made", "status": "creating"}]}})
    m = await listing.list_models("azure")
    assert m == listing.ModelList("azure", ["gpt-5-prod"], "live")


async def test_openai_list_drops_non_chat_models(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key-123456")
    _mock(monkeypatch, {"/models": {"data": [{"id": "gpt-6.1-sol"}, {"id": "gpt-4o-realtime"},
                                             {"id": "text-embedding-3"}, {"id": "gpt-5-mini"}]}})
    m = await listing.list_models("openai")
    assert "gpt-4o-realtime" not in m.models and "text-embedding-3" not in m.models
    assert m.models[0] == "gpt-6.1-sol" and "gpt-5-mini" in m.models


async def test_network_failure_falls_back_to_suggestions(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-key-123456")
    _mock(monkeypatch, {})
    m = await listing.list_models("deepseek")
    assert m.source == "suggested" and m.models == ["deepseek-chat", "deepseek-reasoner"]
