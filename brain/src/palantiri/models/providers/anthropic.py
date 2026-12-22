"""Anthropic Messages API adapters.

Registered providers (all speak the Anthropic wire format):

* ``anthropic:<model>`` -- first-party Claude API (``ANTHROPIC_API_KEY``).
* ``anthropic-compatible:<model>`` -- any Anthropic-format endpoint; set
  ``base_url`` (and ``api_key``) in the provider config.
* ``deepseek-anthropic:<model>`` -- preset for
  ``https://api.deepseek.com/anthropic`` with ``DEEPSEEK_API_KEY``.
* ``bedrock-claude:<model>`` -- Claude on AWS Bedrock through the Mantle
  Messages endpoint (``AsyncAnthropicBedrockMantle``), e.g.
  ``bedrock-claude:anthropic.claude-opus-5-5``. Region/profile come from the
  provider config or the usual AWS environment.

How Palantiri requests are rendered
----------------------------------
* **Thinking.** Generation-aware (see :func:`claude_traits`). Models from
  Claude 4.6 on get ``thinking={"type": "adaptive", "display": ...}`` and
  ``output_config.effort``; ``budget_tokens`` is only ever sent to older
  models. On models whose thinking is on by default, adaptive thinking is
  always requested (with ``display: "summarized"`` unless
  ``show_thinking`` is off); ``thinking_budget=0`` asks to turn it off where
  the model allows that.
* **Sampling.** The SDK pins API version ``2026-10-21``, which rejects
  ``temperature`` on every Claude model, so it is never sent to Anthropic's
  own endpoints. Anthropic-compatible third parties still receive it when
  the caller set it explicitly.
* **Tool choice.** Forced choices (``any`` / a tool name) are downgraded to
  ``auto`` on Claude 5.x models and whenever thinking is on; steer with the
  prompt or use ``ModelRequest.structured_output`` instead.
* **Caching.** ``TextBlock.cache`` marks become ``cache_control``
  breakpoints. With ``ModelRequest.prompt_cache`` the stable prefix gets an
  explicit breakpoint (last system block, or the last tool when there is no
  system prompt) and the growing tail uses top-level automatic caching
  (``cache_control`` on the request). Endpoints without automatic caching
  get an explicit breakpoint on the final message block instead. Never more
  than four breakpoints are used.
* **Streaming input.** Client tools carry ``eager_input_streaming`` so long
  tool inputs (file bodies, patches) stream as they are generated; invalid
  JSON is surfaced as ``{"_raw": ...}`` for the agent loop to report.
* **Opaque blocks.** Compaction blocks, server-tool use/results and fallback
  markers are returned as :class:`~palantiri.models.types.RawBlock` and replayed
  verbatim. Thinking blocks are replayed with their signatures; redacted
  thinking keeps its payload in ``ThinkingBlock.signature``.
* **Server features.** ``ModelRequest.server_tools`` entries in Anthropic's
  dated format (``web_search_20260209``...) are appended to ``tools``;
  ``structured_output`` becomes ``output_config.format``; ``compaction``
  turns on server-side compaction (beta ``compact-2026-01-12``).
* **Stop reasons.** ``pause_turn`` (and a ``compaction`` pause) map to
  Palantiri's ``pause_turn`` -- re-send the history to resume; ``refusal`` is
  passed through with ``stop_details`` in ``ModelResponse.raw``.
"""

from __future__ import annotations

import inspect
import logging
import os
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from functools import lru_cache
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

from palantiri.models.providers import (
    ProviderError,
    apply_extra,
    claude_replayable,
    merge_turns,
    parse_json_object,
    requested_effort,
    select_server_tools,
    status_is_retryable,
    truncated_stream_error,
)
from palantiri.models.providers.base import Provider, ProviderConfig, register_provider
from palantiri.models.providers.pricing import estimate_cost
from palantiri.models.types import (
    ContentBlock,
    ImageBlock,
    Message,
    ModelRequest,
    ModelResponse,
    ProviderDone,
    ProviderEvent,
    RawBlock,
    StopReason,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ThinkingDelta,
    ToolResultBlock,
    ToolUseBlock,
    ToolUseDelta,
    ToolUseStart,
    Usage,
    as_dict,
)

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic

__all__ = [
    "MAX_CACHE_BREAKPOINTS",
    "AnthropicBedrockMantleProvider",
    "AnthropicCompatibleProvider",
    "AnthropicProvider",
    "ClaudeTraits",
    "DeepSeekAnthropicProvider",
    "MessagesDialect",
    "build_messages_params",
    "claude_traits",
]

log = logging.getLogger("palantiri.models.providers.anthropic")

