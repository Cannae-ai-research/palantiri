"""Live mode over the wire against a fake OpenAI / Azure OpenAI Realtime server.

The fake speaks the Realtime WebSocket protocol (and Azure's deployment list
over plain HTTP GET on the same port); each test scripts what the "model"
sends and checks what Palantiri sends back to the model and to the app.
"""

from __future__ import annotations

import asyncio
import base64
import json

import pytest
from brain_helpers import ScriptedModel, config, jpeg
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from palantiri import wire
from palantiri.live import agent as A
from palantiri.live.realtime import OpenAIRealtime
from palantiri.server.hub import Hub
from palantiri.server.owner import Owner
from palantiri.server.session import Session
from palantiri.voice import endpoint as E

ENVS = ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "PALANTIRI_LIVE_ENDPOINT",
        "PALANTIRI_LIVE_API_KEY", "PALANTIRI_LIVE_MODEL")
DEPLOYMENTS = [{"id": "gpt-realtime-2.1", "model": "gpt-realtime-2.1", "status": "succeeded"},
               {"id": "my-transcribe", "model": "gpt-4o-mini-transcribe", "status": "succeeded"},
               {"id": "gpt-6.2-astra", "model": "gpt-6.2-astra", "status": "succeeded"}]


# --------------------------------------------------------------------------- the fake model server


