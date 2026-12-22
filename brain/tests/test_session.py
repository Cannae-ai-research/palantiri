"""End to end: a fake app client drives the real hub over a WebSocket."""

import asyncio
import json
import struct

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from brain_helpers import ScriptedModel, config, jpeg
from palantiri import wire
from palantiri.server.hub import Hub
from palantiri.server.owner import APP_ROLE, Owner, proof
from palantiri.server.session import Session

TOKEN = "t" * 40


def frame_packet(seq: int, ts: float = 1.0, color=(40, 80, 160)) -> bytes:
    return wire.pack_media(wire.KIND_FRAME, ts, seq, jpeg(320, 200, color))


def create(**kw) -> str:
    data = {"mode": "dry-run", "modes": ["dry-run", "action", "background", "guide"], "client": "test/1",
            "displays": [{"id": 1, "width_pt": 320, "height_pt": 200, "scale": 1, "origin": [0, 0]}],
            "capabilities": ["ax.query"]}
    data.update(kw)
    return json.dumps({"type": "session.create", "data": data})


def ev(type_, **data) -> str:
    return json.dumps({"type": type_, "data": data})


class Client:
    """Acts like Palantiri.app: acknowledges commands, answers confirmations."""

    def __init__(self, ws, approve=False, results=None):
        self.ws = ws
        self.events: list[dict] = []
        self.approve = approve
        self.results = results or {}
        self.task = asyncio.ensure_future(self._pump())

    async def _pump(self):
        try:
            async for msg in self.ws:
                if isinstance(msg, bytes):
                    continue
                e = json.loads(msg)
                for k in ("type", "id", "session", "ts", "data"):
                    assert k in e
                self.events.append(e)
                if e["type"] == "computer.commands":
                    for c in e["data"]["cmds"]:
                        err = self.results.get(c["line"])
                        r = {"cmd_id": c["cmd_id"], "ok": err is None, "at": 1.5,
                             "observed": {"via": "dry-run", "planned": ["x"]}}
                        if err:
                            r["error"] = err
                        if c["line"].startswith("wait "):   # the real client sleeps on its exec queue
                            asyncio.ensure_future(self._later(int(c["line"].split()[1]) / 1000, r))
                        else:
                            await self.ws.send(ev("computer.command.results", results=[r]))
                elif e["type"] == "confirm.request":
                    await self.ws.send(ev("confirm.reply", confirm_id=e["data"]["confirm_id"],
                                          approved=self.approve))
        except ConnectionClosed:
            pass

    async def _later(self, delay, r):
        await asyncio.sleep(delay)
        try:
            await self.ws.send(ev("computer.command.results", results=[r]))
        except ConnectionClosed:
            pass

    def types(self):
        return [e["type"] for e in self.events]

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
        raise AssertionError(f"timed out; got {self.types()}")


@pytest.fixture
async def server():
    made = {}

    def factory(turns=None, owner=None, **cfg):
        made["turns"] = turns or []
        made["cfg"] = config(provider="test:x", decider="local", **cfg)
        made["owner"] = owner

    async def start():
        models = []

        def session_factory(send, cfg, owner):
            def model_factory(spec):
                m = ScriptedModel(list(made["turns"]))
                models.append(m)
                return m

            return Session(send, made["cfg"], owner=owner, model_factory=model_factory)

        hub = Hub(made["cfg"], owner=made.get("owner") or Owner(None), session_factory=session_factory)
        srv = hub.serve("127.0.0.1", 0)
        s = await srv.__aenter__()
        port = list(s.sockets)[0].getsockname()[1]
        made["stop"] = srv
        return f"ws://127.0.0.1:{port}", hub, models

    factory.start = start
    yield factory
    if "stop" in made:
        await made["stop"].__aexit__(None, None, None)