MAX_CACHE_BREAKPOINTS = 4
COMPACTION_BETA = "compact-2026-01-12"
#: Lets ``thinking.block_binding`` be set: thinking blocks whose conversation prefix changed are dropped, not a 400.
THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"
_EPHEMERAL: dict[str, str] = {"type": "ephemeral"}
_MIN_THINKING_BUDGET = 1024
_ALL_EFFORTS = ("low", "medium", "high", "xhigh", "max")


# --------------------------------------------------------------------------- model traits


@dataclass(frozen=True)
class ClaudeTraits:
    """What one Claude model generation accepts. Shared with the Bedrock adapter.

    Attributes:
        is_claude: the id names a Claude model at all.
        adaptive_thinking: uses ``thinking={"type": "adaptive"}`` (4.6+).
        budget_thinking: accepts ``thinking.budget_tokens`` (before 4.6).
        thinking_default_on: thinking runs even when ``thinking`` is omitted.
        disable_thinking: how to switch thinking off -- ``"omit"`` (just
            leave it out), ``"disabled"``, ``"between_tools"`` or ``None``
            when the model cannot run without thinking.
        sampling: the model itself accepts ``temperature`` (endpoint API
            versions may still forbid it).
        efforts: accepted ``output_config.effort`` levels (empty: no effort).
        forced_tool_choice: ``tool_choice`` ``any``/``tool`` is allowed.
        compaction: server-side compaction is available.
    """

    is_claude: bool
    adaptive_thinking: bool = False
    budget_thinking: bool = False
    thinking_default_on: bool = False
    disable_thinking: str | None = "omit"
    sampling: bool = True
    efforts: tuple[str, ...] = ()
    forced_tool_choice: bool = True
    compaction: bool = False

    def clamp_effort(self, effort: str | None) -> str | None:
        """Map a requested effort onto the closest level this model accepts."""
        if effort is None or not self.efforts:
            return None
        if effort == "minimal":
            effort = "low"
        if effort in self.efforts:
            return effort
        order: list[str] = list(_ALL_EFFORTS)
        wanted = order.index(effort) if effort in order else order.index("high")
        allowed = [e for e in order if e in self.efforts]
        below = [e for e in allowed if order.index(e) <= wanted]
        return below[-1] if below else allowed[0]


_CLAUDE_ID = re.compile(r"claude-(opus|sonnet|haiku|fable|mythos)-(\d+)(?:[-.](\d{1,2})(?!\d))?")


@lru_cache(maxsize=256)
def claude_traits(model: str) -> ClaudeTraits:
    """Infer request capabilities from a Claude model id (any vendor prefix)."""
    lowered = model.lower()
    m = _CLAUDE_ID.search(lowered)
    if not m:
        return ClaudeTraits(is_claude="claude" in lowered, budget_thinking="claude" in lowered)
    family, major, minor = m.group(1), int(m.group(2)), int(m.group(3) or 0)
    if family in ("fable", "mythos") or major >= 5:
        # Fable/Mythos and Opus 5.5 always think; Sonnet 5.5 can only defer
        # thinking until after tools; Opus 5, Sonnet 5 and Haiku 5.5 accept
        # an explicit "disabled" at moderate effort.
        if family in ("fable", "mythos") or (family == "opus" and (major, minor) >= (5, 5)):
            off: str | None = None
        elif family == "sonnet" and (major, minor) >= (5, 5):
            off = "between_tools"
        else:
            off = "disabled"
        return ClaudeTraits(
            True,
            adaptive_thinking=True,
            thinking_default_on=True,
            disable_thinking=off,
            sampling=False,
            efforts=_ALL_EFFORTS,
            forced_tool_choice=False,
            compaction=True,
        )
    if major == 4 and minor >= 7:
        return ClaudeTraits(
            True, adaptive_thinking=True, sampling=False, efforts=_ALL_EFFORTS, compaction=True
        )
    if major == 4 and minor == 6:
        return ClaudeTraits(
            True, adaptive_thinking=True, efforts=("low", "medium", "high", "max"), compaction=True
        )
    efforts: tuple[str, ...] = ("low", "medium", "high") if (family, major, minor) == ("opus", 4, 5) else ()
    return ClaudeTraits(True, budget_thinking=True, efforts=efforts)


def _thinking_budget(request: ModelRequest) -> tuple[int, int]:
    """Return ``(budget_tokens, max_tokens)`` satisfying ``budget < max_tokens``."""
    budget = max(_MIN_THINKING_BUDGET, int(request.thinking_budget or 0))
    max_tokens = request.max_tokens
    if budget >= max_tokens:
        max_tokens = budget + max(_MIN_THINKING_BUDGET, request.max_tokens)
    return budget, max_tokens


# --------------------------------------------------------------------------- dialects


