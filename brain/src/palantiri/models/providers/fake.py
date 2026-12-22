"""Deterministic scripted provider for tests and offline demos.

``fake:echo`` replies with the last user text. Scripted turns can be queued
globally (handy in tests) or passed via ``ProviderConfig.extra["script"]``::

    from palantiri.models.providers.fake import FakeProvider, FakeTurn
    FakeProvider.queue("fake:t1", [
        FakeTurn(tool_calls=[("write_todos", {"todos": [...]})]),
        FakeTurn(text="done"),
    ])

Each call to ``stream`` for that model pops the next turn. When the queue is
empty it falls back to ``extra["rules"]``, then to echo behaviour.

Rules script a whole conversation without shared state (the UI smoke tests use them)::

    rules: [{when: "make a file", turns: [{tool_calls: [[write_file, {...}]]}, {text: "Done."}]}]

The rule whose ``when`` occurs in the latest user text applies, and the number of
assistant replies since that text picks the turn.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from palantiri.models.providers.base import Provider, ProviderConfig, register_provider
from palantiri.models.types import (
    Message,
    ModelRequest,
    ModelResponse,
    ProviderDone,
    ProviderEvent,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ThinkingDelta,
    ToolUseBlock,
    ToolUseDelta,
    ToolUseStart,
    Usage,
    new_id,
)


class FakeTurn(BaseModel):
    text: str = ""
    thinking: str = ""
    tool_calls: list[tuple[str, dict[str, Any]]] = Field(default_factory=list)
    stop_reason: str | None = None
    delay_s: float = 0  # wait before answering (to test a turn that is still running)


class FakeProvider(Provider):
    name = "fake"
    _queues: ClassVar[dict[str, deque[FakeTurn]]] = defaultdict(deque)
    # Every request seen, keyed by model (tests assert on these).
    requests: ClassVar[dict[str, list[ModelRequest]]] = defaultdict(list)

    def __init__(self, config: ProviderConfig | None = None) -> None:
        super().__init__(config)
        for model, turns in (self.config.extra.get("script") or {}).items():
            self.queue(model, [FakeTurn.model_validate(t) for t in turns])

    @classmethod
    def queue(cls, model: str, turns: list[FakeTurn]) -> None:
        cls._queues[model.removeprefix("fake:")].extend(turns)

    @classmethod
    def reset(cls) -> None:
        cls._queues.clear()
        cls.requests.clear()

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        self.requests[request.model].append(request)
        q = self._queues.get(request.model)
        turn = q.popleft() if q else (self._by_rule(request.messages) or self._echo(request.messages))
        if turn.delay_s:
            await asyncio.sleep(turn.delay_s)

        blocks: list[Any] = []
        if turn.thinking:
            yield ThinkingDelta(thinking=turn.thinking)
            blocks.append(ThinkingBlock(thinking=turn.thinking, signature="fake-sig"))
        if turn.text:
            for i in range(0, len(turn.text), 16):
                yield TextDelta(text=turn.text[i : i + 16])
            blocks.append(TextBlock(text=turn.text))
        for name, args in turn.tool_calls:
            tid = new_id("toolu_")
            yield ToolUseStart(id=tid, name=name)
            yield ToolUseDelta(id=tid, partial_json=json.dumps(args))
            blocks.append(ToolUseBlock(id=tid, name=name, input=args))

        in_tokens = sum(len(m.text) for m in request.messages) // 4 + 1
        out_tokens = max(1, len(turn.text) // 4)
        stop = turn.stop_reason or ("tool_use" if turn.tool_calls else "end_turn")
        yield ProviderDone(
            response=ModelResponse(
                message=Message(role="assistant", content=blocks),
                stop_reason=stop,  # type: ignore[arg-type]
                usage=Usage(input_tokens=in_tokens, output_tokens=out_tokens, cost_usd=0.0),
                model=f"fake:{request.model}",
            )
        )

    @staticmethod
    def _echo(messages: list[Message]) -> FakeTurn:
        last_user = next((m for m in reversed(messages) if m.role == "user" and m.text), None)
        return FakeTurn(text=f"echo: {last_user.text if last_user else ''}")

    def _by_rule(self, messages: list[Message]) -> FakeTurn | None:
        rules = self.config.extra.get("rules") or []
        at = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "user" and messages[i].text), None)
        if at is None or not rules:
            return None
        text = messages[at].text
        replies = sum(1 for m in messages[at + 1 :] if m.role == "assistant")
        for rule in rules:
            if str(rule.get("when", "")) in text:
                turns = rule.get("turns") or []
                return FakeTurn.model_validate(turns[replies]) if replies < len(turns) else None
        return None


register_provider("fake", FakeProvider)
