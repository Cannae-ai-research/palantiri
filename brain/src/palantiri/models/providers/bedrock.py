"""AWS Bedrock adapter using the Converse streaming API (``bedrock:<model-id>``).

Works with every Bedrock chat model (Claude, Nova, Llama, Mistral, DeepSeek,
...). Model ids may be base ids, cross-region inference profiles
(``us.anthropic.claude-sonnet-5-5``) or ARNs. For full Claude feature parity
(server tools, compaction, automatic caching) prefer ``bedrock-claude``, which
speaks the Anthropic Messages API on Bedrock's Mantle endpoint.

Configuration: ``region`` and ``profile`` from the provider config, else the
standard AWS environment (``AWS_REGION`` / ``AWS_DEFAULT_REGION``,
``AWS_PROFILE``, access keys, SSO, instance roles; ``AWS_BEARER_TOKEN_BEDROCK``
API keys are honoured by botocore). ``base_url`` overrides the endpoint.

boto3 is synchronous, so the ConverseStream event stream is consumed on a
daemon worker thread that hands events to the event loop through an
:class:`asyncio.Queue`; cancelling the consumer closes the stream.

Conversion notes
----------------
* Content blocks map to ``text`` / ``image`` (raw bytes) / ``toolUse`` /
  ``toolResult`` (``status`` success|error) / ``reasoningContent`` (text +
  signature, or ``redactedContent`` bytes kept base64 in the signature).
* ``cachePoint`` blocks follow cache-marked text (and, with
  ``prompt_cache``, the system prompt, the tool list and the last message)
  on models with Bedrock prompt caching (Claude, Nova), at most four.
* Claude thinking goes through ``additionalModelRequestFields``: adaptive
  thinking on Claude 4.6+ (effort via ``outputConfig.effort``), a
  ``budget_tokens`` block on older models. Temperature is only sent when the
  caller set it, thinking is off and the model accepts it.
* When the history contains tool calls but the request declares no tools,
  Converse would reject it, so tool traffic is rendered as plain text.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Iterable
from contextlib import aclosing
from dataclasses import dataclass, field
from importlib.util import find_spec
from typing import Any

from palantiri.models.providers import (
    ProviderError,
    claude_replayable,
    merge_turns,
    parse_json_object,
    requested_effort,
    truncated_stream_error,
)
from palantiri.models.providers.anthropic import ClaudeTraits, claude_traits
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
    new_id,
)

__all__ = ["BedrockProvider", "build_converse_params"]

log = logging.getLogger("palantiri.models.providers.bedrock")

_MAX_CACHE_POINTS = 4
_CACHE_POINT: dict[str, Any] = {"cachePoint": {"type": "default"}}
_IMAGE_FORMATS = {"png": "png", "jpeg": "jpeg", "jpg": "jpeg", "gif": "gif", "webp": "webp"}
_MIN_THINKING_BUDGET = 1024
_RETRYABLE_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "InternalServerException",
        "ModelNotReadyException",
        "ModelTimeoutException",
        "ModelStreamErrorException",
        "throttlingException",
        "serviceUnavailableException",
        "internalServerException",
        "modelStreamErrorException",
    }
)


# --------------------------------------------------------------------------- request


@dataclass
class _CachePoints:
    enabled: bool
    used: int = 0

    def take(self) -> bool:
        if not self.enabled or self.used >= _MAX_CACHE_POINTS:
            return False
        self.used += 1
        return True


_UNCACHED_CLAUDE = re.compile(r"claude-(?:v\d|instant|3-(?:haiku|sonnet|opus|5-sonnet))")


def _supports_cache_points(model: str) -> tuple[bool, bool]:
    """Return ``(messages/system caching, tool-list caching)`` support for a model id."""
    lowered = model.lower()
    if claude_traits(model).is_claude:
        cached = _UNCACHED_CLAUDE.search(lowered) is None  # Claude 3 / 3.5 Sonnet predate Bedrock caching
        return cached, cached
    if "amazon.nova" in lowered or ".nova-" in lowered:
        return True, False
    return False, False


def _image_block(block: ImageBlock) -> dict[str, Any] | None:
    fmt = _IMAGE_FORMATS.get(block.media_type.split("/")[-1].lower())
    if fmt is None:
        log.debug("image type %s is not supported by Converse; dropped", block.media_type)
        return None
    try:
        data = base64.b64decode(block.data, validate=False)
    except (binascii.Error, ValueError):
        log.debug("image data is not valid base64; dropped")
        return None
    return {"image": {"format": fmt, "source": {"bytes": data}}}


def _tool_result_block(block: ToolResultBlock) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    for item in block.content:
        if isinstance(item, TextBlock):
            if item.text:
                content.append({"text": item.text})
        else:
            img = _image_block(item)
            if img is not None:
                content.append(img)
    if not content:
        content = [{"text": "The tool failed without output." if block.is_error else "(no output)"}]
    return {
        "toolResult": {
            "toolUseId": block.tool_use_id,
            "content": content,
            "status": "error" if block.is_error else "success",
        }
    }


def _reasoning_block(block: ThinkingBlock) -> dict[str, Any] | None:
    if not claude_replayable(block):
        return None
    if block.redacted:
        try:
            payload = base64.b64decode(block.signature or "")
        except (binascii.Error, ValueError):
            return None
        return {"reasoningContent": {"redactedContent": payload}}
    return {"reasoningContent": {"reasoningText": {"text": block.thinking, "signature": block.signature}}}


def _as_text_turns(blocks: list[ContentBlock]) -> list[ContentBlock]:
    """Render tool calls/results as text (used when the request declares no tools)."""
    out: list[ContentBlock] = []
    for block in blocks:
        if isinstance(block, ToolUseBlock):
            args = json.dumps(block.input, ensure_ascii=False)
            out.append(TextBlock(text=f"[tool call {block.name} id={block.id}] {args}"))
        elif isinstance(block, ToolResultBlock):
            label = "tool error" if block.is_error else "tool result"
            out.append(
                TextBlock(text=f"[{label} for {block.tool_use_id}] {block.text}", cache=_cached(block))
            )
        else:
            out.append(block)
    return out


def _cached(block: ContentBlock) -> bool:
    if isinstance(block, TextBlock):
        return block.cache
    if isinstance(block, ToolResultBlock):
        return any(isinstance(b, TextBlock) and b.cache for b in block.content)
    return False


def converse_messages(
    messages: list[Message], cache: _CachePoints, *, tools_declared: bool, raw_tag: str = "bedrock"
) -> list[dict[str, Any]]:
    """Palantiri messages -> Converse ``messages``."""
    out: list[dict[str, Any]] = []
    for role, blocks in merge_turns(messages):
        if not tools_declared:
            blocks = _as_text_turns(blocks)
        content: list[dict[str, Any]] = []
        for block in blocks:
            item: dict[str, Any] | None
            if isinstance(block, TextBlock):
                item = {"text": block.text} if block.text.strip() else None
            elif isinstance(block, ImageBlock):
                item = _image_block(block) if role == "user" else None
            elif isinstance(block, ToolUseBlock):
                item = {"toolUse": {"toolUseId": block.id, "name": block.name, "input": block.input}}
            elif isinstance(block, ToolResultBlock):
                item = _tool_result_block(block)
            elif isinstance(block, ThinkingBlock):
                item = _reasoning_block(block) if role == "assistant" else None
            elif isinstance(block, RawBlock):
                item = dict(block.data) if block.provider == raw_tag and block.data else None
            else:  # pragma: no cover - exhaustive over ContentBlock
                item = None
            if item is None:
                continue
            content.append(item)
            if _cached(block) and cache.take():
                content.append(dict(_CACHE_POINT))
        if not content:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(content)
        else:
            out.append({"role": role, "content": content})
    return out


def _thinking_fields(
    request: ModelRequest, traits: ClaudeTraits, effort: str | None
) -> tuple[dict[str, Any], int, bool]:
    """Return ``(additionalModelRequestFields, maxTokens, thinking_on)`` for Claude."""
    if not traits.is_claude:
        return {}, request.max_tokens, False
    display = "summarized" if request.show_thinking else "omitted"
    wants_off = request.thinking_budget == 0
    if traits.adaptive_thinking:
        if (
            wants_off
            and traits.disable_thinking in ("disabled", "between_tools")
            and effort not in ("xhigh", "max")
        ):
            return {"thinking": {"type": traits.disable_thinking}}, request.max_tokens, False
        if wants_off and traits.disable_thinking == "omit":
            return {}, request.max_tokens, False
        if traits.thinking_default_on or request.thinking_budget:
            return {"thinking": {"type": "adaptive", "display": display}}, request.max_tokens, True
        return {}, request.max_tokens, False
    if request.thinking_budget:
        budget = max(_MIN_THINKING_BUDGET, request.thinking_budget)
        max_tokens = request.max_tokens if budget < request.max_tokens else budget + request.max_tokens
        return {"thinking": {"type": "enabled", "budget_tokens": budget}}, max_tokens, True
    return {}, request.max_tokens, False


def _history_has_tools(messages: Iterable[Message]) -> bool:
    return any(isinstance(b, ToolUseBlock | ToolResultBlock) for m in messages for b in m.content)


def build_converse_params(request: ModelRequest, *, raw_tag: str = "bedrock") -> dict[str, Any]:
    """Translate a :class:`ModelRequest` into ``converse_stream`` keyword arguments."""
    traits = claude_traits(request.model)
    msg_cache, tool_cache = _supports_cache_points(request.model)
    cache = _CachePoints(enabled=msg_cache)
    params: dict[str, Any] = {"modelId": request.model}

    system: list[dict[str, Any]] = []
    raw_system = [TextBlock(text=request.system)] if isinstance(request.system, str) else request.system
    for tb in raw_system:
        if not tb.text.strip():
            continue
        system.append({"text": tb.text})
        if tb.cache and cache.take():
            system.append(dict(_CACHE_POINT))

    tools_declared = bool(request.tools)
    if not tools_declared and _history_has_tools(request.messages):
        log.debug("history has tool traffic but no tools are declared; rendering it as text")
    messages = converse_messages(request.messages, cache, tools_declared=tools_declared, raw_tag=raw_tag)

    tool_entries: list[dict[str, Any]] = [
        {
            "toolSpec": {
                "name": spec.name,
                "description": spec.description or spec.name,
                "inputSchema": {"json": spec.input_schema},
            }
        }
        for spec in request.tools
    ]

    if request.prompt_cache:
        if tool_entries and tool_cache and cache.take():
            tool_entries.append(dict(_CACHE_POINT))
        if system and "cachePoint" not in system[-1] and cache.take():
            system.append(dict(_CACHE_POINT))
        if messages and "cachePoint" not in messages[-1]["content"][-1] and cache.take():
            messages[-1]["content"].append(dict(_CACHE_POINT))

    if system:
        params["system"] = system
    params["messages"] = messages

    effort = traits.clamp_effort(requested_effort(request)) if traits.is_claude else None
    additional, max_tokens, thinking_on = _thinking_fields(request, traits, effort)

    if tool_entries:
        tool_config: dict[str, Any] = {"tools": tool_entries}
        choice = request.tool_choice
        forced = choice not in ("auto", "none")
        if forced and (thinking_on or (traits.is_claude and not traits.forced_tool_choice)):
            log.debug("tool_choice %r downgraded to auto for %s", choice, request.model)
            choice = "auto"
        if choice == "any":
            tool_config["toolChoice"] = {"any": {}}
        elif choice not in ("auto", "none"):
            tool_config["toolChoice"] = {"tool": {"name": choice}}
        # Converse has no "none" choice; the tools stay declared (they may be
        # referenced by the history) and the model decides.
        params["toolConfig"] = tool_config

    inference: dict[str, Any] = {"maxTokens": max_tokens}
    if request.temperature is not None:
        if thinking_on or (traits.is_claude and not traits.sampling):
            log.debug("temperature ignored for %s", request.model)
        else:
            inference["temperature"] = request.temperature
    if request.stop_sequences:
        inference["stopSequences"] = list(request.stop_sequences)
    params["inferenceConfig"] = inference

    output_config: dict[str, Any] = {}
    if effort:
        output_config["effort"] = effort
    if request.structured_output:
        output_config["textFormat"] = {
            "type": "json_schema",
            "structure": {
                "jsonSchema": {"schema": json.dumps(request.structured_output), "name": "palantiri_output"}
            },
        }
    if output_config:
        params["outputConfig"] = output_config
    if additional:
        params["additionalModelRequestFields"] = additional
    if request.server_tools:
        log.debug(
            "Converse has no provider-hosted tools; ignoring %d server tool(s)", len(request.server_tools)
        )
    return params


_CONVERSE_FIELDS = frozenset(
    {
        "modelId",
        "messages",
        "system",
        "inferenceConfig",
        "toolConfig",
        "guardrailConfig",
        "additionalModelRequestFields",
        "promptVariables",
        "additionalModelResponseFieldPaths",
        "requestMetadata",
        "performanceConfig",
        "serviceTier",
        "outputConfig",
    }
)


def _merge_extra(params: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Top-level Converse fields override; anything else goes to the model's own fields."""
    for key, value in extra.items():
        if key in _CONVERSE_FIELDS:
            if isinstance(value, dict) and isinstance(params.get(key), dict):
                params[key] = {**params[key], **value}
            else:
                params[key] = value
        else:
            params.setdefault("additionalModelRequestFields", {})[key] = value
    return params


