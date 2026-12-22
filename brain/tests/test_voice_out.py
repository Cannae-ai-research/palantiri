"""Palantiri's spoken voice for replies (OpenAI speech, faked here). Live mode: test_live.py."""

import asyncio
import json
import math
import struct

import pytest
from brain_helpers import ScriptedModel, config, jpeg
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from palantiri import wire
from palantiri.planner import prompt as P
from palantiri.server.hub import Hub
from palantiri.server.owner import Owner
from palantiri.server.session import Session, _spoken_summary
from palantiri.voice import tts as T
from palantiri.voice.transcript import is_noise

RATE = wire.AUDIO_RATE
CHUNK = RATE // 10 * 2          # 100 ms of mic audio


def tone(seconds: float, amp: int = 8000) -> bytes:
    return b"".join(struct.pack("<h", int(amp * math.sin(i / 10))) for i in range(int(RATE * seconds)))


def silence(seconds: float) -> bytes:
    return b"\x00\x00" * int(RATE * seconds)


# --------------------------------------------------------------------------- pure helpers


def test_voices():
    ids = [v["id"] for v in T.voice_list()]
    assert ids[0] == T.DEFAULT_VOICE == "marin"
    assert set(ids) == {"alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar"}
    assert all(v["label"] for v in T.voice_list())
    assert T.clamp_speed(5) == 2.0 and T.clamp_speed(0.1) == 0.5 and T.clamp_speed(1.25) == 1.25


def test_speakable_and_sentences():
    assert T.speakable("**Done.** See [the docs](https://x.y) or https://a.b/c") == "Done. See the docs or the link"
    assert T.speakable("- one\n- two") == "one two"
    assert T.speakable("") == "" and T.speakable(None) == ""
    assert T.sentences("Hi there. How are you? Fine!") == ["Hi there.", "How are you?", "Fine!"]
    long = ", ".join(["word " * 10] * 10)
    parts = T.sentences(long, max_chars=120)
    assert all(len(p) <= 120 for p in parts) and " ".join(parts).split() == long.split()


def test_chunks_and_blocks():
    parts = T.chunks(b"\x01" * 10000)
    assert [len(p) for p in parts] == [4800, 4800, 4800]
    assert parts[-1].endswith(b"\x00" * 100)
    assert T.chunks(b"") == []
    text = " ".join(f"Sentence number {i} is here." for i in range(400))
    blocks = T.blocks(text)
    assert len(blocks) > 1 and all(len(b) <= T.MAX_INPUT for b in blocks)
    assert " ".join(blocks) == text


async def test_make_tts(monkeypatch):
    from palantiri.voice import endpoint as E

    for env in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.delenv(env, raising=False)
    E.clear_cache()
    assert await T.make_tts("off") is None
    assert isinstance(await T.make_tts("fake"), T.FakeTTS)
    assert await T.make_tts("auto", config()) is None             # no key: the app speaks with the system voice
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    tts = await T.make_tts("openai", config())
    assert isinstance(tts, T.OpenAITTS) and tts.available() and tts.model == "gpt-4o-mini-tts"
    assert tts.base_url == "https://api.openai.com/v1"
    with pytest.raises(ValueError):
        await T.make_tts("kokoro")


async def test_openai_tts_streams_pcm():
    import httpx

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers.get("authorization"), json.loads(request.content)))
        return httpx.Response(200, content=b"\x05\x00" * 3000)

    tts = T.OpenAITTS({"authorization": "Bearer sk-x"}, transport=httpx.MockTransport(handler))
    out = [pcm async for pcm in tts.stream("Hello there. How are you?", "cedar", 1.25)]
    assert b"".join(out) == b"\x05\x00" * 3000
    path, auth, body = seen[0]
    assert path == "/v1/audio/speech" and auth == "Bearer sk-x"
    assert body["model"] == "gpt-4o-mini-tts" and body["voice"] == "cedar" and body["response_format"] == "pcm"
    assert body["input"] == "Hello there. How are you?" and body["speed"] == 1.25
    assert "Palantiri" in body["instructions"]

    def refuse(request):
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    bad = T.OpenAITTS({"api-key": "k"}, base_url="https://r.openai.azure.com/openai/v1", model="my-tts",
                      vendor="azure", transport=httpx.MockTransport(refuse))
    with pytest.raises(T.TTSError, match="401"):
        [p async for p in bad.stream("Hi.")]


