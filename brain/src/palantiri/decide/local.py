"""Offline heuristic decider: no network, instant, conservative (spec 5)."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from typing import Any

from palantiri.decide.base import Answer, Question
from palantiri.safety.words import imperative, risk_level

_WORDS = re.compile(r"\w+")


class LocalDecider:
    name = "local"
    text_only = False

    async def decide(
        self, questions: Sequence[Question], text: str = "", images: Sequence[Any] = (), state: Any = None
    ) -> list[Answer]:
        return self.decide_now(questions, text)

    def decide_now(self, questions: Sequence[Question], text: str = "") -> list[Answer]:
        t0 = time.perf_counter()
        text = text or ""
        out: list[Answer] = []
        for q in questions:
            ans = Answer(name=q.name, kind=q.kind, backend=self.name)
            if q.kind == "predicate":
                if q.name == "addressed_to_agent":
                    ans.probability = 0.85 if imperative(text) else 0.3
                elif q.name == "needs_replan":
                    ans.probability = 0.1
                else:
                    ans.probability = 0.5
            elif q.kind == "choice":
                opts = list(q.options)
                if opts:
                    words = set(_WORDS.findall(text.lower()))
                    scores = [len(words & set(_WORDS.findall(o.lower()))) + 0.01 for o in opts]
                    total = sum(scores)
                    ans.probabilities = {o: s / total for o, s in zip(opts, scores)}
                    ans.choice = opts[scores.index(max(scores))]
            else:
                ans.score = risk_level(text, q.score_levels)
            out.append(ans)
        ms = (time.perf_counter() - t0) * 1000
        for a in out:
            a.latency_ms = ms
        return out
