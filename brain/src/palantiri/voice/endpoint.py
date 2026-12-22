"""Where Palantiri's speech models live: OpenAI, the user's Azure OpenAI resource, or Gemini.

When the provider chosen in the app (PALANTIRI_LIVE_PROVIDER) is Gemini or
Gemini Computer Use, Live mode runs on Gemini Live with GEMINI_API_KEY
(model PALANTIRI_LIVE_MODEL, default gemini-4-live); see `live_vendor`.
Everything else below is the OpenAI protocol.

Live mode (Realtime), spoken replies (speech) and push-to-talk transcription
all use the same OpenAI protocol.

* Live: PALANTIRI_LIVE_ENDPOINT + PALANTIRI_LIVE_API_KEY (an Azure OpenAI /
  AI Foundry resource of its own, deployment PALANTIRI_LIVE_MODEL or
  `live_model`), else the Microsoft Foundry provider's FOUNDRY_ENDPOINT +
  FOUNDRY_API_KEY, else AZURE_OPENAI_ENDPOINT + AZURE_OPENAI_API_KEY, else
  OPENAI_API_KEY.
* Speech and transcription: OPENAI_API_KEY, else the AZURE_OPENAI_* resource.

On Azure the deployment is the one asked for when the resource has it, else
the first whose model name says what it is ("realtime", "tts", "transcribe");
if the deployment list cannot be read, the deployment asked for is used as is.
Azure's v1 API takes the deployment name as `model` and the key in an
`api-key` header; *.openai.azure.com, *.services.ai.azure.com and
*.cognitiveservices.azure.com hosts all serve it under /openai/v1.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

KINDS = {"realtime": "realtime", "tts": "tts", "transcribe": "transcribe"}
OPENAI_DEFAULTS = {"realtime": "gpt-realtime-2.1", "tts": "gpt-4o-mini-tts", "transcribe": "gpt-4o-mini-transcribe"}
TRANSCRIBE_DEFAULT = OPENAI_DEFAULTS["transcribe"]
CACHE_S = 120.0
_cache: dict[str, tuple[float, list[tuple[str, str]]]] = {}

NO_KEY = "Live needs an OpenAI API key. Add it in Settings › Models."
AZURE_NO_REALTIME = ("Your Azure OpenAI resource has no realtime model. Deploy gpt-realtime in Azure AI Foundry, "
                     "then pick it in Settings › Models.")
AZURE_REFUSED = "Azure refused the Live key. Check the Live endpoint and key in Settings › Models."


@dataclass
class Endpoint:
    vendor: str                   # "openai" | "azure"
    base_url: str                 # https://api.openai.com/v1 or https://<res>.openai.azure.com/openai/v1
    model: str                    # model id, or the Azure deployment name
    headers: dict[str, str] = field(repr=False, default_factory=dict)

    @property
    def label(self) -> str:
        return f"{'Azure OpenAI' if self.vendor == 'azure' else 'OpenAI'} {self.model}"


@dataclass
class NoEndpoint:
    reason: str                   # "no_key" | "azure_none" | "azure_auth" | "azure_error"
    vendor: str = ""
    detail: str = ""


GEMINI_PROVIDERS = ("gemini", "gemini-computer-use")
GEMINI_LIVE_DEFAULT = "gemini-4-live"
GEMINI_NO_KEY = "Live with Gemini needs a Google Gemini API key. Add it in Settings › Models."


def live_vendor() -> str:
    """"gemini" when the chosen provider is a Gemini one (Live then runs on Gemini Live), else "openai"."""
    chosen = os.environ.get("PALANTIRI_LIVE_PROVIDER", "").strip().lower()
    return "gemini" if chosen in GEMINI_PROVIDERS else "openai"


def gemini_key() -> str:
    from palantiri.models.gemini import api_key

    return api_key()


def gemini_live_model(config=None) -> str:
    """PALANTIRI_LIVE_MODEL (or `live_model`) when it names a Gemini model, else gemini-4-live.
    A Live model left over from OpenAI or Azure is never sent to Gemini."""
    preferred = live_preferred(config).removeprefix("models/")
    return preferred if preferred.startswith("gemini") else GEMINI_LIVE_DEFAULT


def clear_cache() -> None:
    _cache.clear()


def openai_key(config=None) -> str:
    if config is not None and hasattr(config, "api_key"):
        return config.api_key("openai")
    return os.environ.get("OPENAI_API_KEY", "").strip()


def openai_base(config=None) -> str:
    if config is not None and hasattr(config, "base_url"):
        try:
            return config.base_url("openai") or "https://api.openai.com/v1"
        except ValueError:
            return "https://api.openai.com/v1"
    return "https://api.openai.com/v1"


def live_resource() -> tuple[str, str] | None:
    """(resource root URL, key) from PALANTIRI_LIVE_ENDPOINT / PALANTIRI_LIVE_API_KEY, or None."""
    return azure_resource("PALANTIRI_LIVE_ENDPOINT", "PALANTIRI_LIVE_API_KEY")


def foundry_resource() -> tuple[str, str] | None:
    """(resource root URL, key) from the Microsoft Foundry provider's own
    settings (FOUNDRY_ENDPOINT may be just the resource name), so Live and
    speech reuse the credentials the user already entered for Foundry."""
    endpoint = os.environ.get("FOUNDRY_ENDPOINT", "").strip()
    if endpoint and "://" not in endpoint:
        os.environ["PALANTIRI_FOUNDRY_ROOT"] = f"https://{endpoint}.services.ai.azure.com"
        return azure_resource("PALANTIRI_FOUNDRY_ROOT", "FOUNDRY_API_KEY")
    return azure_resource("FOUNDRY_ENDPOINT", "FOUNDRY_API_KEY")


def azure_resources() -> list[tuple[str, str]]:
    """Every configured Azure OpenAI / Foundry resource. The provider the user
    chose in the app (PALANTIRI_LIVE_PROVIDER) comes first, so Live always
    follows the provider list."""
    chosen = os.environ.get("PALANTIRI_LIVE_PROVIDER", "").strip().lower()
    order = [live_resource, foundry_resource, azure_resource]
    if chosen == "azure":
        order = [live_resource, azure_resource, foundry_resource]
    return [r for r in (f() for f in order) if r is not None]


def azure_resource(endpoint_env: str = "AZURE_OPENAI_ENDPOINT",
                   key_env: str = "AZURE_OPENAI_API_KEY") -> tuple[str, str] | None:
    """(resource root URL, key) from AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY, or None."""
    endpoint = os.environ.get(endpoint_env, "").strip()
    key = os.environ.get(key_env, "").strip()
    if not endpoint or not key:
        return None
    if "://" not in endpoint:
        endpoint = f"https://{endpoint}.openai.azure.com"
    # Accept any address the Azure or Foundry portal shows (resource root,
    # /openai/v1, a Foundry project URL /api/projects/<name>, a playground
    # link): only the scheme and host matter.
    parts = urlsplit(endpoint.strip())
    host = (parts.hostname or "").lower()
    root = f"{parts.scheme}://{parts.netloc}".rstrip("/")
    if parts.scheme != "https" and host not in ("127.0.0.1", "localhost", "::1"):
        return None               # never send the key in the clear
    return root, key


def _cache_rows(root: str, key: str) -> list[tuple[str, str]] | None:
    """The deployments last read for a resource (None if not read lately)."""
    tag = root + "|" + hashlib.sha256(key.encode()).hexdigest()[:16]
    hit = _cache.get(tag)
    return hit[1] if hit is not None else None


async def azure_deployments(root: str, key: str, *, timeout: float = 5.0) -> list[tuple[str, str]]:
    """[(deployment name, model name)] of the resource's succeeded deployments (cached briefly)."""
    tag = root + "|" + hashlib.sha256(key.encode()).hexdigest()[:16]
    hit = _cache.get(tag)
    if hit is not None and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(f"{root}/openai/deployments", params={"api-version": "2022-12-01"},
                                headers={"api-key": key})
    resp.raise_for_status()
    rows = []
    for row in (resp.json() or {}).get("data") or []:
        if isinstance(row, dict) and row.get("id") and row.get("status", "succeeded") == "succeeded":
            rows.append((str(row["id"]), str(row.get("model") or "")))
    _cache[tag] = (time.monotonic(), rows)
    return rows


