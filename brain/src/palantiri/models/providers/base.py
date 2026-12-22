"""Model provider protocol + registry.

Model strings use ``"<provider>:<model>"``, e.g.::

    anthropic:claude-opus-5-5
    openai:gpt-5            (Responses API by default)
    openai-chat:gpt-4.1     (Chat Completions API; also any OpenAI-compatible endpoint)
    azure:my-gpt5-deployment
    bedrock:anthropic.claude-sonnet-4-5-20250929-v1:0
    deepseek:deepseek-chat  (OpenAI-compatible endpoint preset)
    fake:echo               (deterministic test provider)

Only the text before the FIRST colon is the provider; the remainder (which may
itself contain colons, as Bedrock ids do) is the native model id.
"""

from __future__ import annotations

import abc
import os
from collections.abc import AsyncIterator, Callable
from typing import Any

from pydantic import BaseModel, Field

from palantiri.models.types import ModelRequest, ModelResponse, ProviderDone, ProviderEvent


class ProviderConfig(BaseModel):
    """Connection settings for one provider. Secrets default to env vars."""

    api_key: str | None = None
    base_url: str | None = None
    # Azure OpenAI
    azure_endpoint: str | None = None
    api_version: str | None = None
    # AWS Bedrock
    region: str | None = None
    profile: str | None = None
    # Generic
    timeout_s: float = 600.0
    max_retries: int = 3
    default_headers: dict[str, str] = Field(default_factory=dict)
    extra: dict[str, Any] = Field(default_factory=dict)

    def secret(self, env_var: str) -> str | None:
        return self.api_key or os.environ.get(env_var)


class Provider(abc.ABC):
    """A chat model backend. Implementations live in ``palantiri.models.providers.<name>``."""

    name: str = "base"

    def __init__(self, config: ProviderConfig | None = None) -> None:
        self.config = config or ProviderConfig()

    @abc.abstractmethod
    def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        """Yield deltas; the LAST item MUST be :class:`ProviderDone`."""

    async def complete(self, request: ModelRequest) -> ModelResponse:
        final: ModelResponse | None = None
        async for event in self.stream(request):
            if isinstance(event, ProviderDone):
                final = event.response
        if final is None:  # pragma: no cover - contract violation
            raise RuntimeError(f"provider {self.name} stream ended without ProviderDone")
        return final

    async def aclose(self) -> None:
        return None


ProviderFactory = Callable[[ProviderConfig], Provider]
_FACTORIES: dict[str, ProviderFactory] = {}


def register_provider(name: str, factory: ProviderFactory) -> None:
    _FACTORIES[name] = factory


def available_providers() -> list[str]:
    _ensure_builtin()
    return sorted(_FACTORIES)


def parse_model(model: str) -> tuple[str, str]:
    """Split ``"provider:model"``. A bare model id defaults to ``anthropic``."""
    if ":" not in model:
        return "anthropic", model
    provider, _, native = model.partition(":")
    return provider, native


def get_provider(name: str, config: ProviderConfig | None = None) -> Provider:
    _ensure_builtin()
    if name not in _FACTORIES:
        raise KeyError(f"unknown provider {name!r}; available: {', '.join(sorted(_FACTORIES))}")
    return _FACTORIES[name](config or ProviderConfig())


_BUILTIN_LOADED = False


def _ensure_builtin() -> None:
    """Import built-in provider modules lazily; each registers itself on import.

    Missing optional SDKs are tolerated: the provider just won't be available.
    """
    global _BUILTIN_LOADED
    if _BUILTIN_LOADED:
        return
    _BUILTIN_LOADED = True
    import importlib

    for mod in ("fake", "anthropic", "openai", "azure", "foundry", "bedrock"):
        try:
            importlib.import_module(f"palantiri.models.providers.{mod}")
        except ImportError:
            continue