@dataclass(frozen=True)
class MessagesDialect:
    """Endpoint-specific knobs for rendering a request in the Messages format.

    Attributes:
        raw_tag: provider tag stamped on :class:`RawBlock` content we create.
        accepted_raw: RawBlock tags this endpoint replays verbatim.
        auto_cache: the endpoint supports top-level automatic caching.
        eager_input_streaming: mark client tools for eager input streaming.
        sampling: the endpoint accepts ``temperature`` at all.
        server_tools: forward Anthropic server tools from the request.
        blocked_server_tools: server-tool type prefixes this endpoint lacks.
        thinking_binding: send ``thinking.block_binding`` (``drop_block``) with adaptive
            thinking, so a replayed thinking block whose conversation changed since it was
            written (e.g. the system prompt) is dropped instead of failing the request.
    """

    raw_tag: str = "anthropic"
    accepted_raw: frozenset[str] = frozenset({"anthropic"})
    auto_cache: bool = True
    eager_input_streaming: bool = True
    sampling: bool = False
    server_tools: bool = True
    blocked_server_tools: tuple[str, ...] = ()
    thinking_binding: bool = True


FIRST_PARTY = MessagesDialect()


@dataclass
class _Breakpoints:
    """Hands out ``cache_control`` markers without exceeding the API's cap."""

    limit: int = MAX_CACHE_BREAKPOINTS
    used: int = 0

    @property
    def free(self) -> int:
        return self.limit - self.used

    def place(self, block: dict[str, Any]) -> bool:
        if self.used >= self.limit or "cache_control" in block:
            return False
        block["cache_control"] = dict(_EPHEMERAL)
        self.used += 1
        return True


def _image_param(block: ImageBlock) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": block.media_type, "data": block.data},
    }


def _tool_result_param(block: ToolResultBlock) -> dict[str, Any]:
    parts: list[dict[str, Any]] = []
    for item in block.content:
        if isinstance(item, TextBlock):
            if item.text:
                parts.append({"type": "text", "text": item.text})
        else:
            parts.append(_image_param(item))
    out: dict[str, Any] = {"type": "tool_result", "tool_use_id": block.tool_use_id}
    if block.is_error:
        out["is_error"] = True
        if not parts:  # an error with no explanation still needs some content
            parts = [{"type": "text", "text": "The tool failed without producing output."}]
    if parts:
        out["content"] = parts
    return out


def _wants_cache(block: ContentBlock) -> bool:
    if isinstance(block, TextBlock):
        return block.cache
    if isinstance(block, ToolResultBlock):
        return any(isinstance(b, TextBlock) and b.cache for b in block.content)
    return False


