import asyncio
import math
import struct
import wave

import httpx
import pytest

from palantiri.voice import stt as S
from palantiri.voice.audio import heard_speech, level_db, read_wav, resample, write_wav
from palantiri.voice.transcript import clean, is_stop, language_name, normalize_language
from palantiri.voice.vad import EarlyTranscriber, EnergyVAD


def pcm(samples) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


def tone(seconds: float, rate: int = 16000, amp: int = 8000, freq: float = 220.0) -> bytes:
    n = int(seconds * rate)
    return pcm([int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)])


def silence(seconds: float, rate: int = 16000) -> bytes:
    return b"\x00\x00" * int(seconds * rate)


def at_level(db: float, seconds: float, rate: int) -> bytes:
    amp = int(32768 * 10 ** (db / 20) * math.sqrt(2))
    return tone(seconds, rate, amp, 300)


# --------------------------------------------------------------------------- audio


def test_levels():
    assert level_db(b"") == -120.0
    assert level_db(b"\x00\x00" * 10) == -120.0
    assert abs(level_db(pcm([0x2000] * 100)) - (-12.04)) < 0.1
    assert abs(level_db(tone(0.1, amp=8000)) - (-15.2)) < 0.3


VEC = [-32768, -4, -1, 32767, 3, 4, -9, -32768, 32767, 8, 5, -2]


@pytest.mark.parametrize("src,dst,expect", [
    (48000, 16000, [-32768, 32767, -9, 8]),
    (48000, 24000, [-32768, -1, 3, -9, 32767, 5]),
    (24000, 16000, [-32768, -2, 32767, 3, -9, 0, 8, 1]),
])
def test_resample_vectors(src, dst, expect):
    for n in range(len(VEC) + 1):
        out = resample(pcm(VEC[:n]), src, dst)
        k = n * dst // src
        assert list(struct.unpack(f"<{len(out) // 2}h", out)) == expect[:k]


