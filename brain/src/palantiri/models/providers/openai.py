"""OpenAI adapters: the Responses API and Chat Completions (plus compatible presets).

Registered providers:

* ``openai:<model>`` -- the Responses API (``OPENAI_API_KEY``). Stateless by
  default (``store=False``): the full transcript is sent every turn and
  reasoning items are replayed from their encrypted form, so Palantiri owns the
  history and ZDR organisations work.
* ``openai-chat:<model>`` -- Chat Completions against OpenAI.
* ``openai-compatible:<model>`` -- Chat Completions against any compatible
  server; ``base_url`` is required (``api_key`` optional).
* ``deepseek:<model>`` -- ``https://api.deepseek.com`` with
  ``DEEPSEEK_API_KEY``; ``reasoning_content`` streams as thinking.
* ``openrouter:<vendor>/<model>`` -- ``https://openrouter.ai/api/v1`` with
  ``OPENROUTER_API_KEY``.
* ``ollama:<model>`` -- a local Ollama server (``http://localhost:11434/v1``
  unless ``base_url`` says otherwise; no key needed).
* ``vercel:<lab>/<model>`` -- Vercel AI Gateway (``https://ai-gateway.vercel.sh/v1``)
  with ``AI_GATEWAY_API_KEY``.

Conversion summary
------------------
=====================  ==============================  ===============================
Palantiri               Responses input item            Chat Completions message
=====================  ==============================  ===============================
system prompt          ``instructions``                ``{"role": "system"}``
user text / image      ``input_text`` / ``input_image``  ``text`` / ``image_url`` parts
assistant text         ``{"role": "assistant"}``       ``content``
ToolUseBlock           ``function_call`` (call_id)     ``tool_calls[]``
ToolResultBlock        ``function_call_output``        ``{"role": "tool"}`` (+ images
                                                       in a follow-up user message)
reasoning              RawBlock(``reasoning`` item)    DeepSeek ``reasoning_content``
=====================  ==============================  ===============================

Reasoning summaries are also kept as unsigned :class:`ThinkingBlock` content
so transcripts show them; unsigned thinking is display-only and never sent to
any provider (except DeepSeek's own ``reasoning_content`` round-trip).
Tool schemas are sent with ``strict=False`` (no schema rewriting needed).
"""

from __future__ import annotations

import inspect
import json
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from functools import lru_cache
from importlib.util import find_spec
from typing import Any

from palantiri.models.providers import (
    ProviderError,
    apply_extra,
    merge_turns,
    parse_json_object,
    requested_effort,
    select_server_tools,
    status_is_retryable,
    system_text,
    truncated_stream_error,
)
from palantiri.models.providers.base import Provider, ProviderConfig, register_provider
from palantiri.models.providers.pricing import canonical_model_id, estimate_cost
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
    new_id,
)

__all__ = [
    "ChatDialect",
    "DeepSeekProvider",
    "OllamaProvider",
    "OpenAIChatProvider",
    "OpenAICompatibleProvider",
    "OpenAIResponsesProvider",
    "OpenRouterProvider",
    "accepted_efforts",
    "build_chat_params",
    "build_responses_params",
    "clamp_effort",
    "is_reasoning_model",
    "lowest_effort",
]

log = logging.getLogger("palantiri.models.providers.openai")

_STRUCTURED_NAME = "palantiri_output"


# --------------------------------------------------------------------------- shared helpers


def is_reasoning_model(model: str) -> bool:
    """Heuristic: does this OpenAI model id take reasoning settings (and no temperature)?"""
    mid = canonical_model_id(model)
    if mid.startswith("gpt-5") and "chat" not in mid:
        return True
    return mid.startswith(("o1", "o3", "o4", "gpt-oss", "codex"))


# Palantiri's effort ladder from least to most reasoning; ``none`` is OpenAI's
# "skip reasoning" setting (GPT-5.1 and later).
_EFFORT_LADDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_GPT5_VERSION = re.compile(r"^gpt-5\.(\d+)")


def accepted_efforts(model: str) -> tuple[str, ...]:
    """The ``reasoning.effort`` values an OpenAI reasoning model accepts, lowest first.

    Derived from the model id; ids we cannot place get the conservative
    ``low``/``medium``/``high`` set every reasoning model understands.
    """
    mid = canonical_model_id(model)
    if mid.startswith("gpt-5"):
        match = _GPT5_VERSION.match(mid)
        minor = int(match.group(1)) if match else 0
        if "-pro" in mid:
            return ("high",) if minor < 2 else ("medium", "high", "xhigh")
        if "codex-max" in mid:
            return ("low", "medium", "high", "xhigh")
        if "codex" in mid:
            return ("low", "medium", "high") if minor < 2 else ("low", "medium", "high", "xhigh")
        if minor == 0:
            return ("minimal", "low", "medium", "high")
        if minor == 1:
            return ("none", "low", "medium", "high")
        return ("none", "low", "medium", "high", "xhigh")
    return ("low", "medium", "high")  # o-series, gpt-oss, codex-mini, unknown


def clamp_effort(model: str, effort: str, accepted: tuple[str, ...] | None = None) -> str:
    """Fit a Palantiri effort level to what ``model`` (or ``accepted``) allows.

    An accepted level is returned unchanged. Otherwise the strongest allowed
    level not above the request is used, falling back to the weakest allowed
    level; ``none`` is never picked unless it was asked for, because it turns
    reasoning off rather than making it cheaper. Values outside Palantiri's
    ladder pass through untouched so the API can report them.
    """
    allowed = accepted or accepted_efforts(model)
    if effort in allowed or effort not in _EFFORT_LADDER:
        return effort
    rank = _EFFORT_LADDER.index(effort)
    usable = [e for e in allowed if e in _EFFORT_LADDER and e != "none"] or list(allowed)
    usable.sort(key=_EFFORT_LADDER.index)
    at_or_below = [e for e in usable if _EFFORT_LADDER.index(e) <= rank]
    return at_or_below[-1] if at_or_below else usable[0]


