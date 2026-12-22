"""Gemini, Gemini Computer Use and Vercel AI Gateway against fake HTTP servers."""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from brain_helpers import jpeg

from palantiri.grammar import parse_line
from palantiri.models import gemini as G
from palantiri.models import listing
from palantiri.models.planner import Image, Message, MissingKey, PlannerModel, ProviderError

KEY = "gemini-test-key-0123456789"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AI_GATEWAY_API_KEY", "PALANTIRI_GEMINI_BASE_URL",
                "PALANTIRI_VERCEL_BASE_URL", "PALANTIRI_GEMINI_COMPUTER_USE_BASE_URL", "HTTP_PROXY", "HTTPS_PROXY",
                "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)


# --------------------------------------------------------------------------- a fake HTTP server


class FakeHTTP:
    """A tiny HTTP/1.1 server on 127.0.0.1. `route(method, path, headers, body)` returns
    (status, content_type, body bytes or a list of SSE chunks)."""

    def __init__(self, route):
        self.route = route
        self.requests: list[dict] = []
        self.server = None
        self.port = 0
        self.writers: set = set()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        for w in list(self.writers):       # keep-alive connections from pooled clients
            w.close()
        await asyncio.wait_for(self.server.wait_closed(), 5)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _client(self, reader, writer):
        self.writers.add(writer)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                method, target, _ = line.decode().split(" ", 2)
                headers = {}
                while (h := await reader.readline()) not in (b"\r\n", b"\n", b""):
                    k, _, v = h.decode().partition(":")
                    headers[k.strip().lower()] = v.strip()
                body = await reader.readexactly(int(headers.get("content-length", 0) or 0))
                req = {"method": method, "path": target, "headers": headers,
                       "json": json.loads(body) if body else None}
                self.requests.append(req)
                status, ctype, payload = self.route(req)
                if isinstance(payload, list):
                    writer.write(f"HTTP/1.1 {status} X\r\ncontent-type: {ctype}\r\n"
                                 "transfer-encoding: chunked\r\n\r\n".encode())
                    for chunk in payload:
                        data = chunk.encode() if isinstance(chunk, str) else chunk
                        writer.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                        await writer.drain()
                        await asyncio.sleep(0)
                    writer.write(b"0\r\n\r\n")
                else:
                    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                    writer.write(f"HTTP/1.1 {status} X\r\ncontent-type: {ctype}\r\n"
                                 f"content-length: {len(data)}\r\n\r\n".encode() + data)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.writers.discard(writer)
            writer.close()


def sse(*events: dict) -> list[str]:
    return [f"data: {json.dumps(e)}\n\n" for e in events]


def text_event(*texts: str, thought: str = "", usage: dict | None = None) -> dict:
    parts = ([{"text": thought, "thought": True}] if thought else []) + [{"text": t} for t in texts]
    ev: dict = {"candidates": [{"content": {"role": "model", "parts": parts}}]}
    if usage:
        ev["usageMetadata"] = usage
    return ev


def msgs(*pairs) -> list[Message]:
    return [Message(r, c) for r, c in pairs]


# --------------------------------------------------------------------------- gemini:


def test_default_thinking_by_model_version():
    assert G.default_thinking("gemini-2.5-flash") == {"thinkingBudget": 0}
    assert G.default_thinking("gemini-3.1-flash-lite") == {"thinkingLevel": "minimal"}
    assert G.default_thinking("gemini-3.8-flash") == {"thinkingLevel": "low"}
    assert G.default_thinking("gemini-4-flash") == {"thinkingLevel": "low"}
    assert G.default_thinking("gemini-4-live") is None
    assert G.default_thinking("gemini-3.1-pro") is None


