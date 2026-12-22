import asyncio

import pytest

from brain_helpers import ScriptedModel, config, jpeg, ring_with_frame
from palantiri.command import ALLOW, CONFIRM, DENY, ExecResult, Verdict
from palantiri.decide import FakeDecider, LocalDecider
from palantiri.elements import TableStore
from palantiri.frames import Frame
from palantiri.planner.loop import Brain, BrainEvents, DryRunSink, crop_region, user_message, RunResult
from palantiri.safety.gate import Gate
from palantiri.tasks import TaskStore


class RecordingSink(DryRunSink):
    def __init__(self, errors=None, ring=None, change=False):
        super().__init__()
        self.errors = errors or {}
        self.ring = ring
        self.change = change
        self.seq = 100

    async def execute(self, cmd, *, frame, fast, cmd_id, bypass=False):
        res = await super().execute(cmd, frame=frame, fast=fast, cmd_id=cmd_id, bypass=bypass)
        err = self.errors.get(cmd.raw)
        if err:
            return ExecResult(error=err, posted_t=res.posted_t)
        if self.change and self.ring is not None and cmd.mutating:
            self.seq += 1
            import time

            self.ring.push(Frame(jpeg(320, 200, (self.seq % 255, 10, 10)), 320, 200, time.monotonic(), self.seq))
        return res


class Gatekeeper:
    """A gate double: allow everything except listed raw lines."""

    def __init__(self, deny=(), confirm=(), delay=0.0):
        self.deny, self.confirm, self.delay = set(deny), set(confirm), delay
        self.held: set[str] = set()
        self.assessed: list[str] = []
        self.finalized: list[str] = []

    async def assess(self, cmd, frame=None, context="", targets=(), held=frozenset(), under="", allow_fast=True):
        self.assessed.append(cmd.raw)
        if self.delay:
            await asyncio.sleep(self.delay)
        if cmd.raw in self.deny:
            return Verdict(DENY, "denied by test")
        if cmd.raw in self.confirm:
            return Verdict(CONFIRM, "risky")
        return Verdict(ALLOW, "ok")

    async def finalize(self, cmd, verdict):
        self.finalized.append(cmd.raw)
        return verdict

    def mouse_held(self):
        return "mouse" in self.held


def brain(turns, *, mode="dry-run", gate=None, sink=None, ring=None, decider=None, events=None, **kw):
    ring = ring or ring_with_frame()
    return Brain(ScriptedModel(turns), gate or Gatekeeper(), sink or RecordingSink(ring=ring), ring, TableStore(),
                 TaskStore(), decider, config(), mode=mode, events=events, **kw)


async def test_dry_run_plans_and_finishes():
    b = brain(['say "hi"\nclick 10 20\ntype "hello"\ndone "all set"\nclick 1 1\n'])
    r = await b.run("say hi")
    assert r.status == "done" and r.summary == "all set"
    assert b.sink.lines == ["click 10 20", 'type "hello"']   # nothing after done
    assert r.said == ["hi"]
    assert any(c.startswith("click 10 20 (ok") for c in r.confirmed)


async def test_assessment_starts_before_dispatch_finishes():
    gate = Gatekeeper(delay=0.05)
    b = brain(["click 10 20\nclick 30 40\ndone\n"], gate=gate)
    await b.run("x")
    assert gate.assessed[:2] == ["click 10 20", "click 30 40"]


async def test_rejected_line_gives_feedback_and_next_turn():
    model_turns = ["click 9999 5\n", 'done "ok"\n']
    b = brain(model_turns)
    r = await b.run("x")
    assert r.status == "done"
    second_ctx = b.model.calls[1][0][1].content
    assert "rejected 'click 9999 5'" in second_ctx


async def test_deny_blanket_policy_kills():
    gate = Gatekeeper(deny={"click 10 20"})
    b = brain(["click 10 20\ntype \"x\"\n"], gate=gate)
    r = await b.run("x")
    assert r.status == "stopped"
    assert b.sink.lines == []
    assert any("(denied: denied by test)" in c for c in r.confirmed)


