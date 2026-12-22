import numpy as np

from palantiri import sounds
from palantiri.sounds import SoundDetector

R = 24000
rng = np.random.default_rng(1)


def silence(s):
    return rng.normal(0, 60, int(R * s))


def snap(amp=14000):
    n = int(R * 0.03)
    x = np.diff(np.concatenate([[0], rng.normal(0, 1, n)]))
    return amp * 0.5 * x * np.exp(-np.arange(n) / (R * 0.006))


def clap(amp=14000):
    n = int(R * 0.05)
    x = np.convolve(rng.normal(0, 1, n), np.ones(4) / 4, "same")
    return amp * x * np.exp(-np.arange(n) / (R * 0.010))


def speech(s=1.2):
    t = np.arange(int(R * s)) / R
    return 6000 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t)) + rng.normal(0, 300, t.size)


def heard(parts):
    d, out = SoundDetector(), []
    sig = np.concatenate(parts).clip(-32767, 32767).astype("<i2").tobytes()
    for i in range(0, len(sig), 2400):
        p = d.feed(sig[i:i + 2400])
        if p:
            out.append((p.kind, p.count))
    return out


def test_hears_snaps_and_claps_but_not_speech_or_noise():
    gap = lambda: silence(0.35)  # noqa: E731
    assert heard([silence(.5), snap(), gap(), snap(), gap(), snap(), silence(1.5)]) == [("snap", 3)]
    assert heard([silence(.5), clap(), gap(), clap(), silence(1.5)]) == [("clap", 2)]
    assert heard([silence(.5), snap(3000), gap(), snap(3000), silence(1.5)]) == [("snap", 2)]   # quiet ones too
    assert heard([silence(.5), speech(), silence(1.5)]) == []
    assert heard([silence(.5), snap(), silence(1.5)]) == []                                      # one is an accident
    assert heard([rng.normal(0, 400, R * 3)]) == []
    assert heard([silence(.5), snap(), silence(1.2), snap(), silence(1.5)]) == []                # too far apart


def test_shortcuts_are_saved_replaced_and_removed():
    assert sounds.add("snap", 3, "open YouTube")["count"] == 3
    assert sounds.add("snaps", 3, "open Spotify")["action"] == "open Spotify"     # same pattern: replaced
    sounds.add("clap", 2, "pause the video")
    assert [(r["sound"], r["count"], r["action"]) for r in sounds.shortcuts()] == [
        ("snap", 3, "open Spotify"), ("clap", 2, "pause the video")]
    assert isinstance(sounds.add("snap", 1, "x"), str) and isinstance(sounds.add("whistle", 3, "x"), str)
    assert sounds.find("snap", 3)["action"] == "open Spotify"
    assert sounds.find("snap", 2)["action"] == "pause the video"                 # heard as snaps: same count wins
    assert sounds.remove("clap", 2) and sounds.find("clap", 2) is None


async def test_live_does_the_shortcut_when_it_hears_it():
    from palantiri.live import agent as A

    notes = []

    class B:
        max_fps, speak, coordinate_space = 1.0, False, "pixels"

        async def send_note(self, text, respond=True):
            notes.append(text)

        async def update_instructions(self, text):
            pass

    class S:
        displays, mode, voice_until = {}, "action", 0.0

        def emit(self, *_):
            pass

    ag = A.LiveAgent(S(), B())
    assert (await ag.tool_sound_shortcut(sound="snap", count=3, action="open YouTube"))["ok"]
    assert "3 snaps: open YouTube" in ag.instructions()
    await ag._on_sound("snap", 3)
    assert notes and "open YouTube" in notes[0] and "Do it now" in notes[0]
    await ag._on_sound("clap", 5)                                   # no shortcut: nothing happens
    assert len(notes) == 1


def test_typing_is_never_a_snap():
    # Key clicks: short bright ticks at an uneven pace.
    gaps = [0.18, 0.42, 0.21]
    parts = [silence(.5)]
    for g in gaps:
        parts += [snap(9000), silence(g)]
    parts += [snap(9000), silence(1.5)]
    assert heard(parts) == []                                  # the beat is uneven: not snaps


def test_a_keypress_cancels_the_sounds_around_it():
    d = SoundDetector()
    gap = silence(0.35)
    sig = np.concatenate([silence(.5), snap(), gap, snap(), gap, snap(), silence(1.5)])
    pcm = sig.clip(-32767, 32767).astype("<i2").tobytes()
    out, typed = [], False
    for i in range(0, len(pcm), 2400):
        if not typed and d.t > 1.3:                            # the app reports a keypress mid-pattern
            d.typing()
            typed = True
        p = d.feed(pcm[i:i + 2400])
        if p:
            out.append(p)
    assert out == []


async def test_the_app_reports_typing_to_live():
    from palantiri.server.session import Session

    class Agent:
        def __init__(self):
            self.sounds = SoundDetector()

    s = Session.__new__(Session)
    s.live_agent = Agent()
    await s._on_typing({})
    assert s.live_agent.sounds.quiet_until > 0