class FakeRealtime:
    """Records every client message; `script(msg, fake)` reacts to each one."""

    def __init__(self, deployments=None, deployments_status: int = 200, ws_status: int | None = None):
        self.deployments = DEPLOYMENTS if deployments is None else deployments
        self.deployments_status = deployments_status
        self.ws_status = ws_status
        self.got: list[dict] = []
        self.requests: list = []
        self.ws = None
        self.script = None
        self.closed = asyncio.Event()

    def process_request(self, connection, request):
        self.requests.append(request)
        if request.path.startswith("/openai/deployments"):
            if request.headers.get("api-key") != "azure-key" or self.deployments_status != 200:
                return connection.respond(self.deployments_status if self.deployments_status != 200 else 401,
                                          '{"error": {"code": "401"}}')
            return connection.respond(200, json.dumps({"data": self.deployments}))
        if self.ws_status is not None:
            return connection.respond(self.ws_status, "refused")
        return None

    async def handler(self, ws):
        self.ws = ws
        try:
            async for raw in ws:
                msg = json.loads(raw)
                self.got.append(msg)
                if self.script is not None:
                    await self.script(msg, self)
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()

    async def send(self, type_, **data):
        await self.ws.send(json.dumps({"type": type_, **data}))

    def of(self, type_):
        return [m for m in self.got if m["type"] == type_]

    async def wait_for(self, pred, timeout=5.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            for m in self.got:
                if pred(m):
                    return m
            await asyncio.sleep(0.01)
        raise AssertionError(f"model never got it; got {[m['type'] for m in self.got]}")


def audio_delta(pcm: bytes, item="item_a") -> dict:
    return {"type": "response.output_audio.delta", "item_id": item, "delta": base64.b64encode(pcm).decode()}


def call(name: str, args: dict, call_id: str, status="completed") -> dict:
    return {"type": "response.output_item.done", "item": {"type": "function_call", "status": status, "name": name,
                                                          "call_id": call_id, "arguments": json.dumps(args)}}


# --------------------------------------------------------------------------- the fake app


def create(**kw) -> str:
    data = {"mode": "action", "modes": ["dry-run", "action", "background", "guide"], "client": "test/1",
            "displays": [{"id": 1, "width_pt": 320, "height_pt": 200, "scale": 1, "origin": [0, 0]}],
            "capabilities": ["live", "voice.out", "draw"]}
    data.update(kw)
    return json.dumps({"type": "session.create", "data": data})


def ev(type_, **data) -> str:
    return json.dumps({"type": type_, "data": data})


def frame_packet(seq: int, color=(40, 80, 160)) -> bytes:
    return wire.pack_media(wire.KIND_FRAME, 1.0, seq, jpeg(320, 200, color))


class App:
    def __init__(self, ws):
        self.ws = ws
        self.events: list[dict] = []
        self.voice: list[wire.Media] = []
        self.task = asyncio.ensure_future(self._pump())

    async def _pump(self):
        try:
            async for msg in self.ws:
                if isinstance(msg, bytes):
                    self.voice.append(wire.unpack_media(msg))
                    continue
                e = json.loads(msg)
                self.events.append(e)
                if e["type"] == "computer.commands":
                    for c in e["data"]["cmds"]:
                        r = {"cmd_id": c["cmd_id"], "ok": True, "at": 1.5, "observed": {"planned": ["x"]}}
                        if c["line"].startswith("wait "):
                            asyncio.ensure_future(self._later(int(c["line"].split()[1]) / 1000, r))
                        else:
                            await self.ws.send(ev("computer.command.results", results=[r]))
        except ConnectionClosed:
            pass

    async def _later(self, delay, r):
        await asyncio.sleep(delay)
        try:
            await self.ws.send(ev("computer.command.results", results=[r]))
        except ConnectionClosed:
            pass

    def of(self, type_):
        return [e["data"] for e in self.events if e["type"] == type_]

    async def wait_for(self, pred, timeout=5.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            for e in self.events:
                if pred(e):
                    return e
            await asyncio.sleep(0.01)
        raise AssertionError(f"app never got it; got {[e['type'] for e in self.events]}")


@pytest.fixture
async def rig(monkeypatch):
    for env in ENVS:
        monkeypatch.delenv(env, raising=False)
    E.clear_cache()
    made: dict = {}

    async def start(fake: FakeRealtime | None = None, *, azure: bool = True, turns=None, **cfg):
        fake = fake or FakeRealtime()
        srv = serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request)
        s = await srv.__aenter__()
        made.setdefault("stops", []).append(srv)
        port = list(s.sockets)[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        if azure:
            monkeypatch.setenv("PALANTIRI_LIVE_ENDPOINT", base)
            monkeypatch.setenv("PALANTIRI_LIVE_API_KEY", "azure-key")
        else:
            monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        c = config(provider="test:x", decider="local", tts="off", **cfg)
        c.base_urls = dict(c.base_urls, openai=f"{base}/v1")
        sessions: list[Session] = []

        def session_factory(send, cfg_, owner):
            s_ = Session(send, cfg_, owner=owner, model_factory=lambda spec: ScriptedModel(list(turns or [])))
            sessions.append(s_)
            return s_

        hub = Hub(c, owner=Owner(None), session_factory=session_factory)
        hsrv = hub.serve("127.0.0.1", 0)
        h = await hsrv.__aenter__()
        made["stops"].append(hsrv)
        hport = list(h.sockets)[0].getsockname()[1]
        return f"ws://127.0.0.1:{hport}{wire.PATH}", fake, sessions

    yield start
    for srv in reversed(made.get("stops", [])):
        await srv.__aexit__(None, None, None)


async def go_live(url, *, speak=True, **create_kw):
    ws = await connect(url)
    await ws.send(create(**create_kw))
    app = App(ws)
    await app.wait_for(lambda e: e["type"] == "session.created")
    await ws.send(frame_packet(1))
    await ws.send(ev("live.start", speak=speak))
    return ws, app


# --------------------------------------------------------------------------- pure parts


def test_prompt_and_tools():
    p = A.LIVE_PROMPT
    assert "Palantiri" in p and "Mac" in p and "clearly meant for you" in p and "stay completely silent" in p
    assert "even before the user finishes" in p and "Never read out" in p and "checked by Palantiri" in p
    assert "Do the whole job" in p and "DY is in PIXELS" in p and "keep_scrolling" in p
    names = [t.name for t in A.tools(can_draw=True)]
    assert names == ["act", "draw", "do_task", "keep_scrolling", "stop", "remember", "forget", "sound_shortcut", "remove_sound_shortcut"]
    assert [t.name for t in A.tools(can_draw=False)] == ["act", "do_task", "keep_scrolling", "stop", "remember", "forget", "sound_shortcut", "remove_sound_shortcut"]
    assert "look" in [t.name for t in A.tools(can_draw=False, screens=2)]


def test_session_update_and_urls():
    b = OpenAIRealtime("gpt-realtime-2.1", headers={"api-key": "k"}, vendor="azure", voice="cedar",
                       base_url="https://res.services.ai.azure.com/openai/v1", silence_ms=300, speak=False,
                       transcribe=None)
    assert b.url() == "wss://res.services.ai.azure.com/openai/v1/realtime?model=gpt-realtime-2.1"
    assert b.name == "azure-realtime:gpt-realtime-2.1"
    s = b.session_update("hi", A.tools(False))["session"]
    assert s["output_modalities"] == ["text"] and "transcription" not in s["audio"]["input"]
    td = s["audio"]["input"]["turn_detection"]
    assert td == {"type": "server_vad", "silence_duration_ms": 300, "create_response": True,
                  "interrupt_response": True}
    assert s["audio"]["output"]["voice"] == "cedar" and s["audio"]["input"]["format"]["rate"] == 24000


def test_azure_resource_hosts(monkeypatch):
    for env in ENVS:
        monkeypatch.delenv(env, raising=False)
    for given, root in (("https://a.openai.azure.com/openai/v1/", "https://a.openai.azure.com"),
                        ("https://a.services.ai.azure.com", "https://a.services.ai.azure.com"),
                        ("https://a.cognitiveservices.azure.com/openai", "https://a.cognitiveservices.azure.com"),
                        ("acme", "https://acme.openai.azure.com")):
        monkeypatch.setenv("PALANTIRI_LIVE_ENDPOINT", given)
        monkeypatch.setenv("PALANTIRI_LIVE_API_KEY", "k")
        assert E.live_resource() == (root, "k")
    monkeypatch.setenv("PALANTIRI_LIVE_ENDPOINT", "http://evil.example.com")
    assert E.live_resource() is None                        # never a key over cleartext to another host
    assert E.pick([("a", "gpt-6"), ("rt", "gpt-realtime-2.1")], "realtime") == "rt"
    assert E.pick([("a", "gpt-6"), ("rt", "gpt-realtime")], "realtime", "a") == "a"
    assert E.pick([("a", "gpt-6")], "realtime") is None


def test_redacts_live_key():
    from palantiri import redact

    assert "PALANTIRI_LIVE_API_KEY" in redact._KNOWN_KEY_ENVS


# --------------------------------------------------------------------------- over the wire


async def test_live_turn_with_act_on_azure(rig):
    fake = FakeRealtime()

    async def script(msg, f):
        if msg["type"] == "input_audio_buffer.append" and len(f.of("input_audio_buffer.append")) == 1:
            await f.send("input_audio_buffer.speech_started")
            await f.send("conversation.item.input_audio_transcription.delta", item_id="u1", delta="open ")
            await f.send("conversation.item.input_audio_transcription.completed", item_id="u1",
                         transcript="open notes")
            await f.send("input_audio_buffer.speech_stopped")
            await f.send("response.created")
            await f.send("response.output_audio_transcript.delta", delta="On it.")
            await f.ws.send(json.dumps(audio_delta(b"\x07\x00" * 3000)))
            await f.ws.send(json.dumps(call("act", {"lines": ['open "Notes"']}, "call_1")))
            await f.send("response.done", response={"status": "completed"})

    fake.script = script
    url, fake, sessions = await rig(fake)
    ws, app = await go_live(url)
    state = (await app.wait_for(lambda e: e["type"] == "live.state"))["data"]
    assert state["on"] is True and state["provider"] == "azure-realtime:gpt-realtime-2.1" and "error" not in state
    assert state["speak"] is True and state["fps"] == 0.5

    upd = (await fake.wait_for(lambda m: m["type"] == "session.update"))["session"]
    assert upd["output_modalities"] == ["audio"] and upd["audio"]["output"]["voice"] == "marin"
    assert upd["audio"]["input"]["turn_detection"]["silence_duration_ms"] == 300
    assert upd["audio"]["input"]["transcription"] == {"model": "my-transcribe"}
    assert [t["name"] for t in upd["tools"]] == ["act", "draw", "do_task", "keep_scrolling", "stop", "remember",
                                                 "forget", "sound_shortcut", "remove_sound_shortcut"]
    assert "stay completely silent" in upd["instructions"]
    hs = [r for r in fake.requests if r.path.startswith("/openai/v1/realtime")][0]
    assert hs.path == "/openai/v1/realtime?model=gpt-realtime-2.1" and hs.headers["api-key"] == "azure-key"

    img = await fake.wait_for(lambda m: m["type"] == "conversation.item.create"
                              and m["item"]["content"][-1]["type"] == "input_image")
    assert "Screen now (320x200 pixels)" in img["item"]["content"][0]["text"]
    assert img["item"]["content"][-1]["image_url"].startswith("data:image/jpeg;base64,")

    mic = b"\x01\x02" * 2400
    await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 1, mic))
    app_ = await fake.wait_for(lambda m: m["type"] == "input_audio_buffer.append")
    assert base64.b64decode(app_["audio"]) == mic           # straight through, no resampling

    out = await fake.wait_for(lambda m: m["type"] == "conversation.item.create"
                              and m["item"]["type"] == "function_call_output")
    assert out["item"]["call_id"] == "call_1"
    result = json.loads(out["item"]["output"])
    assert result["ok"] is True and result["done"] == ['open "Notes" (ok)']
    # It saw the screen after its step before the result, and keeps a record of what it did.
    assert result["recent"] == ['open "Notes" -> sent, but nothing changed on screen'] and "newest screen image" in result["screen"]
    idx = fake.got.index(out)
    assert any(m["type"] == "conversation.item.create" and m["item"].get("content")
               and m["item"]["content"][-1]["type"] == "input_image" for m in fake.got[idx - 3:idx])
    await fake.wait_for(lambda m: m["type"] == "response.create")
    cmds = app.of("computer.commands")
    assert [c["line"] for c in cmds[0]["cmds"]] == ['open "Notes"']
    assert app.of("computer.safety.started")              # it went through the safety gate

    await app.wait_for(lambda e: e["type"] == "voice.finished")
    acts = app.of("live.activity")
    assert acts[0] == {"who": "user", "active": True, "interrupted": False}
    assert {"who": "user", "active": False} in acts
    assert {"who": "agent", "active": True} in acts
    assert app.of("live.transcript")[:2] == [{"role": "user", "text": "open ", "final": False},
                                            {"role": "user", "text": "open notes", "final": True}]
    assert {"role": "agent", "text": "On it.", "final": True} in app.of("live.transcript")
    started, fin = app.of("voice.started")[0], app.of("voice.finished")[0]
    assert fin == {"id": started["id"], "interrupted": False}
    assert [len(m.payload) for m in app.voice] == [4800, 4800] and all(m.kind == wire.KIND_VOICE for m in app.voice)
    assert app.voice[0].payload == b"\x07\x00" * 2400 and app.voice[1].payload.endswith(b"\x00" * 3600)
    assert [m.seq for m in app.voice] == [1, 2]

    # The same call delivered again: answered again, never run twice.
    await fake.ws.send(json.dumps(call("act", {"lines": ['open "Notes"']}, "call_1")))
    await fake.wait_for(lambda m: len([x for x in fake.of("conversation.item.create")
                                       if x["item"]["type"] == "function_call_output"]) == 2)
    await asyncio.sleep(0.05)
    assert len(app.of("computer.commands")) == 1

    await ws.send(ev("live.stop"))
    await app.wait_for(lambda e: e["type"] == "live.state" and e["data"]["on"] is False)
    await asyncio.wait_for(fake.closed.wait(), 3)
    assert sessions[0].live is False and sessions[0].live_agent is None
    assert not [e for e in app.of("error") if e["code"] == "bad_event"]
    await ws.close()


