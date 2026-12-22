"""Deciders: data model, validation, standard questions, local, fake, structured (spec 4, 5)."""

import json
import math

import pytest

from palantiri.decide import (
    STANDARD,
    FakeDecider,
    LocalDecider,
    MalformedDecision,
    Question,
    StructuredDecider,
    make_decider,
    normalized_score,
    parse_answers,
    question,
    validate_questions,
)
from palantiri.decide.structured import SYSTEM_PROMPT, strip_fence

DONE = Question("done", "predicate", "done?")


# --------------------------------------------------------------------------- standard questions


def test_standard_questions_exact_wording():
    assert set(STANDARD) == {"addressed_to_agent", "target", "step_done", "risk", "needs_replan",
                             "intent_complete"}
    assert STANDARD["risk"].kind == "score" and STANDARD["risk"].levels == 5
    assert STANDARD["risk"].instructions.startswith("Is executing this computer action right now irreversible")
    assert STANDARD["risk"].instructions.endswith("dragging, copying, pasting.")
    assert STANDARD["step_done"].instructions == (
        "Looking at the latest screenshot, has the expected effect described in the text happened?")
    assert STANDARD["target"].kind == "choice"
    assert STANDARD["intent_complete"].instructions.startswith("This is a partial live transcript;")
    assert question("target", options=["a", "b"]).options == ("a", "b")


# --------------------------------------------------------------------------- validation 4.4


def test_validate_questions():
    validate_questions([])
    with pytest.raises(ValueError, match="Duplicate"):
        validate_questions([DONE, DONE])
    with pytest.raises(ValueError, match="Provide at least two distinct options"):
        validate_questions([Question("t", "choice", "x", options=("a", "a"))])
    with pytest.raises(ValueError, match="Provide 2 to 10 score levels"):
        validate_questions([Question("s", "score", "x", levels=11)])
    with pytest.raises(ValueError):
        validate_questions([Question("", "predicate", "x")])
    with pytest.raises(ValueError):
        validate_questions([Question("x", "bogus", "x")])


@pytest.mark.parametrize("reply", [
    {"answers": [{"name": "done"}]},
    {"answers": [{"name": "done", "type": "predicate"}]},
    {"answers": [{"name": "done", "type": "predicate", "probability": 0.5, "probabilities": "x"}]},
    {"answers": [{"name": "done", "type": "predicate", "probability": 0.5, "probabilities": [{"value": "a"}]}]},
    {"answers": [42]},
    {"answers": {"name": "done"}},
    {"no_answers": []},
    {"answers": [{"name": "done", "type": "score", "probability": 0.5}]},
    {"answers": [{"name": "done", "probability": True}]},
    {"answers": [{"name": "done", "probability": "0.5"}]},
    {"answers": [{"name": "done", "probability": 1.5}]},
    {"answers": [{"name": "done", "probability": 0.5}, {"name": "done", "probability": 0.5}]},
    {"answers": [{"name": "other", "probability": 0.5}]},
    {"answers": [{"name": "done", "probability": float("nan")}]},
    {"answers": [{"name": "done", "probability": 0.5, "confidence": 2}]},
])
def test_malformed_answers(reply):
    with pytest.raises(ValueError):
        parse_answers(reply.get("answers"), [DONE], "x", 1.0)


def test_valid_answers():
    out = parse_answers([{"name": "done", "type": "predicate", "probability": 0.25}], [DONE], "b", 3.0)
    assert out[0].probability == 0.25 and out[0].backend == "b" and out[0].latency_ms == 3.0
    t = Question("t", "choice", "x", options=("a", "b"))
    s = Question("s", "score", "x", levels=5)
    out = parse_answers(
        [{"name": "s", "score": 3.5},
         {"name": "t", "choice": "b", "probabilities": [{"value": "a", "probability": 0.2},
                                                       {"value": "b", "probability": 0.8}]}],
        [t, s], "b", 0)
    assert [a.name for a in out] == ["t", "s"]
    assert out[0].probabilities == {"a": 0.2, "b": 0.8} and out[1].score == 3.5
    with pytest.raises(MalformedDecision, match="Unknown choice"):
        parse_answers([{"name": "t", "choice": "c"}], [t], "b", 0)
    with pytest.raises(MalformedDecision):
        parse_answers([{"name": "s", "score": 4.5}], [s], "b", 0)
    with pytest.raises(MalformedDecision):
        parse_answers([{"name": "t", "choice": "a", "probabilities": {"a": 1}}], [t], "b", 0)


@pytest.mark.parametrize("value", [None, True, False, "2", " 1 ", b"3", float("nan"), math.inf, -math.inf,
                                   -1, -0.01, 4.01, 5, 100, object()])
def test_normalized_score_unusable(value):
    assert normalized_score(value, 5) is None


def test_normalized_score_values():
    assert normalized_score(0, 5) == 0.0
    assert normalized_score(4, 5) == 1.0
    assert normalized_score(2, 5) == 0.5
    assert normalized_score(0, 1) == 0.0


# --------------------------------------------------------------------------- local


async def test_local_answers():
    d = LocalDecider()
    qs = [STANDARD["addressed_to_agent"], STANDARD["needs_replan"], STANDARD["step_done"], STANDARD["risk"]]
    out = await d.decide(qs, "please open the browser")
    assert [a.name for a in out] == [q.name for q in qs]
    assert out[0].probability == 0.85 and out[1].probability == 0.1 and out[2].probability == 0.5
    assert out[3].score == 0 and all(a.backend == "local" for a in out)
    assert (await d.decide([STANDARD["addressed_to_agent"]], "palantiri, what is this"))[0].probability == 0.85
    assert (await d.decide([STANDARD["addressed_to_agent"]], "nice weather today"))[0].probability == 0.3
    assert (await d.decide([STANDARD["risk"]], "send"))[0].score == 4
    assert (await d.decide([STANDARD["risk"].with_(levels=10)], "send"))[0].score == 9


