"""Microsoft Foundry adapter (``foundry:<deployment>``).

One Foundry resource serves models from several vendors. The model part of the
model string is the *deployment name*, and the adapter picks the right route:

* Claude deployments (a name containing ``claude``, or one listed in
  ``extra.claude_deployments``) use Foundry's Anthropic Messages route,
  ``https://<resource>.services.ai.azure.com/anthropic``, through the Anthropic
  SDK's Foundry client;
* every other deployment (GPT, DeepSeek, Grok, Llama, Mistral...) uses the
  OpenAI v1 route, ``https://<resource>.services.ai.azure.com/openai/v1/``,
  with Chat Completions, switching to the Responses API for deployments that
  ask for it (as the Azure OpenAI adapter does).

Settings (provider config ``providers.foundry`` or environment):

==================  ===================================  ========================
Setting             Config field                         Environment fallback
==================  ===================================  ========================
resource            ``azure_endpoint`` or ``base_url``   ``FOUNDRY_ENDPOINT``
API key             ``api_key``                          ``FOUNDRY_API_KEY``
==================  ===================================  ========================

The resource may be given as its address (``https://<resource>.services.ai.azure.com``,
also with ``/anthropic``, ``/openai/v1`` or a ``/api/projects/...`` path, or the
resource's ``openai.azure.com`` / ``cognitiveservices.azure.com`` address) or
just as its name. Without an API key the adapter signs in with Microsoft Entra
ID through ``azure-identity`` when that package is installed.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator
from importlib.util import find_spec
from typing import Any
from urllib.parse import urlsplit

from palantiri.models.providers import ProviderError
from palantiri.models.providers.base import Provider, ProviderConfig, register_provider
from palantiri.models.types import ModelRequest, ProviderEvent

__all__ = ["ENDPOINT_ENV", "KEY_ENV", "FoundryProvider", "foundry_base_url", "is_claude_deployment"]

ENDPOINT_ENV = "FOUNDRY_ENDPOINT"
KEY_ENV = "FOUNDRY_API_KEY"
_CLAUDE_SCOPE = "https://cognitiveservices.azure.com/.default"
_RESOURCE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
_AZURE_HOST_SUFFIXES = (".services.ai.azure.com", ".openai.azure.com", ".cognitiveservices.azure.com")


def foundry_base_url(config: ProviderConfig | None = None) -> str:
    """The resource's ``https://<resource>.services.ai.azure.com`` address (no trailing slash)."""
    cfg = config or ProviderConfig()
    raw = (cfg.azure_endpoint or cfg.base_url or os.environ.get(ENDPOINT_ENV) or "").strip()
    if not raw:
        raise ProviderError(
            f"no Microsoft Foundry resource configured (set {ENDPOINT_ENV} or providers.foundry.azure_endpoint)",
            provider="foundry",
        )
    if "://" not in raw:
        if not _RESOURCE_NAME.match(raw):
            raise ProviderError(f"{raw!r} is not a Foundry resource name or address", provider="foundry")
        return f"https://{raw}.services.ai.azure.com"
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        raise ProviderError("the Foundry address must start with https://", provider="foundry")
    for suffix in _AZURE_HOST_SUFFIXES:
        if host.endswith(suffix):
            # Every route of the resource lives on its services.ai.azure.com host.
            return f"https://{host.removesuffix(suffix)}.services.ai.azure.com"
    # Another host (a gateway or proxy in front of Foundry): keep it, minus a known route suffix.
    path = parts.path.rstrip("/")
    for suffix in ("/anthropic", "/openai/v1", "/openai", "/models"):
        path = path.removesuffix(suffix)
    path = re.sub(r"/api/projects/[^/]+$", "", path)
    port = f":{parts.port}" if parts.port else ""
    return f"https://{host}{port}{path}"


def is_claude_deployment(deployment: str, config: ProviderConfig | None = None) -> bool:
    listed = (config or ProviderConfig()).extra.get("claude_deployments") or []
    return "claude" in deployment.lower() or deployment in {str(d) for d in listed}


