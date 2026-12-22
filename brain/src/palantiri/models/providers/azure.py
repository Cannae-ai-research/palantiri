"""Azure OpenAI adapter (``azure:<deployment>``).

The model part of the model string is the Azure *deployment name*. Settings
(provider config ``providers.azure`` or environment):

==================  ==============================  =========================================
Setting             Config field                    Environment fallback
==================  ==============================  =========================================
resource endpoint   ``azure_endpoint``              ``AZURE_OPENAI_ENDPOINT``
API key             ``api_key``                     ``AZURE_OPENAI_API_KEY``
API version         ``api_version``                 ``AZURE_OPENAI_API_VERSION``
                                                    (default ``2025-04-01-preview``)
wire API            ``extra.api``                   ``"chat"`` (default) or ``"responses"``
underlying model    ``extra.model``                 used for pricing and reasoning detection
==================  ==============================  =========================================

Without an API key the adapter authenticates with Microsoft Entra ID through
``azure-identity`` (``DefaultAzureCredential``) when that package is
installed; ``extra.token_scope`` overrides the token scope.

``api_version: v1`` selects Azure's version-less v1 API, which is served by
the plain OpenAI client at ``<endpoint>/openai/v1/``. Every other value uses
``AsyncAzureOpenAI`` with that dated ``api-version``.

Request/response conversion is shared with :mod:`palantiri.models.providers.openai`;
only client construction and the RawBlock tag (``"azure"``) differ.
"""

from __future__ import annotations

import inspect
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from importlib.util import find_spec
from typing import Any

from palantiri.models.providers import ProviderError
from palantiri.models.providers.base import Provider, ProviderConfig, register_provider
from palantiri.models.providers.openai import (
    OpenAIChatProvider,
    OpenAIResponsesProvider,
    ResponsesDialect,
    _OpenAIClientMixin,
)
from palantiri.models.types import ModelRequest, ProviderEvent

__all__ = [
    "DEFAULT_API_VERSION",
    "AzureChatProvider",
    "AzureResponsesProvider",
    "make_azure_provider",
]

log = logging.getLogger("palantiri.models.providers.azure")

DEFAULT_API_VERSION = "2025-04-01-preview"
_LEGACY_SCOPE = "https://cognitiveservices.azure.com/.default"
_V1_SCOPE = "https://ai.azure.com/.default"

TokenProvider = Callable[[], "str | Awaitable[str]"]


def _identity_installed() -> bool:
    """Whether ``azure-identity`` can be imported.

    ``find_spec`` on a dotted name imports the parent package first and raises
    when ``azure`` itself is missing, so that case is folded into ``False``.
    """
    try:
        return find_spec("azure.identity") is not None
    except (ImportError, ValueError):
        return False


def _async_token_source(source: TokenProvider, provider: str) -> Callable[[], Awaitable[str]]:
    """Adapt a sync-or-async token callable to the coroutine form ``AsyncOpenAI`` awaits.

    Failures to obtain a token surface as a :class:`ProviderError` naming the
    credential problem instead of an arbitrary credential-library exception.
    """

    async def fetch() -> str:
        try:
            token = source()
            if inspect.isawaitable(token):
                token = await token
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                f"could not obtain an Entra ID token ({exc.__class__.__name__})",
                provider=provider,
                code="credentials",
            ) from exc
        if not isinstance(token, str) or not token:
            raise ProviderError("the Entra ID token provider returned no token", provider=provider)
        return token

    return fetch


