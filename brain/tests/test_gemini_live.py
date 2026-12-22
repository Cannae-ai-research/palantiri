"""Live mode on Gemini Live, over the wire against a fake BidiGenerateContent server."""

from __future__ import annotations

import asyncio
import base64
import json

import pytest
from brain_helpers import ScriptedModel, config
from test_live import App, create, ev, frame_packet
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from palantiri import wire
from palantiri.live import agent as A
from palantiri.live.gemini import GeminiLive, ws_url
from palantiri.models import listing
from palantiri.server.hub import Hub
from palantiri.server.owner import Owner
from palantiri.server.session import Session
from palantiri.voice import endpoint as E

KEY = "gemini-live-test-key-0123456789"
ENVS = ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "PALANTIRI_LIVE_ENDPOINT",
        "PALANTIRI_LIVE_API_KEY", "PALANTIRI_LIVE_MODEL", "FOUNDRY_API_KEY", "FOUNDRY_ENDPOINT", "GEMINI_API_KEY",
        "GOOGLE_API_KEY", "PALANTIRI_GEMINI_BASE_URL", "PALANTIRI_LIVE_PROVIDER")


class FakeGeminiLive:
    """Answers `setup` with setupComplete and a resumption handle; `script(msg, fake)` reacts to the rest."""

    def __init__(self):
        self.got: list[dict] = []
        self.paths: list[str] = []
        self.headers: list = []
        self.ws = None
        self.script = None
        self.sockets = 0
        self.closed = asyncio.Event()

    def process_request(self, connection, request):
        self.paths.append(request.path)
        self.headers.append(request.headers)

    async def handler(self, ws):
        self.ws = ws
        self.sockets += 1
        try:
            async for raw in ws:
                msg = json.loads(raw)
                self.got.append(msg)
                if "setup" in msg:
                    await ws.send(json.dumps({"setupComplete": {}}))
                    await ws.send(json.dumps({"sessionResumptionUpdate": {"newHandle": f"h{self.sockets}",
                                                                          "resumable": True}}))
                    continue
                if self.script is not None:
                    await self.script(msg, self)
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()

    async def send(self, **msg):
        await self.ws.send(json.dumps(msg))

    def of(self, key):
        return [m[key] for m in self.got if key in m]

    async def wait_for(self, pred, timeout=5.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            for m in self.got:
                if pred(m):
                    return m
            await asyncio.sleep(0.01)
        raise AssertionError(f"model never got it; got {[list(m) for m in self.got]}")


@pytest.fixture
async def rig(monkeypatch):
    for env in ENVS:
        monkeypatch.delenv(env, raising=False)
    E.clear_cache()
    stops: list = []

    async def start(fake: FakeGeminiLive | None = None, *, key: bool = True, turns=None):
        fake = fake or FakeGeminiLive()
        srv = serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request)
        s = await srv.__aenter__()
        stops.append(srv)
        port = list(s.sockets)[0].getsockname()[1]
        monkeypatch.setenv("PALANTIRI_GEMINI_BASE_URL", f"http://127.0.0.1:{port}/v1beta")
        monkeypatch.setenv("PALANTIRI_LIVE_PROVIDER", "gemini")
        if key:
            monkeypatch.setenv("GEMINI_API_KEY", KEY)
        c = config(provider="test:x", decider="local", tts="off")
        sessions: list[Session] = []

        def session_factory(send, cfg_, owner):
            s_ = Session(send, cfg_, owner=owner, model_factory=lambda spec: ScriptedModel(list(turns or [])))
            sessions.append(s_)
            return s_

        hub = Hub(c, owner=Owner(None), session_factory=session_factory)
        hsrv = hub.serve("127.0.0.1", 0)
        h = await hsrv.__aenter__()
        stops.append(hsrv)
        hport = list(h.sockets)[0].getsockname()[1]
        return f"ws://127.0.0.1:{hport}{wire.PATH}", fake, sessions

    yield start
    for srv in reversed(stops):
        await srv.__aexit__(None, None, None)


async def go_live(url, *, speak=True):
    ws = await connect(url)
    await ws.send(create())
    app = App(ws)
    await app.wait_for(lambda e: e["type"] == "session.created")
    await ws.send(frame_packet(1))
    await ws.send(ev("live.start", speak=speak))
    return ws, app


def audio_part(pcm: bytes) -> dict:
    return {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(pcm).decode()}}


# --------------------------------------------------------------------------- pure parts


def test_ws_url_from_the_rest_base():
    assert ws_url("https://generativelanguage.googleapis.com/v1beta") == (
        "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService."
        "BidiGenerateContent")
    assert ws_url("http://127.0.0.1:9/v1alpha").startswith("ws://127.0.0.1:9/ws/google.ai.generativelanguage.v1alpha")
    given = "wss://proxy.example/ws/x.BidiGenerateContent"
    assert ws_url(given) == given