def _block_param(block: ContentBlock, role: str, dialect: MessagesDialect) -> dict[str, Any] | None:
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text} if block.text else None
    if isinstance(block, ImageBlock):
        return _image_param(block) if role == "user" else None
    if isinstance(block, ToolUseBlock):
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    if isinstance(block, ToolResultBlock):
        return _tool_result_param(block)
    if isinstance(block, ThinkingBlock):
        if role != "assistant" or not claude_replayable(block):
            return None
        if block.redacted:
            return {"type": "redacted_thinking", "data": block.signature}
        return {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
    if isinstance(block, RawBlock):
        if block.provider not in dialect.accepted_raw or not block.data.get("type"):
            return None
        return dict(block.data)
    return None  # pragma: no cover - exhaustive over ContentBlock


def render_messages(
    messages: list[Message], dialect: MessagesDialect, marks: _Breakpoints
) -> list[dict[str, Any]]:
    """Palantiri messages -> Anthropic ``messages`` (merged, filtered, cache-marked)."""
    out: list[dict[str, Any]] = []
    for role, blocks in merge_turns(messages):
        params: list[dict[str, Any]] = []
        for block in blocks:
            param = _block_param(block, role, dialect)
            if param is None:
                continue
            if _wants_cache(block):
                marks.place(param)
            params.append(param)
        if not params:
            continue
        if out and out[-1]["role"] == role:  # a turn vanished between two same-role turns
            out[-1]["content"].extend(params)
        else:
            out.append({"role": role, "content": params})
    return out


_UNCACHEABLE = frozenset({"thinking", "redacted_thinking", "compaction", "fallback"})


def _mark_tail(messages: list[dict[str, Any]], marks: _Breakpoints) -> None:
    if not messages:
        return
    for block in reversed(messages[-1]["content"]):
        if block.get("type") in _UNCACHEABLE:
            continue
        marks.place(block)
        return


def _thinking_params(
    request: ModelRequest, traits: ClaudeTraits, effort: str | None
) -> tuple[dict[str, Any] | None, int]:
    """Return ``(thinking param or None, max_tokens)`` for a request."""
    display = "summarized" if request.show_thinking else "omitted"
    wants_off = request.thinking_budget == 0
    wants_on = bool(request.thinking_budget)
    if traits.adaptive_thinking:
        if wants_off and traits.disable_thinking == "disabled" and effort not in ("xhigh", "max"):
            return {"type": "disabled"}, request.max_tokens
        if wants_off and traits.disable_thinking == "between_tools" and effort not in ("xhigh", "max"):
            return {"type": "between_tools"}, request.max_tokens
        if wants_off and traits.disable_thinking == "omit":
            return None, request.max_tokens
        if traits.thinking_default_on or wants_on:
            return {"type": "adaptive", "display": display}, request.max_tokens
        return None, request.max_tokens
    if wants_on:
        budget, max_tokens = _thinking_budget(request)
        return {"type": "enabled", "budget_tokens": budget}, max_tokens
    return None, request.max_tokens


def build_messages_params(request: ModelRequest, dialect: MessagesDialect = FIRST_PARTY) -> dict[str, Any]:
    """Translate a :class:`ModelRequest` into Messages API keyword arguments.

    The result excludes ``stream`` and ``request.extra`` (merged later). When
    beta features are required the dict carries a ``betas`` list; callers
    route such requests to ``client.beta.messages``.
    """
    traits = claude_traits(request.model)
    marks = _Breakpoints()
    params: dict[str, Any] = {"model": request.model}

    # System prompt first: explicit marks there take precedence over later ones.
    system_blocks: list[dict[str, Any]] = []
    raw_system = [TextBlock(text=request.system)] if isinstance(request.system, str) else request.system
    for tb in raw_system:
        if not tb.text:
            continue
        blk: dict[str, Any] = {"type": "text", "text": tb.text}
        if tb.cache:
            marks.place(blk)
        system_blocks.append(blk)

    messages = render_messages(request.messages, dialect, marks)

    tools: list[dict[str, Any]] = []
    for spec in request.tools:
        tool: dict[str, Any] = {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.input_schema,
        }
        if dialect.eager_input_streaming:
            tool["eager_input_streaming"] = True
        tools.append(tool)
    if dialect.server_tools:
        for server_tool in select_server_tools(request.server_tools, "anthropic"):
            stype = str(server_tool.get("type", ""))
            if dialect.blocked_server_tools and stype.startswith(dialect.blocked_server_tools):
                log.warning("server tool %s is not available on this endpoint; skipped", stype)
                continue
            tools.append(server_tool)

    if request.prompt_cache:
        # Stable prefix: tools render before system, so one marker at the end
        # of the system prompt covers both.
        if system_blocks:
            marks.place(system_blocks[-1])
        elif tools:
            marks.place(tools[-1])
        if dialect.auto_cache and marks.free > 0:
            params["cache_control"] = dict(_EPHEMERAL)
            marks.used += 1
        else:
            _mark_tail(messages, marks)

    if system_blocks:
        params["system"] = system_blocks
    params["messages"] = messages

    effort = traits.clamp_effort(requested_effort(request)) if traits.is_claude else None
    thinking, max_tokens = _thinking_params(request, traits, effort)
    betas: list[str] = []
    if thinking is not None and thinking["type"] == "adaptive" and dialect.thinking_binding:
        # Palantiri rebuilds the system prompt each turn (todos, folder, website mode...). Newer
        # Claude models bind thinking blocks to the exact prefix that produced them, so drop a
        # stale block (the model re-plans without it) instead of failing the whole request.
        thinking["block_binding"] = {"prefix_mismatch_behavior": "drop_block"}
        betas.append(THINKING_BINDING_BETA)
    if thinking is not None:
        params["thinking"] = thinking
    params["max_tokens"] = max_tokens
    thinking_on = thinking is not None and thinking["type"] in ("adaptive", "enabled")

    if tools:
        params["tools"] = tools
        choice = request.tool_choice
        forced = choice not in ("auto", "none")
        if forced and (thinking_on or not traits.forced_tool_choice):
            log.debug("tool_choice %r downgraded to auto for %s", choice, request.model)
            choice = "auto"
        if choice in ("auto", "any", "none"):
            if choice != "auto":  # auto is the API default; omit it to keep requests minimal
                params["tool_choice"] = {"type": choice}
        else:
            params["tool_choice"] = {"type": "tool", "name": choice}

    output_config: dict[str, Any] = {}
    if effort:
        output_config["effort"] = effort
    if request.structured_output:
        output_config["format"] = {"type": "json_schema", "schema": request.structured_output}
    if output_config:
        params["output_config"] = output_config

    if request.temperature is not None:
        if dialect.sampling and not thinking_on and (traits.sampling or not traits.is_claude):
            params.setdefault("extra_body", {})["temperature"] = request.temperature
        else:
            log.debug("temperature ignored for %s (not accepted by this endpoint/model)", request.model)
    if request.stop_sequences:
        params["stop_sequences"] = list(request.stop_sequences)

    if request.compaction:
        if traits.compaction:
            betas.append(COMPACTION_BETA)
            params["context_management"] = {"edits": [{"type": "compact_20260112"}]}
        else:
            log.debug("server-side compaction is not available for %s", request.model)
    if betas:
        params["betas"] = betas
    return params


@lru_cache(maxsize=2)
def _create_kwarg_names(beta: bool) -> frozenset[str]:
    if beta:
        from anthropic.resources.beta.messages import AsyncMessages
    else:
        from anthropic.resources.messages import AsyncMessages  # type: ignore[assignment]
    return frozenset(inspect.signature(AsyncMessages.create).parameters) - {"self"}


# --------------------------------------------------------------------------- response handling

_STOP_MAP: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "stop_sequence": "stop_sequence",
    "refusal": "refusal",
    "pause_turn": "pause_turn",
    "compaction": "pause_turn",
    "model_context_window_exceeded": "max_tokens",
}