def lowest_effort(model: str, accepted: tuple[str, ...] | None = None) -> str:
    """The cheapest reasoning effort a model accepts (used for ``thinking_budget=0``)."""
    allowed = accepted or accepted_efforts(model)
    return min(allowed, key=lambda e: _EFFORT_LADDER.index(e) if e in _EFFORT_LADDER else 0)


def _data_url(block: ImageBlock) -> str:
    return f"data:{block.media_type};base64,{block.data}"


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


def _tool_result_text(block: ToolResultBlock) -> str:
    text = block.text
    if block.is_error:
        return f"[tool error] {text}" if text else "[tool error] the tool failed without output"
    return text


def _cost(usage: Usage, *models: str) -> float | None:
    for candidate in models:
        if candidate:
            cost = estimate_cost(candidate, usage)
            if cost is not None:
                return cost
    return None


def wrap_openai_error(exc: Exception, provider: str) -> ProviderError:
    """Translate an ``openai`` SDK exception into a :class:`ProviderError`."""
    import openai

    if isinstance(exc, openai.APIStatusError):
        body = exc.body if isinstance(exc.body, dict) else {}
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        message = (err or {}).get("message") or exc.message or exc.__class__.__name__
        code = (err or {}).get("code") or (err or {}).get("type")
        retryable = status_is_retryable(exc.status_code) and code != "insufficient_quota"
        return ProviderError(
            str(message), provider=provider, status=exc.status_code, retryable=retryable, code=code
        )
    if isinstance(exc, openai.APITimeoutError):
        return ProviderError("the request timed out", provider=provider, retryable=True, code="timeout")
    if isinstance(exc, openai.APIConnectionError):
        return ProviderError(
            f"connection failed: {exc}", provider=provider, retryable=True, code="connection"
        )
    return ProviderError(f"{exc.__class__.__name__}: {exc}", provider=provider)


@lru_cache(maxsize=2)
def _create_kwarg_names(api: str) -> frozenset[str]:
    if api == "responses":
        from openai.resources.responses import AsyncResponses as target
    else:
        from openai.resources.chat.completions import AsyncCompletions as target  # type: ignore[assignment]
    return frozenset(inspect.signature(target.create).parameters) - {"self"}


# --------------------------------------------------------------------------- Responses API: request


@dataclass(frozen=True)
class ResponsesDialect:
    """Endpoint-specific knobs for the Responses API.

    Attributes:
        raw_tag: provider tag for RawBlocks (reasoning items etc.) we create.
        accepted_raw: RawBlock tags replayed verbatim as input items.
        stateless: send ``store=False`` and ask for encrypted reasoning.
    """

    raw_tag: str = "openai"
    accepted_raw: frozenset[str] = frozenset({"openai"})
    stateless: bool = True


def _responses_user_items(blocks: list[ContentBlock], dialect: ResponsesDialect) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []

    def flush() -> None:
        if parts:
            items.append({"type": "message", "role": "user", "content": list(parts)})
            parts.clear()

    for block in blocks:
        if isinstance(block, ToolResultBlock):
            flush()
            images = [b for b in block.content if isinstance(b, ImageBlock)]
            output: str | list[dict[str, Any]] = _tool_result_text(block)
            if images:
                output = [{"type": "input_text", "text": output or "(see images)"}] + [
                    {"type": "input_image", "image_url": _data_url(img)} for img in images
                ]
            items.append({"type": "function_call_output", "call_id": block.tool_use_id, "output": output})
        elif isinstance(block, TextBlock):
            if block.text:
                parts.append({"type": "input_text", "text": block.text})
        elif isinstance(block, ImageBlock):
            parts.append({"type": "input_image", "image_url": _data_url(block)})
        elif isinstance(block, RawBlock) and block.provider in dialect.accepted_raw:
            flush()
            items.append(dict(block.data))
    flush()
    return items


def _responses_assistant_items(blocks: list[ContentBlock], dialect: ResponsesDialect) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    text: list[str] = []

    def flush() -> None:
        if text:
            items.append({"type": "message", "role": "assistant", "content": "".join(text)})
            text.clear()

    for block in blocks:
        if isinstance(block, TextBlock):
            text.append(block.text)
        elif isinstance(block, ToolUseBlock):
            flush()
            items.append(
                {
                    "type": "function_call",
                    "call_id": block.id,
                    "name": block.name,
                    "arguments": json.dumps(block.input, ensure_ascii=False),
                }
            )
        elif isinstance(block, RawBlock) and block.provider in dialect.accepted_raw:
            flush()
            items.append(dict(block.data))
        # ThinkingBlocks are display copies of reasoning; the RawBlock carries the item.
    flush()
    return items


def responses_input(
    messages: list[Message], dialect: ResponsesDialect = ResponsesDialect()
) -> list[dict[str, Any]]:
    """Palantiri messages -> Responses API ``input`` items."""
    items: list[dict[str, Any]] = []
    for role, blocks in merge_turns(messages):
        if role == "user":
            items.extend(_responses_user_items(blocks, dialect))
        else:
            items.extend(_responses_assistant_items(blocks, dialect))
    return items