# --------------------------------------------------------------------------- response

_STOP_MAP: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "stop_sequence": "stop_sequence",
    "guardrail_intervened": "refusal",
    "content_filtered": "refusal",
    "malformed_model_output": "error",
    "malformed_tool_use": "error",
    "model_context_window_exceeded": "max_tokens",
}


@dataclass
class _Piece:
    kind: str  # text | reasoning | tool_use
    chunks: list[str] = field(default_factory=list)
    signature: str | None = None
    redacted: bytes = b""
    tool_id: str = ""
    tool_name: str = ""


class ConverseStreamAssembler:
    """Turns ConverseStream events (boto3-parsed dicts) into Palantiri deltas + a response."""

    def __init__(self, provider: str = "bedrock") -> None:
        self.provider = provider
        self.pieces: dict[int, _Piece] = {}
        self.usage = Usage()
        self.stop_raw: str | None = None
        self.stopped = False  # saw messageStop
        self.metrics: dict[str, Any] = {}

    def feed(self, event: dict[str, Any]) -> list[ProviderEvent]:
        """Consume one stream event; return the Palantiri deltas it produces."""
        if "contentBlockStart" in event:
            body = event["contentBlockStart"]
            start = body.get("start") or {}
            tool = start.get("toolUse")
            if tool:
                piece = _Piece(
                    "tool_use",
                    tool_id=tool.get("toolUseId") or new_id("tooluse_"),
                    tool_name=tool.get("name", ""),
                )
                self.pieces[int(body.get("contentBlockIndex", 0))] = piece
                return [ToolUseStart(id=piece.tool_id, name=piece.tool_name)]
            return []
        if "contentBlockDelta" in event:
            body = event["contentBlockDelta"]
            idx = int(body.get("contentBlockIndex", 0))
            return self._delta(idx, body.get("delta") or {})
        if "messageStop" in event:
            self.stop_raw = event["messageStop"].get("stopReason")
            self.stopped = True
            return []
        if "metadata" in event:
            meta = event["metadata"]
            usage = meta.get("usage") or {}
            self.usage = Usage(
                input_tokens=int(usage.get("inputTokens") or 0),
                output_tokens=int(usage.get("outputTokens") or 0),
                cache_read_tokens=int(usage.get("cacheReadInputTokens") or 0),
                cache_write_tokens=int(usage.get("cacheWriteInputTokens") or 0),
            )
            self.metrics = dict(meta.get("metrics") or {})
            return []
        for key, body in event.items():
            if key.endswith("Exception"):
                message = (body or {}).get("message") if isinstance(body, dict) else str(body)
                raise ProviderError(
                    message or key, provider=self.provider, code=key, retryable=key in _RETRYABLE_CODES
                )
        return []  # messageStart, contentBlockStop, unknown events

    def _delta(self, idx: int, delta: dict[str, Any]) -> list[ProviderEvent]:
        if "text" in delta:
            piece = self.pieces.setdefault(idx, _Piece("text"))
            text = delta.get("text") or ""
            piece.chunks.append(text)
            return [TextDelta(text=text)] if text else []
        if "toolUse" in delta:
            piece = self.pieces.get(idx)
            if piece is None:  # start event missing: still keep the arguments
                piece = self.pieces.setdefault(idx, _Piece("tool_use", tool_id=new_id("tooluse_")))
            fragment = (delta.get("toolUse") or {}).get("input") or ""
            piece.chunks.append(fragment)
            return [ToolUseDelta(id=piece.tool_id, partial_json=fragment)] if fragment else []
        if "reasoningContent" in delta:
            piece = self.pieces.setdefault(idx, _Piece("reasoning"))
            body = delta.get("reasoningContent") or {}
            if body.get("signature"):
                piece.signature = (piece.signature or "") + body["signature"]
            if body.get("redactedContent"):
                raw = body["redactedContent"]
                piece.redacted += raw if isinstance(raw, bytes | bytearray) else base64.b64decode(raw)
            text = body.get("text") or ""
            if text:
                piece.chunks.append(text)
                return [ThinkingDelta(thinking=text)]
        return []

    def finish(self, requested_model: str) -> ModelResponse:
        """Build the final response; raises if the stream never sent ``messageStop``."""
        if not self.stopped:
            raise truncated_stream_error(self.provider, "messageStop event")
        blocks: list[ContentBlock] = []
        for idx in sorted(self.pieces):
            piece = self.pieces[idx]
            joined = "".join(piece.chunks)
            if piece.kind == "text":
                if joined:
                    blocks.append(TextBlock(text=joined))
            elif piece.kind == "tool_use":
                blocks.append(
                    ToolUseBlock(id=piece.tool_id, name=piece.tool_name, input=parse_json_object(joined))
                )
            elif piece.redacted:
                blocks.append(
                    ThinkingBlock(
                        thinking="", signature=base64.b64encode(piece.redacted).decode(), redacted=True
                    )
                )
            else:
                blocks.append(ThinkingBlock(thinking=joined, signature=piece.signature))
        has_tools = any(isinstance(b, ToolUseBlock) for b in blocks)
        stop = _STOP_MAP.get(self.stop_raw or "", "tool_use" if has_tools else "end_turn")
        self.usage.cost_usd = estimate_cost(requested_model, self.usage)
        raw: dict[str, Any] = {"stop_reason": self.stop_raw}
        if self.metrics:
            raw["metrics"] = self.metrics
        return ModelResponse(
            message=Message(role="assistant", content=blocks),
            stop_reason=stop,
            usage=self.usage,
            model=requested_model,
            raw=raw,
        )


