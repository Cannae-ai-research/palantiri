"""Provider-neutral message and content types.

Every model provider adapter converts to/from these types; every agent runner
(native or external harness) emits events built from them. Keep this module
dependency-free (pydantic only).
"""

from __future__ import annotations

import time
import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


def new_id(prefix: str = "") -> str:
    """Return a short unique id, optionally prefixed (e.g. ``run_``)."""
    return f"{prefix}{uuid.uuid4().hex[:16]}"


def now() -> float:
    return time.time()


# --------------------------------------------------------------------------- content


class TextBlock(BaseModel):
    type: Literal["text"] = "text"
    text: str
    # Provider hint: place a prompt-cache breakpoint after this block.
    cache: bool = False


class ImageBlock(BaseModel):
    type: Literal["image"] = "image"
    media_type: str = "image/png"
    data: str  # base64 (no data: prefix)


class ThinkingBlock(BaseModel):
    type: Literal["thinking"] = "thinking"
    thinking: str
    # Opaque provider signature that must be replayed verbatim (Anthropic / Bedrock).
    signature: str | None = None
    redacted: bool = False


class ToolUseBlock(BaseModel):
    type: Literal["tool_use"] = "tool_use"
    id: str
    name: str
    input: dict[str, Any] = Field(default_factory=dict)


class ToolResultBlock(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str
    content: list[TextBlock | ImageBlock] = Field(default_factory=list)
    is_error: bool = False

    @property
    def text(self) -> str:
        return "".join(b.text for b in self.content if isinstance(b, TextBlock))


class RawBlock(BaseModel):
    """An opaque provider-native block that must be replayed verbatim.

    Used for blocks Palantiri does not model itself: Anthropic compaction blocks,
    server-tool use/results (web_search, web_fetch, code_execution), fallback
    markers, OpenAI reasoning items, etc. The owning provider re-sends ``data``
    unchanged; every other provider drops the block.
    """

    type: Literal["raw"] = "raw"
    provider: str
    data: dict[str, Any] = Field(default_factory=dict)


ContentBlock = Annotated[
    TextBlock | ImageBlock | ThinkingBlock | ToolUseBlock | ToolResultBlock | RawBlock,
    Field(discriminator="type"),
]


class Message(BaseModel):
    """A single conversation turn.

    ``role == "user"`` messages carry text/images and tool results.
    ``role == "assistant"`` messages carry text, thinking and tool uses.
    The system prompt is NOT a message; it lives on :class:`ModelRequest`.
    """

    id: str = Field(default_factory=lambda: new_id("msg_"))
    role: Literal["user", "assistant"]
    content: list[ContentBlock] = Field(default_factory=list)
    # Which agent produced this (assistant) message; informational.
    name: str | None = None
    created_at: float = Field(default_factory=now)

    @classmethod
    def user(cls, text: str) -> Message:
        return cls(role="user", content=[TextBlock(text=text)])

    @classmethod
    def assistant(cls, text: str) -> Message:
        return cls(role="assistant", content=[TextBlock(text=text)])

    @property
    def text(self) -> str:
        return "".join(b.text for b in self.content if isinstance(b, TextBlock))

    @property
    def tool_uses(self) -> list[ToolUseBlock]:
        return [b for b in self.content if isinstance(b, ToolUseBlock)]

    @property
    def tool_results(self) -> list[ToolResultBlock]:
        return [b for b in self.content if isinstance(b, ToolResultBlock)]


# --------------------------------------------------------------------------- usage


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None

    def __add__(self, other: Usage) -> Usage:
        cost = None
        if self.cost_usd is not None or other.cost_usd is not None:
            cost = (self.cost_usd or 0.0) + (other.cost_usd or 0.0)
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cost_usd=cost,
        )


# --------------------------------------------------------------------------- model I/O


class ToolSpec(BaseModel):
    """JSON-schema tool definition sent to a model."""

    name: str
    description: str
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


StopReason = Literal[
    "end_turn", "tool_use", "max_tokens", "stop_sequence", "refusal", "pause_turn", "error", "cancelled"
]


class ModelRequest(BaseModel):
    model: str  # provider-native model id / deployment name (no "provider:" prefix)
    system: str | list[TextBlock] = ""
    messages: list[Message] = Field(default_factory=list)
    tools: list[ToolSpec] = Field(default_factory=list)
    max_tokens: int = 8192
    temperature: float | None = None
    # Extended thinking / reasoning budget. None disables. Providers map it:
    # anthropic/bedrock-claude -> thinking.budget_tokens; openai -> reasoning effort.
    thinking_budget: int | None = None
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    # Effort / depth control (Anthropic output_config.effort; OpenAI reasoning effort).
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    # Whether to return readable thinking summaries (Anthropic thinking.display).
    show_thinking: bool = True
    # JSON schema the final answer must follow (structured outputs). Never
    # implemented via forced tool_choice (rejected by current Claude models).
    structured_output: dict[str, Any] | None = None
    # Provider-hosted tools passed through verbatim (e.g. Anthropic
    # {"type": "web_search_20260209", "name": "web_search"}).
    server_tools: list[dict[str, Any]] = Field(default_factory=list)
    # Ask the provider to compact long context server-side when supported.
    compaction: bool = False
    # NOTE: "any"/specific-tool choices are rejected by current Claude models;
    # providers downgrade them to "auto" for those models.
    tool_choice: Literal["auto", "any", "none"] | str = "auto"
    stop_sequences: list[str] = Field(default_factory=list)
    # Enable automatic prompt caching (system + tools + last message) where supported.
    prompt_cache: bool = True
    # Groups requests that share a prompt prefix (one per chat), so providers that
    # route by key (OpenAI, Azure OpenAI, Foundry) keep each chat's cache together.
    cache_key: str | None = None
    # Free-form provider-specific passthrough (merged into the SDK call kwargs).
    extra: dict[str, Any] = Field(default_factory=dict)


class ModelResponse(BaseModel):
    message: Message
    stop_reason: StopReason = "end_turn"
    usage: Usage = Field(default_factory=Usage)
    model: str = ""
    raw: dict[str, Any] | None = None


# Streaming deltas a provider yields while generating. The final item of every
# provider stream MUST be a ``ProviderDone`` carrying the assembled response.


class TextDelta(BaseModel):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ThinkingDelta(BaseModel):
    type: Literal["thinking_delta"] = "thinking_delta"
    thinking: str


class ToolUseStart(BaseModel):
    type: Literal["tool_use_start"] = "tool_use_start"
    id: str
    name: str


class ToolUseDelta(BaseModel):
    type: Literal["tool_use_delta"] = "tool_use_delta"
    id: str
    partial_json: str


class ProviderDone(BaseModel):
    type: Literal["done"] = "done"
    response: ModelResponse


ProviderEvent = TextDelta | ThinkingDelta | ToolUseStart | ToolUseDelta | ProviderDone


def as_dict(value: Any) -> dict[str, Any]:
    """``value`` when it is a mapping, else an empty dict (for reading loose JSON safely)."""
    return value if isinstance(value, dict) else {}