def build_responses_params(
    request: ModelRequest,
    dialect: ResponsesDialect = ResponsesDialect(),
    *,
    reasoning: bool | None = None,
    summary: str | None = "auto",
    efforts: tuple[str, ...] | None = None,
    effort_model: str | None = None,
) -> dict[str, Any]:
    """Translate a :class:`ModelRequest` into ``responses.create`` kwargs (minus ``stream``).

    ``reasoning`` overrides the model-name heuristic that decides whether
    reasoning settings are sent (useful for Azure deployment names).
    ``summary`` is the reasoning-summary mode requested when
    ``show_thinking`` is on (``None`` never asks for summaries, e.g. for
    organisations that are not verified for them). The requested effort is
    clamped to ``efforts`` when given, else to what ``effort_model`` (default:
    the request's model) is known to accept.
    """
    reasoning_model = is_reasoning_model(request.model) if reasoning is None else reasoning
    params: dict[str, Any] = {
        "model": request.model,
        "input": responses_input(request.messages, dialect),
        "max_output_tokens": request.max_tokens,
    }
    instructions = system_text(request.system)
    if instructions:
        params["instructions"] = instructions

    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.input_schema,
            "strict": False,
        }
        for spec in request.tools
    ]
    tools.extend(select_server_tools(request.server_tools, "openai"))
    if tools:
        params["tools"] = tools
        choice = request.tool_choice
        if choice == "any":
            params["tool_choice"] = "required"
        elif choice == "none":
            params["tool_choice"] = "none"
        elif choice != "auto":
            params["tool_choice"] = {"type": "function", "name": choice}

    effort = requested_effort(request)
    effort_id = effort_model or request.model
    if reasoning_model and request.thinking_budget != 0:
        settings: dict[str, Any] = {}
        if effort:
            settings["effort"] = clamp_effort(effort_id, effort, efforts)
        if request.show_thinking and summary:
            settings["summary"] = summary
        if settings:
            params["reasoning"] = settings
    elif reasoning_model and request.thinking_budget == 0:
        params["reasoning"] = {"effort": lowest_effort(effort_id, efforts)}
    if request.temperature is not None and not reasoning_model:
        params["temperature"] = request.temperature

    if dialect.stateless:
        params["store"] = False
        if reasoning_model:
            params["include"] = ["reasoning.encrypted_content"]
    if request.structured_output:
        params["text"] = {
            "format": {
                "type": "json_schema",
                "name": _STRUCTURED_NAME,
                "schema": request.structured_output,
                "strict": False,
            }
        }
    if request.stop_sequences:
        log.debug("the Responses API has no stop sequences; ignoring %d", len(request.stop_sequences))
    return params


# --------------------------------------------------------------------------- Responses API: stream


@dataclass
class _OutputItem:
    kind: str  # message | reasoning | function_call | other
    text: list[str] = field(default_factory=list)
    refusal: list[str] = field(default_factory=list)
    thinking: list[str] = field(default_factory=list)
    call_id: str = ""
    name: str = ""
    args: list[str] = field(default_factory=list)
    item: dict[str, Any] | None = None  # final item from output_item.done