# --------------------------------------------------------------------------- provider


def _wrap_boto_error(exc: BaseException, provider: str) -> ProviderError:
    try:
        from botocore import exceptions as bexc
    except ImportError:  # pragma: no cover - boto3 always ships botocore
        return ProviderError(f"{exc.__class__.__name__}: {exc}", provider=provider)
    if isinstance(exc, bexc.ClientError):
        err = exc.response.get("Error", {}) if isinstance(exc.response, dict) else {}
        meta = exc.response.get("ResponseMetadata", {}) if isinstance(exc.response, dict) else {}
        code = err.get("Code") or exc.__class__.__name__
        status = meta.get("HTTPStatusCode")
        retryable = code in _RETRYABLE_CODES or (isinstance(status, int) and status >= 500)
        return ProviderError(
            err.get("Message") or str(exc), provider=provider, status=status, retryable=retryable, code=code
        )
    if isinstance(exc, bexc.NoCredentialsError | bexc.PartialCredentialsError):
        return ProviderError("no AWS credentials found for Bedrock", provider=provider, code="credentials")
    if isinstance(exc, bexc.NoRegionError):
        return ProviderError(
            "no AWS region configured (set providers.bedrock.region or AWS_REGION)",
            provider=provider,
            code="region",
        )
    if isinstance(exc, bexc.ReadTimeoutError | bexc.ConnectTimeoutError):
        return ProviderError("the request timed out", provider=provider, retryable=True, code="timeout")
    if isinstance(exc, bexc.EndpointConnectionError | bexc.ConnectionClosedError):
        return ProviderError(
            f"connection failed: {exc}", provider=provider, retryable=True, code="connection"
        )
    if isinstance(exc, bexc.BotoCoreError):
        return ProviderError(str(exc), provider=provider)
    return ProviderError(f"{exc.__class__.__name__}: {exc}", provider=provider)