async def test_barge_in_stops_the_voice_and_truncates(rig):
    url, fake, sessions = await rig()
    ws, app = await go_live(url)
    await app.wait_for(lambda e: e["type"] == "live.state")
    await fake.wait_for(lambda m: m["type"] == "session.update")
    await fake.send("response.created")
    await fake.ws.send(json.dumps(audio_delta(b"\x03\x00" * 24000, item="item_b")))    # 2 s of speech
    await app.wait_for(lambda e: e["type"] == "voice.started")
    await fake.send("input_audio_buffer.speech_started")
    act = await app.wait_for(lambda e: e["type"] == "live.activity" and e["data"]["who"] == "user")
    assert act["data"] == {"who": "user", "active": True, "interrupted": True}
    fin = await app.wait_for(lambda e: e["type"] == "voice.finished")
    assert fin["data"]["interrupted"] is True
    trunc = await fake.wait_for(lambda m: m["type"] == "conversation.item.truncate")
    assert trunc["item_id"] == "item_b" and 0 <= trunc["audio_end_ms"] < 2000
    n = len(app.voice)
    await fake.ws.send(json.dumps(audio_delta(b"\x03\x00" * 4800, item="item_b")))    # late audio: dropped
    await fake.send("response.done", response={"status": "cancelled"})
    await asyncio.sleep(0.1)
    assert len(app.voice) == n and len(app.of("voice.finished")) == 1
    await ws.send(ev("voice.stop"))                # nothing to cancel: harmless
    await asyncio.sleep(0.05)
    assert not app.of("error")
    await ws.close()