def map_stop_reason(raw: str | None, has_tool_calls: bool) -> StopReason:
    if raw is None:
        return "tool_use" if has_tool_calls else "end_turn"
    return _STOP_MAP.get(raw, "end_turn")


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return {k: v for k, v in obj.items() if v is not None}
    dump = getattr(obj, "model_dump", None)
    if dump is not None:
        return dump(mode="json", exclude_none=True, by_alias=True)
    return {}


@dataclass
class _Part:
    """Accumulator for one streamed content block."""

    kind: str  # text | thinking | redacted | tool_use | raw
    chunks: list[str] = field(default_factory=list)
    signature: str | None = None
    tool_id: str = ""
    tool_name: str = ""
    seed_input: dict[str, Any] | None = None
    raw: dict[str, Any] | None = None
    raw_fields: dict[str, list[str]] = field(default_factory=dict)

    def finish(self, raw_tag: str) -> ContentBlock | None:
        joined = "".join(self.chunks)
        if self.kind == "text":
            return TextBlock(text=joined) if joined else None
        if self.kind == "thinking":
            return ThinkingBlock(thinking=joined, signature=self.signature)
        if self.kind == "redacted":
            return ThinkingBlock(thinking="", signature=self.signature, redacted=True)
        if self.kind == "tool_use":
            args = parse_json_object(joined) if joined else dict(self.seed_input or {})
            return ToolUseBlock(id=self.tool_id, name=self.tool_name, input=args)
        if self.kind == "raw" and self.raw is not None:
            data = dict(self.raw)
            if joined:  # server_tool_use / mcp_tool_use input arrives as JSON deltas
                data["input"] = parse_json_object(joined)
            for key, pieces in self.raw_fields.items():
                data[key] = (data.get(key) or "") + "".join(pieces)
            return RawBlock(provider=raw_tag, data=data)
        return None