_END = object()


class BedrockProvider(Provider):
    """Streams completions from Bedrock's ConverseStream API.

    A pre-built boto3 ``bedrock-runtime`` client (or any object with a
    compatible ``converse_stream`` method) may be injected via ``client``.
    """

    name = "bedrock"
    raw_tag = "bedrock"

    def __init__(self, config: ProviderConfig | None = None, *, client: Any | None = None) -> None:
        super().__init__(config)
        self._client = client
        self._client_lock = threading.Lock()

    def _make_client(self) -> Any:
        import boto3.session
        from botocore.config import Config

        session = (
            boto3.session.Session(profile_name=self.config.profile)
            if self.config.profile
            else boto3.session.Session()
        )
        retries = {"max_attempts": max(1, self.config.max_retries + 1), "mode": "adaptive"}
        botocfg = Config(read_timeout=self.config.timeout_s, connect_timeout=30, retries=retries)
        kwargs: dict[str, Any] = {"config": botocfg}
        if self.config.region:
            kwargs["region_name"] = self.config.region
        if self.config.base_url:
            kwargs["endpoint_url"] = self.config.base_url
        return session.client("bedrock-runtime", **kwargs)

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is None:
                try:
                    self._client = self._make_client()
                except ImportError as exc:  # pragma: no cover - guarded by registration
                    raise ProviderError(
                        "the 'boto3' package is not installed (pip install 'palantiri[bedrock]')",
                        provider=self.name,
                    ) from exc
                except Exception as exc:
                    raise _wrap_boto_error(exc, self.name) from exc
            return self._client

    def build_params(self, request: ModelRequest) -> dict[str, Any]:
        """The exact keyword arguments sent to ``converse_stream``."""
        return _merge_extra(build_converse_params(request, raw_tag=self.raw_tag), dict(request.extra))

    async def _events(self, params: dict[str, Any]) -> AsyncGenerator[dict[str, Any], None]:
        """Run the blocking ConverseStream call on a worker thread and relay its events."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Any] = asyncio.Queue()
        stop = threading.Event()
        holder: dict[str, Any] = {}

        def post(item: Any) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:  # the loop is gone; nobody is listening any more
                stop.set()

        def shut(stream: Any) -> None:
            close = getattr(stream, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:  # pragma: no cover - best effort cleanup
                    log.debug("error while closing the Bedrock stream", exc_info=True)

        def worker() -> None:
            stream: Any = None
            try:
                response = self._get_client().converse_stream(**params)
                stream = response["stream"] if isinstance(response, dict) else response
                holder["stream"] = stream
                # The consumer may have gone away while the call was in flight;
                # its cleanup ran before the stream existed, so close it here.
                if not stop.is_set():
                    for event in stream:
                        if stop.is_set():
                            break
                        post(event)
            except BaseException as exc:  # noqa: BLE001 - relayed to the consumer thread
                if not stop.is_set():
                    post(exc)
            finally:
                if stop.is_set() and stream is not None:
                    shut(stream)
                post(_END)

        thread = threading.Thread(target=worker, name="palantiri-bedrock-stream", daemon=True)
        thread.start()
        try:
            while True:
                item = await queue.get()
                if item is _END:
                    return
                if isinstance(item, ProviderError):
                    raise item
                if isinstance(item, BaseException):
                    raise _wrap_boto_error(item, self.name) from item
                yield item
        finally:
            stop.set()
            if "stream" in holder:  # otherwise the worker closes it once the call returns
                shut(holder["stream"])

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        params = self.build_params(request)
        assembler = ConverseStreamAssembler(self.name)
        # aclosing() makes an early exit (cancellation, consumer break) close
        # the worker's event stream right away instead of at garbage collection.
        async with aclosing(self._events(params)) as events:
            async for event in events:
                for delta in assembler.feed(event):
                    yield delta
        yield ProviderDone(response=assembler.finish(request.model))


if find_spec("boto3") is not None:
    register_provider("bedrock", lambda cfg: BedrockProvider(cfg))