async def test_text_replies_on_openai(rig):
    url, fake, sessions = await rig(azure=False)
    ws, app = await go_live(url, speak=False)
    state = (await app.wait_for(lambda e: e["type"] == "live.state"))["data"]
    assert state["provider"] == "openai-realtime:gpt-realtime-2.1" and state["speak"] is False
    upd = (await fake.wait_for(lambda m: m["type"] == "session.update"))["session"]
    assert upd["output_modalities"] == ["text"]
    assert upd["audio"]["input"]["transcription"] == {"model": "gpt-4o-mini-transcribe"}
    hs = [r for r in fake.requests if "realtime" in r.path][0]
    assert hs.path == "/v1/realtime?model=gpt-realtime-2.1" and hs.headers["Authorization"] == "Bearer sk-test"
    await fake.send("response.created")
    await fake.send("response.output_text.delta", delta="Hello! ")
    await fake.send("response.output_text.delta", delta="I am Palantiri.")
    await fake.send("response.done", response={"status": "completed"})
    fin = await app.wait_for(lambda e: e["type"] == "live.transcript" and e["data"]["final"])
    assert fin["data"] == {"role": "agent", "text": "Hello! I am Palantiri.", "final": True}
    assert {"role": "agent", "text": "Hello! ", "final": False} in app.of("live.transcript")
    assert not app.voice and not app.of("voice.started")
    # switching speech on goes to the model without reconnecting
    await ws.send(ev("live.start", speak=True))
    upd2 = await fake.wait_for(lambda m: m["type"] == "session.update" and m["session"].get("output_modalities")
                               == ["audio"])
    assert "tools" not in upd2["session"]
    await ws.close()