class ResponsesStreamAssembler:
    """Turns Responses API stream events into Palantiri deltas + a final response."""

    def __init__(self, provider: str, raw_tag: str, *, stateless: bool = True) -> None:
        self.provider = provider
        self.raw_tag = raw_tag
        # With store=False a reasoning item can only be replayed from its
        # encrypted content; a bare id refers to nothing on the server.
        self.stateless = stateless
        self.terminated = False  # saw response.completed / response.incomplete
        self.items: dict[int, _OutputItem] = {}
        self.by_item_id: dict[str, int] = {}
        self.usage = Usage()
        self.response_id: str | None = None
        self.model: str | None = None
        self.status: str | None = None
        self.incomplete_reason: str | None = None

    def _slot(self, event: Any) -> _OutputItem | None:
        idx = _get(event, "output_index")
        if idx is None:
            idx = self.by_item_id.get(_get(event, "item_id") or "")
        return self.items.get(idx) if idx is not None else None

    def _absorb_response(self, response: Any) -> None:
        if response is None:
            return
        self.response_id = _get(response, "id") or self.response_id
        self.model = _get(response, "model") or self.model
        self.status = _get(response, "status") or self.status
        details = _get(response, "incomplete_details")
        if details is not None:
            self.incomplete_reason = _get(details, "reason") or self.incomplete_reason
        usage = _get(response, "usage")
        if usage is not None:
            total_in = int(_get(usage, "input_tokens") or 0)
            in_details = _get(usage, "input_tokens_details")
            cached = int(_get(in_details, "cached_tokens") or 0)
            written = int(_get(in_details, "cache_write_tokens") or 0)
            self.usage = Usage(
                input_tokens=max(0, total_in - cached - written),
                output_tokens=int(_get(usage, "output_tokens") or 0),
                cache_read_tokens=cached,
                cache_write_tokens=written,
            )

    def feed(self, event: Any) -> list[ProviderEvent]:
        """Consume one stream event; return the Palantiri deltas it produces."""
        kind = _get(event, "type") or ""
        if kind in ("response.created", "response.in_progress", "response.queued"):
            self._absorb_response(_get(event, "response"))
        elif kind == "response.output_item.added":
            return self._item_added(event)
        elif kind == "response.output_item.done":
            item = _get(event, "item")
            slot = self.items.get(_get(event, "output_index"))
            if slot is None:
                self._item_added(event)
                slot = self.items.get(_get(event, "output_index"))
            if slot is not None:
                slot.item = _as_dict(item)
        elif kind == "response.output_text.delta":
            slot = self._slot(event)
            piece = _get(event, "delta") or ""
            if slot is not None and piece:
                slot.text.append(piece)
                return [TextDelta(text=piece)]
        elif kind == "response.refusal.delta":
            slot = self._slot(event)
            piece = _get(event, "delta") or ""
            if slot is not None and piece:
                slot.refusal.append(piece)
                return [TextDelta(text=piece)]
        elif kind == "response.function_call_arguments.delta":
            slot = self._slot(event)
            piece = _get(event, "delta") or ""
            if slot is not None and piece:
                slot.args.append(piece)
                return [ToolUseDelta(id=slot.call_id, partial_json=piece)]
        elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            slot = self._slot(event)
            piece = _get(event, "delta") or ""
            if slot is not None and piece:
                slot.thinking.append(piece)
                return [ThinkingDelta(thinking=piece)]
        elif kind == "response.reasoning_summary_part.added":
            slot = self._slot(event)
            if slot is not None and slot.thinking and (_get(event, "summary_index") or 0) > 0:
                slot.thinking.append("\n\n")
                return [ThinkingDelta(thinking="\n\n")]
        elif kind in ("response.completed", "response.incomplete"):
            self._absorb_response(_get(event, "response"))
            self.terminated = True
        elif kind == "response.failed":
            response = _get(event, "response")
            self._absorb_response(response)
            err = _get(response, "error")
            code = _get(err, "code")
            raise ProviderError(
                _get(err, "message") or "the response failed",
                provider=self.provider,
                code=code,
                retryable=code in (None, "server_error", "rate_limit_exceeded"),
            )
        elif kind == "error":
            code = _get(event, "code")
            raise ProviderError(
                _get(event, "message") or "the stream reported an error",
                provider=self.provider,
                code=code,
                retryable=code in (None, "server_error", "rate_limit_exceeded"),
            )
        return []

    def _item_added(self, event: Any) -> list[ProviderEvent]:
        idx = _get(event, "output_index")
        item = _get(event, "item")
        itype = _get(item, "type") or "other"
        if idx is None:
            idx = len(self.items)
        if itype == "function_call":
            slot = _OutputItem(
                "function_call",
                call_id=_get(item, "call_id") or _get(item, "id") or new_id("call_"),
                name=_get(item, "name") or "",
            )
            seeded = _get(item, "arguments") or ""
            if seeded:
                slot.args.append(seeded)
            events: list[ProviderEvent] = [ToolUseStart(id=slot.call_id, name=slot.name)]
            if seeded:
                events.append(ToolUseDelta(id=slot.call_id, partial_json=seeded))
        else:
            slot = _OutputItem(itype if itype in ("message", "reasoning") else "other")
            events = []
        self.items[idx] = slot
        item_id = _get(item, "id")
        if item_id:
            self.by_item_id[item_id] = idx
        return events

    def _blocks(self) -> tuple[list[ContentBlock], bool]:
        blocks: list[ContentBlock] = []
        refused = False
        for idx in sorted(self.items):
            slot = self.items[idx]
            item = slot.item or {}
            if slot.kind == "message":
                text, refusal = "".join(slot.text), "".join(slot.refusal)
                if item.get("content"):
                    text = "".join(
                        p.get("text", "") for p in item["content"] if p.get("type") == "output_text"
                    )
                    refusal = "".join(
                        p.get("refusal", "") for p in item["content"] if p.get("type") == "refusal"
                    )
                if refusal:
                    refused = True
                if text or refusal:
                    blocks.append(TextBlock(text=text or refusal))
            elif slot.kind == "reasoning":
                summary = "".join(slot.thinking)
                if item:
                    parts = [p.get("text", "") for p in item.get("summary") or []]
                    summary = "\n\n".join(p for p in parts if p) or summary
                if summary:
                    blocks.append(ThinkingBlock(thinking=summary))
                replayable = item.get("encrypted_content") if self.stateless else item.get("id")
                if replayable:
                    replay = {k: v for k, v in item.items() if k != "status"}
                    blocks.append(RawBlock(provider=self.raw_tag, data=replay))
            elif slot.kind == "function_call":
                args: Any = item.get("arguments")
                if args is None:
                    args = "".join(slot.args)
                blocks.append(
                    ToolUseBlock(
                        id=item.get("call_id") or slot.call_id,
                        name=item.get("name") or slot.name,
                        input=parse_json_object(args),
                    )
                )
            elif item:
                # Hosted-tool calls (web_search_call, ...) are kept for replay.
                blocks.append(RawBlock(provider=self.raw_tag, data=item))
        return blocks, refused

    def finish(self, requested_model: str, *pricing_models: str) -> ModelResponse:
        """Build the final response; raises if no terminal response event arrived."""
        if not self.terminated:
            raise truncated_stream_error(self.provider, "response.completed or response.incomplete event")
        blocks, refused = self._blocks()
        has_tools = any(isinstance(b, ToolUseBlock) for b in blocks)
        stop: StopReason
        if refused or self.incomplete_reason == "content_filter":
            stop = "refusal"
        elif self.incomplete_reason == "max_output_tokens":
            stop = "max_tokens"
        elif has_tools:
            stop = "tool_use"
        else:
            stop = "end_turn"
        model = self.model or requested_model
        self.usage.cost_usd = _cost(self.usage, *pricing_models, model, requested_model)
        raw: dict[str, Any] = {"id": self.response_id, "status": self.status}
        if self.incomplete_reason:
            raw["incomplete_reason"] = self.incomplete_reason
        return ModelResponse(
            message=Message(role="assistant", content=blocks),
            stop_reason=stop,
            usage=self.usage,
            model=model,
            raw=raw,
        )


