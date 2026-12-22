"""The brain's view of a model: messages and screen frames in, plain text out.

Wraps the shared provider adapters so the planner and the decision model can
stream a reply line by line, attach screenshots to the last user turn, and
read timing marks for the six clocks.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Sequence

from palantiri import redact
from palantiri.models import cli_agents
from palantiri.models.catalog import BY_ID
from palantiri.models.providers import ProviderError as _AdapterError
from palantiri.models.providers.base import ProviderConfig, get_provider, parse_model
from palantiri.models.types import ImageBlock, Message as _Msg, ModelRequest, ProviderDone, TextBlock, TextDelta


class ProviderError(RuntimeError):
    """A model call failed. The message never carries a key."""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(redact.redact(message, provider_text=True))
        self.retryable = retryable


class MissingKey(ProviderError):
    def __init__(self, provider_id: str, env: str, message: str | None = None):
        label = BY_ID[provider_id].label if provider_id in BY_ID else provider_id
        super().__init__(message or f"No key for {label}. Add it in Settings > Models, or set {env}.")
        self.provider_id = provider_id
        self.env = env


class MissingTool(MissingKey):
    """An agent CLI provider whose tool is not installed on this Mac."""

    def __init__(self, provider_id: str, message: str):
        super().__init__(provider_id, "", message)


@dataclass(slots=True)
class Message:
    role: str  # system | user | assistant
    content: str


@dataclass(slots=True)
class Image:
    jpeg: bytes
    width: int
    height: int
    label: str = ""


@dataclass
class StreamTiming:
    request_start: float = field(default_factory=time.monotonic)
    headers_at: float | None = None
    first_token_at: float | None = None
    done_at: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


#: Providers served by palantiri.models.gemini instead of a shared adapter.
GEMINI_IDS = ("gemini", "gemini-computer-use")

# Models that answer with points on a 0-1000 grid whatever the prompt says.
_NORM1000 = re.compile(r"(?:^|/)(?:qwen3-vl(?:$|[:\-])|.*gemini)", re.I)


def coordinate_space(provider_id: str, model: str) -> str:
    if provider_id == "gemini-computer-use":
        return "pixels"  # its 0-999 grid is converted to pixels before the lines come out
    if provider_id in ("deepseek", "gemini"):
        return "norm1000"
    if _NORM1000.search(model):
        return "norm1000"
    return "pixels"


def spec_parts(spec: str) -> tuple[str, str]:
    if spec.strip().lower() in ("demo", "demo:"):
        return "demo", "demo"
    bare = spec.strip().rstrip(":").lower()
    if bare in GEMINI_IDS:
        return bare, ""  # Gemini's default model
    if bare in cli_agents.ALL:
        return bare, ""  # an agent CLI with its own default model
    provider_id, model = parse_model(spec.strip())
    return provider_id.strip().lower(), model.strip()


def _provider_config(provider_id: str) -> ProviderConfig:
    cfg = ProviderConfig(timeout_s=60.0, max_retries=1)
    env = os.environ.get(f"PALANTIRI_{provider_id.upper().replace('-', '_')}_BASE_URL", "").strip()
    if env:
        cfg.base_url = env.rstrip("/")
    if provider_id == "bedrock":
        cfg.region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or None
        cfg.profile = os.environ.get("AWS_PROFILE") or None
    return cfg


class PlannerModel:
    """One configured model. Cheap to keep; the SDK client and its TLS
    connections are reused across turns (the warm-connection trick)."""

    supports_images = True

    def __init__(self, spec: str):
        provider_id, model = spec_parts(spec)
        if provider_id not in BY_ID:
            known = ", ".join(sorted(BY_ID))
            raise ValueError(f"unknown provider '{provider_id}'; pick one of: {known}")
        if not model and provider_id in GEMINI_IDS:
            from palantiri.models import gemini

            model = gemini.COMPUTER_USE_MODEL if provider_id == "gemini-computer-use" else gemini.DEFAULT_MODEL
        if not model and provider_id not in ("demo", *cli_agents.ALL):
            raise ValueError(f"provider spec {spec!r} needs a model, e.g. {provider_id}:<model>")
        self.provider_id = provider_id
        self.model = model
        self.name = f"{provider_id}:{model}" if model else provider_id
        self.coordinate_space = coordinate_space(provider_id, model)
        self.timing = StreamTiming()
        self._adapter = None
        self._gemini = None

    def check_key(self) -> None:
        if self.provider_id in cli_agents.ALL:
            try:
                cli_agents.CliAgent(cli_agents.ALL[self.provider_id], self.model).check()
            except cli_agents.CliAgentError as exc:
                raise MissingTool(self.provider_id, str(exc)) from None
            return
        from palantiri.models.catalog import missing_settings

        missing = missing_settings(self.provider_id)
        if missing:
            raise MissingKey(self.provider_id, missing[0].env)

    async def warm(self) -> None:
        """Get ready for the first turn (Codex starts its app-server now). Never raises."""
        if self.provider_id in cli_agents.ALL:
            await cli_agents.CliAgent(cli_agents.ALL[self.provider_id], self.model).warm()

    def _get_adapter(self):
        if self._adapter is None:
            try:
                self._adapter = get_provider(self.provider_id, _provider_config(self.provider_id))
            except KeyError as exc:
                raise ProviderError(f"provider {self.provider_id} is not available in this build ({exc})") from None
        return self._adapter

    def _request(self, messages: Sequence[Message], images: Sequence[Image], max_tokens: int) -> ModelRequest:
        system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
        turns: list[_Msg] = []
        for m in messages:
            if m.role == "system":
                continue
            role = "assistant" if m.role == "assistant" else "user"
            turns.append(_Msg(role=role, content=[TextBlock(text=m.content)] if m.content else []))
        if not turns or turns[-1].role != "user":
            turns.append(_Msg(role="user", content=[]))
        if images:
            blocks = [ImageBlock(media_type="image/jpeg", data=base64.b64encode(i.jpeg).decode()) for i in images]
            turns[-1].content = [*blocks, *turns[-1].content]
        if not turns[-1].content:
            turns[-1].content = [TextBlock(text="(continue)")]
        req = ModelRequest(
            model=self.model,
            system=[TextBlock(text=system, cache=True)] if system else "",
            messages=turns,
            max_tokens=max_tokens,
            prompt_cache=True,
        )
        # A control loop wants the first command fast: least reasoning that works.
        if self.provider_id in ("openai", "azure", "foundry"):
            req.reasoning_effort = "minimal"
        if self.provider_id == "openrouter":
            req.extra = {"reasoning": {"enabled": False}, "usage": {"include": True}}
        if self.provider_id in ("deepseek",):
            req.extra = {"thinking": {"type": "disabled"}}
        return req

    async def stream(
        self,
        messages: Sequence[Message],
        images: Sequence[Image] = (),
        max_tokens: int = 600,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        if self.provider_id == "demo":
            async for piece in _demo_stream(self.timing, images):
                yield piece
            return
        if self.provider_id in cli_agents.ALL:
            async for piece in self._cli_stream(messages, images):
                yield piece
            return
        self.check_key()
        if self.provider_id in GEMINI_IDS:
            async for piece in self._gemini_stream(messages, images, max_tokens):
                yield piece
            return
        adapter = self._get_adapter()
        req = self._request(messages, images, max_tokens)
        timing = self.timing
        try:
            async for event in adapter.stream(req):
                if timing.headers_at is None:
                    timing.headers_at = time.monotonic()
                if isinstance(event, TextDelta):
                    if event.text:
                        if timing.first_token_at is None:
                            timing.first_token_at = time.monotonic()
                        yield event.text
                elif isinstance(event, ProviderDone):
                    usage = event.response.usage
                    timing.input_tokens = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
                    timing.output_tokens = usage.output_tokens
        except _AdapterError as exc:
            raise ProviderError(str(exc), retryable=exc.retryable) from None
        except asyncio.CancelledError:
            raise
        except ProviderError:
            raise
        except Exception as exc:  # SDK errors not mapped by an adapter
            raise ProviderError(f"{self.name}: {type(exc).__name__}: {exc}") from None
        finally:
            timing.done_at = time.monotonic()

    async def _gemini_stream(self, messages: Sequence[Message], images: Sequence[Image],
                             max_tokens: int) -> AsyncIterator[str]:
        """Gemini (text) or Gemini Computer Use, straight over httpx."""
        from palantiri.models import gemini

        if self._gemini is None:
            cls = gemini.GeminiComputerUse if self.provider_id == "gemini-computer-use" else gemini.GeminiChat
            self._gemini = cls(self.model, self.provider_id)
        timing = self.timing
        try:
            async for piece in self._gemini.stream(messages, images, max_tokens, timing):
                yield piece
        except gemini.GeminiError as exc:
            raise ProviderError(f"{self.name}: {exc}", retryable=exc.retryable) from None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"{self.name}: {type(exc).__name__}: {exc}") from None
        finally:
            timing.done_at = time.monotonic()

    async def _cli_stream(self, messages: Sequence[Message], images: Sequence[Image]) -> AsyncIterator[str]:
        """Claude Code, Codex or Pi with the user's own sign-in."""
        timing = self.timing
        system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
        turns = [m for m in messages if m.role != "system"]
        if len(turns) <= 1:
            prompt = turns[0].content if turns else ""
        else:
            # One-shot CLIs get earlier turns as a transcript.
            prompt = "\n\n".join(f"{'Assistant' if m.role == 'assistant' else 'User'}: {m.content}" for m in turns)

        def headers() -> None:
            if timing.headers_at is None:
                timing.headers_at = time.monotonic()

        def first_token() -> None:
            if timing.first_token_at is None:
                timing.first_token_at = time.monotonic()

        agent = cli_agents.CliAgent(cli_agents.ALL[self.provider_id], self.model)
        try:
            async for piece in agent.stream(system, prompt, [(i.jpeg, i.width, i.height) for i in images],
                                            cli_agents._Timing(headers, first_token)):
                yield piece
        except cli_agents.CliAgentError as exc:
            raise ProviderError(str(exc)) from None
        finally:
            timing.done_at = time.monotonic()

    async def complete(self, messages: Sequence[Message], images: Sequence[Image] = (), max_tokens: int = 300) -> str:
        parts = [p async for p in self.stream(messages, images, max_tokens)]
        return "".join(parts)


DEMO_SAY = "This is a dry run: I plan every click and key, and your apps stay untouched."
DEMO_DONE = "Dry run finished. Your apps were not touched."


async def _demo_stream(timing: StreamTiming, images: Sequence[Image]) -> AsyncIterator[str]:
    x, y = 640, 360
    if images:
        last = images[-1]
        if x >= last.width or y >= last.height:
            x, y = last.width // 2, last.height // 2
    script = (
        f'say "{DEMO_SAY}"\n'
        f"move {x} {y}\n"
        f"click {x} {y}\n"
        'type "hello from Palantiri"\n'
        f'done "{DEMO_DONE}"\n'
    )
    timing.headers_at = time.monotonic()
    for i in range(0, len(script), 7):
        if i == 0:
            timing.first_token_at = time.monotonic()
        yield script[i : i + 7]
        await asyncio.sleep(0)
    timing.done_at = time.monotonic()