class Ev(BrainEvents):
    def __init__(self):
        self.n = 0
        self.started, self.finished, self.withdrawn, self.says, self.clocks = [], [], [], [], []

    def next_cmd_id(self):
        self.n += 1
        return f"c_{self.n:012d}"

    def on_command_start(self, cmd, cmd_id, target, frame_seq):
        self.started.append((cmd_id, target, frame_seq))

    def on_safety_finished(self, cmd_id, verdict):
        self.finished.append((cmd_id, verdict.action))

    def on_withdrawn(self, cmd_id):
        self.withdrawn.append(cmd_id)

    def on_say(self, text):
        self.says.append(text)

    def on_clock(self, marks):
        self.clocks.append(marks.cmd_id)


async def test_session_policy_recovers_from_client_refusal():
    ring = ring_with_frame()
    sink = RecordingSink(errors={"press cmd+t": "no_target_app: nothing in front"}, ring=ring)
    ev = Ev()
    b = brain(["press cmd+t\ntype \"x\"\n", 'open "Safari"\ndone "ok"\n'], sink=sink, ring=ring, events=ev,
              mode="background")
    r = await b.run("new tab")
    assert r.status == "done", r
    ctx = b.model.calls[1][0][1].content
    assert "did not run (no_target_app)" in ctx
    assert ev.started[0][1] is None or ev.started[0][1]["x"] >= 0
    assert ev.clocks


async def test_session_policy_deny_kills_and_withdraws():
    ev = Ev()
    gate = Gatekeeper(deny={"click 10 20"})
    b = brain(["click 10 20\n"], gate=gate, events=ev, mode="background")
    r = await b.run("x")
    assert r.status == "stopped"
    assert ev.withdrawn == ["c_000000000001"]
    assert ev.started[0][1] == {"x": 10, "y": 20, "display": 0}


async def test_guide_refuses_acting_lines_and_ends():
    ev = Ev()
    b = brain(['click 10 20\nsay "it is there"\npoint 50 60 "here"\n'], mode="guide", events=ev)
    r = await b.run("where is it")
    assert r.status == "done"
    assert b.sink.lines == ["point 50 60 \"here\""]
    assert any("refused: guide mode never acts" in c for c in r.confirmed)
    assert ev.says == ["it is there"]


async def test_asked_status():
    b = brain(['say "which file?"\n'])
    r = await b.run("open it")
    assert r.status == "asked" and r.summary == "which file?"


async def test_background_global_shortcut_skips_rest_of_turn():
    ev = Ev()
    b = brain(["press cmd+space\ntype \"safari\"\n", 'done "x"\n'], mode="background", events=ev)
    r = await b.run("x")
    assert 'type "safari" (skipped: an earlier line was refused)' in r.confirmed
    assert "press cmd+space (refused: background mode)" in r.confirmed


async def test_repeat_guard_ends_stuck():
    ring = ring_with_frame()
    b = brain(["click 10 20\n"] * 5, ring=ring, mode="dry-run")
    b.dry_run = False  # exercise the guard without real input (sink is a recorder)
    r = await b.run("x")
    assert r.status == "stuck"
    assert b.sink.lines.count("click 10 20") == 2


async def test_hold_mouse_needs_a_point_and_let_go_on_end():
    b = brain(["hold mouse\n"])
    r = await b.run("x")
    assert any("hold mouse needs a move or click first" in c for c in r.confirmed)
    b2 = brain(["move 5 5\nhold mouse\nmove 30 30\n", 'done "drawn"\n'])
    r2 = await b2.run("draw")
    assert b2.sink.lines[-2:] == ["move 5 5", "release mouse"]


async def test_stroke_limit():
    lines = "".join(f"drag 1 1 {i + 2} 2\n" for i in range(8)) + "release mouse\n"
    b = brain([lines, 'done "x"\n'])
    await b.run("x")
    assert sum(1 for l in b.sink.lines if l.startswith("drag")) == 6
    assert any("and the rest of that turn were skipped" in f for f in b.model.calls[1][0][1].content.split(" | "))


