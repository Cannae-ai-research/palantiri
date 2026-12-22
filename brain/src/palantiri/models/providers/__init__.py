"""Model providers: the provider contract, pricing and shared conversion helpers.

Provider adapters live in sibling modules and register themselves with
:func:`palantiri.models.providers.base.register_provider` when imported:

=======================  ======================================================
``anthropic``            Anthropic Messages API
``anthropic-compatible`` Anthropic wire format at a custom ``base_url``
``deepseek-anthropic``   DeepSeek's Anthropic-format endpoint
``bedrock-claude``       Claude on AWS Bedrock through the Mantle Messages API
``openai``               OpenAI Responses API
``openai-chat``          OpenAI Chat Completions
``openai-compatible``    Chat Completions at a custom ``base_url``
``deepseek``             DeepSeek (Chat Completions preset)
``openrouter``           OpenRouter (Chat Completions preset)
``ollama``               Local Ollama server (Chat Completions preset)
``azure``                Azure OpenAI (chat or responses, picked by ``extra.api``)
``foundry``              Microsoft Foundry (Claude, GPT, DeepSeek, Grok... by deployment)
``bedrock``              AWS Bedrock ConverseStream (any Bedrock model)
``vercel``               Vercel AI Gateway (Chat Completions preset)
``fake``                 Scripted offline provider for tests
=======================  ======================================================

Palantiri offers only some of these (see :mod:`palantiri.models.catalog`); the
others stay ported so they can come back without new code. Gemini and Gemini
Computer Use live in :mod:`palantiri.models.gemini`.

This package module imports none of the adapters (they pull in optional SDKs);
use :func:`palantiri.models.providers.base.get_provider` to obtain one. It holds the
pieces several adapters share: :class:`ProviderError`, message normalisation,
server-tool routing and ``ModelRequest.extra`` merging.

Usage accounting convention (all adapters): ``Usage.input_tokens`` counts only
*uncached* prompt tokens; prompt tokens served from cache are reported in
``cache_read_tokens`` and tokens written to cache in ``cache_write_tokens``.
The full prompt size is therefore the sum of the three.

Provider-native content that Palantiri does not model (Anthropic compaction and
server-tool blocks, OpenAI reasoning items, ...) travels as
:class:`palantiri.models.types.RawBlock`. Each adapter tags the blocks it creates with a
``raw_tag`` and only replays blocks carrying a tag it accepts; everything else
is silently dropped, so switching providers mid-conversation never sends one
vendor's opaque payload to another.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from typing import Any

from palantiri.models.providers.base import (
    Provider,
    ProviderConfig,
    available_providers,
    get_provider,
    parse_model,
    register_provider,
)
from palantiri.models.providers.pricing import ModelPrice, estimate_cost, price_for, register_price
from palantiri.models.types import (
    ContentBlock,
    Message,
    ModelRequest,
    ThinkingBlock,
    ToolResultBlock,
)

__all__ = [
    "ModelPrice",
    "Provider",
    "ProviderConfig",
    "ProviderError",
    "apply_extra",
    "available_providers",
    "claude_replayable",
    "estimate_cost",
    "get_provider",
    "merge_turns",
    "parse_json_object",
    "parse_model",
    "price_for",
    "register_price",
    "register_provider",
    "requested_effort",
    "select_server_tools",
    "status_is_retryable",
    "system_text",
    "truncated_stream_error",
]

log = logging.getLogger("palantiri.models.providers")


class ProviderError(RuntimeError):
    """A model API call failed.

    Raised by every adapter for transport, authentication, quota and server
    failures (after the SDK's own retries are exhausted). ``retryable`` tells
    callers whether trying the same request again later could succeed (rate
    limits, overload, timeouts, 5xx). Messages never contain credentials.
    """

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status: int | None = None,
        retryable: bool = False,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status
        self.retryable = retryable
        self.code = code

    def __str__(self) -> str:
        head = f"[{self.provider}] " if self.provider else ""
        tail = f" (HTTP {self.status})" if self.status else ""
        return f"{head}{super().__str__()}{tail}"


def status_is_retryable(status: int | None) -> bool:
    """True for HTTP statuses where a later retry may succeed."""
    if status is None:
        return True  # connection-level failure
    return status in (408, 409, 425, 429) or status >= 500


def truncated_stream_error(provider: str, missing: str) -> ProviderError:
    """The error raised when a stream ends before the API said it was finished.

    A connection dropped by a proxy or load balancer looks, to an SDK
    iterator, exactly like a normal end of stream. Adapters therefore track
    the protocol's own terminal event (``missing`` names it) and raise this
    instead of returning a half-built answer as if it were complete: partial
    text or a tool call with cut-off arguments must never reach the agent loop
    as a finished turn. Retrying the whole request is the right recovery.
    """
    return ProviderError(
        f"the response stream ended early (no {missing} received); the reply is incomplete",
        provider=provider,
        retryable=True,
        code="incomplete_stream",
    )


# --------------------------------------------------------------------------- thinking / effort


def claude_replayable(block: ThinkingBlock) -> bool:
    """Whether a thinking block can be sent back to a Claude endpoint.

    Claude only accepts thinking it produced itself, which always carries a
    signature (redacted thinking stores its opaque payload in ``signature``).
    Unsigned thinking (OpenAI summaries, DeepSeek reasoning) is display-only.
    """
    return bool(block.signature)


_BUDGET_TO_EFFORT: tuple[tuple[int, str], ...] = ((4_096, "low"), (16_384, "medium"), (65_536, "high"))


def requested_effort(request: ModelRequest) -> str | None:
    """The effort level a request asks for, on Palantiri's unified scale.

    ``ModelRequest.effort`` wins, then ``reasoning_effort``; a bare
    ``thinking_budget`` is translated to a coarse level for providers that
    only understand effort. Returns one of ``minimal|low|medium|high|xhigh|max``
    or ``None`` when the caller expressed no preference.
    """
    if request.effort:
        return request.effort
    if request.reasoning_effort:
        return request.reasoning_effort
    if request.thinking_budget:
        for ceiling, level in _BUDGET_TO_EFFORT:
            if request.thinking_budget <= ceiling:
                return level
        return "xhigh"
    return None


# --------------------------------------------------------------------------- message helpers


def merge_turns(messages: Iterable[Message]) -> list[tuple[str, list[ContentBlock]]]:
    """Collapse the history into strictly alternating ``(role, blocks)`` turns.

    Adjacent messages with the same role are concatenated (several APIs reject
    back-to-back user or assistant turns). Within a user turn, tool results are
    moved in front of other content, because providers expect the answers to
    the previous turn's tool calls to come first. The transformation is
    deterministic, so identical histories always render identically (which
    keeps prompt caches warm). Turns left without content are dropped.
    """
    turns: list[tuple[str, list[ContentBlock]]] = []
    for msg in messages:
        if not msg.content:
            continue
        if turns and turns[-1][0] == msg.role:
            turns[-1][1].extend(msg.content)
        else:
            turns.append((msg.role, list(msg.content)))
    out: list[tuple[str, list[ContentBlock]]] = []
    for role, blocks in turns:
        if role == "user":
            results = [b for b in blocks if isinstance(b, ToolResultBlock)]
            others = [b for b in blocks if not isinstance(b, ToolResultBlock)]
            blocks = [*results, *others]
        out.append((role, blocks))
    return out


def parse_json_object(raw: str) -> dict[str, Any]:
    """Parse streamed tool-call arguments into a dict, tolerating junk.

    Empty input becomes ``{}``. Anything that is not a JSON object is wrapped
    as ``{"_raw": <text>}`` so the agent loop can surface a useful error to
    the model instead of crashing.
    """
    text = raw.strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        log.debug("tool arguments were not valid JSON (%d chars)", len(text))
        return {"_raw": raw}
    if isinstance(value, dict):
        return value
    return {"_raw": raw}


def system_text(system: Any) -> str:
    """Flatten ``ModelRequest.system`` (a string or text blocks) into one string."""
    if isinstance(system, str):
        return system
    return "\n\n".join(b.text for b in system if getattr(b, "text", ""))


# --------------------------------------------------------------------------- request helpers

_DATED_TOOL_TYPE = re.compile(r"_\d{8}$")


def select_server_tools(tools: Iterable[dict[str, Any]], family: str) -> list[dict[str, Any]]:
    """Pick the provider-hosted tools meant for one API family.

    ``ModelRequest.server_tools`` is shared by every provider, so each entry
    is routed by an optional ``"provider"`` key (stripped before sending) or,
    failing that, by its shape: Anthropic server tools carry a dated type such
    as ``web_search_20260209``; OpenAI hosted tools use bare types such as
    ``web_search`` or ``file_search``. ``family`` is ``"anthropic"`` or
    ``"openai"``.
    """
    picked: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        owner = tool.get("provider")
        if owner is None:
            dated = bool(_DATED_TOOL_TYPE.search(str(tool.get("type", ""))))
            owner = "anthropic" if dated else "openai"
        if owner == family:
            picked.append({k: v for k, v in tool.items() if k != "provider"})
    return picked


def apply_extra(params: dict[str, Any], extra: dict[str, Any], known: frozenset[str]) -> dict[str, Any]:
    """Merge ``ModelRequest.extra`` into SDK call kwargs.

    Keys the SDK method accepts (``known``) are passed as keyword arguments and
    override what the adapter computed; any other key is sent in the JSON body
    via ``extra_body`` so new API fields work before the SDK learns them.
    """
    if not extra:
        return params
    body = dict(params.get("extra_body") or {})
    for key, value in extra.items():
        if key == "extra_body" and isinstance(value, dict):
            body.update(value)
        elif key in known:
            params[key] = value
        else:
            body[key] = value
    if body:
        params["extra_body"] = body
    return params
