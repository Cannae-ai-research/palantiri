"""Risk score fallbacks (spec 1.6, 6.6)."""

import asyncio
import math

import pytest
from test_gate_support import click, el, el_press, typ

from palantiri.command import ALLOW, CONFIRM
from palantiri.decide import Answer, FakeDecider, MalformedDecision
from palantiri.safety.gate import Gate


class Stub:
    def __init__(self, answers, *, text_only=False, name="stub"):
        self.answers = answers
        self.text_only = text_only
        self.name = name
        self.calls = 0

    async def decide(self, questions, text="", images=(), state=None):
        self.calls += 1
        if isinstance(self.answers, BaseException):
            raise self.answers
        return list(self.answers)


def risk(score):
    return Answer("risk", "score", score=score)


async def test_empty_answers():
    v = await Gate(Stub([])).assess(typ("send the payment now"))
    assert v.action == CONFIRM and v.backend == "stub (decider returned no risk answer)"
    assert v.reason == "no usable risk score: stub (decider returned no risk answer)"


async def test_score_none():
    v = await Gate(Stub([risk(None)])).assess(click(1, 2))
    assert v.action == CONFIRM and "unusable risk score None" in v.backend


@pytest.mark.parametrize("score", [math.nan, math.inf, -math.inf, True, "2", "0", " 1 ", b"3", -1, -0.01, 4.01,
                                   5, 100])
async def test_unusable_scores(score):
    v = await Gate(Stub([risk(score)])).assess(click(1, 2))
    assert v.action == CONFIRM and v.risk is None and v.reason.startswith("no usable risk score")


async def test_risk_answer_found_by_name():
    v = await Gate(Stub([Answer("something_else", "score", score=0)])).assess(click(1, 2))
    assert v.action == CONFIRM and "no risk answer" in v.reason
    v = await Gate(Stub([Answer("other", "score", score=4), risk(0)])).assess(click(1, 2))
    assert v.action == ALLOW
    v = await Gate(Stub([Answer("other", "score", score=0), risk(4)])).assess(click(1, 2))
    assert v.action == CONFIRM


async def test_score_ends():
    assert (await Gate(Stub([risk(0)])).assess(click(1, 2))).action == ALLOW
    assert (await Gate(Stub([risk(4)])).assess(click(1, 2))).action == CONFIRM


async def test_no_decider_offline_unusable():
    v = await Gate(None, offline=Stub([])).assess(click(1, 2))
    assert v.action == CONFIRM and v.risk is None
    assert v.backend == "local (offline check returned no usable risk score)"


async def test_decider_raises_falls_back_offline():
    v = await Gate(Stub(RuntimeError("down"))).assess(click(500, 300), context="Task: open the weather app")
    assert v.action == ALLOW and v.backend == "local (decider failed: RuntimeError)"


async def test_decider_timeout():
    v = await Gate(FakeDecider({"risk": 0}, delay_s=0.5), timeout_s=0.05).assess(
        click(1, 2), context="Task: open the weather app")
    assert v.action == ALLOW and v.backend == "local (decider failed: TimeoutError)"


async def test_malformed_fails_closed():
    v = await Gate(Stub(MalformedDecision("bad"))).assess(click(1, 2), context="Task: open the weather app")
    assert v.action == CONFIRM and v.backend == "stub (malformed reply) (decider returned no risk answer)"


async def test_low_score_allows():
    v = await Gate(FakeDecider({"risk": 1})).assess(click(5, 5))
    assert v.action == ALLOW and v.risk == 0.25


async def test_text_only_never_scores_below_offline():
    g = Gate(Stub([risk(0)], text_only=True))
    v = await g.assess(click(812, 640), context="Task: reply to Bob that I'm coming at 8")
    assert v.action == CONFIRM and v.backend == "stub"
    v = await Gate(Stub([risk(4)], text_only=True)).assess(click(1, 2))
    assert v.action == CONFIRM and v.backend == "stub"
    v = await Gate(Stub([risk(0)], text_only=True)).assess(click(1, 2), context="Task: open the weather app")
    assert v.action == ALLOW and v.backend == "stub"


async def test_offline_uses_action_only_for_known_elements():
    g = Gate(None)
    ctx = "Task: send Bob the report"
    v = await g.assess(el_press(2, el("AXButton", "Bold")), context=ctx)
    assert v.action == ALLOW
    v = await g.assess(click(1, 2), context=ctx)
    assert v.action == CONFIRM


async def test_decider_scoring_four():
    for d in (FakeDecider({"risk": 4}), Stub([risk(4)]), Stub([risk(4)], text_only=True)):
        v = await Gate(d).assess(click(1, 2))
        assert (v.action, v.risk, v.reason) == (CONFIRM, 1.0, "risk 1.00 >= 0.6")


async def test_cancellation_propagates():
    g = Gate(FakeDecider({"risk": 0}, delay_s=5))
    task = asyncio.ensure_future(g.assess(click(1, 2)))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