class MessagesStreamAssembler:
    """Turns Messages API stream events into Palantiri deltas + a final response."""

    def __init__(self, provider: str, raw_tag: str) -> None:
        self.provider = provider
        self.raw_tag = raw_tag
        self.parts: dict[int, _Part] = {}
        self.usage = Usage()
        self.stop_raw: str | None = None
        self.stop_sequence: str | None = None
        self.stop_details: Any = None
        self.message_id: str | None = None
        self.model: str | None = None
        self.stopped = False  # saw message_stop (or a final stop_reason)

    def _absorb_usage(self, usage: Any) -> None:
        if usage is None:
            return
        for attr, target in (
            ("input_tokens", "input_tokens"),
            ("output_tokens", "output_tokens"),
            ("cache_read_input_tokens", "cache_read_tokens"),
            ("cache_creation_input_tokens", "cache_write_tokens"),
        ):
            value = _get(usage, attr)
            if value is not None:  # later events carry cumulative totals
                setattr(self.usage, target, int(value))

    def _start(self, block: Any) -> tuple[_Part, list[ProviderEvent]]:
        btype = _get(block, "type")
        events: list[ProviderEvent] = []
        if btype == "text":
            part = _Part("text")
            initial = _get(block, "text") or ""
            if initial:
                part.chunks.append(initial)
                events.append(TextDelta(text=initial))
        elif btype == "thinking":
            part = _Part("thinking", signature=_get(block, "signature") or None)
            initial = _get(block, "thinking") or ""
            if initial:
                part.chunks.append(initial)
                events.append(ThinkingDelta(thinking=initial))
        elif btype == "redacted_thinking":
            part = _Part("redacted", signature=_get(block, "data"))
        elif btype == "tool_use":
            part = _Part(
                "tool_use",
                tool_id=_get(block, "id", ""),
                tool_name=_get(block, "name", ""),
                seed_input=_get(block, "input") or None,
            )
            events.append(ToolUseStart(id=part.tool_id, name=part.tool_name))
        else:
            # Server tool calls/results, compaction, fallback markers, ...:
            # keep the provider's own representation for verbatim replay.
            raw = _as_dict(block)
            if btype in ("server_tool_use", "mcp_tool_use") and not raw.get("input"):
                raw.pop("input", None)
            part = _Part("raw", raw=raw)
        return part, events

    def feed(self, event: Any) -> list[ProviderEvent]:
        """Consume one stream event; return the Palantiri deltas it produces."""
        kind = _get(event, "type")
        out: list[ProviderEvent] = []
        if kind == "message_start":
            msg = _get(event, "message")
            self.message_id = _get(msg, "id")
            self.model = _get(msg, "model")
            self._absorb_usage(_get(msg, "usage"))
        elif kind == "content_block_start":
            part, out = self._start(_get(event, "content_block"))
            self.parts[int(_get(event, "index", 0))] = part
        elif kind == "content_block_delta":
            part = self.parts.setdefault(int(_get(event, "index", 0)), _Part("text"))
            out = self._delta(part, _get(event, "delta"))
        elif kind == "message_delta":
            delta = _get(event, "delta")
            self.stop_raw = _get(delta, "stop_reason") or self.stop_raw
            self.stop_sequence = _get(delta, "stop_sequence") or self.stop_sequence
            self.stop_details = _get(delta, "stop_details") or self.stop_details
            self._absorb_usage(_get(event, "usage"))
            if self.stop_raw:
                self.stopped = True
        elif kind == "message_stop":
            self.stopped = True
        elif kind == "error":
            err = _get(event, "error")
            etype = _get(err, "type") or "error"
            raise ProviderError(
                _get(err, "message") or "the stream reported an error",
                provider=self.provider,
                code=etype,
                retryable=etype in ("overloaded_error", "api_error", "rate_limit_error", "timeout_error"),
            )
        return out

    @staticmethod
    def _delta(part: _Part, delta: Any) -> list[ProviderEvent]:
        dtype = _get(delta, "type")
        if dtype == "text_delta":
            piece = _get(delta, "text") or ""
            part.chunks.append(piece)
            return [TextDelta(text=piece)] if piece else []
        if dtype == "thinking_delta":
            piece = _get(delta, "thinking") or ""
            part.chunks.append(piece)
            return [ThinkingDelta(thinking=piece)] if piece else []
        if dtype == "signature_delta":
            part.signature = (part.signature or "") + (_get(delta, "signature") or "")
        elif dtype == "input_json_delta":
            piece = _get(delta, "partial_json") or ""
            part.chunks.append(piece)
            if piece and part.kind == "tool_use":
                return [ToolUseDelta(id=part.tool_id, partial_json=piece)]
        elif dtype == "compaction_delta":
            for key in ("content", "encrypted_content"):
                piece = _get(delta, key)
                if piece:
                    part.raw_fields.setdefault(key, []).append(piece)
        elif dtype == "citations_delta" and part.raw is not None:
            citation = _as_dict(_get(delta, "citation"))
            part.raw.setdefault("citations", []).append(citation)
        return []

    def finish(self, requested_model: str) -> ModelResponse:
        """Build the final response; raises if the stream never signalled its end."""
        if not self.stopped:
            raise truncated_stream_error(self.provider, "message_stop event")
        blocks: list[ContentBlock] = []
        for idx in sorted(self.parts):
            block = self.parts[idx].finish(self.raw_tag)
            if block is not None:
                blocks.append(block)
        has_tools = any(isinstance(b, ToolUseBlock) for b in blocks)
        model = self.model or requested_model
        cost = estimate_cost(model, self.usage)
        self.usage.cost_usd = cost if cost is not None else estimate_cost(requested_model, self.usage)
        raw: dict[str, Any] = {"id": self.message_id, "stop_reason": self.stop_raw}
        if self.stop_sequence:
            raw["stop_sequence"] = self.stop_sequence
        if self.stop_details is not None:
            raw["stop_details"] = _as_dict(self.stop_details) or self.stop_details
        return ModelResponse(
            message=Message(role="assistant", content=blocks),
            stop_reason=map_stop_reason(self.stop_raw, has_tools),
            usage=self.usage,
            model=model,
            raw=raw,
        )


# --------------------------------------------------------------------------- providers


