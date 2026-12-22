"""Decision model ("decider"): bounded, typed questions answered fast."""

from __future__ import annotations

from typing import Any

from palantiri.decide.base import (
    Answer,
    Decider,
    MalformedDecision,
    Question,
    normalized_score,
    parse_answers,
    validate_questions,
)
from palantiri.decide.fake import FakeDecider
from palantiri.decide.local import LocalDecider
from palantiri.decide.standard import STANDARD, question
from palantiri.decide.structured import StructuredDecider

LOCAL_KINDS = frozenset({"local", "heuristic", "none"})
LATER_KINDS = {
    "decisions": "decisions API",
    "openai-decisions": "decisions API",
    "jev": "system one",
    "typesafe": "system one",
    "nemotron": "nemotron",
}


def _provider_ids() -> set[str]:
    try:
        from palantiri.models.catalog import BY_ID
    except Exception:  # pragma: no cover - catalog always ships
        return set()
    return set(BY_ID)


def make_decider(spec: str, config: Any = None) -> Decider:
    """Build a decider from a spec.

    `local`/`heuristic`/`none` -> offline heuristic; `fake` -> scripted (env
    PALANTIRI_FAKE_ANSWERS / PALANTIRI_FAKE_DECIDE_MS); `structured:<provider
    spec>` or a bare `<provider spec>` -> JSON answers from that chat model."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("invalid decider")
    spec = spec.strip()
    kind, _, rest = spec.partition(":")
    kind = kind.strip().lower()
    if kind in LOCAL_KINDS and not rest:
        return LocalDecider()
    if kind == "fake" and not rest:
        return FakeDecider.from_env()
    if kind in LATER_KINDS:
        raise ValueError(f"decider '{kind}' is not available in this build ({LATER_KINDS[kind]})")
    providers = _provider_ids()
    if kind == "structured":
        target = rest.strip()
        if not target:
            raise ValueError("structured decider needs a provider spec, e.g. structured:openai:<model>")
    elif kind in providers:
        target = spec
    else:
        known = sorted(LOCAL_KINDS | {"fake", "structured"} | providers)
        raise ValueError(f"unknown decider '{kind}'; known: {', '.join(known)}")
    from palantiri.models.planner import PlannerModel

    return StructuredDecider(PlannerModel(target))


__all__ = [
    "STANDARD",
    "Answer",
    "Decider",
    "FakeDecider",
    "LocalDecider",
    "MalformedDecision",
    "Question",
    "StructuredDecider",
    "make_decider",
    "normalized_score",
    "parse_answers",
    "question",
    "validate_questions",
]