# --------------------------------------------------------------------------- Chat Completions: request


@dataclass(frozen=True)
class ChatDialect:
    """What a Chat Completions endpoint accepts.

    Attributes:
        max_tokens_field: ``max_completion_tokens`` (OpenAI) or ``max_tokens``.
        strict_field: send ``strict: false`` on function tools.
        reasoning_style: how effort is expressed -- ``"openai"``
            (``reasoning_effort``, reasoning models only), ``"openrouter"``
            (``reasoning: {effort}``), ``"deepseek"`` (``thinking`` toggle) or
            ``None``.
        replay_reasoning: send ``reasoning_content`` back on assistant turns
            that called tools (DeepSeek thinking mode needs it).
        json_schema: supports ``response_format`` type ``json_schema``
            (otherwise ``json_object`` is used for structured output).
        stream_usage: ask for usage in the final chunk.
    """

    max_tokens_field: str = "max_completion_tokens"
    strict_field: bool = True
    reasoning_style: str | None = "openai"
    replay_reasoning: bool = False
    json_schema: bool = True
    stream_usage: bool = True


def _chat_user_messages(blocks: list[ContentBlock]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []
    tool_images: list[tuple[str, ImageBlock]] = []
    for block in blocks:
        if isinstance(block, ToolResultBlock):
            out.append(
                {"role": "tool", "tool_call_id": block.tool_use_id, "content": _tool_result_text(block)}
            )
            tool_images.extend((block.tool_use_id, b) for b in block.content if isinstance(b, ImageBlock))
        elif isinstance(block, TextBlock):
            if block.text:
                parts.append({"type": "text", "text": block.text})
        elif isinstance(block, ImageBlock):
            parts.append({"type": "image_url", "image_url": {"url": _data_url(block)}})
    if tool_images:
        # Tool messages carry text only; images go in a user message right after.
        image_parts: list[dict[str, Any]] = []
        for call_id, img in tool_images:
            image_parts.append({"type": "text", "text": f"Image returned by tool call {call_id}:"})
            image_parts.append({"type": "image_url", "image_url": {"url": _data_url(img)}})
        parts = image_parts + parts
    if parts:
        if all(p["type"] == "text" for p in parts):
            out.append({"role": "user", "content": "\n\n".join(p["text"] for p in parts)})
        else:
            out.append({"role": "user", "content": parts})
    return out


def _chat_assistant_message(blocks: list[ContentBlock], dialect: ChatDialect) -> dict[str, Any] | None:
    text = "".join(b.text for b in blocks if isinstance(b, TextBlock))
    calls = [
        {
            "id": b.id,
            "type": "function",
            "function": {"name": b.name, "arguments": json.dumps(b.input, ensure_ascii=False)},
        }
        for b in blocks
        if isinstance(b, ToolUseBlock)
    ]
    if not text and not calls:
        return None
    msg: dict[str, Any] = {"role": "assistant", "content": text or None}
    if calls:
        msg["tool_calls"] = calls
        if dialect.replay_reasoning:
            reasoning = "".join(
                b.thinking for b in blocks if isinstance(b, ThinkingBlock) and not b.signature
            )
            if reasoning:
                msg["reasoning_content"] = reasoning
    return msg


def chat_messages(
    system: Any, messages: list[Message], dialect: ChatDialect = ChatDialect()
) -> list[dict[str, Any]]:
    """Palantiri system prompt + messages -> Chat Completions ``messages``."""
    out: list[dict[str, Any]] = []
    sys_text = system_text(system)
    if sys_text:
        out.append({"role": "system", "content": sys_text})
    for role, blocks in merge_turns(messages):
        if role == "user":
            out.extend(_chat_user_messages(blocks))
        else:
            msg = _chat_assistant_message(blocks, dialect)
            if msg is not None:
                out.append(msg)
    return out


def build_chat_params(
    request: ModelRequest,
    dialect: ChatDialect = ChatDialect(),
    *,
    reasoning: bool | None = None,
    efforts: tuple[str, ...] | None = None,
    effort_model: str | None = None,
) -> dict[str, Any]:
    """Translate a :class:`ModelRequest` into ``chat.completions.create`` kwargs (minus ``stream``).

    ``reasoning``, ``efforts`` and ``effort_model`` work as in
    :func:`build_responses_params`.
    """
    reasoning_model = is_reasoning_model(request.model) if reasoning is None else reasoning
    params: dict[str, Any] = {
        "model": request.model,
        "messages": chat_messages(request.system, request.messages, dialect),
        dialect.max_tokens_field: request.max_tokens,
    }
    if dialect.stream_usage:
        params["stream_options"] = {"include_usage": True}
    if request.tools:
        tools = []
        for spec in request.tools:
            fn: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.input_schema,
            }
            if dialect.strict_field:
                fn["strict"] = False
            tools.append({"type": "function", "function": fn})
        params["tools"] = tools
        choice = request.tool_choice
        if choice == "any":
            params["tool_choice"] = "required"
        elif choice == "none":
            params["tool_choice"] = "none"
        elif choice != "auto":
            params["tool_choice"] = {"type": "function", "function": {"name": choice}}
    if request.server_tools:
        log.debug(
            "Chat Completions has no hosted tools; ignoring %d server tool(s)", len(request.server_tools)
        )

    effort = requested_effort(request)
    extra_body: dict[str, Any] = {}
    effort_id = effort_model or request.model
    if dialect.reasoning_style == "openai" and reasoning_model:
        if request.thinking_budget == 0:
            params["reasoning_effort"] = lowest_effort(effort_id, efforts)
        elif effort:
            params["reasoning_effort"] = clamp_effort(effort_id, effort, efforts)
    elif dialect.reasoning_style == "openrouter" and (effort or request.thinking_budget is not None):
        if request.thinking_budget == 0:
            extra_body["reasoning"] = {"enabled": False}
        else:
            # OpenRouter normalises effort per upstream model but tops out at xhigh.
            level = "xhigh" if effort == "max" else effort
            extra_body["reasoning"] = {"effort": level or "medium"}
    elif dialect.reasoning_style == "deepseek" and request.thinking_budget is not None:
        extra_body["thinking"] = {"type": "enabled" if request.thinking_budget else "disabled"}

    if request.temperature is not None and not (dialect.reasoning_style == "openai" and reasoning_model):
        params["temperature"] = request.temperature
    if request.stop_sequences:
        params["stop"] = list(request.stop_sequences)
    if request.structured_output:
        if dialect.json_schema:
            params["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": _STRUCTURED_NAME,
                    "schema": request.structured_output,
                    "strict": False,
                },
            }
        else:
            params["response_format"] = {"type": "json_object"}
    if extra_body:
        params["extra_body"] = extra_body
    return params