def _wrap_sdk_error(exc: Exception, provider: str) -> ProviderError:
    import anthropic

    if isinstance(exc, anthropic.APIStatusError):
        body = exc.body if isinstance(exc.body, dict) else {}
        err = as_dict(body.get("error"))
        message = err.get("message") or exc.message or exc.__class__.__name__
        return ProviderError(
            message,
            provider=provider,
            status=exc.status_code,
            retryable=status_is_retryable(exc.status_code),
            code=err.get("type"),
        )
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderError("the request timed out", provider=provider, retryable=True, code="timeout")
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError(
            f"connection failed: {exc}", provider=provider, retryable=True, code="connection"
        )
    return ProviderError(f"{exc.__class__.__name__}: {exc}", provider=provider)


async def _maybe_await(value: Any) -> None:
    if inspect.isawaitable(value):
        await value


class AnthropicProvider(Provider):
    """Streams completions from the Anthropic Messages API.

    ``http_client`` (an ``httpx2.AsyncClient``; ``anthropic`` 1.x+ is built on
    httpx2) or a fully built ``client`` may be injected, mainly for tests and
    custom networking.
    """

    name = "anthropic"
    api_key_env = "ANTHROPIC_API_KEY"
    default_base_url: str | None = None
    require_key = False  # the SDK can also resolve ANTHROPIC_AUTH_TOKEN / profiles
    # An API key not scoped to a workspace must name one in the
    # ``anthropic-workspace-id`` header. Set ``providers.anthropic.workspace_id``
    # or ``ANTHROPIC_WORKSPACE_ID``. ``None`` turns it off (third-party endpoints).
    workspace_env: str | None = "ANTHROPIC_WORKSPACE_ID"
    dialect = FIRST_PARTY

    def __init__(
        self,
        config: ProviderConfig | None = None,
        *,
        http_client: Any | None = None,
        client: Any | None = None,
    ) -> None:
        super().__init__(config)
        self._http_client = http_client
        self._client = client

    # -- client ------------------------------------------------------------
    def _api_key(self) -> str | None:
        env = self.config.extra.get("api_key_env") or self.api_key_env
        return self.config.secret(env)

    def _workspace_id(self) -> str | None:
        if not self.workspace_env:
            return None
        value = self.config.extra.get("workspace_id") or os.environ.get(self.workspace_env) or ""
        return str(value).strip() or None

    def _common_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"timeout": self.config.timeout_s, "max_retries": self.config.max_retries}
        if self.config.default_headers:
            kwargs["default_headers"] = dict(self.config.default_headers)
        if self._http_client is not None:
            kwargs["http_client"] = self._http_client
        return kwargs

    def _make_client(self) -> AsyncAnthropic:
        from anthropic import AsyncAnthropic

        api_key = self._api_key()
        if not api_key and self.require_key:
            raise ProviderError(
                f"no API key configured (set {self.api_key_env} or providers.{self.name}.api_key)",
                provider=self.name,
            )
        kwargs = self._common_kwargs()
        if api_key:
            kwargs["api_key"] = api_key
        workspace_id = self._workspace_id()
        if workspace_id:
            headers = kwargs.setdefault("default_headers", {})
            if not any(k.lower() == "anthropic-workspace-id" for k in headers):
                headers["anthropic-workspace-id"] = workspace_id
        base_url = self.config.base_url or self.default_base_url
        if base_url:
            kwargs["base_url"] = base_url
        return AsyncAnthropic(**kwargs)

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                self._client = self._make_client()
            except ProviderError:
                raise
            except ImportError as exc:  # pragma: no cover - guarded by registration
                raise ProviderError(
                    "the 'anthropic' package is not installed (pip install 'palantiri[anthropic]')",
                    provider=self.name,
                ) from exc
            except Exception as exc:  # SDK-level configuration errors (missing region, ...)
                raise ProviderError(f"cannot create client: {exc}", provider=self.name) from exc
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        close = getattr(client, "close", None)
        if close is not None:
            await _maybe_await(close())

    # -- streaming ---------------------------------------------------------
    def dialect_for(self, request: ModelRequest) -> MessagesDialect:
        """The rendering dialect used for ``request`` (endpoint + model specific)."""
        return self.dialect

    def build_params(self, request: ModelRequest) -> dict[str, Any]:
        """The exact keyword arguments sent to ``messages.create`` (minus ``stream``)."""
        params = build_messages_params(request, self.dialect_for(request))
        extra = dict(request.extra)
        extra_betas = extra.pop("betas", None)
        if extra_betas:
            params["betas"] = sorted({*params.get("betas", []), *extra_betas})
        return apply_extra(params, extra, _create_kwarg_names("betas" in params))

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        import anthropic

        client = self._get_client()
        params = self.build_params(request)
        endpoint = client.beta.messages if "betas" in params else client.messages
        assembler = MessagesStreamAssembler(self.name, self.dialect_for(request).raw_tag)
        try:
            stream = await endpoint.create(**params, stream=True)
        except anthropic.AnthropicError as exc:
            raise _wrap_sdk_error(exc, self.name) from exc
        try:
            async for event in stream:
                for delta in assembler.feed(event):
                    yield delta
        except anthropic.AnthropicError as exc:
            raise _wrap_sdk_error(exc, self.name) from exc
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                try:
                    await _maybe_await(close())
                except Exception:  # pragma: no cover - best effort cleanup
                    log.debug("error while closing the stream", exc_info=True)
        yield ProviderDone(response=assembler.finish(request.model))