async def test_gemini_streams_text_with_images_first(monkeypatch):
    def route(req):
        return 200, "text/event-stream", sse(
            text_event("click 500 ", thought="let me think"),
            text_event("250\n", usage={"promptTokenCount": 1200, "candidatesTokenCount": 9}))

    async with FakeHTTP(route) as srv:
        monkeypatch.setenv("GEMINI_API_KEY", KEY)
        monkeypatch.setenv("PALANTIRI_GEMINI_BASE_URL", srv.base + "/v1beta")
        m = PlannerModel("gemini:models/gemini-3.1-flash-lite")
        assert m.coordinate_space == "norm1000" and m.model == "models/gemini-3.1-flash-lite"
        frame = Image(jpeg(64, 40), 64, 40)
        out = await m.complete(msgs(("system", "You drive a Mac."), ("user", "open notes"),
                                    ("assistant", 'say "ok"'), ("user", "go on")), [frame], max_tokens=300)
    assert out == "click 500 250\n"                       # the thought part is skipped
    req = srv.requests[0]
    assert req["path"] == "/v1beta/models/gemini-3.1-flash-lite:streamGenerateContent?alt=sse"
    assert req["headers"]["x-goog-api-key"] == KEY
    body = req["json"]
    assert body["systemInstruction"] == {"parts": [{"text": "You drive a Mac."}]}
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    last = body["contents"][-1]["parts"]
    assert last[0]["inline_data"]["mime_type"] == "image/jpeg"
    assert base64.b64decode(last[0]["inline_data"]["data"]) == frame.jpeg
    assert last[1] == {"text": "go on"}
    assert body["generationConfig"] == {"maxOutputTokens": 300, "temperature": 0.2,
                                        "thinkingConfig": {"thinkingLevel": "minimal"}}
    assert m.timing.input_tokens == 1200 and m.timing.output_tokens == 9
    assert m.timing.first_token_at is not None and m.timing.done_at is not None


async def test_gemini_retries_once_without_thinking_on_400(monkeypatch):
    def route(req):
        if "thinkingConfig" in req["json"]["generationConfig"]:
            return 400, "application/json", {"error": {"code": 400, "message": "thinking level not supported",
                                                       "status": "INVALID_ARGUMENT"}}
        return 200, "text/event-stream", sse(text_event('done "ok"\n'))

    async with FakeHTTP(route) as srv:
        monkeypatch.setenv("GOOGLE_API_KEY", KEY)                 # the other key name works too
        monkeypatch.setenv("PALANTIRI_GEMINI_BASE_URL", srv.base + "/v1beta")
        m = PlannerModel("gemini:gemini-4-flash")
        assert await m.complete(msgs(("user", "hi"))) == 'done "ok"\n'
        assert await m.complete(msgs(("user", "again"))) == 'done "ok"\n'
    sent = [("thinkingConfig" in r["json"]["generationConfig"]) for r in srv.requests]
    assert sent == [True, False, False]                     # the fallback sticks


async def test_gemini_errors_never_show_the_key(monkeypatch):
    def route(req):
        if req["json"]["contents"][0]["parts"][0]["text"] == "quota":
            return 200, "text/event-stream", sse({"error": {"status": "RESOURCE_EXHAUSTED", "message": "slow down"}})
        return 403, "application/json", {"error": {"message": f"API key {KEY} not valid", "status": "PERMISSION_DENIED"}}

    async with FakeHTTP(route) as srv:
        monkeypatch.setenv("GEMINI_API_KEY", KEY)
        monkeypatch.setenv("PALANTIRI_GEMINI_BASE_URL", srv.base + "/v1beta")
        m = PlannerModel("gemini:gemini-3.1-flash-lite")
        with pytest.raises(ProviderError) as bad:
            await m.complete(msgs(("user", "hi")))
        assert "HTTP 403 from 127.0.0.1" in str(bad.value) and KEY not in str(bad.value)
        assert "PERMISSION_DENIED" in str(bad.value)
        with pytest.raises(ProviderError, match="Gemini error: RESOURCE_EXHAUSTED: slow down"):
            await m.complete(msgs(("user", "quota")))
    assert len(srv.requests) == 2                         # a 403 is not the thinking fallback


async def test_gemini_needs_a_key():
    m = PlannerModel("gemini")
    assert m.model == G.DEFAULT_MODEL
    with pytest.raises(MissingKey) as e:
        await m.complete(msgs(("user", "hi")))
    assert e.value.env == "GEMINI_API_KEY" and "Google Gemini" in str(e.value)