def pick(rows: list[tuple[str, str]], kind: str, preferred: str = "") -> str | None:
    """The preferred deployment when the resource has it, else the first that fits `kind`."""
    if preferred and any(name == preferred for name, _ in rows):
        return preferred
    word = KINDS[kind]
    for name, model in rows:
        if word in model.lower() or (not model and word in name.lower()):
            return name
    if kind == "realtime":                     # gpt-live-* and other realtime models named otherwise
        from palantiri.live.audiochat import is_realtime

        for name, model in rows:
            if is_realtime(model or name):
                return name
    return None


def _status(exc: BaseException) -> int | None:
    return getattr(getattr(exc, "response", None), "status_code", None)


async def _on_azure(root: str, key: str, kind: str, preferred: str, fallback: str) -> Endpoint | NoEndpoint:
    try:
        rows = await azure_deployments(root, key)
    except Exception as exc:  # noqa: BLE001 - unreadable list: trust the deployment asked for
        status = _status(exc)
        if status in (401, 403):
            return NoEndpoint("azure_auth", "azure", f"HTTP {status}")
        name = preferred or fallback
        if not name:
            return NoEndpoint("azure_error", "azure", f"HTTP {status}" if status else type(exc).__name__)
        return Endpoint("azure", f"{root}/openai/v1", name, {"api-key": key})
    name = pick(rows, kind, preferred)
    if name is None:
        return NoEndpoint("azure_none", "azure")
    return Endpoint("azure", f"{root}/openai/v1", name, {"api-key": key})