async def test_do_task_runs_the_planner_and_reports_back(rig):
    url, fake, sessions = await rig(turns=['done "found the weather"\n'])
    ws, app = await go_live(url)
    await fake.wait_for(lambda m: m["type"] == "session.update")
    await fake.ws.send(json.dumps(call("do_task", {"request": "check the weather in Paris"}, "call_t")))
    out = await fake.wait_for(lambda m: m["type"] == "conversation.item.create"
                              and m["item"]["type"] == "function_call_output")
    assert json.loads(out["item"]["output"])["ok"] is True
    note = await fake.wait_for(lambda m: m["type"] == "conversation.item.create" and m["item"]["type"] == "message"
                               and "ended" in m["item"]["content"][0].get("text", ""))
    text = note["item"]["content"][0]["text"]
    assert text.startswith("[Palantiri]") and "check the weather in Paris" in text and "(done)" in text
    assert "found the weather" in text
    assert len(fake.of("response.create")) >= 2
    task = [t for t in app.of("task.updated") if t["title"] == "check the weather in Paris"]
    assert task and task[-1]["state"] == "done"
    await ws.close()


async def test_stop_tool_stops_a_running_job(rig):
    url, fake, sessions = await rig(turns=['wait 3000\ndone "x"\n'])
    ws, app = await go_live(url)
    await fake.wait_for(lambda m: m["type"] == "session.update")
    await fake.ws.send(json.dumps(call("do_task", {"request": "a long job"}, "c1")))
    await app.wait_for(lambda e: e["type"] == "computer.commands")
    await fake.ws.send(json.dumps(call("stop", {}, "c2")))
    await app.wait_for(lambda e: e["type"] == "computer.label.updated" and e["data"]["label"] == "Paused")
    outs = await fake.wait_for(lambda m: m["type"] == "conversation.item.create"
                               and m["item"].get("call_id") == "c2")
    assert json.loads(outs["item"]["output"]) == {"ok": True}
    note = await fake.wait_for(lambda m: m["type"] == "conversation.item.create" and m["item"]["type"] == "message"
                               and "ended (stopped)" in m["item"]["content"][0].get("text", ""))
    assert "a long job" in note["item"]["content"][0]["text"]
    assert sessions[0].live is True and not sessions[0].busy
    await ws.close()