async def test_sse_reader_tolerates_odd_framing(monkeypatch):
    a, b = json.dumps(text_event("one ")), json.dumps(text_event("two"))
    chunks = [f"data: {a}\n", f"data: {b}\n",                              # no blank separators
              'data: {"candidates": [{"content": \n', 'data: {"parts": [{"text": " three"}]}}]}\n\n',
              ": comment\n\n", "data: not json\n\n", "data: [DONE]\n\n", f"data: {a}\n\n"]

    async with FakeHTTP(lambda req: (200, "text/event-stream", chunks)) as srv:
        monkeypatch.setenv("GEMINI_API_KEY", KEY)
        monkeypatch.setenv("PALANTIRI_GEMINI_BASE_URL", srv.base + "/v1beta")
        out = await PlannerModel("gemini:gemini-2.5-flash").complete(msgs(("user", "hi")))
    assert out == "one two three"


# --------------------------------------------------------------------------- gemini-computer-use:


def _ok(line: str, w: int = 1000, h: int = 500) -> str:
    cmd = parse_line(line, w, h, space="pixels")
    assert getattr(cmd, "raw", None), f"{line!r} -> {cmd}"
    return cmd.raw


def test_computer_use_actions_become_valid_command_lines():
    w, h = 1000, 500
    cases = {
        ("click_at", (("x", 500), ("y", 500))): ["click 500 250"],
        ("double_click", (("x", 999), ("y", 999))): ["double 999 499"],
        ("triple_click", (("x", 0), ("y", 0))): ["click 0 0 left x3"],
        ("right_click", (("x", 100), ("y", 100))): ["click 100 50 right"],
        ("hover_at", (("x", 2000), ("y", -5))): ["move 999 0"],
        ("drag_and_drop", (("x", 100), ("y", 100), ("destination_x", 200), ("destination_y", 400))):
            ["drag 100 50 200 200"],
        ("scroll_document", (("direction", "down"),)): ["scroll 500 250 0 150"],
        ("scroll_at", (("x", 100), ("y", 200), ("direction", "left"), ("magnitude", 500))): ["scroll 100 100 -500 0"],
        ("type_text_at", (("x", 300), ("y", 600), ("text", "hi \"you\""), ("press_enter", True),
                          ("clear_before_typing", True))):
            ["click 300 300", "press cmd+a", "press delete", 'type "hi \\"you\\""', "press return"],
        ("key_combination", (("keys", "Control_L+Shift_L+t"),)): ["press control+shift+t"],
        ("press_key", (("key", "Delete"),)): ["press forwarddelete"],
        ("press_key", (("key", "BackSpace"),)): ["press delete"],
        ("wait_5_seconds", ()): ["wait 5000"],
        ("wait", (("seconds", 60),)): ["wait 10000"],
        ("navigate", (("url", "example.com/a"),)): ['open "https://example.com/a"'],
        ("open_app", (("app_name", "Notes"),)): ['open "Notes"'],
        ("search", ()): ['open "https://www.google.com"'],
        ("go_back", ()): ["press cmd+["],
        ("mouse_down", (("x", 10), ("y", 10))): ["move 10 5", "hold mouse"],
        ("mouse_up", ()): ["release mouse"],
    }
    for (name, args), want in cases.items():
        got = G.action_to_lines(name, dict(args), w, h)
        assert got == want, (name, got)
        for line in got:
            _ok(line, w, h)


def test_computer_use_never_drops_an_action_silently():
    w, h = 800, 600
    for name, args in (("teleport", {"intent": "go to Mars"}), ("click_at", {"x": "left"}),
                       ("press_key", {"key": "hyper"}), ("scroll_at", {"direction": "sideways"}),
                       ("click_at", {"x": 1, "y": 1, "safety_decision": {"decision": "blocked",
                                                                          "explanation": "payment page"}}),
                       ("type_text_at", {"text": "x", "safety_decision": {"decision": "require_confirmation"}})):
        lines = G.action_to_lines(name, args, w, h)
        assert len(lines) == 1 and lines[0].startswith("say "), (name, lines)
        _ok(lines[0], w, h)
    assert "go to Mars" in G.action_to_lines("teleport", {"intent": "go to Mars"}, w, h)[0]
    assert "payment page" in G.action_to_lines(
        "click_at", {"x": 1, "y": 1, "safety_decision": {"decision": "blocked", "explanation": "payment page"}},
        w, h)[0]