class _AzureClientMixin(_OpenAIClientMixin):
    """Builds an Azure-flavoured OpenAI SDK client from Palantiri config."""

    name = "azure"
    api_key_env = "AZURE_OPENAI_API_KEY"

    def __init__(
        self,
        config: ProviderConfig | None = None,
        *,
        http_client: Any | None = None,
        client: Any | None = None,
        token_provider: TokenProvider | None = None,
    ) -> None:
        super().__init__(config, http_client=http_client, client=client)
        self._token_provider = token_provider

    # -- settings ----------------------------------------------------------
    def endpoint(self) -> str:
        endpoint = (
            self.config.azure_endpoint or self.config.base_url or os.environ.get("AZURE_OPENAI_ENDPOINT")
        )
        if not endpoint:
            raise ProviderError(
                "no Azure endpoint configured (set providers.azure.azure_endpoint or AZURE_OPENAI_ENDPOINT)",
                provider=self.name,
            )
        return endpoint.rstrip("/")

    def api_version(self) -> str:
        return self.config.api_version or os.environ.get("AZURE_OPENAI_API_VERSION") or DEFAULT_API_VERSION

    def _uses_v1(self) -> bool:
        return self.api_version().lower() == "v1" or self.endpoint().endswith("/openai/v1")

    def _entra_token_provider(self, scope: str) -> TokenProvider:
        if self._token_provider is not None:
            return self._token_provider
        if not _identity_installed():
            raise ProviderError(
                "no Azure API key configured (set AZURE_OPENAI_API_KEY or providers.azure.api_key), "
                "and 'azure-identity' is not installed for Entra ID authentication",
                provider=self.name,
            )
        from azure.identity.aio import (  # pyright: ignore[reportMissingImports] - optional extra
            DefaultAzureCredential,
            get_bearer_token_provider,
        )

        self._token_provider = get_bearer_token_provider(DefaultAzureCredential(), scope)
        return self._token_provider

    # -- client ------------------------------------------------------------
    def _make_client(self) -> Any:
        api_key = self.config.secret(self.config.extra.get("api_key_env") or self.api_key_env)
        kwargs = self._common_kwargs()
        if self._uses_v1():
            from openai import AsyncOpenAI

            base = self.endpoint()
            if not base.endswith("/openai/v1"):
                base = f"{base}/openai/v1"
            scope = self.config.extra.get("token_scope") or _V1_SCOPE
            credential: Any = api_key or _async_token_source(self._entra_token_provider(scope), self.name)
            return AsyncOpenAI(base_url=f"{base}/", api_key=credential, **kwargs)

        from openai import AsyncAzureOpenAI

        kwargs.update(azure_endpoint=self.endpoint(), api_version=self.api_version())
        if api_key:
            kwargs["api_key"] = api_key
        else:
            scope = self.config.extra.get("token_scope") or _LEGACY_SCOPE
            kwargs["azure_ad_token_provider"] = _async_token_source(
                self._entra_token_provider(scope), self.name
            )
        return AsyncAzureOpenAI(**kwargs)


class AzureResponsesProvider(_AzureClientMixin, OpenAIResponsesProvider):
    """Azure OpenAI through the Responses API (recommended for reasoning models)."""

    responses_dialect = ResponsesDialect(raw_tag="azure", accepted_raw=frozenset({"azure"}))


def _wants_responses_api(exc: ProviderError) -> bool:
    """Azure rejects some Chat Completions requests and asks for ``/responses`` instead."""
    return exc.status == 400 and "/responses" in str(exc)


class AzureChatProvider(_AzureClientMixin, OpenAIChatProvider):
    """Azure OpenAI through Chat Completions (works with every deployment type).

    A deployment that refuses a Chat Completions request and points to the
    Responses API (for example function tools with ``reasoning_effort`` on newer
    reasoning models) is retried through :class:`AzureResponsesProvider`, and
    later requests for that deployment go there directly.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._responses_deployments: set[str] = set()
        self._responses_provider: AzureResponsesProvider | None = None

    def _responses(self) -> AzureResponsesProvider:
        if self._responses_provider is None:
            self._responses_provider = AzureResponsesProvider(
                self.config, client=self._get_client(), token_provider=self._token_provider
            )
        return self._responses_provider

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        if request.model not in self._responses_deployments:
            started = False
            try:
                async for event in super().stream(request):
                    started = True
                    yield event
                return
            except ProviderError as exc:
                if started or not _wants_responses_api(exc):
                    raise
                log.info("Azure deployment %s needs the Responses API; switching to it", request.model)
                self._responses_deployments.add(request.model)
        async for event in self._responses().stream(request):
            yield event


def make_azure_provider(config: ProviderConfig | None = None, **kwargs: Any) -> Provider:
    """Create the Azure adapter selected by ``config.extra['api']``."""
    cfg = config or ProviderConfig()
    api = str(cfg.extra.get("api") or "chat").lower()
    if api == "responses":
        return AzureResponsesProvider(cfg, **kwargs)
    if api != "chat":
        raise ProviderError(f"unknown Azure api {api!r}; use 'chat' or 'responses'", provider="azure")
    return AzureChatProvider(cfg, **kwargs)


if find_spec("openai") is not None:
    register_provider("azure", make_azure_provider)