async def test_speaker_keeps_chunks_whole_across_network_pieces():
    class Pieces:
        async def stream(self, text, voice, speed):
            for n in (1000, 4000, 3000):          # 8000 bytes in odd network pieces
                yield b"\x01\x00" * (n // 2)

    o = Out()
    sp = T.Speaker(Pieces(), o.emit, o.voice.append)
    sp.say("Hi.")
    await sp.wait()
    assert [len(c) for c in o.voice] == [4800, 4800]       # 4800 + 3200 padded at the very end only
    assert o.voice[1].endswith(b"\x00" * 1600) and o.voice[1][:3200] == b"\x01\x00" * 1600


def test_noise_transcripts():
    assert is_noise("") and is_noise("you") and is_noise(" Thank you for watching! ") and is_noise("[BLANK_AUDIO]")
    assert not is_noise("open notes") and not is_noise("hello who are you")


def test_spoken_summary():
    assert _spoken_summary("opened Notes") == "opened Notes"
    assert _spoken_summary("done") == _spoken_summary("") == "Done."
    assert _spoken_summary("verified complete by step_done (p=0.97) without another planner turn") == "Done."
    assert _spoken_summary("answered") == ""


def test_voice_hint_text():
    h = P.voice_hint()
    assert "say" in h and "1-2 sentences" in h and "no markdown" in h and "Palantiri" in h


# --------------------------------------------------------------------------- the speaker


class Out:
    def __init__(self):
        self.events, self.voice, self.lines = [], [], []

    def emit(self, t, d):
        self.events.append((t, d))

    def types(self):
        return [t for t, _ in self.events]


async def test_speaker_speaks_lines_in_order():
    o = Out()
    sp = T.Speaker(T.FakeTTS(b"\x02\x00" * 3000), o.emit, o.voice.append, voice="coral", speed=1.5,
                   on_line=lambda a, i: o.lines.append((a, i)))
    id1 = sp.say("First. Second.")
    id2 = sp.say("**Third**")
    assert sp.say("  ") is None
    await sp.wait()
    assert o.types() == ["voice.started", "voice.finished", "voice.started", "voice.finished"]
    assert o.events[0][1] == {"id": id1, "text": "First. Second."}
    assert o.events[2][1] == {"id": id2, "text": "Third"}
    assert all(d.get("interrupted") is False for t, d in o.events if t == "voice.finished")
    assert len(o.voice) == 5 and all(len(c) == T.CHUNK_BYTES for c in o.voice)   # 12000 B -> 3, 6000 B -> 2
    assert sp.tts.spoken[0] == ("First.", "coral", 1.5)
    assert o.lines == [(True, False), (False, False), (True, False), (False, False)]
    assert sp.speaking        # the client is still playing what was sent
    assert sp.cancel() is True and not sp.speaking


async def test_speaker_cancel_interrupts_and_drops_queue():
    o = Out()
    sp = T.Speaker(T.FakeTTS(delay=0.05), o.emit, o.voice.append)
    sp.say("One. Two. Three.")
    sp.say("Never said.")
    await asyncio.sleep(0.07)
    assert sp.cancel() is True
    await asyncio.sleep(0.05)
    assert o.types() == ["voice.started", "voice.finished"]
    assert o.events[1][1]["interrupted"] is True
    assert sp.cancel() is False


async def test_speaker_engine_error_is_reported_once():
    class Broken:
        async def stream(self, text, voice, speed):
            raise RuntimeError("no metal")
            yield b""

    o = Out()
    sp = T.Speaker(Broken(), o.emit, o.voice.append)
    sp.say("Hello.")
    sp.say("Again.")
    await sp.wait()
    assert o.types() == ["voice.started", "error", "voice.finished"]
    assert o.events[1][1]["code"] == "voice_out"


# --------------------------------------------------------------------------- over the wire


def create(**kw) -> str:
    data = {"mode": "dry-run", "modes": ["dry-run", "action", "background", "guide"], "client": "test/1",
            "displays": [{"id": 1, "width_pt": 320, "height_pt": 200, "scale": 1, "origin": [0, 0]}],
            "capabilities": ["live", "voice.out"]}
    data.update(kw)
    return json.dumps({"type": "session.create", "data": data})


def ev(type_, **data) -> str:
    return json.dumps({"type": type_, "data": data})


def frame_packet(seq: int) -> bytes:
    return wire.pack_media(wire.KIND_FRAME, 1.0, seq, jpeg(320, 200, (40, 80, 160)))


class Client:
    """A fake Palantiri.app that also collects binary kind-3 speech."""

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
        raise AssertionError(f"timed out; got {[e['type'] for e in self.events]}")

    async def utter(self, pcm: bytes, seq0: int = 1) -> int:
        """Stream mic audio in 100 ms packets the way Live mode does."""
        seq = seq0
        for i in range(0, len(pcm), CHUNK):
            await self.ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, seq, pcm[i:i + CHUNK]))
            seq += 1
        return seq