def live_preferred(config=None) -> str:
    env = os.environ.get("PALANTIRI_LIVE_MODEL", "").strip()
    return env or (getattr(config, "live_model", "") or "").strip()


async def resolve(kind: str, config=None, preferred: str = "") -> Endpoint | NoEndpoint:
    key = openai_key(config)
    if kind == "realtime":
        preferred = preferred or live_preferred(config)
        if os.environ.get("PALANTIRI_LIVE_PROVIDER", "").strip().lower() == "openai" and key:
            return Endpoint("openai", openai_base(config).rstrip("/"), preferred or OPENAI_DEFAULTS[kind],
                            {"Authorization": f"Bearer {key}"})
        for res in azure_resources():
            return await _on_azure(*res, kind, preferred, OPENAI_DEFAULTS["realtime"])
        if key:
            return Endpoint("openai", openai_base(config).rstrip("/"), preferred or OPENAI_DEFAULTS[kind],
                            {"Authorization": f"Bearer {key}"})
        return NoEndpoint("no_key")
    if key:
        return Endpoint("openai", openai_base(config).rstrip("/"), preferred or OPENAI_DEFAULTS[kind],
                        {"Authorization": f"Bearer {key}"})
    resources = [r for r in (foundry_resource(), azure_resource()) if r is not None]
    if not resources:
        return NoEndpoint("no_key")
    return await _on_azure(*resources[0], kind, preferred, "")


async def realtime_models(config=None) -> tuple[str, list[str]]:
    """(vendor, model ids or deployment names) usable for Live mode, for the app's picker."""
    if live_vendor() == "gemini":
        from palantiri.live.gemini import MODELS
        from palantiri.models.gemini import list_live_models

        if not gemini_key():
            return "gemini", []
        try:
            models = await list_live_models()
        except Exception:  # noqa: BLE001 - offer the known Live models
            models = []
        return "gemini", models or list(MODELS)
    from palantiri.live.audiochat import audio_models

    found = azure_resources()
    res = found[0] if found else None
    # The provider the user chose comes first: with OpenAI chosen (and its key), list OpenAI's.
    if os.environ.get("PALANTIRI_LIVE_PROVIDER", "").strip().lower() == "openai" and openai_key(config):
        res = None
    if res is not None:
        try:
            rows = await azure_deployments(*res)
        except Exception:  # noqa: BLE001 - offer the deployment the user named
            return "azure", [live_preferred(config) or OPENAI_DEFAULTS["realtime"]]
        from palantiri.live.audiochat import is_realtime

        named = [name for name, model in rows if is_realtime(model or name) or is_realtime(name)]
        from palantiri.live.audiochat import realtime_ok

        # A realtime-looking model that refuses the realtime connection is left out.
        checks = await asyncio.gather(*(realtime_ok(f"{res[0]}/openai/v1", {"api-key": res[1]}, n) for n in named),
                                      return_exceptions=True)
        realtime = [n for n, ok in zip(named, checks) if ok is not False]
        # Chat deployments that hear audio natively (e.g. GPT 6.3 Astra) also run Live, turn by turn.
        others = [name for name, model in rows if name not in realtime]
        try:
            hearing = await audio_models(f"{res[0]}/openai/v1", {"api-key": res[1]}, others)
        except Exception:  # noqa: BLE001 - the realtime ones are still offered
            hearing = []
        # Every other chat model runs Live too: the user's words are written down for it.
        from palantiri.live.audiochat import NOT_CHAT

        # A realtime-looking model that refused the realtime connection is no chat model either.
        rest = [n for n, m in rows if n not in named and n not in hearing
                and not any(w in (m or n).lower() for w in NOT_CHAT)]
        return "azure", realtime + hearing + rest
    key = openai_key(config)
    if key:
        base, headers = openai_base(config).rstrip("/"), {"Authorization": f"Bearer {key}"}
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                r = await client.get(f"{base}/models", headers=headers)
            ids = sorted({str(m.get("id")) for m in (r.json().get("data") or []) if isinstance(m, dict)
                          and str(m.get("id", "")).startswith(("gpt-", "o"))}, reverse=True)
        except Exception:  # noqa: BLE001
            ids = []
        from palantiri.live.audiochat import NOT_CHAT, is_realtime, realtime_ok

        # Only models on the user's key. A realtime-looking one is offered only if it accepts a
        # realtime connection (e.g. gpt-live-1.2 does not: it would fail when Live starts).
        named = [m for m in ids if is_realtime(m)]
        checks = await asyncio.gather(*(realtime_ok(base, headers, m) for m in named), return_exceptions=True)
        realtime = [m for m, ok in zip(named, checks) if ok is True
                    and not any(w in m.lower() for w in ("whisper", "translate", "transcribe", "tts"))]
        # Refused by the realtime connection but on the key (gpt-live-1.2): a chat model, run turn by turn.
        refused = [m for m, ok in zip(named, checks) if ok is False
                   and not any(w in m.lower() for w in ("whisper", "translate", "transcribe", "tts"))]
        others = refused + [m for m in ids if m not in named]
        try:
            hearing = await audio_models(base, headers, others)
        except Exception:  # noqa: BLE001
            hearing = []
        rest = [m for m in others if m not in hearing and not any(w in m.lower() for w in NOT_CHAT)][:40]
        return "openai", realtime + hearing + rest
    return "", []