def test_setup_message_and_prompt():
    b = GeminiLive("gemini-4-live", api_key="k", voice="cedar", silence_ms=300, speak=False)
    assert b.name == "gemini-live:gemini-4-live" and b.max_fps == 1.0 and b.coordinate_space == "norm1000"
    setup = b.setup_message("hi", A.tools(False), handle="abc")["setup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"]["responseModalities"] == ["TEXT"] and "speechConfig" not in setup["generationConfig"]
    assert [d["name"] for d in setup["tools"][0]["functionDeclarations"]] == ["act", "do_task", "keep_scrolling", "stop", "remember", "forget", "sound_shortcut", "remove_sound_shortcut"]
    stop = next(d for d in setup["tools"][0]["functionDeclarations"] if d["name"] == "stop")
    assert "parameters" not in stop                                                   # stop() takes nothing
    assert setup["realtimeInputConfig"] == {"activityHandling": "START_OF_ACTIVITY_INTERRUPTS",
                                            "automaticActivityDetection": {"silenceDurationMs": 300}}
    assert setup["sessionResumption"] == {"handle": "abc"} and "contextWindowCompression" in setup
    assert setup["inputAudioTranscription"] == {} and "outputAudioTranscription" not in setup
    assert "0-1000 grid" in A.prompt_for(b) and "0-1000 grid" not in A.LIVE_PROMPT


def test_event_mapping():
    b = GeminiLive(api_key="k")
    kinds = lambda evs: [(e.kind, e.text or e.name or e.active or e.cancelled) for e in evs]
    assert kinds(b.parse({"serverContent": {"inputTranscription": {"text": "open"}}})) == [
        ("user_speech", True), ("user_text", "open")]
    assert kinds(b.parse({"serverContent": {"inputTranscription": {"text": " notes"}}})) == [("user_text", " notes")]
    out = b.parse({"serverContent": {"modelTurn": {"parts": [{"text": "hmm", "thought": True}, audio_part(b"\1\0")]},
                                     "outputTranscription": {"text": "On it."}}})
    assert [e.kind for e in out] == ["user_speech", "user_text", "response_started", "agent_audio", "agent_text"]
    assert out[1].final and out[1].text == "open notes" and out[3].audio == b"\1\0"
    calls = b.parse({"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"lines": ["wait 1"]}},
                                                    {"id": "c2", "name": "stop"}]}})
    assert [(e.call_id, e.name, e.args) for e in calls] == [("c1", "act", {"lines": ["wait 1"]}), ("c2", "stop", {})]
    assert b._names == {"c1": "act", "c2": "stop"}
    assert kinds(b.parse({"serverContent": {"turnComplete": True}})) == [("response_done", False)]
    # The user talks over the next reply.
    b.parse({"serverContent": {"outputTranscription": {"text": "Sure"}}})
    assert kinds(b.parse({"serverContent": {"interrupted": True}})) == [("user_speech", True), ("response_done", True)]
    assert kinds(b.parse({"error": {"status": "INVALID_ARGUMENT", "message": "bad"}})) == [("error", "INVALID_ARGUMENT")]
    b.parse({"sessionResumptionUpdate": {"newHandle": "h9", "resumable": True}})
    b._control({"sessionResumptionUpdate": {"newHandle": "h9", "resumable": True}})
    assert b._valid_handle() == "h9"


# --------------------------------------------------------------------------- over the wire