# --------------------------------------------------------------------------- Chat Completions: stream


@dataclass
class _CallSlot:
    call_id: str = ""
    name: str = ""
    args: list[str] = field(default_factory=list)
    started: bool = False


_FINISH_MAP: dict[str, StopReason] = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "content_filter": "refusal",
}


class ChatStreamAssembler:
    """Turns Chat Completions chunks into Palantiri deltas + a final response."""

    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.text: list[str] = []
        self.reasoning: list[str] = []
        self.refusal: list[str] = []
        self.calls: dict[int, _CallSlot] = {}
        self.finish_reason: str | None = None
        self.usage = Usage()
        self.model: str | None = None
        self.response_id: str | None = None

    def _absorb_usage(self, usage: Any) -> None:
        prompt = int(_get(usage, "prompt_tokens") or 0)
        details = _get(usage, "prompt_tokens_details")
        cached = _get(details, "cached_tokens")
        if cached is None:  # DeepSeek reports cache hits separately
            cached = _get(usage, "prompt_cache_hit_tokens")
        cached = int(cached or 0)
        self.usage = Usage(
            input_tokens=max(0, prompt - cached),
            output_tokens=int(_get(usage, "completion_tokens") or 0),
            cache_read_tokens=cached,
        )

    def feed(self, chunk: Any) -> list[ProviderEvent]:
        """Consume one chunk; return the Palantiri deltas it produces."""
        out: list[ProviderEvent] = []
        self.model = _get(chunk, "model") or self.model
        self.response_id = _get(chunk, "id") or self.response_id
        usage = _get(chunk, "usage")
        if usage is not None:
            self._absorb_usage(usage)
        error = _get(chunk, "error")
        if error:
            raise ProviderError(
                _get(error, "message") or "the stream reported an error",
                provider=self.provider,
                code=_get(error, "code"),
                retryable=True,
            )
        for choice in _get(chunk, "choices") or []:
            if (_get(choice, "index") or 0) != 0:
                continue
            delta = _get(choice, "delta")
            reasoning = _get(delta, "reasoning_content") or _get(delta, "reasoning")
            if isinstance(reasoning, str) and reasoning:
                self.reasoning.append(reasoning)
                out.append(ThinkingDelta(thinking=reasoning))
            content = _get(delta, "content")
            if isinstance(content, str) and content:
                self.text.append(content)
                out.append(TextDelta(text=content))
            refusal = _get(delta, "refusal")
            if isinstance(refusal, str) and refusal:
                self.refusal.append(refusal)
                out.append(TextDelta(text=refusal))
            for position, call in enumerate(_get(delta, "tool_calls") or []):
                out.extend(self._call_delta(position, call))
            finish = _get(choice, "finish_reason")
            if finish:
                self.finish_reason = finish
        return out

    def _call_delta(self, position: int, call: Any) -> list[ProviderEvent]:
        index = _get(call, "index")
        slot = self.calls.setdefault(position if index is None else int(index), _CallSlot())
        if _get(call, "id"):
            slot.call_id = _get(call, "id")
        fn = _get(call, "function")
        if _get(fn, "name"):
            slot.name = _get(fn, "name")
        events: list[ProviderEvent] = []
        if not slot.started and slot.name:
            slot.call_id = slot.call_id or new_id("call_")
            slot.started = True
            events.append(ToolUseStart(id=slot.call_id, name=slot.name))
            if slot.args:  # arguments that arrived before the name
                events.append(ToolUseDelta(id=slot.call_id, partial_json="".join(slot.args)))
        piece = _get(fn, "arguments") or ""
        if piece:
            slot.args.append(piece)
            if slot.started:
                events.append(ToolUseDelta(id=slot.call_id, partial_json=piece))
        return events

    def finish(self, requested_model: str, *pricing_models: str) -> ModelResponse:
        """Build the final response; raises if no choice ever reported a finish_reason."""
        if not self.finish_reason:
            raise truncated_stream_error(self.provider, "finish_reason")
        blocks: list[ContentBlock] = []
        if self.reasoning:
            blocks.append(ThinkingBlock(thinking="".join(self.reasoning)))
        text = "".join(self.text) or "".join(self.refusal)
        if text:
            blocks.append(TextBlock(text=text))
        for idx in sorted(self.calls):
            slot = self.calls[idx]
            if not slot.name:
                continue
            blocks.append(
                ToolUseBlock(
                    id=slot.call_id or new_id("call_"),
                    name=slot.name,
                    input=parse_json_object("".join(slot.args)),
                )
            )
        has_tools = any(isinstance(b, ToolUseBlock) for b in blocks)
        stop = _FINISH_MAP.get(self.finish_reason or "", "end_turn")
        if self.refusal and not self.text:
            stop = "refusal"
        elif has_tools and stop == "end_turn":
            stop = "tool_use"  # some servers report "stop" alongside tool calls
        model = self.model or requested_model
        self.usage.cost_usd = _cost(self.usage, *pricing_models, model, requested_model)
        return ModelResponse(
            message=Message(role="assistant", content=blocks),
            stop_reason=stop,
            usage=self.usage,
            model=model,
            raw={"id": self.response_id, "finish_reason": self.finish_reason},
        )