async def test_draw_and_bad_lines(rig):
    url, fake, sessions = await rig()
    ws, app = await go_live(url)
    await fake.wait_for(lambda m: m["type"] == "session.update")
    await fake.ws.send(json.dumps(call("draw", {"lines": ['box 10 10 50 40 "Here"']}, "d1")))
    await fake.ws.send(json.dumps(call("act", {"lines": ["fly to the moon"]}, "d2")))
    await fake.ws.send(json.dumps(call("draw", {"lines": ["click 10 10"]}, "d3")))
    await fake.ws.send(json.dumps(call("act", {"lines": ["wait 10"] * 13}, "d4")))

    def out(cid):
        return fake.wait_for(lambda m: m["type"] == "conversation.item.create" and m["item"].get("call_id") == cid)

    r1 = json.loads((await out("d1"))["item"]["output"])
    assert r1["ok"] is True
    assert any(c["line"].startswith("box 10 10 50 40") for e in app.of("computer.commands") for c in e["cmds"])
    r2 = json.loads((await out("d2"))["item"]["output"])
    assert r2["ok"] is False and r2["error"].startswith("line 1")
    r3 = json.loads((await out("d3"))["item"]["output"])
    assert r3["ok"] is False and "drawing lines only" in r3["error"]
    r4 = json.loads((await out("d4"))["item"]["output"])
    assert r4 == {"ok": False, "error": "at most 12 lines per act"}
    await ws.close()


async def test_element_table_goes_with_the_screen(rig):
    url, fake, sessions = await rig()
    ws = await connect(url)
    await ws.send(create())
    app = App(ws)
    await app.wait_for(lambda e: e["type"] == "session.created")
    table = {"table": "t1", "frame_seq": 1, "frame": [320, 200],
             "elements": [{"n": 1, "role": "AXButton", "title": "Search", "x": 10, "y": 10, "w": 40, "h": 20}]}
    await ws.send(ev("live.start", speak=True))
    await app.wait_for(lambda e: e["type"] == "live.state")
    await ws.send(ev("ax.elements", **table))
    await ws.send(frame_packet(1))
    img = await fake.wait_for(lambda m: m["type"] == "conversation.item.create"
                              and m["item"]["content"][-1]["type"] == "input_image")
    note = img["item"]["content"][0]["text"]
    assert "act with #N" in note and '#1 button "Search"' in note
    await fake.ws.send(json.dumps(call("act", {"lines": ["press #1"]}, "p1")))
    res = await fake.wait_for(lambda m: m["type"] == "conversation.item.create" and m["item"].get("call_id") == "p1")
    assert json.loads(res["item"]["output"])["ok"] is True, res["item"]["output"]
    cmd = app.of("computer.commands")[0]["cmds"][0]
    assert cmd["element"] == {"table": "t1", "n": 1}
    await ws.close()


async def test_frames_are_change_gated_and_only_two_kept(rig):
    url, fake, sessions = await rig()
    ws, app = await go_live(url)
    await fake.wait_for(lambda m: m["type"] == "conversation.item.create")
    agent = sessions[0].live_agent
    agent.idle_gap_s = agent.busy_gap_s = 0.05
    await ws.send(frame_packet(2))                         # same picture: not sent again
    await asyncio.sleep(0.3)
    images = [m for m in fake.of("conversation.item.create") if m["item"]["content"][-1]["type"] == "input_image"]
    assert len(images) == 1
    for seq, color in ((3, (200, 30, 30)), (4, (30, 200, 30))):
        await ws.send(frame_packet(seq, color))
        await asyncio.sleep(0.3)
    images = [m for m in fake.of("conversation.item.create") if m["item"]["content"][-1]["type"] == "input_image"]
    assert len(images) == 3
    deleted = [m["item_id"] for m in fake.of("conversation.item.delete")]
    assert deleted == [images[0]["item"]["id"]]
    await ws.close()


async def test_disconnect_turns_live_off(rig):
    url, fake, sessions = await rig()
    ws, app = await go_live(url)
    await fake.wait_for(lambda m: m["type"] == "session.update")
    await fake.ws.close()
    st = await app.wait_for(lambda e: e["type"] == "live.state" and e["data"]["on"] is False)
    assert st["data"]["error"].startswith("Live disconnected")
    assert sessions[0].live is False
    await ws.close()