def _call(name, **args):
    return {"candidates": [{"content": {"parts": [{"functionCall": {"name": name, "args": args}}]}}]}


async def test_computer_use_streams_actions_in_frame_pixels(monkeypatch):
    replies = [
        sse({"candidates": [{"content": {"parts": [{"text": "I will open Notes", "thought": True},
                                                   {"text": "Opening the search box."}]}}]},
            _call("key_combination", keys="Meta_L+space"),
            _call("type_text_at", x=500, y=500, text="Notes", press_enter=True)),
        sse(text_event("The note is open.")),
        sse(text_event("Which note do you mean?")),
    ]

    async with FakeHTTP(lambda req: (200, "text/event-stream", replies.pop(0))) as srv:
        monkeypatch.setenv("GEMINI_API_KEY", KEY)
        monkeypatch.setenv("PALANTIRI_GEMINI_BASE_URL", srv.base + "/v1beta")
        m = PlannerModel("gemini-computer-use")
        assert m.model == "gemini-3.5-flash-lite" and m.coordinate_space == "pixels"
        frame = Image(jpeg(1600, 1000), 1600, 1000)
        first = await m.complete(msgs(("system", "rules"), ("user", "open notes")), [frame])
        done = await m.complete(msgs(("user", "go on")), [frame])
        asked = await m.complete(msgs(("user", "go on")))
    assert first.splitlines() == ['say "Opening the search box."', "press cmd+space", "click 800 500",
                                  'type "Notes"', "press return"]
    assert done == 'done "The note is open."\n'
    assert asked == 'say "Which note do you mean?"\n'
    for line in first.splitlines():
        _ok(line, 1600, 1000)
    body = srv.requests[0]["json"]
    assert body["tools"] == [{"computerUse": {"environment": "ENVIRONMENT_DESKTOP"}}]
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert body["contents"][-1]["parts"][0]["inlineData"]["mimeType"] == "image/jpeg"
    assert body["systemInstruction"]["parts"][0]["text"] == "rules"


async def test_computer_use_passes_written_commands_through(monkeypatch):
    reply = sse(text_event('Here goes.\nclick 10 10\ndone "Clicked it"\n'))
    async with FakeHTTP(lambda req: (200, "text/event-stream", reply)) as srv:
        monkeypatch.setenv("GEMINI_API_KEY", KEY)
        monkeypatch.setenv("PALANTIRI_GEMINI_BASE_URL", srv.base + "/v1beta")
        out = await PlannerModel("gemini-computer-use:gemini-4-neon").complete(msgs(("user", "x")))
    assert out.splitlines() == ['say "Here goes."', "click 10 10", 'done "Clicked it"']


# --------------------------------------------------------------------------- vercel:


def _chunk(content: str | None = None, finish: str | None = None, usage: dict | None = None) -> dict:
    choice = {"index": 0, "delta": {"content": content} if content else {}, "finish_reason": finish}
    out = {"id": "gen-1", "object": "chat.completion.chunk", "created": 1, "model": "anthropic/claude-haiku-5-5",
           "choices": [choice] if usage is None else []}
    if usage:
        out["usage"] = usage
    return out


