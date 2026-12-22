"""Scripted decider for tests and offline benchmarks."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from palantiri.decide.base import Answer, Question


class FakeDecider:
    """Answers from a dict name -> value (probability, choice or score).

    Defaults: predicate 0.5, choice the first option, score 0.0. A value may
    be an exception (raised) or a callable `(question, text) -> value`.
    Every call is recorded in `calls` as {"names", "text", "images"}."""

    def __init__(self, answers: Mapping[str, Any] | None = None, *, delay_s: float = 0.0, name: str = "fake",
                 text_only: bool = False):
        self.answers = dict(answers or {})
        self.delay_s = delay_s
        self.name = name
        self.text_only = text_only
        self.calls: list[dict[str, Any]] = []

    @classmethod
    def from_env(cls) -> FakeDecider:
        answers: dict[str, Any] = {}
        raw = os.environ.get("PALANTIRI_FAKE_ANSWERS", "").strip()
        if raw:
            try:
                parsed = json.loads(raw)
            except ValueError:
                raise ValueError("PALANTIRI_FAKE_ANSWERS is not valid JSON") from None
            if not isinstance(parsed, dict):
                raise ValueError("PALANTIRI_FAKE_ANSWERS must be a JSON object")
            answers = parsed
        delay = 0.0
        ms = os.environ.get("PALANTIRI_FAKE_DECIDE_MS", "").strip()
        if ms:
            try:
                delay = max(0.0, float(ms)) / 1000
            except ValueError:
                raise ValueError("PALANTIRI_FAKE_DECIDE_MS must be a number") from None
        return cls(answers, delay_s=delay)

    async def decide(
        self, questions: Sequence[Question], text: str = "", images: Sequence[Any] = (), state: Any = None
    ) -> list[Answer]:
        t0 = time.perf_counter()
        self.calls.append({"names": [q.name for q in questions], "text": text, "images": len(images)})
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        out: list[Answer] = []
        for q in questions:
            value = self.answers.get(q.name, _MISSING)
            if isinstance(value, BaseException):
                raise value
            if callable(value):
                value = value(q, text)
            ans = Answer(name=q.name, kind=q.kind, backend=self.name)
            if q.kind == "predicate":
                ans.probability = 0.5 if value is _MISSING else value
            elif q.kind == "choice":
                ans.choice = (q.options[0] if q.options else None) if value is _MISSING else value
            else:
                ans.score = 0.0 if value is _MISSING else value
            out.append(ans)
        ms = (time.perf_counter() - t0) * 1000
        for a in out:
            a.latency_ms = ms
        return out


class _Missing:
    def __repr__(self) -> str:
        return "<missing>"


_MISSING: Any = _Missing()

AnswerFn = Callable[[Question, str], Any]