@pytest.mark.parametrize("setup, message", [
    ("none", E.NO_KEY),
    ("no_realtime", E.AZURE_NO_REALTIME),
    ("refused", E.AZURE_REFUSED),
    ("ws_refused", E.AZURE_REFUSED),
])
async def test_live_start_errors(rig, monkeypatch, setup, message):
    if setup == "none":
        url, fake, sessions = await rig()
        monkeypatch.delenv("PALANTIRI_LIVE_ENDPOINT")
        monkeypatch.delenv("PALANTIRI_LIVE_API_KEY")
    elif setup == "no_realtime":
        url, fake, sessions = await rig(FakeRealtime(deployments=[{"id": "gpt-6.2-astra", "model": "gpt-6.2-astra"}]))
    elif setup == "refused":
        url, fake, sessions = await rig(FakeRealtime(deployments_status=401))
    else:
        url, fake, sessions = await rig(FakeRealtime(ws_status=401))
    ws, app = await go_live(url)
    st = (await app.wait_for(lambda e: e["type"] == "live.state"))["data"]
    assert st["on"] is False and st["error"] == message
    assert sessions[0].live is False
    await ws.send(ev("live.start", speak="loud"))
    await app.wait_for(lambda e: e["type"] == "error" and e["data"]["code"] == "bad_event")
    await ws.close()


async def test_listing_falls_back_to_the_named_deployment(rig, monkeypatch):
    url, fake, sessions = await rig(FakeRealtime(deployments_status=500))
    monkeypatch.setenv("PALANTIRI_LIVE_MODEL", "my-live")
    ws, app = await go_live(url)
    st = (await app.wait_for(lambda e: e["type"] == "live.state"))["data"]
    assert st["on"] is True and st["provider"] == "azure-realtime:my-live"
    await ws.close()


async def test_live_model_listing(rig, monkeypatch):
    from palantiri.models.listing import list_models

    url, fake, sessions = await rig()
    m = await list_models("live")
    # Realtime first, then every other chat deployment (its words are written down for it).
    assert m.models[0] == "gpt-realtime-2.1" and "gpt-6.2-astra" in m.models
    assert not [x for x in m.models if "transcribe" in x] and m.detail == "azure" and m.source == "live"
    for env in ENVS:
        monkeypatch.delenv(env, raising=False)
    E.clear_cache()
    assert (await list_models("live")).models == []
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    m = await list_models("live")
    assert m.models == [] and m.detail == "openai"     # nothing invented: only models on the user's key


async def test_push_to_talk_on_azure_transcribe(rig, monkeypatch):
    """`auto` speech to text finds the Azure transcribe deployment."""
    from palantiri.voice import stt as S

    url, fake, sessions = await rig()
    import os

    base = os.environ["PALANTIRI_LIVE_ENDPOINT"]
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", base)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-key")
    ep = await E.resolve("transcribe")
    assert isinstance(ep, E.Endpoint) and ep.model == "my-transcribe" and ep.headers == {"api-key": "azure-key"}
    assert ep.base_url == base + "/openai/v1"
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "wrong")
    E.clear_cache()
    with pytest.raises(S.MissingSTTKey):
        await S.AutoSTT().transcribe(b"\x00\x00" * 100, 24000)