# --------------------------------------------------------------------------- providers


class _OpenAIClientMixin(Provider):
    """Client construction shared by every OpenAI-SDK based adapter."""

    api_key_env = "OPENAI_API_KEY"
    default_base_url: str | None = None
    require_base_url = False
    placeholder_key: str | None = None  # for servers that need no key (ollama)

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

    def _common_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"timeout": self.config.timeout_s, "max_retries": self.config.max_retries}
        if self.config.default_headers:
            kwargs["default_headers"] = dict(self.config.default_headers)
        if self._http_client is not None:
            kwargs["http_client"] = self._http_client
        return kwargs

    def _make_client(self) -> Any:
        from openai import AsyncOpenAI

        base_url = self.config.base_url or self.default_base_url
        if self.require_base_url and not base_url:
            raise ProviderError(f"{self.name} needs providers.{self.name}.base_url", provider=self.name)
        env = self.config.extra.get("api_key_env") or self.api_key_env
        api_key = self.config.secret(env) or self.placeholder_key
        if not api_key:
            raise ProviderError(
                f"no API key configured (set {env} or providers.{self.name}.api_key)", provider=self.name
            )
        kwargs = self._common_kwargs()
        kwargs["api_key"] = api_key
        if base_url:
            kwargs["base_url"] = base_url
        return AsyncOpenAI(**kwargs)

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                self._client = self._make_client()
            except ProviderError:
                raise
            except ImportError as exc:  # pragma: no cover - guarded by registration
                raise ProviderError(
                    "the 'openai' package is not installed (pip install 'palantiri[openai]')",
                    provider=self.name,
                ) from exc
            except Exception as exc:  # SDK configuration errors
                raise ProviderError(f"cannot create client: {exc}", provider=self.name) from exc
        return self._client

    def pricing_models(self) -> tuple[str, ...]:
        """Extra model names tried for cost lookup (``extra.model`` overrides)."""
        hint = self.config.extra.get("model")
        return (hint,) if isinstance(hint, str) and hint else ()

    def effort_hint(self) -> tuple[tuple[str, ...] | None, str | None]:
        """``(accepted efforts, model id)`` used to clamp the requested effort.

        ``extra.reasoning_efforts`` (a list) states the accepted levels
        outright; ``extra.model`` names the underlying model when the request
        carries a deployment or alias name.
        """
        listed = self.config.extra.get("reasoning_efforts")
        accepted = tuple(str(e) for e in listed) if isinstance(listed, list | tuple) and listed else None
        hints = self.pricing_models()
        return accepted, (hints[0] if hints else None)

    def settle_cost(self, response: ModelResponse) -> ModelResponse:
        """Final say over ``usage.cost_usd`` (presets for free local servers override it)."""
        return response

    def reasoning_hint(self, request: ModelRequest) -> bool | None:
        """``extra.reasoning`` forces reasoning handling on/off; otherwise guess from the name."""
        forced = self.config.extra.get("reasoning")
        if isinstance(forced, bool):
            return forced
        hints = self.pricing_models()
        return is_reasoning_model(hints[0]) if hints else None

    async def aclose(self) -> None:
        client, self._client = self._client, None
        close = getattr(client, "close", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result

    async def _drain(self, stream: Any, assembler: Any) -> AsyncGenerator[ProviderEvent, None]:
        import openai

        try:
            async for event in stream:
                for delta in assembler.feed(event):
                    yield delta
        except openai.OpenAIError as exc:
            raise wrap_openai_error(exc, self.name) from exc
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                try:
                    result = close()
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # pragma: no cover - best effort cleanup
                    log.debug("error while closing the stream", exc_info=True)


class OpenAIResponsesProvider(_OpenAIClientMixin):
    """OpenAI Responses API (``openai:<model>``)."""

    name = "openai"
    responses_dialect = ResponsesDialect()

    def build_params(self, request: ModelRequest) -> dict[str, Any]:
        """The exact keyword arguments sent to ``responses.create`` (minus ``stream``)."""
        # extra.reasoning_summary: "auto" (default), "concise", "detailed", or
        # false for organisations that may not request reasoning summaries.
        summary = self.config.extra.get("reasoning_summary", "auto")
        efforts, effort_model = self.effort_hint()
        params = build_responses_params(
            request,
            self.responses_dialect,
            reasoning=self.reasoning_hint(request),
            summary=summary if isinstance(summary, str) and summary else None,
            efforts=efforts,
            effort_model=effort_model,
        )
        if request.prompt_cache and request.cache_key:
            params["prompt_cache_key"] = request.cache_key
        return apply_extra(params, request.extra, _create_kwarg_names("responses"))

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        import openai

        client = self._get_client()
        params = self.build_params(request)
        assembler = ResponsesStreamAssembler(
            self.name, self.responses_dialect.raw_tag, stateless=self.responses_dialect.stateless
        )
        try:
            stream = await client.responses.create(**params, stream=True)
        except openai.OpenAIError as exc:
            raise wrap_openai_error(exc, self.name) from exc
        async with aclosing(self._drain(stream, assembler)) as deltas:
            async for delta in deltas:
                yield delta
        yield ProviderDone(response=self.settle_cost(assembler.finish(request.model, *self.pricing_models())))


class OpenAIChatProvider(_OpenAIClientMixin):
    """OpenAI Chat Completions (``openai-chat:<model>``)."""

    name = "openai-chat"
    chat_dialect = ChatDialect()
    #: Send ``prompt_cache_key`` (OpenAI and Azure honour it; other compatible servers may reject it).
    sends_cache_key = True

    def build_params(self, request: ModelRequest) -> dict[str, Any]:
        """The exact keyword arguments sent to ``chat.completions.create`` (minus ``stream``)."""
        efforts, effort_model = self.effort_hint()
        params = build_chat_params(
            request,
            self.chat_dialect,
            reasoning=self.reasoning_hint(request),
            efforts=efforts,
            effort_model=effort_model,
        )
        if self.sends_cache_key and request.prompt_cache and request.cache_key:
            params["prompt_cache_key"] = request.cache_key
        return apply_extra(params, request.extra, _create_kwarg_names("chat"))

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        import openai

        client = self._get_client()
        params = self.build_params(request)
        assembler = ChatStreamAssembler(self.name)
        try:
            stream = await client.chat.completions.create(**params, stream=True)
        except openai.OpenAIError as exc:
            raise wrap_openai_error(exc, self.name) from exc
        async with aclosing(self._drain(stream, assembler)) as deltas:
            async for delta in deltas:
                yield delta
        yield ProviderDone(response=self.settle_cost(assembler.finish(request.model, *self.pricing_models())))


_COMPAT_DIALECT = ChatDialect(max_tokens_field="max_tokens", strict_field=False, reasoning_style=None)


class OpenAICompatibleProvider(OpenAIChatProvider):
    """Any Chat Completions compatible server (``base_url`` required)."""

    name = "openai-compatible"
    api_key_env = "OPENAI_COMPATIBLE_API_KEY"
    require_base_url = True
    placeholder_key = "not-needed"
    chat_dialect = _COMPAT_DIALECT
    sends_cache_key = False


class DeepSeekProvider(OpenAIChatProvider):
    """DeepSeek's OpenAI-compatible API (``deepseek-chat``, ``deepseek-reasoner``)."""

    name = "deepseek"
    api_key_env = "DEEPSEEK_API_KEY"
    default_base_url = "https://api.deepseek.com"
    sends_cache_key = False
    chat_dialect = ChatDialect(
        max_tokens_field="max_tokens",
        strict_field=False,
        reasoning_style="deepseek",
        replay_reasoning=True,
        json_schema=False,
    )


class OpenRouterProvider(OpenAIChatProvider):
    """OpenRouter's unified API (model ids look like ``anthropic/claude-sonnet-5-5``)."""

    name = "openrouter"
    api_key_env = "OPENROUTER_API_KEY"
    default_base_url = "https://openrouter.ai/api/v1"
    sends_cache_key = False
    chat_dialect = ChatDialect(
        max_tokens_field="max_tokens", strict_field=False, reasoning_style="openrouter"
    )


class OllamaProvider(OpenAIChatProvider):
    """A local Ollama server through its OpenAI-compatible endpoint.

    Local weights cost nothing per token, so responses report
    ``cost_usd == 0.0`` even when the model shares a name with a hosted model
    (``deepseek-r1`` is free here, not DeepSeek's API price). Set
    ``extra.model`` to a priced model id to bill against that instead.
    """

    name = "ollama"
    api_key_env = "OLLAMA_API_KEY"
    default_base_url = "http://localhost:11434/v1"
    placeholder_key = "ollama"
    chat_dialect = _COMPAT_DIALECT
    sends_cache_key = False

    def settle_cost(self, response: ModelResponse) -> ModelResponse:
        response.usage.cost_usd = _cost(response.usage, *self.pricing_models()) or 0.0
        return response


class VercelGatewayProvider(OpenAIChatProvider):
    """Vercel AI Gateway (model ids look like ``anthropic/claude-haiku-5-5``)."""

    name = "vercel"
    api_key_env = "AI_GATEWAY_API_KEY"
    default_base_url = "https://ai-gateway.vercel.sh/v1"
    chat_dialect = _COMPAT_DIALECT
    sends_cache_key = False

    def _make_client(self) -> Any:
        if not self.config.secret(self.api_key_env):
            raise ProviderError("no Vercel AI Gateway key (set AI_GATEWAY_API_KEY)", provider=self.name)
        return super()._make_client()


def _factory(cls: type[_OpenAIClientMixin]) -> Callable[[ProviderConfig], Provider]:
    return lambda cfg: cls(cfg)


if find_spec("openai") is not None:
    register_provider("openai", _factory(OpenAIResponsesProvider))
    register_provider("openai-chat", _factory(OpenAIChatProvider))
    register_provider("openai-compatible", _factory(OpenAICompatibleProvider))
    register_provider("deepseek", _factory(DeepSeekProvider))
    register_provider("openrouter", _factory(OpenRouterProvider))
    register_provider("ollama", _factory(OllamaProvider))
    register_provider("vercel", _factory(VercelGatewayProvider))