async def test_local_choice():
    d = LocalDecider()
    q = Question("target", "choice", "x", options=("Save As", "Open Recent", "Close Tab"))
    a = (await d.decide([q], "open the recent file"))[0]
    assert a.choice == "Open Recent"
    assert abs(sum(a.probabilities.values()) - 1) < 1e-9
    a = (await d.decide([Question("t", "choice", "x", options=("alpha", "beta"))], "nothing here"))[0]
    assert a.choice == "alpha" and a.probabilities["alpha"] == pytest.approx(0.5)
    a = (await d.decide([Question("t", "choice", "x")], "x"))[0]
    assert a.choice is None and a.probabilities == {}


# --------------------------------------------------------------------------- fake


async def test_fake_defaults_and_records():
    d = FakeDecider({"risk": 3})
    q = [STANDARD["step_done"], Question("t", "choice", "x", options=("a", "b")), STANDARD["risk"]]
    out = await d.decide(q, "hello", images=[object()])
    assert out[0].probability == 0.5 and out[1].choice == "a" and out[2].score == 3
    assert d.calls == [{"names": ["step_done", "t", "risk"], "text": "hello", "images": 1}]
    with pytest.raises(RuntimeError):
        await FakeDecider({"risk": RuntimeError("boom")}).decide([STANDARD["risk"]])


def test_fake_from_env(monkeypatch):
    monkeypatch.setenv("PALANTIRI_FAKE_ANSWERS", json.dumps({"risk": 4}))
    monkeypatch.setenv("PALANTIRI_FAKE_DECIDE_MS", "25")
    d = make_decider("fake")
    assert isinstance(d, FakeDecider) and d.answers == {"risk": 4} and d.delay_s == 0.025


# --------------------------------------------------------------------------- structured


class StubModel:
    name = "stub:model"

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    async def complete(self, messages, images=(), max_tokens=300):
        self.calls.append((messages, list(images), max_tokens))
        return self.reply


async def test_structured_request_and_parse():
    reply = '```json\n{"answers":[{"name":"risk","type":"score","score":1}]}\n```'
    m = StubModel(reply)
    d = StructuredDecider(m)
    assert d.name == "structured:stub:model"
    out = await d.decide([STANDARD["risk"]], "Proposed action: click 1 2", state={"app": "Mail"})
    assert out[0].score == 1 and out[0].backend == "structured:stub:model"
    messages, images, max_tokens = m.calls[0]
    assert messages[0].role == "system" and messages[0].content == SYSTEM_PROMPT
    payload = json.loads(messages[1].content)
    assert payload["text"] == "Proposed action: click 1 2" and payload["state"] == {"app": "Mail"}
    assert payload["questions"][0] == {
        "name": "risk", "type": "score", "instructions": STANDARD["risk"].instructions, "options": None,
        "levels": 5,
    }
    assert max_tokens == 800


async def test_structured_images_and_tokens():
    from palantiri.frames import Frame

    m = StubModel(json.dumps({"answers": [{"name": f"q{i}", "probability": 0.1} for i in range(8)]}))
    qs = [Question(f"q{i}", "predicate", "x") for i in range(8)]
    frame = Frame(jpeg=b"\xff\xd8", width=10, height=20, t=0.0, seq=1)
    await StructuredDecider(m).decide(qs, "t", images=[frame])
    _, images, max_tokens = m.calls[0]
    assert max_tokens == 1024 and images[0].width == 10 and images[0].jpeg == b"\xff\xd8"


@pytest.mark.parametrize("reply", ["not json", "[]", '{"answers": {}}', "null", "",
                                   '{"answers":[{"name":"risk","score":9}]}'])
async def test_structured_malformed(reply):
    with pytest.raises(MalformedDecision) as info:
        await StructuredDecider(StubModel(reply)).decide([STANDARD["risk"]], "x")
    assert reply == "" or reply not in str(info.value)


async def test_structured_empty_questions_no_call():
    m = StubModel("{}")
    assert await StructuredDecider(m).decide([], "x") == []
    assert m.calls == []


def test_strip_fence():
    assert strip_fence('```json\n{"a":1}\n```') == '{"a":1}'
    assert strip_fence('```\n{"a":1}\n```') == '{"a":1}'
    assert strip_fence('json\n{"a":1}') == '{"a":1}'
    assert strip_fence('{"a":1}') == '{"a":1}'


# --------------------------------------------------------------------------- make_decider


def test_make_decider_specs():
    for spec in ("local", "heuristic", "none", "LOCAL"):
        assert isinstance(make_decider(spec), LocalDecider)
    d = make_decider("structured:openai:gpt-test")
    assert isinstance(d, StructuredDecider) and d.name == "structured:openai:gpt-test"
    d = make_decider("anthropic:claude-test")
    assert isinstance(d, StructuredDecider) and d.name == "structured:anthropic:claude-test"
    with pytest.raises(ValueError, match="unknown decider 'bogus'; known: "):
        make_decider("bogus")
    with pytest.raises(ValueError, match="not available in this build"):
        make_decider("nemotron")
    with pytest.raises(ValueError):
        make_decider("")