async def test_live_turn_on_gemini(rig):
    fake = FakeGeminiLive()

    async def script(msg, f):
        audio = msg.get("realtimeInput", {}).get("audio")
        if audio and len([m for m in f.got if m.get("realtimeInput", {}).get("audio")]) == 1:
            await f.send(serverContent={"inputTranscription": {"text": "open notes"}})
            await f.send(serverContent={"modelTurn": {"parts": [audio_part(b"\x07\x00" * 3000)]},
                                        "outputTranscription": {"text": "On it."}})
            await f.send(toolCall={"functionCalls": [{"id": "fc1", "name": "act",
                                                      "args": {"lines": ['open "Notes"', "click 500 500"]}}]})
            await f.send(serverContent={"turnComplete": True})

    fake.script = script
    url, fake, sessions = await rig(fake)
    ws, app = await go_live(url)
    state = (await app.wait_for(lambda e: e["type"] == "live.state"))["data"]
    assert state["on"] is True and state["provider"] == "gemini-live:gemini-4-live" and state["fps"] == 1.0

    setup = fake.got[0]["setup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Aoede"
    assert [d["name"] for d in setup["tools"][0]["functionDeclarations"]] == ["act", "draw", "do_task", "keep_scrolling", "stop", "remember", "forget", "sound_shortcut", "remove_sound_shortcut"]
    assert "stay completely silent" in setup["systemInstruction"]["parts"][0]["text"]
    assert "0-1000 grid" in setup["systemInstruction"]["parts"][0]["text"]
    assert fake.paths[0] == "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    assert fake.headers[0]["x-goog-api-key"] == KEY

    video = await fake.wait_for(lambda m: "video" in m.get("realtimeInput", {}))
    assert video["realtimeInput"]["video"]["mimeType"] == "image/jpeg"
    note = await fake.wait_for(lambda m: "clientContent" in m)
    assert "0-1000 grid" in note["clientContent"]["turns"][0]["parts"][0]["text"]
    assert note["clientContent"]["turnComplete"] is False

    mic = b"\x01\x02" * 2400                               # 100 ms at 24 kHz
    await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 1, mic))
    sent = await fake.wait_for(lambda m: "audio" in m.get("realtimeInput", {}))
    assert sent["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"
    assert len(base64.b64decode(sent["realtimeInput"]["audio"]["data"])) == 3200   # resampled to 16 kHz

    resp = await fake.wait_for(lambda m: "toolResponse" in m)
    fr = resp["toolResponse"]["functionResponses"][0]
    assert fr["id"] == "fc1" and fr["name"] == "act"
    assert fr["response"]["ok"] is True and fr["response"]["done"][0] == 'open "Notes" (ok)'
    lines = [c["line"] for e in app.of("computer.commands") for c in e["cmds"]]
    assert lines == ['open "Notes"', "click 160 100"]       # grid 500 500 on a 320x200 screen

    await app.wait_for(lambda e: e["type"] == "voice.finished")
    assert {"role": "user", "text": "open notes", "final": True} in app.of("live.transcript")
    assert {"role": "agent", "text": "On it.", "final": True} in app.of("live.transcript")
    assert app.of("live.activity")[0] == {"who": "user", "active": True, "interrupted": False}
    assert [len(m.payload) for m in app.voice] == [4800, 4800] and all(m.kind == wire.KIND_VOICE for m in app.voice)
    assert app.of("voice.finished")[0]["interrupted"] is False

    # The socket drops: Live resumes the session with the newest handle, and stays on.
    await fake.ws.close()
    await fake.wait_for(lambda m: m.get("setup", {}).get("sessionResumption") == {"handle": "h1"})
    assert fake.sockets == 2
    await asyncio.sleep(0.05)
    assert sessions[0].live is True
    assert not [e for e in app.of("live.state") if e.get("error")]

    await ws.send(ev("live.stop"))
    await app.wait_for(lambda e: e["type"] == "live.state" and e["data"]["on"] is False)
    assert sessions[0].live is False
    await ws.close()


async def test_gemini_live_needs_a_gemini_key(rig):
    url, fake, _ = await rig(key=False)
    ws, app = await go_live(url)
    state = (await app.wait_for(lambda e: e["type"] == "live.state"))["data"]
    assert state["on"] is False and state["error"] == E.GEMINI_NO_KEY
    assert fake.sockets == 0
    await ws.close()


async def test_gemini_live_setup_error_is_reported(rig):
    fake = FakeGeminiLive()

    async def handler(ws):
        fake.sockets += 1
        await ws.recv()
        await ws.send(json.dumps({"error": {"status": "NOT_FOUND", "message": "no such model"}}))
        await ws.wait_closed()

    fake.handler = handler
    url, fake, _ = await rig(fake)
    ws, app = await go_live(url)
    state = (await app.wait_for(lambda e: e["type"] == "live.state"))["data"]
    assert state["on"] is False and "Gemini" in state["error"] and "NOT_FOUND" in state["error"]
    assert KEY not in state["error"]
    await ws.close()


async def test_live_model_listing_follows_the_chosen_provider(monkeypatch):
    for env in ENVS:
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("PALANTIRI_LIVE_PROVIDER", "gemini-computer-use")
    m = await listing.list_models("live")
    assert m.detail == "gemini" and m.models == [] and m.source == "none"     # no key yet
    monkeypatch.setenv("GEMINI_API_KEY", KEY)

    async def live_models(timeout=8.0):
        return ["gemini-4-live", "gemini-3.5-flash-live"]

    from palantiri.models import gemini

    monkeypatch.setattr(gemini, "list_live_models", live_models)
    m = await listing.list_models("live")
    assert m == listing.ModelList("live", ["gemini-4-live", "gemini-3.5-flash-live"], "live", "gemini")

    async def broken(timeout=8.0):
        raise OSError("offline")

    monkeypatch.setattr(gemini, "list_live_models", broken)
    assert (await listing.list_models("live")).models[0] == "gemini-4-live"
    # Any other provider keeps OpenAI / Azure / Foundry Realtime.
    monkeypatch.setenv("PALANTIRI_LIVE_PROVIDER", "anthropic")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert (await listing.list_models("live")).detail == "openai"