async def test_stream_guard_divergence_stops_turn():
    from palantiri.planner.guard import Positioned

    chunks = [Positioned("click 10 20\n", 0, 0), Positioned("type \"b\"\n", 0, 1)]
    b = brain([chunks, 'done "x"\n'])
    r = await b.run("x")
    assert b.sink.lines == ["click 10 20"]
    assert "started over with different lines" in b.model.calls[1][0][1].content


async def test_model_error_reports_failed_model():
    from palantiri.models.planner import ProviderError

    b = brain([ProviderError("boom")])
    r = await b.run("x")
    assert r.status == "error" and r.failed_model == "test:scripted"
    assert user_message(r).startswith("Model call failed (test:scripted)")


async def test_unreadable_reply_is_retried_once():
    from palantiri.models.planner import ProviderError

    b = brain([ProviderError("could not parse tool call"), 'done "fine"\n'])
    r = await b.run("x")
    assert r.status == "done"
    assert "could not be read" in b.model.calls[1][0][1].content


async def test_done_verified_by_decider_in_live_modes():
    ring = ring_with_frame()
    sink = RecordingSink(ring=ring, change=True)
    dec = FakeDecider({"step_done": 0.2})
    b = brain(['click 10 20\ndone "clicked"\n', 'done "clicked"\n'], mode="background", ring=ring, sink=sink,
              decider=dec, events=Ev())
    b.max_turns = 2
    r = await b.run("x")
    assert r.status == "unverified"
    assert "Verifier thinks the task is not done yet" in b.model.calls[1][0][1].content


async def test_no_frames_is_an_error():
    from palantiri.frames import FrameRing
    import palantiri.planner.loop as L

    L.FIRST_FRAME_WAIT_S, old = 0.05, L.FIRST_FRAME_WAIT_S
    try:
        b = Brain(ScriptedModel([]), Gatekeeper(), DryRunSink(), FrameRing(), None, TaskStore(), None, config(),
                  mode="dry-run")
        r = await b.run("x")
    finally:
        L.FIRST_FRAME_WAIT_S = old
    assert r.status == "error" and "no frames captured" in r.error


async def test_inspect_crop_and_next_turn_image():
    b = brain(["inspect 10 10 50 40\n", 'done "seen"\n'])
    await b.run("x")
    images = b.model.calls[1][1]
    assert len(images) == 2 and images[1].width == 200  # 4x cap
    assert "Image 2 shows inspect (10, 10, 60, 50)" in b.model.calls[1][0][1].content


def test_crop_outside_frame_is_none():
    f = Frame(jpeg(100, 100), 100, 100, 0.0, 1)
    assert crop_region(f, 200, 200, 10, 10) is None


async def test_real_gate_dry_run_would_ask():
    gate = Gate(LocalDecider(), dry_run=True)
    b = brain(['press return\ndone "sent"\n'], gate=gate)
    r = await b.run("send it")
    assert r.status == "done"
    assert any(c.startswith("press return (ok") for c in r.confirmed)


async def test_note_and_task_verbs():
    b = brain(['note "remember me"\ntask add "later"\ndone "x"\n'])
    r = await b.run("x")
    tid = b.task_id
    assert b.tasks.notes(tid) == ["remember me"]
    assert any(t.title == "later" for t in b.tasks.all())


async def test_run_lines_direct_batch():
    b = brain([])
    r = await b.run_lines(["scroll 10 10 0 120"], title="scroll down")
    assert r.status == "done" and b.sink.lines == ["scroll 10 10 0 120"]
    with pytest.raises(ValueError):
        b.parse_batch(["click 99999 1"])


def test_user_messages():
    assert user_message(RunResult(status="max_turns", turns=3)) == "Stopped after 3 turn(s) without finishing"
    assert user_message(RunResult(status="stuck")).startswith("Stopped: the same actions")
    assert user_message(RunResult(status="unverified", error="why")) == "Task ended without verification: why"