@pytest.fixture
async def server():
    made = {}

    def factory(turns=None, tts=None, **cfg):
        made["turns"] = turns or []
        made["tts"] = tts
        made["cfg"] = config(provider="test:x", decider="local", **cfg)

    async def start():
        models, sessions = [], []

        def session_factory(send, cfg, owner):
            def model_factory(spec):
                m = ScriptedModel(list(made["turns"]))
                models.append(m)
                return m

            tts = made["tts"]
            s = Session(send, made["cfg"], owner=owner, model_factory=model_factory,
                        tts_factory=(lambda spec: tts) if tts is not None else (lambda spec: None))
            sessions.append(s)
            return s

        hub = Hub(made["cfg"], owner=Owner(None), session_factory=session_factory)
        srv = hub.serve("127.0.0.1", 0)
        s = await srv.__aenter__()
        port = list(s.sockets)[0].getsockname()[1]
        made["stop"] = srv
        return f"ws://127.0.0.1:{port}", models, sessions

    factory.start = start
    yield factory
    if "stop" in made:
        await made["stop"].__aexit__(None, None, None)


async def test_created_reports_voice_out(server):
    server(tts=T.FakeTTS())
    url, _, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(speak=True, voice="cedar"))
        c = Client(ws)
        created = (await c.wait_for(lambda e: e["type"] == "session.created"))["data"]
        assert created["voice_out"] is True and created["speak"] is True and created["voice"] == "cedar"
        assert [v["id"] for v in created["voices"]] == [v for v, _ in T.VOICES]
        c.task.cancel()


async def test_created_without_engine_and_bad_voice(server):
    server(tts=T.FakeTTS(ok=False))
    url, _, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(speak=True, voice="nope"))
        c = Client(ws)
        created = (await c.wait_for(lambda e: e["type"] == "session.created"))["data"]
        assert created["voice_out"] is False and "voices" not in created
        c.task.cancel()
    server(tts=T.FakeTTS())
    url, _, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(voice="nope", speed=9))   # bad voice -> default, speed clamped
        c = Client(ws)
        created = (await c.wait_for(lambda e: e["type"] == "session.created"))["data"]
        assert created["voice"] == "marin" and created["speak"] is False
        c.task.cancel()


async def test_say_lines_are_spoken(server):
    server(['say "Hi there. I am Palantiri."\n'], tts=T.FakeTTS(b"\x03\x00" * 6000))
    url, models, sessions = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(speak=True))
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="hello who are you"))
        fin = await c.wait_for(lambda e: e["type"] == "voice.finished")
        started = c.of("voice.started")[0]
        assert started["text"] == "Hi there. I am Palantiri." and fin["data"] == {"id": started["id"],
                                                                                   "interrupted": False}
        assert c.of("say")[0]["text"] == "Hi there. I am Palantiri."
        assert len(c.voice) == 5 and all(m.kind == wire.KIND_VOICE and len(m.payload) == 4800 for m in c.voice)
        assert [m.seq for m in c.voice] == list(range(1, 6))
        assert not c.of("live.transcript")       # not in Live mode
        ctx = models[0].calls[0][0][1].content
        assert "Voice: the user is talking to you by voice" in ctx
        c.task.cancel()