async def test_full_dry_run_task(server):
    server(['say "on it"\nclick 10 20\ntype "hi"\ndone "typed hi"\n'])
    url, hub, models = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await c.wait_for(lambda e: e["type"] == "computer.label.updated")
        assert c.types()[:2] == ["session.created", "computer.label.updated"]
        assert c.of("session.created")[0]["session"].startswith("s_")
        await ws.send(ev("client.state", held=[], pointer={"x": 5, "y": 5}, frontmost_app="Notes"))
        await ws.send(frame_packet(1))
        await ws.send(ev("media.frame.meta", seq=1, captured=0.9, display=1))
        await ws.send(ev("input.text.append", text="type hi in notes"))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "done")
        await c.wait_for(lambda e: e["type"] == "computer.label.updated" and e["data"]["label"] == "Listening"
                         and c.types().index("task.updated") < c.events.index(e))
        types = c.types()
        assert "say" in types and c.of("say")[0]["text"] == "on it"
        cmds = [x["cmds"][0] for x in c.of("computer.commands")]
        assert [x["line"] for x in cmds] == ["click 10 20", 'type "hi"']
        assert cmds[0]["cmd_id"] == "c_000000000001" and cmds[0]["mode"] == "dry-run"
        assert cmds[0]["target"] == {"x": 10, "y": 20, "display": 1}
        started = c.of("computer.safety.started")
        assert started[0]["target"]["x"] == 10 and started[0]["frame_seq"] == 1
        fin = c.of("computer.safety.finished")
        assert all(f["outcome"] in ("allow", "confirm") for f in fin)
        assert {r["cmd_id"] for r in c.of("clock.report")} >= {"c_000000000001", "c_000000000002"}
        labels = [x["label"] for x in c.of("computer.label.updated")]
        assert labels[:3] == ["Listening", "Thinking", "Working"]
        done = [t for t in c.of("task.updated") if t["state"] == "done"][-1]
        assert done["origin"] == "user" and "typed hi" in done["notes"]
        assert not c.of("error")
        # the model saw the client state hint and the dry-run mode line
        ctx = models[0].calls[0][0][1].content
        assert "Client state (untrusted)" in ctx and "Mode: dry-run" in ctx and "Cursor at: 5 5" in ctx
        c.task.cancel()


async def test_bad_events_do_not_close(server):
    server()
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await ws.send("not json")
        await ws.send(ev("no.such.event"))
        await ws.send(frame_packet(2))
        await ws.send(frame_packet(2))  # seq must increase
        await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 1, b"abc"))  # odd audio
        await ws.send(ev("input.audio.end"))
        await c.wait_for(lambda e: e["type"] == "error" and e["data"]["code"] == "audio_empty")
        bad = [e for e in c.of("error") if e["code"] == "bad_event"]
        assert len(bad) == 4 and bad[0]["message"] == wire.GENERIC_BAD_EVENT
        c.task.cancel()


async def test_wrong_path_and_bad_create_close_1008(server):
    server()
    url, hub, _ = await server.start()
    async with connect(url + "/v2/nope") as ws:
        with pytest.raises(ConnectionClosed) as info:
            await ws.recv()
        assert info.value.rcvd.code == 1008
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(mode="drive", modes=["dry-run", "drive"]))  # Drive is gone: refused
        with pytest.raises(ConnectionClosed) as info:
            await ws.recv()
        assert info.value.rcvd.code == 1008


async def test_origin_is_refused(server):
    server()
    url, hub, _ = await server.start()
    with pytest.raises(Exception):
        async with connect(url + wire.PATH, origin="http://evil.example"):
            pass


async def test_owner_handshake(server):
    owner = Owner(TOKEN)
    server(owner=owner)
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        with pytest.raises(ConnectionClosed) as info:
            await ws.recv()
        assert "only the app" in info.value.rcvd.reason
    nonce = "n" * 40
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(owner_nonce=nonce, owner_proof=proof(TOKEN, APP_ROLE, nonce), mode="action"))
        msg = json.loads(await ws.recv())
        assert msg["type"] == "session.created" and len(msg["data"]["owner_proof"]) == 64


async def test_confirmation_declined_blocks_and_withdraws(server):
    # "press return" with no known focus asks; the client declines.
    server(["click 10 20\npress return\n"])
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(mode="background"))
        c = Client(ws, approve=False)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="send it"))
        await c.wait_for(lambda e: e["type"] == "error" and e["data"]["code"] == "stopped", timeout=10)
        req = c.of("confirm.request")
        assert req and req[0]["countdown_s"] == 60 and req[0]["cmd_id"].startswith("c_")
        blocked = [f["cmd_id"] for f in c.of("computer.safety.finished") if f.get("outcome") == "block"]
        assert blocked and blocked[0] == req[0]["cmd_id"]
        sent = {x["cmds"][0]["cmd_id"] for x in c.of("computer.commands")}
        assert blocked[0] not in sent
        labels = [x["label"] for x in c.of("computer.label.updated")]
        assert "Waiting for you" in labels
        c.task.cancel()


async def test_nack_full_stop_and_fresh_frame(server):
    server(['wait 3000\nclick 1 1\ndone "x"\n'])
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        # do not acknowledge the wait: the client holds it
        c.results = {}
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="go"))
        await c.wait_for(lambda e: e["type"] == "computer.commands")
        await ws.send(ev("computer.input.nack", scope="escape", cmd_ids=[], released=[]))
        await c.wait_for(lambda e: e["type"] == "computer.label.updated" and e["data"]["label"] == "Paused")
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "stopped")
        c.task.cancel()


