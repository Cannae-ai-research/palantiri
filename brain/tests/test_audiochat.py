import asyncio
import base64
import json

import httpx
import numpy as np

from palantiri.live.audiochat import AudioChatLive, is_realtime, supports_audio
from palantiri.live.realtime import Tool


def speech(seconds=0.8, rate=24000):
    t = np.arange(int(rate * seconds)) / rate
    return (8000 * np.sin(2 * np.pi * 220 * t)).astype("<i2").tobytes()


def quiet(seconds, rate=24000):
    return b"\x00\x00" * int(rate * seconds)


async def test_audio_support_is_checked_once_and_remembered():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body["model"])
        if body["model"] == "gpt-6.3-astra":
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})
        return httpx.Response(400, json={"error": {"message": "This model does not support audio input."}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        assert await supports_audio(c, "https://x/openai/v1", {}, "gpt-6.3-astra") is True
        assert await supports_audio(c, "https://x/openai/v1", {}, "kimi-k3") is False
        assert await supports_audio(c, "https://x/openai/v1", {}, "gpt-6.3-astra") is True     # remembered
    assert calls == ["gpt-6.3-astra", "kimi-k3", "kimi-k3"]          # kimi: chat, then the Responses API
    assert is_realtime("gpt-realtime-2.1") and not is_realtime("gpt-6.3-astra")


async def test_a_spoken_turn_hears_sees_acts_and_answers():
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        sent.append(body)
        if len(sent) == 1:                       # first: the model acts
            return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "act",
                                                               "arguments": json.dumps({"lines": ['open "https://youtube.com"']})}}]}}]})
        audio = base64.b64encode(b"\x01\x00" * 2400).decode()
        return httpx.Response(200, json={"choices": [{"message": {
            "content": None, "audio": {"id": "a1", "data": audio, "transcript": "YouTube is open."}}}]})

    live = AudioChatLive("gpt-6.3-astra", base_url="https://x/openai/v1", headers={"api-key": "k"},
                         vendor="azure", transport=httpx.MockTransport(handler))
    await live.connect("You are Palantiri.", [Tool("act", "Act.", {"type": "object", "properties": {}})])
    await live.send_image(b"\xff\xd8jpeg", "[Palantiri] Screen now (320x200 pixels).")
    for chunk in (quiet(0.3), speech(0.8), quiet(1.0)):
        for i in range(0, len(chunk), 4800):
            await live.send_audio(chunk[i:i + 4800])

    seen = []
    async def read():
        async for ev in live.events():
            seen.append(ev)
            if ev.kind == "tool_call":
                await live.send_tool_result(ev.call_id, {"ok": True})
            if ev.kind == "response_done":
                return
    await asyncio.wait_for(read(), 5)
    kinds = [e.kind for e in seen]
    assert kinds[:2] == ["user_speech", "user_speech"]                       # heard on this Mac
    assert "tool_call" in kinds and kinds[-1] == "response_done"
    assert next(e for e in seen if e.kind == "agent_text").text == "YouTube is open."
    assert next(e for e in seen if e.kind == "agent_audio").audio == b"\x01\x00" * 2400
    first = sent[0]
    user = [m for m in first["messages"] if m["role"] == "user"]
    assert user[0]["content"][0]["type"] == "input_audio"                    # the voice itself goes in
    assert user[-1]["content"][1]["type"] == "image_url"                     # with the newest screen
    assert first["modalities"] == ["text", "audio"]
    assert sent[1]["messages"][-2]["role"] == "tool"                         # the act result went back
    await live.close()


def test_live_named_models_are_realtime():
    assert is_realtime("gpt-live-1.2") and is_realtime("gemini-4-live") and is_realtime("my-realtime")
    assert not is_realtime("deliverable-model") and not is_realtime("gpt-6.3-astra")


async def test_newer_models_hear_audio_through_the_responses_api():
    from palantiri.live.audiochat import audio_api

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/chat/completions"):
            return httpx.Response(400, json={"error": {"message": "Content blocks are expected to be text or image_url"}})
        body = json.loads(req.content)
        if body["model"] == "astra-on":
            return httpx.Response(200, json={"id": "r1", "output": []})
        return httpx.Response(400, json={"error": {"code": "audio_input_unavailable"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        assert await supports_audio(c, "https://x/v1", {}, "astra-on") is True
        assert audio_api("https://x/v1", "astra-on") == "responses"
        assert await supports_audio(c, "https://x/v1", {}, "astra-off") is False      # rechecked tomorrow


async def test_a_turn_through_the_responses_api():
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        sent.append(body)
        if len(sent) == 1:
            return httpx.Response(200, json={"id": "r1", "output": [
                {"type": "function_call", "call_id": "c1", "name": "act", "arguments": '{"lines": ["press k"]}'}]})
        return httpx.Response(200, json={"id": "r2", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "Paused the video."}]}]})

    live = AudioChatLive("astra", base_url="https://x/v1", headers={}, transport=httpx.MockTransport(handler),
                         api="responses", speak=False)
    await live.connect("You are Palantiri.", [Tool("act", "Act.", {"type": "object", "properties": {}})])
    await live.send_note("pause the video", respond=True)
    seen = []
    async def read():
        async for ev in live.events():
            seen.append(ev)
            if ev.kind == "tool_call":
                await live.send_tool_result(ev.call_id, {"ok": True})
            if ev.kind == "response_done":
                return
    await asyncio.wait_for(read(), 5)
    assert next(e for e in seen if e.kind == "tool_call").name == "act"
    assert next(e for e in seen if e.kind == "agent_text").text == "Paused the video."
    assert sent[1]["previous_response_id"] == "r1"
    assert sent[1]["input"][0] == {"type": "function_call_output", "call_id": "c1", "output": '{"ok": true}'}
    await live.close()