async def live_transcriber(cep: Endpoint, config=None):
    """The best cloud speech-to-text for Live with a model that does not hear audio:
    a transcribe deployment on the resource, OpenAI's gpt-4o-transcribe, else the
    resource's realtime model writing down what was said. None: nothing available."""
    from palantiri.live.audiochat import RealtimeTranscriber, is_realtime
    from palantiri.voice.stt import OpenAICompatibleSTT, WhisperSmallSTT

    # Whisper Small on this Mac first, when the user downloaded it: fast and needs nothing.
    if WhisperSmallSTT.available():
        return WhisperSmallSTT()
    rows: list[tuple[str, str]] = []
    if cep.vendor == "azure":
        try:
            rows = await azure_deployments(cep.base_url.removesuffix("/openai/v1"), cep.headers["api-key"])
        except Exception:  # noqa: BLE001
            rows = []
        best = ("gpt-4o-transcribe", "transcribe", "whisper")
        for want in best:
            name = next((n for n, m in rows if want in (m or n).lower() and "mini" not in (m or n).lower()), None) \
                or next((n for n, m in rows if want in (m or n).lower()), None)
            if name:
                return OpenAICompatibleSTT("azure", name, base_url=cep.base_url, headers=dict(cep.headers))
    key = openai_key(config)
    if key:
        return OpenAICompatibleSTT("openai", "gpt-4o-transcribe", base_url=openai_base(config), key=key)
    realtime = next((n for n, m in rows if is_realtime(m or n) or is_realtime(n)), None)
    if realtime:
        return RealtimeTranscriber(realtime, base_url=cep.base_url, headers=dict(cep.headers))
    return None


NO_TRANSCRIBER = ("Live with this model needs speech to text: deploy gpt-4o-transcribe (or a realtime model) on "
                  "your resource, or add an OpenAI key in Settings › Models.")


def chat_endpoint(config=None) -> Endpoint | None:
    """Where Live's audio-capable chat model runs: the chosen Azure / Foundry resource, else OpenAI."""
    model = live_preferred(config)
    found = azure_resources()
    if found and os.environ.get("PALANTIRI_LIVE_PROVIDER", "").strip().lower() != "openai":
        root, key = found[0]
        return Endpoint("azure", f"{root}/openai/v1", model, {"api-key": key})
    key = openai_key(config)
    if key:
        return Endpoint("openai", openai_base(config).rstrip("/"), model, {"Authorization": f"Bearer {key}"})
    return None


async def azure_transcriber(ep: Endpoint) -> str | None:
    """A transcribe deployment on the Live resource, so the user's words show as text (None: no transcript)."""
    root = ep.base_url.removesuffix("/openai/v1")
    key = ep.headers.get("api-key", "")
    try:
        rows = await azure_deployments(root, key)
    except Exception:  # noqa: BLE001 - Live still works, without the user's transcript
        return None
    return pick(rows, "transcribe")