async def test_vercel_gateway_streams_chat_completions(monkeypatch):
    def route(req):
        return 200, "text/event-stream", [*sse(_chunk("click 1"), _chunk("0 20\n"), _chunk(finish="stop"),
                                               _chunk(usage={"prompt_tokens": 50, "completion_tokens": 4,
                                                             "total_tokens": 54})), "data: [DONE]\n\n"]

    async with FakeHTTP(route) as srv:
        monkeypatch.setenv("AI_GATEWAY_API_KEY", "vck-test-gateway-key-123")
        monkeypatch.setenv("PALANTIRI_VERCEL_BASE_URL", srv.base + "/v1")
        m = PlannerModel("vercel:anthropic/claude-haiku-5-5")
        assert m.coordinate_space == "pixels"
        out = await m.complete(msgs(("system", "rules"), ("user", "go")), [Image(jpeg(32, 32), 32, 32)])
    assert out == "click 10 20\n"
    req = srv.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["authorization"] == "Bearer vck-test-gateway-key-123"
    body = req["json"]
    assert body["model"] == "anthropic/claude-haiku-5-5" and body["stream"] is True
    parts = body["messages"][-1]["content"]
    assert parts[0]["type"] == "image_url" and parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert m.timing.input_tokens == 50 and m.timing.output_tokens == 4


async def test_vercel_needs_its_key():
    with pytest.raises(MissingKey) as e:
        await PlannerModel("vercel:openai/gpt-6.1-sol").complete(msgs(("user", "hi")))
    assert e.value.env == "AI_GATEWAY_API_KEY"


# --------------------------------------------------------------------------- model lists


def _mock(monkeypatch, routes):
    def handler(request: httpx.Request) -> httpx.Response:
        for fragment, body in routes.items():
            if fragment in str(request.url):
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={})

    real = httpx.AsyncClient

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", client)


async def test_gemini_listing_keeps_vision_models_that_generate(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    gen, live = ["generateContent", "countTokens"], ["bidiGenerateContent"]
    _mock(monkeypatch, {"/models": {"models": [
        {"name": "models/gemini-3.1-flash-lite", "supportedGenerationMethods": gen},
        {"name": "models/gemini-9-flash", "supportedGenerationMethods": gen},
        {"name": "models/gemini-embedding-2", "supportedGenerationMethods": ["embedContent"]},
        {"name": "models/gemini-3.1-flash-tts", "supportedGenerationMethods": gen},
        {"name": "models/gemini-4-live", "supportedGenerationMethods": live},
        {"name": "models/imagen-5", "supportedGenerationMethods": ["predict"]},
    ]}})
    m = await listing.list_models("gemini")
    assert m.source == "live"
    assert m.models == ["gemini-3.1-flash-lite", "gemini-9-flash"]
    cu = await listing.list_models("gemini-computer-use")
    assert cu.source == "live" and cu.models == ["gemini-9-flash", "gemini-3.1-flash-lite"]
    assert await G.list_live_models() == ["gemini-4-live"]


async def test_gemini_listing_without_a_key_suggests():
    m = await listing.list_models("gemini")
    assert m.source == "suggested" and m.models[0] == "gemini-3.1-flash-lite"
    cu = await listing.list_models("gemini-computer-use")
    assert cu.source == "suggested" and cu.models[0] == "gemini-3.5-flash-lite"


async def test_vercel_listing_keeps_vision_and_tool_models(monkeypatch):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "vck-test-gateway-key-123")
    _mock(monkeypatch, {"/models": {"data": [
        {"id": "anthropic/claude-haiku-5-5", "type": "language", "tags": ["vision", "tool-use", "reasoning"]},
        {"id": "deepseek/deepseek-v4", "type": "language", "tags": ["tool-use"]},
        {"id": "openai/text-embedding-3", "type": "embedding", "tags": []},
        {"id": "google/gemini-3.1-flash-lite", "type": "language", "tags": ["tool-use", "vision"]},
    ]}})
    m = await listing.list_models("vercel")
    assert m.source == "live"
    assert m.models == ["anthropic/claude-haiku-5-5", "google/gemini-3.1-flash-lite"]


def test_removed_providers_are_not_offered():
    from palantiri.models.catalog import BY_ID

    for gone in ("ollama", "openai-compatible", "anthropic-compatible", "openai-chat", "deepseek-anthropic",
                 "bedrock-claude"):
        assert gone not in BY_ID and gone not in listing.SUGGESTED
        with pytest.raises(ValueError, match="unknown provider"):
            PlannerModel(f"{gone}:x")