def test_resample_errors_and_upsample():
    with pytest.raises(ValueError):
        resample(b"abc", 24000, 16000)
    with pytest.raises(ValueError):
        resample(b"abc", 48000, 16000)
    out = resample(silence(0.2), 16000, 24000)
    assert abs(len(out) // 2 - 4800) <= 2


def test_wav_roundtrip_and_stereo(tmp_path):
    p = tmp_path / "a.wav"
    write_wav(str(p), pcm([1, 2, 3]), 16000)
    assert read_wav(str(p)) == (pcm([1, 2, 3]), 16000)
    with pytest.raises(ValueError):
        write_wav(str(p), b"abc", 16000)
    assert read_wav(str(p))[0] == pcm([1, 2, 3])   # untouched by the failed write
    s = tmp_path / "s.wav"
    with wave.open(str(s), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(pcm([100, 300, 200, 400]))
    assert read_wav(str(s)) == (pcm([200, 300]), 8000)


def test_heard_speech():
    assert not heard_speech(silence(1), 16000)
    assert heard_speech(silence(0.5) + tone(0.05), 16000)


# --------------------------------------------------------------------------- VAD


def kinds(events):
    return [(e.kind, round(e.t, 4)) for e in events if e.kind != "speech"]


def test_vad_small_rate_vector():
    v = EnergyVAD(rate=1000, start_ms=20)
    chunk = pcm([0x2000] * 10)
    assert v.feed(chunk) == []
    assert v.feed(b"") == []
    ev = v.feed(chunk)
    assert [(e.kind, e.t) for e in ev] == [("start", 0.02)]
    assert v.feed(b"") == []
    end = v.flush()
    assert end[0].kind == "end" and end[0].pcm == chunk * 2


def test_vad_44100_boundaries():
    v = EnergyVAD(rate=44100)
    assert v.feed(pcm([0x2000] * 3968)) == []
    assert [e.kind for e in v.feed(pcm([0x2000]))] == ["start"]
    assert [e.kind for e in v.feed(silence(22049 / 44100, 44100))] == ["speech"]
    ev = v.feed(b"\x00\x00")
    assert [e.kind for e in ev] == ["speech", "end"] and abs(ev[1].t - 0.59) < 1e-3


def test_vad_22050_chunks():
    rate = 22050
    v = EnergyVAD(rate=rate)
    events = []
    for _ in range(4):
        events += v.feed(pcm([0x2000] * 661), emit_speech=False)
    for _ in range(17):
        events += v.feed(b"\x00\x00" * 661, emit_speech=False)
    assert [(e.kind, e.t) for e in events] == [("start", 4 * 661 / rate), ("end", 21 * 661 / rate)]


def test_vad_tone_one_utterance():
    v = EnergyVAD()
    audio = silence(0.5) + tone(1.0) + silence(1.0)
    step = 480 * 2
    events = []
    for i in range(0, len(audio), step):
        events += v.feed(audio[i:i + step], emit_speech=False)
    ks = [e.kind for e in events]
    assert ks == ["start", "end"]
    assert 0.9 <= len(events[1].pcm) / 2 / 16000 <= 2.0


def test_vad_end_time_40ms_chunks():
    v = EnergyVAD()
    audio = silence(0.3) + tone(1.0) + silence(1.5)
    step = 640 * 2
    ends = []
    for i in range(0, len(audio), step):
        ends += [e for e in v.feed(audio[i:i + step], emit_speech=False) if e.kind == "end"]
    assert len(ends) == 1 and 1.78 <= ends[0].t <= 1.86


def test_vad_noise_escape():
    import random

    rnd = random.Random(1)
    rate = 16000

    def fan(seconds):
        out, prev = [], 0.0
        for _ in range(int(seconds * rate)):
            prev = 0.95 * prev + 0.05 * rnd.gauss(0, 2600)
            out.append(int(max(-32768, min(32767, prev * 1.25))))
        return pcm(out)

    f = fan(4.0)
    assert -40 < level_db(f) < -30
    audio = silence(0.3) + tone(1.0) + f
    step = 480 * 2

    def run(a, **kw):
        v = EnergyVAD(**kw)
        evs = []
        for i in range(0, len(a), step):
            evs += [e for e in v.feed(a[i:i + step], emit_speech=False)]
        return evs

    evs = run(audio)
    assert [e.kind for e in evs] == ["start", "end"]
    assert 2.0 <= evs[1].t <= 2.2
    assert [e.kind for e in run(audio, noise_escape_ms=0)] == ["start"]


# --------------------------------------------------------------------------- transcript


def test_clean():
    assert clean("[BLANK_AUDIO]") == ""
    assert clean("(coughing) *laughs* ♪ ♪") == ""
    assert clean("  open   [noise] safari ") == "open safari"


@pytest.mark.parametrize("text,stop", [
    ("Stop!", True), ("please stop", True), ("Hey Palantiri, cancel please", True), ("stop, stop", True),
    ("Arrête ça.", True), ("stop the timer", False), ("please", False), ("[BLANK_AUDIO] stop", True),
    ("стоп", True), ("停止", True), ("stop stop stop", True), ("", False),
])
def test_stop_words(text, stop):
    assert is_stop(text) is stop


def test_languages():
    assert normalize_language("pt_BR") == "pt"
    assert normalize_language("ES") == "es"
    assert normalize_language("auto") == ""
    with pytest.raises(ValueError):
        normalize_language("english!")
    assert language_name("fr") == "French" and language_name("xx") == "xx"


# --------------------------------------------------------------------------- STT


def test_early_enabled():
    assert not S.early_enabled("openai:gpt-4o-mini-transcribe", "auto")
    assert S.early_enabled("whisper-local", "auto")
    assert S.early_enabled("openai:x", "on")
    assert not S.early_enabled("whisper-local", "off")
    with pytest.raises(ValueError):
        S.early_enabled("x", "sometimes")


def test_local_url_rules():
    assert S.check_local_url("http://127.0.0.1:8178/v1/") == "http://127.0.0.1:8178/v1"
    assert S.check_local_url("http://[::1]:8178/v1")
    for bad in ("http://localhost:8178/v1", "http://10.0.0.2/v1", "ftp://127.0.0.1/", "http://u:p@127.0.0.1/"):
        with pytest.raises(S.LocalURLError):
            S.check_local_url(bad)


async def test_fake_stt_words():
    f = S.make_stt("fake:one two three four five")
    assert await f.transcribe(silence(1.0), 16000) == "one two three"
    assert await f.transcribe(b"", 16000) == "one"
    assert f.calls == 2


async def test_openai_stt_request(monkeypatch):
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = request.content
        return httpx.Response(200, json={"text": " test transcript "})

    real = httpx.AsyncClient

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    s = S.OpenAICompatibleSTT("openai", "gpt-4o-mini-transcribe", key="sk-test", language="es")
    assert await s.transcribe(silence(0.1), 24000) == "test transcript"
    assert seen["url"].endswith("/audio/transcriptions") and seen["auth"] == "Bearer sk-test"
    assert b'name="language"' in seen["body"] and b"audio.wav" in seen["body"]
    s2 = S.OpenAICompatibleSTT("openai-compatible", "m", key="")
    seen.clear()
    await s2.transcribe(silence(0.1), 24000)
    assert seen["auth"] is None


async def test_stt_errors(monkeypatch):
    real = httpx.AsyncClient

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(lambda r: httpx.Response(429, json={"error": {"message": "slow down"}}))
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    s = S.OpenAICompatibleSTT("openai", "m", key="k" * 20)
    with pytest.raises(S.STTError) as info:
        await s.transcribe(silence(0.1), 24000)
    assert "STT HTTP 429: slow down (429)" in str(info.value)
    assert S.user_message(info.value) == "Transcription failed (HTTP 429)."
    missing = S.OpenAICompatibleSTT("openai", "m", key="")
    with pytest.raises(S.MissingSTTKey):
        await missing.transcribe(b"", 24000)
    assert S.user_message(httpx.ConnectTimeout("x")) == "Speech service timed out. Try again."
    assert S.user_message(httpx.ConnectError("x")) == "Cannot reach the speech service."


async def test_whisper_local_resamples_to_16k(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "hi"})

    real = httpx.AsyncClient

    def client(*a, **k):
        assert k.get("trust_env") is False and k.get("follow_redirects") is False
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    w = S.WhisperLocalSTT()
    assert await w.transcribe(silence(0.3, 24000), 24000) == "hi"
    assert struct.pack("<I", 16000) in seen["body"]


class SlowSTT:
    def __init__(self):
        self.calls = []

    async def transcribe(self, audio, rate):
        self.calls.append(len(audio))
        await asyncio.sleep(0.01)
        return "early text"


def feed_pieces(et, audio, rate=24000, piece_ms=20):
    step = rate * piece_ms // 1000 * 2
    so_far = bytearray()
    for i in range(0, len(audio), step):
        chunk = audio[i:i + step]
        so_far += chunk
        et.feed(chunk, lambda: bytes(so_far))


async def test_early_transcriber_uses_pause():
    rate = 24000
    stt = SlowSTT()
    et = EarlyTranscriber(stt, rate)
    speech, quiet = tone(0.6, rate), silence(0.4, rate)
    feed_pieces(et, speech + quiet, rate)
    assert et.stats.started == 1
    assert await et.take() == "early text"
    assert len(speech) < stt.calls[0] < len(speech) + len(quiet)


async def test_early_transcriber_discards_when_speech_resumes():
    rate = 24000
    et = EarlyTranscriber(SlowSTT(), rate)
    feed_pieces(et, tone(0.6, rate) + silence(0.3, rate) + tone(0.4, rate), rate)
    assert et.stats.started == 1 and et.stats.discarded == 1
    assert await et.take() is None


async def test_early_transcriber_silence_and_soft_ending():
    rate = 24000
    et = EarlyTranscriber(SlowSTT(), rate)
    feed_pieces(et, silence(2.0, rate), rate)
    assert et.stats.started == 0 and await et.take() is None
    et2 = EarlyTranscriber(SlowSTT(), rate)
    audio = (silence(0.3, rate) + at_level(-30, 0.8, rate) + silence(0.4, rate) + at_level(-50, 0.5, rate)
             + silence(0.3, rate))
    feed_pieces(et2, audio, rate)
    assert await et2.take() is None


def test_early_transcriber_without_loop():
    et = EarlyTranscriber(SlowSTT(), 24000)
    feed_pieces(et, tone(0.6, 24000) + silence(0.4, 24000))
    assert et.stats.started == 0