async def test_silent_by_default_and_voice_set(server):
    server(['say "one"\n'], tts=T.FakeTTS())     # every task's model replies the same
    url, models, sessions = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="first"))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] != "active")
        await c.wait_for(lambda e: e["type"] == "computer.label.updated" and e["data"]["label"] == "Listening"
                         and c.events.index(e) > 2)
        assert c.of("say") and not c.of("voice.started") and not c.voice
        assert "Voice:" not in models[0].calls[0][0][1].content
        await ws.send(ev("voice.set", speak=True, voice="ash", speed=1.5))
        await ws.send(ev("input.text.append", text="second"))
        await c.wait_for(lambda e: e["type"] == "voice.finished")
        assert sessions[0].speaker.tts.spoken[-1] == ("one", "ash", 1.5)
        for bad in ({"voice": "xx_nobody"}, {"speak": "yes"}, {"speed": True}, {"speed": "fast"}):
            await ws.send(ev("voice.set", **bad))
        await c.wait_for(lambda e: len([x for x in c.of("error") if x["code"] == "bad_event"]) == 4)
        c.task.cancel()


async def test_voice_stop_and_full_stop_interrupt(server):
    server(['say "One. Two. Three. Four."\n', 'say "Five. Six. Seven."\n'], tts=T.FakeTTS(delay=0.1))
    url, _, sessions = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(speak=True))
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="count"))
        await c.wait_for(lambda e: e["type"] == "voice.started")
        await ws.send(ev("voice.stop"))
        fin = await c.wait_for(lambda e: e["type"] == "voice.finished")
        assert fin["data"]["interrupted"] is True
        await c.wait_for(lambda e: e["type"] == "computer.label.updated" and e["data"]["label"] == "Listening")
        await ws.send(ev("input.text.append", text="count again"))
        await c.wait_for(lambda e: len(c.of("voice.started")) == 2)
        await ws.send(ev("computer.input.nack", scope="escape", cmd_ids=[], released=[]))   # Esc twice
        await c.wait_for(lambda e: len(c.of("voice.finished")) == 2)
        assert c.of("voice.finished")[1]["interrupted"] is True
        c.task.cancel()


async def test_voice_task_speaks_done_summary(server):
    server(['done "opened Notes"\n'], tts=T.FakeTTS(), stt="fake:write a short greeting please")
    url, _, sessions = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(speak=True))
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 1, tone(1.0)))
        await ws.send(ev("input.audio.end"))
        await c.wait_for(lambda e: e["type"] == "voice.finished")
        assert c.of("voice.started")[0]["text"] == "opened Notes"
        assert not c.of("say")
        c.task.cancel()


async def test_typed_task_does_not_speak_summary(server):
    server(['done "opened Notes"\n'], tts=T.FakeTTS())
    url, _, _ = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create(speak=True))
        c = Client(ws)
        await ws.send(frame_packet(1))
        await ws.send(ev("input.text.append", text="open notes"))
        await c.wait_for(lambda e: e["type"] == "task.updated" and e["data"]["state"] == "done")
        await asyncio.sleep(0.05)
        assert not c.of("voice.started")
        c.task.cancel()


async def test_push_to_talk_without_a_key_says_so(server, monkeypatch):
    from palantiri.voice import endpoint as E

    for env in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.delenv(env, raising=False)
    E.clear_cache()
    server(tts=T.FakeTTS())
    url, _, sessions = await server.start()
    async with connect(url + wire.PATH) as ws:
        await ws.send(create())
        c = Client(ws)
        await c.wait_for(lambda e: e["type"] == "session.created")
        sessions[0].stt_factory = None           # the real `auto` speech to text
        await ws.send(wire.pack_media(wire.KIND_AUDIO, 1.0, 1, tone(1.0)))
        await ws.send(ev("input.audio.end"))
        err = await c.wait_for(lambda e: e["type"] == "error" and e["data"]["code"] == "audio")
        assert err["data"]["message"] == ("No key for OpenAI speech to text. Add it in Settings › Models. "
                                          "You can still type.")
        c.task.cancel()


def test_wire_lists_new_events():
    assert {"voice.set", "voice.stop", "live.start", "live.stop"} <= wire.CLIENT_EVENTS
    assert {"voice.started", "voice.finished", "live.state", "live.transcript", "live.activity"} <= wire.BRAIN_EVENTS