class AnthropicCompatibleProvider(AnthropicProvider):
    """Anthropic wire format against a third-party ``base_url`` (required).

    Third-party endpoints rarely implement Anthropic's automatic caching,
    eager input streaming or server tools, so those are not requested;
    ``temperature`` is forwarded when the caller set it.
    """

    name = "anthropic-compatible"
    workspace_env = None
    dialect = MessagesDialect(
        raw_tag="anthropic-compatible",
        accepted_raw=frozenset({"anthropic-compatible"}),
        auto_cache=False,
        eager_input_streaming=False,
        sampling=True,
        server_tools=False,
        thinking_binding=False,
    )

    def _make_client(self) -> AsyncAnthropic:
        if not (self.config.base_url or self.default_base_url):
            raise ProviderError(f"{self.name} needs providers.{self.name}.base_url", provider=self.name)
        return super()._make_client()


class DeepSeekAnthropicProvider(AnthropicCompatibleProvider):
    """DeepSeek's Anthropic-format endpoint."""

    name = "deepseek-anthropic"
    api_key_env = "DEEPSEEK_API_KEY"
    default_base_url = "https://api.deepseek.com/anthropic"
    require_key = True
    dialect = MessagesDialect(
        raw_tag="deepseek-anthropic",
        accepted_raw=frozenset({"deepseek-anthropic"}),
        auto_cache=False,
        eager_input_streaming=False,
        sampling=True,
        server_tools=False,
        thinking_binding=False,
    )


class AnthropicBedrockMantleProvider(AnthropicProvider):
    """Claude on AWS Bedrock via the Mantle Messages endpoint.

    Configuration: ``region`` (or ``AWS_REGION`` / ``AWS_DEFAULT_REGION``),
    optional ``profile``, optional ``api_key`` (a Bedrock API key; otherwise
    ``AWS_BEARER_TOKEN_BEDROCK`` or SigV4 credentials from the standard AWS
    chain) and optional ``base_url``. Model ids use Bedrock's ``anthropic.``
    prefix, e.g. ``anthropic.claude-opus-5-5``.
    """

    name = "bedrock-claude"
    api_key_env = "AWS_BEARER_TOKEN_BEDROCK"
    # Bedrock offers no Anthropic web search/fetch or code execution.
    dialect = MessagesDialect(blocked_server_tools=("web_search", "web_fetch", "code_execution"))

    legacy_dialect = MessagesDialect(
        auto_cache=False,
        eager_input_streaming=False,
        blocked_server_tools=("web_search", "web_fetch", "code_execution"),
        thinking_binding=False,
    )

    def dialect_for(self, request: ModelRequest) -> MessagesDialect:
        # Bedrock's older Claude integration (Claude 4.6 and earlier) rejects
        # top-level automatic caching and eager input streaming.
        traits = claude_traits(request.model)
        modern = traits.adaptive_thinking and not traits.sampling
        return self.dialect if modern else self.legacy_dialect

    def _make_client(self) -> Any:
        from anthropic import AsyncAnthropicBedrockMantle  # pyright: ignore[reportPrivateImportUsage] - public in the SDK docs

        kwargs = self._common_kwargs()
        if self.config.api_key:
            kwargs["api_key"] = self.config.api_key
        if self.config.region:
            kwargs["aws_region"] = self.config.region
        if self.config.profile:
            kwargs["aws_profile"] = self.config.profile
        if self.config.base_url:
            kwargs["base_url"] = self.config.base_url
        if self.config.extra.get("skip_auth"):
            kwargs["skip_auth"] = True
        return AsyncAnthropicBedrockMantle(**kwargs)


def _factory(cls: type[AnthropicProvider]) -> Callable[[ProviderConfig], Provider]:
    return lambda cfg: cls(cfg)


if find_spec("anthropic") is not None:
    register_provider("anthropic", _factory(AnthropicProvider))
    register_provider("anthropic-compatible", _factory(AnthropicCompatibleProvider))
    register_provider("deepseek-anthropic", _factory(DeepSeekAnthropicProvider))
    register_provider("bedrock-claude", _factory(AnthropicBedrockMantleProvider))