def _entra_token_provider(scope: str) -> Any:
    from palantiri.models.providers.azure import _identity_installed

    if not _identity_installed():
        raise ProviderError(
            f"no Microsoft Foundry API key configured (set {KEY_ENV} or providers.foundry.api_key), "
            "and 'azure-identity' is not installed for Entra ID sign-in",
            provider="foundry",
        )
    from azure.identity.aio import (  # pyright: ignore[reportMissingImports] - optional extra
        DefaultAzureCredential,
        get_bearer_token_provider,
    )

    return get_bearer_token_provider(DefaultAzureCredential(), scope)


# --------------------------------------------------------------------- Claude route


def _claude_provider(config: ProviderConfig, **kwargs: Any) -> Provider:
    from palantiri.models.providers.anthropic import AnthropicProvider, MessagesDialect

    class FoundryClaudeProvider(AnthropicProvider):
        """Claude deployments through Foundry's Anthropic Messages route."""

        name = "foundry"
        api_key_env = KEY_ENV
        workspace_env = None  # Foundry keys belong to the resource, not an Anthropic workspace
        # Palantiri's own web tools stand in for Anthropic's hosted ones here.
        dialect = MessagesDialect(
            raw_tag="foundry",
            accepted_raw=frozenset({"foundry"}),
            blocked_server_tools=("web_search", "web_fetch", "code_execution"),
        )

        def _make_client(self) -> Any:
            from anthropic import AsyncAnthropicFoundry

            client_kwargs = self._common_kwargs()
            client_kwargs["base_url"] = f"{foundry_base_url(self.config)}/anthropic"
            api_key = self._api_key()
            if api_key:
                client_kwargs["api_key"] = api_key
            else:
                scope = self.config.extra.get("token_scope") or _CLAUDE_SCOPE
                client_kwargs["azure_ad_token_provider"] = _entra_token_provider(scope)
            return AsyncAnthropicFoundry(**client_kwargs)

    return FoundryClaudeProvider(config, **kwargs)


# --------------------------------------------------------------------- OpenAI v1 route


def _openai_provider(config: ProviderConfig, **kwargs: Any) -> Provider:
    from palantiri.models.providers.azure import AzureChatProvider, AzureResponsesProvider
    from palantiri.models.providers.openai import ResponsesDialect

    class _FoundryV1:
        name = "foundry"
        api_key_env = KEY_ENV

        def endpoint(self) -> str:
            return f"{foundry_base_url(self.config)}/openai/v1"  # type: ignore[attr-defined]

        def api_version(self) -> str:
            return "v1"

    class FoundryResponsesProvider(_FoundryV1, AzureResponsesProvider):
        responses_dialect = ResponsesDialect(raw_tag="foundry", accepted_raw=frozenset({"foundry"}))

    class FoundryChatProvider(_FoundryV1, AzureChatProvider):
        def _responses(self) -> AzureResponsesProvider:
            if self._responses_provider is None:
                self._responses_provider = FoundryResponsesProvider(
                    self.config, client=self._get_client(), token_provider=self._token_provider
                )
            return self._responses_provider

    if str(config.extra.get("api") or "chat").lower() == "responses":
        return FoundryResponsesProvider(config, **kwargs)
    return FoundryChatProvider(config, **kwargs)


# --------------------------------------------------------------------- router


class FoundryProvider(Provider):
    """Sends each request to the Foundry route that serves its deployment."""

    name = "foundry"

    def __init__(self, config: ProviderConfig | None = None, **kwargs: Any) -> None:
        super().__init__(config)
        self._kwargs = kwargs
        self._claude: Provider | None = None
        self._openai: Provider | None = None

    def route(self, deployment: str) -> Provider:
        if is_claude_deployment(deployment, self.config):
            if self._claude is None:
                self._claude = _claude_provider(self.config, **self._kwargs)
            return self._claude
        if self._openai is None:
            self._openai = _openai_provider(self.config, **self._kwargs)
        return self._openai

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        async for event in self.route(request.model).stream(request):
            yield event

    async def aclose(self) -> None:
        for provider in (self._claude, self._openai):
            if provider is not None:
                await provider.aclose()
        self._claude = self._openai = None


if find_spec("openai") is not None or find_spec("anthropic") is not None:
    register_provider("foundry", lambda cfg: FoundryProvider(cfg))