def test_live_reuses_foundry_credentials(monkeypatch):
    """Entering Foundry once is enough: Live and speech use the same resource."""
    from palantiri.voice import endpoint

    for var in ("PALANTIRI_LIVE_ENDPOINT", "PALANTIRI_LIVE_API_KEY", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FOUNDRY_ENDPOINT", "acme-1234-resource")
    monkeypatch.setenv("FOUNDRY_API_KEY", "foundry-test-key-123456")
    assert endpoint.foundry_resource() == ("https://acme-1234-resource.services.ai.azure.com",
                                           "foundry-test-key-123456")
    assert endpoint.azure_resources()[0][0].endswith(".services.ai.azure.com")
    # The dedicated Live resource still wins when it is set.
    monkeypatch.setenv("PALANTIRI_LIVE_ENDPOINT", "https://other.openai.azure.com/openai/v1")
    monkeypatch.setenv("PALANTIRI_LIVE_API_KEY", "live-test-key-123456")
    assert endpoint.azure_resources()[0] == ("https://other.openai.azure.com", "live-test-key-123456")


async def test_reply_request_waits_for_the_reply_in_progress():
    from palantiri.live.realtime import OpenAIRealtime

    class WS:
        def __init__(self, incoming):
            self.incoming = list(incoming)
            self.sent: list[dict] = []

        async def send(self, raw):
            self.sent.append(json.loads(raw))

        async def recv(self):
            if not self.incoming:
                await asyncio.sleep(3600)
            return json.dumps(self.incoming.pop(0))

    rt = OpenAIRealtime(headers={"Authorization": "Bearer x"})
    rt._ws = WS([{"type": "response.created"}])
    gen = rt.events()
    await gen.__anext__()                                   # a reply is running
    await rt.send_tool_result("c1", {"ok": True})
    assert [m["type"] for m in rt._ws.sent] == ["conversation.item.create"]   # held, not refused
    rt._ws.incoming.append({"type": "response.done", "response": {"status": "completed"}})
    await gen.__anext__()
    assert [m["type"] for m in rt._ws.sent] == ["conversation.item.create", "response.create"]


async def test_keep_scrolling_runs_until_the_page_stops_moving():
    import types

    from PIL import Image

    class Frame:
        def __init__(self, seq, shade):
            self.seq, self.width, self.height = seq, 320, 200
            self.img = Image.new("RGB", (320, 200), (shade, shade, shade))

        def image(self):
            return self.img

    frames = [Frame(i, 10 * i) for i in range(4)] + [Frame(9, 200)] * 20   # moves, then the page ends
    ran, notes = [], []

    class S:
        displays = {}
        ring = types.SimpleNamespace(latest=lambda: frames[min(len(ran), len(frames) - 1)])

        async def live_run(self, lines, draw_only, frame_pixels=False, quiet=False, shown=None):
            ran.append((lines[0], frame_pixels))
            return {"ok": True}

    class B:
        max_fps = 1.0
        speak = False

        async def send_note(self, text, respond=True):
            notes.append(text)

    agent = A.LiveAgent(S(), B())
    res = await agent.tool_keep_scrolling("down", "fast")
    assert res["ok"] is True
    A.SCROLL_SPEEDS["fast"] = (1100, 0.45)
    await asyncio.wait_for(agent.scroller, 15)
    assert len(ran) >= 4 and all(line.startswith("scroll 160 110 0 1100") and fp for line, fp in ran)
    assert notes and "end of the page" in notes[0]


async def test_keep_scrolling_tells_the_model_when_it_cannot_scroll():
    import types

    from PIL import Image

    class Frame:
        seq, width, height = 1, 320, 200
        img = Image.new("RGB", (320, 200))

        def image(self):
            return self.img

    notes = []

    class S:
        displays = {}
        ring = types.SimpleNamespace(latest=lambda: Frame())

        async def live_run(self, lines, draw_only, frame_pixels=False, quiet=False, shown=None):
            return {"ok": False, "error": "stale_target"}

    class B:
        max_fps = 1.0
        speak = False

        async def send_note(self, text, respond=True):
            notes.append(text)

    agent = A.LiveAgent(S(), B())
    A.SCROLL_SPEEDS["test"] = (100, 0.01)
    await agent.tool_keep_scrolling("down", "test")
    await asyncio.wait_for(agent.scroller, 5)
    assert notes and "stopped" in notes[0] and "stale_target" in notes[0]   # never a silent stop


async def test_a_refused_reply_request_is_asked_again():
    from palantiri.live.realtime import OpenAIRealtime

    class WS:
        def __init__(self, incoming):
            self.incoming = list(incoming)
            self.sent: list[dict] = []

        async def send(self, raw):
            self.sent.append(json.loads(raw))

        async def recv(self):
            if not self.incoming:
                await asyncio.sleep(3600)
            return json.dumps(self.incoming.pop(0))

    rt = OpenAIRealtime(headers={"Authorization": "Bearer x"})
    rt._ws = WS([{"type": "error", "error": {"code": "conversation_already_has_active_response"}},
                 {"type": "response.done", "response": {"status": "completed"}}])
    gen = rt.events()
    await gen.__anext__()                                   # refused: owed again
    await gen.__anext__()                                   # the running reply ends
    assert [m["type"] for m in rt._ws.sent] == ["response.create"]


async def test_typed_text_joins_the_live_conversation():
    notes, emitted = [], []

    class B:
        max_fps, speak, coordinate_space = 1.0, False, "pixels"

        async def send_note(self, text, respond=True):
            notes.append((text, respond))

    class S:
        displays, mode, voice_until = {}, "action", 0.0

        def emit(self, kind, data):
            emitted.append((kind, data))

    agent = A.LiveAgent(S(), B())
    await agent.typed("open my calendar")
    assert notes == [("open my calendar", True)]                   # said to the model, which answers
    assert ("live.transcript", {"role": "user", "text": "open my calendar", "final": True}) in emitted
    assert agent.last_said == "open my calendar"