async def test_a_text_model_runs_live_on_written_down_words():
    from palantiri.voice.stt import FakeSTT

    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "Opening YouTube."}}]})

    live = AudioChatLive("Kimi-K3.1-Pro", base_url="https://x/openai/v1", headers={"api-key": "k"}, vendor="azure",
                         transport=httpx.MockTransport(handler), transcriber=FakeSTT("open youtube"), speak=True)
    assert live.name == "azure-chat:Kimi-K3.1-Pro"
    await live.connect("You are Palantiri.", [])
    for chunk in (quiet(0.3), speech(0.8), quiet(1.0)):
        for i in range(0, len(chunk), 4800):
            await live.send_audio(chunk[i:i + 4800])
    seen = []
    async def read():
        async for ev in live.events():
            seen.append(ev)
            if ev.kind == "response_done":
                return
    await asyncio.wait_for(read(), 5)
    heard = next(e for e in seen if e.kind == "user_text")
    assert heard.text == "open youtube" and heard.final                       # shown as the user's words
    user = [m for m in sent[0]["messages"] if m["role"] == "user"][0]
    assert user["content"] == [{"type": "text", "text": "open youtube"}]       # the model gets text, not audio
    assert next(e for e in seen if e.kind == "agent_text").text == "Opening YouTube."
    assert not [e for e in seen if e.kind == "agent_audio"]                    # no voice: written in the bar
    await live.close()


def test_whisper_small_is_the_transcriber_when_available(monkeypatch, tmp_path):
    from palantiri.voice import endpoint as E
    from palantiri.voice.stt import WhisperSmallSTT

    import palantiri.voice.stt as stt_mod
    d = tmp_path / "whisper-small"
    d.mkdir()
    monkeypatch.setenv("PALANTIRI_WHISPER_MODEL", str(d))
    monkeypatch.setenv("HOME", str(tmp_path))                          # not this Mac's own download
    assert not WhisperSmallSTT.available()                              # not downloaded: never used
    assert stt_mod.whisper_folder() == ""
    (d / "weights.npz").write_bytes(b"x"); (d / "config.json").write_text("{}")
    assert stt_mod.whisper_folder() == str(d)
    assert WhisperSmallSTT().model == str(d)                            # the downloaded copy
    monkeypatch.setattr(WhisperSmallSTT, "available", staticmethod(lambda: True))
    ep = E.Endpoint("azure", "https://x/openai/v1", "Kimi", {"api-key": "k"})
    stt = asyncio.run(E.live_transcriber(ep))
    assert isinstance(stt, WhisperSmallSTT) and stt.local
    audio = WhisperSmallSTT._to16k(b"\x00\x10" * 24000, 24000)
    assert audio.dtype.name == "float32" and abs(audio.size - 16000) <= 1   # 1 s at 24 kHz -> 16 kHz


async def test_a_model_that_needs_the_responses_api_is_switched_over():
    paths = []

    def handler(req: httpx.Request) -> httpx.Response:
        paths.append(req.url.path)
        if req.url.path.endswith("/chat/completions"):
            return httpx.Response(400, json={"error": {"message": (
                "Function tools with reasoning_effort are not supported for gpt-6.3-astra in /v1/chat/completions. "
                "To use function tools, use /v1/responses or set reasoning_effort to 'none'.")}})
        return httpx.Response(200, json={"id": "r1", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "Hi!"}]}]})

    live = AudioChatLive("gpt-6.3-astra", base_url="https://x/v1", headers={}, transport=httpx.MockTransport(handler))
    await live.connect("You are Palantiri.", [])
    await live.send_note("hello", respond=True)
    seen = []
    async def read():
        async for ev in live.events():
            seen.append(ev)
            if ev.kind == "response_done":
                return
    await asyncio.wait_for(read(), 5)
    assert next(e for e in seen if e.kind == "agent_text").text == "Hi!"
    assert live.api == "responses" and paths[-1].endswith("/responses")       # and it stays there
    await live.close()