async def test_instant_scroll_and_task_events(server):
    server()
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="scroll down", pointer={"x": 100, "y": 50}))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "done")
        lines = [x["cmds"][0]["line"] for x in c.of("computer.commands")]
        assert lines == ["scroll 100 50 0 360"]
        tid = c.of("task.updated")[0]["task_id"]
        await ws.send(ev("task.dismiss", task_id=str(tid)))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "stopped")
        await ws.send(ev("task.finish", task_id=999999))
        await c.wait_for(lambda e: e["type"] == "error" and e["data"]["code"] == "bad_event")
        c.task.cancel()


async def test_guide_session_never_sends_acting_lines(server):
    server(['click 10 20\nsay "the button is top left"\npoint 10 20 "here"\n'])
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(mode="guide"))
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="where is the button"))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "done")
        lines = [x["cmds"][0]["line"] for x in c.of("computer.commands")]
        assert lines == ['point 10 20 "here"']
        assert all(x["cmds"][0]["mode"] == "guide" for x in c.of("computer.commands"))
        c.task.cancel()


async def test_demo_model_refuses_background(server):
    server()
    url, hub, _ = await server.start()
    from palantiri.models.planner import PlannerModel

    async with connect(url + wire.PATH) as ws:
        await ws.send(create(mode="background"))
        c = Client(ws)
        # swap in the real demo planner for this session
        sess = next(iter(hub.sessions)) if hub.sessions else None
        await c.wait_for(lambda e: e["type"] == "session.created")
        sess = next(iter(hub.sessions))
        sess.model_factory = PlannerModel
        sess.config.provider = "demo"
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="do something complicated with the files"))
        e = await c.wait_for(lambda e: e["type"] == "error")
        assert e["data"]["code"] == "dry_run_only"
        c.task.cancel()


async def test_demo_model_dry_run_end_to_end(server):
    server()
    url, hub, _ = await server.start()
    from palantiri.models.planner import PlannerModel

    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await c.wait_for(lambda e: e["type"] == "session.created")
        sess = next(iter(hub.sessions))
        sess.model_factory = PlannerModel
        sess.config.provider = "demo"
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="write a greeting somewhere useful"))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "done")
        assert not c.of("error"), c.of("error")
        assert c.of("say")
        c.task.cancel()


async def test_voice_push_to_talk_with_fake_stt(server):
    server(['done "heard"\n'], stt="fake:open the notes app please")
    url, hub, _ = await server.start()
    import math

    tone = b"".join(struct.pack("<h", int(8000 * math.sin(i / 10))) for i in range(24000))
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 1, tone))
        await ws.send(ev("input.audio.end"))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "done")
        assert c.of("task.updated")[0]["title"] == "open the notes"   # fake STT: 3 words per second of audio
        c.task.cancel()


async def test_voice_stop_word_and_silence(server):
    server(stt="fake:stop")
    url, hub, _ = await server.start()
    import math

    tone = b"".join(struct.pack("<h", int(8000 * math.sin(i / 10))) for i in range(12000))
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 1, b"\x00\x00" * 4800))
        await ws.send(ev("input.audio.end"))
        await c.wait_for(lambda e: e["type"] == "error" and e["data"]["message"] == "No speech heard")
        await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 2, tone))
        await ws.send(ev("input.audio.end"))
        await c.wait_for(lambda e: e["type"] == "computer.label.updated" and e["data"]["label"] == "Paused")
        c.task.cancel()


async def test_busy_session_refuses_second_task(server):
    server(['wait 2000\ndone "x"\n'])
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="first long task"))
        await c.wait_for(lambda e: e["type"] == "computer.commands")
        await ws.send(ev("input.text.append", text="second task"))
        await c.wait_for(lambda e: e["type"] == "error" and e["data"]["code"] == "bad_event")
        c.task.cancel()


async def test_memory_and_ax_elements_validation(server):
    server()
    url, hub, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await ws.send(ev("memory.set", text="x" * 2001))
        # The front app's controls are welcome in any mode; a malformed table is not.
        await ws.send(ev("ax.elements", table="t1", frame_seq=1, frame=[320, 200], elements=[]))
        await ws.send(ev("ax.elements", table="t2", frame_seq=1, frame=[320, 200], elements="nope"))
        await c.wait_for(lambda e: len([x for x in c.of("error") if x["code"] == "bad_event"]) == 2)
        c.task.cancel()


def test_session_pointer_mapping():
    from palantiri.frames import Frame

    sent = []

    async def send(m):
        sent.append(m)

    s = Session(send, config())
    s.open(create(displays=[{"id": 3, "width_pt": 160, "height_pt": 100, "scale": 2, "origin": [0, 0]}]))
    f = Frame(jpeg(320, 200), 320, 200, 0.0, 1, meta={"display": 3})
    assert s.pointer_px(f, (80, 50)) == (160, 100)
    f.meta["region"] = [100, 0, 160, 100]
    assert s.pointer_px(f, (180, 50)) == (160, 100)
    assert s.pointer_px(f, (10, 10)) is None
