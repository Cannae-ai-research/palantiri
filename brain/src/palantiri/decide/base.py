"""Decision model data types and the validation every remote backend shares.

A decider answers small, typed questions quickly: yes/no probabilities
(`predicate`), one of a few options (`choice`) or a level on a short scale
(`score`). Remote backends must return exactly one well-formed answer per
question; anything else raises `MalformedDecision`, which the safety gate
treats as "answered, nothing usable" and fails closed on.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

KINDS = ("predicate", "choice", "score")
DEFAULT_LEVELS = 5


class MalformedDecision(ValueError):
    """The backend answered, but nothing in the answer is usable.

    Messages are fixed phrases: never the reply body, a URL or a secret."""


@dataclass(frozen=True)
class Question:
    name: str
    kind: str                       # predicate | choice | score
    instructions: str
    options: tuple[str, ...] = ()   # choice only
    levels: int | None = None       # score only; None means DEFAULT_LEVELS

    def with_(self, **changes: Any) -> Question:
        if "options" in changes and changes["options"] is not None:
            changes["options"] = tuple(changes["options"])
        return replace(self, **changes)

    @property
    def score_levels(self) -> int:
        return self.levels if self.levels is not None else DEFAULT_LEVELS


@dataclass
class Answer:
    name: str
    kind: str
    probability: float | None = None
    choice: str | None = None
    probabilities: dict[str, float] = field(default_factory=dict)
    score: Any = None
    latency_ms: float = 0.0
    backend: str = ""
    confidence: float | None = None


@runtime_checkable
class Decider(Protocol):
    name: str
    text_only: bool

    async def decide(
        self, questions: Sequence[Question], text: str = "", images: Sequence[Any] = (), state: Any = None
    ) -> list[Answer]: ...


# --------------------------------------------------------------------------- validation


def validate_questions(questions: Sequence[Question]) -> None:
    """Checks made before any question is sent. Raises ValueError."""
    seen: set[str] = set()
    for q in questions:
        if not isinstance(q, Question):
            raise ValueError("Questions must be Question objects")
        if not isinstance(q.name, str) or not q.name.strip():
            raise ValueError("Every question needs a name")
        if q.name in seen:
            raise ValueError(f"Duplicate question name {q.name}")
        seen.add(q.name)
        if q.kind not in KINDS:
            raise ValueError(f"Unknown question kind for {q.name}")
        if q.kind == "choice":
            opts = [o for o in q.options if isinstance(o, str)]
            if len(opts) != len(q.options) or len(set(opts)) < 2:
                raise ValueError("Provide at least two distinct options")
        if q.kind == "score" and q.levels is not None:
            if isinstance(q.levels, bool) or not isinstance(q.levels, int) or not 2 <= q.levels <= 10:
                raise ValueError("Provide 2 to 10 score levels")


def _real(value: Any, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MalformedDecision("Invalid decision value")
    v = float(value)
    if math.isnan(v) or math.isinf(v) or v < lo or v > hi:
        raise MalformedDecision("Invalid decision value")
    return v


def _probabilities(raw: Any, q: Question) -> dict[str, float]:
    if isinstance(raw, list):
        out: dict[str, float] = {}
        for item in raw:
            if not isinstance(item, dict) or "value" not in item or "probability" not in item:
                raise MalformedDecision("Invalid decision value")
            key = item["value"]
            if not isinstance(key, (str, int, float)) or isinstance(key, bool):
                raise MalformedDecision("Invalid decision value")
            out[str(key)] = _real(item["probability"], 0.0, 1.0)
    elif isinstance(raw, dict):
        out = {}
        for key, val in raw.items():
            out[str(key)] = _real(val, 0.0, 1.0)
    else:
        raise MalformedDecision("Invalid decision value")
    if q.kind == "choice" and set(out) != set(q.options):
        raise MalformedDecision("Invalid decision value")
    return out


def parse_answers(rows: Any, questions: Sequence[Question], backend: str, elapsed_ms: float) -> list[Answer]:
    """Validate a reply's answer rows against the questions (spec 4.4).

    Returns answers in question order. Any malformation raises
    MalformedDecision (a ValueError), never a KeyError/TypeError."""
    if not isinstance(rows, list):
        raise MalformedDecision("Decision answers must be a list")
    by_name: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise MalformedDecision("Incomplete or duplicate decision answers")
        if row["name"] in by_name:
            raise MalformedDecision("Incomplete or duplicate decision answers")
        by_name[row["name"]] = row
    if set(by_name) != {q.name for q in questions} or len(rows) != len(questions):
        raise MalformedDecision("Incomplete or duplicate decision answers")
    out: list[Answer] = []
    for q in questions:
        row = by_name[q.name]
        if "type" in row and row["type"] != q.kind:
            raise MalformedDecision(f"Refusal or wrong type for {q.name}")
        ans = Answer(name=q.name, kind=q.kind, latency_ms=elapsed_ms, backend=backend)
        if q.kind == "predicate":
            if "probability" not in row:
                raise MalformedDecision("Invalid decision value")
            ans.probability = _real(row["probability"], 0.0, 1.0)
        elif q.kind == "choice":
            choice = row.get("choice")
            if not isinstance(choice, str) or choice not in q.options:
                raise MalformedDecision("Unknown choice")
            ans.choice = choice
        else:
            if "score" not in row:
                raise MalformedDecision("Invalid decision value")
            ans.score = _real(row["score"], 0.0, float(q.score_levels - 1))
        if row.get("probabilities") is not None:
            ans.probabilities = _probabilities(row["probabilities"], q)
        if row.get("confidence") is not None:
            ans.confidence = _real(row["confidence"], 0.0, 1.0)
        out.append(ans)
    return out


def normalized_score(value: Any, levels: int) -> float | None:
    """Score on 0..levels-1 -> 0..1, or None when unusable (never clamped)."""
    if value is None or isinstance(value, (bool, str, bytes, bytearray)):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    top = levels - 1
    if v < 0 or v > max(top, 0):
        return None
    return v / (max(top, 1))
