"""Which models each provider offers, so nobody has to type a model id.

Live lists come from the user's own credentials (the provider's models
endpoint, Azure/Foundry deployments, Pi's catalogue); when a live list is not
available, suggestions fill in. Listing never calls a model.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from dataclasses import asdict, dataclass, field

import httpx

from palantiri.models import cli_agents

#: Suggestions per provider (shared with Basilisk), newest first.
SUGGESTED: dict[str, list[str]] = {
    "anthropic": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2", "claude-opus-5",
                  "claude-sonnet-5", "claude-opus-4-8", "claude-sonnet-4-6", "claude-haiku-4-5"],
    "openai": ["gpt-6.1-sol", "gpt-6-astra", "gpt-5.6-sol", "gpt-5.5", "gpt-5.4", "gpt-5.1", "gpt-5", "gpt-5-mini",
               "gpt-5-nano", "gpt-5-codex"],
    "bedrock": ["anthropic.claude-opus-5-5", "us.anthropic.claude-sonnet-5-5", "global.anthropic.claude-sonnet-5-5",
                "us.anthropic.claude-haiku-5-5", "anthropic.claude-haiku-4-5-20251001-v1:0", "global.openai.gpt-5.6-sol"],
    "deepseek": ["deepseek-chat", "deepseek-reasoner"],
    "openrouter": ["google/gemini-3.1-flash-lite", "anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5-5",
                   "openai/gpt-6.1-sol"],
    "gemini": ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-4-flash",
               "gemini-4-pro", "gemini-3.1-pro"],
    "gemini-computer-use": ["gemini-3.5-flash-lite", "gemini-4-neon", "gemini-3.5-flash", "gemini-4-flash"],
    "vercel": ["anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5-5", "openai/gpt-6.1-sol",
               "google/gemini-3.1-flash-lite"],
    # Agent CLIs: "" means the tool's own default model.
    "claude-code": ["", "opus", "sonnet", "haiku", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
    "codex": ["", "gpt-6.1-sol", "gpt-5.6-sol", "gpt-5-codex"],
    "pi": ["", "anthropic/claude-sonnet-5-5", "anthropic/claude-opus-5-5", "openai/gpt-6.1-sol"],
    "demo": ["demo"],
}

TIMEOUT = httpx.Timeout(8.0, connect=4.0)


@dataclass
class ModelList:
    provider: str
    models: list[str] = field(default_factory=list)
    source: str = "suggested"      # live | suggested | none
    detail: str = ""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _base(provider: str, default: str) -> str:
    env = _env(f"PALANTIRI_{provider.upper().replace('-', '_')}_BASE_URL")
    return (env or default).rstrip("/")


async def _get_json(url: str, headers: dict[str, str] | None = None, params: dict | None = None) -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        resp = await client.get(url, headers=headers or {}, params=params)
    resp.raise_for_status()
    data = resp.json()
    return data if isinstance(data, dict) else {"data": data}


def _ids(data: dict, key: str = "id") -> list[str]:
    rows = data.get("data") if isinstance(data.get("data"), list) else data.get("models", [])
    return [str(r[key]) for r in rows if isinstance(r, dict) and r.get(key)]


# --------------------------------------------------------------------------- per provider


async def _anthropic() -> list[str]:
    key = _env("ANTHROPIC_API_KEY") or _env("CLAUDE_API_KEY")
    if not key:
        return []
    data = await _get_json(f"{_base('anthropic', 'https://api.anthropic.com/v1')}/models",
                           {"x-api-key": key, "anthropic-version": "2023-06-01"}, {"limit": 100})
    return _ids(data)


async def _openai() -> list[str]:
    key = _env("OPENAI_API_KEY")
    if not key:
        return []
    data = await _get_json(f"{_base('openai', 'https://api.openai.com/v1')}/models", {"authorization": f"Bearer {key}"})
    keep = ("gpt-", "o1", "o3", "o4", "chatgpt", "computer-use")
    drop = ("audio", "realtime", "transcribe", "tts", "image", "search", "embedding", "moderation", "instruct")
    ids = [m for m in _ids(data) if m.startswith(keep) and not any(d in m for d in drop)]
    return sorted(ids, reverse=True)


async def _deepseek() -> list[str]:
    key = _env("DEEPSEEK_API_KEY")
    if not key:
        return []
    data = await _get_json(f"{_base('deepseek', 'https://api.deepseek.com')}/models", {"authorization": f"Bearer {key}"})
    return _ids(data)


async def _openrouter() -> list[str]:
    """Models that read images and call tools (what Palantiri needs); no key required."""
    data = await _get_json(f"{_base('openrouter', 'https://openrouter.ai/api/v1')}/models")
    out = []
    for row in data.get("data") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        arch = row.get("architecture") or {}
        if "image" in (arch.get("input_modalities") or []) and "text" in (arch.get("output_modalities") or ["text"]):
            out.append(str(row["id"]))
    return sorted(out)


async def _vercel() -> list[str]:
    """Gateway language models that read images and call tools."""
    key = _env("AI_GATEWAY_API_KEY")
    if not key:
        return []
    data = await _get_json(f"{_base('vercel', 'https://ai-gateway.vercel.sh/v1')}/models",
                           {"authorization": f"Bearer {key}"})
    out = []
    for row in data.get("data") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        if row.get("type", "language") != "language":
            continue
        tags = {str(t) for t in row.get("tags") or []}
        if {"vision", "tool-use"} <= tags:
            out.append(str(row["id"]))
    return sorted(out)


async def _gemini() -> list[str]:
    from palantiri.models import gemini

    return await gemini.list_models()


async def _azure_like(provider: str) -> list[str]:
    """Deployments of an Azure OpenAI or Microsoft Foundry resource (API key auth)."""
    if provider == "foundry":
        endpoint, key = _env("FOUNDRY_ENDPOINT"), _env("FOUNDRY_API_KEY")
        if endpoint and "://" not in endpoint:
            endpoint = f"https://{endpoint}.services.ai.azure.com"
    else:
        endpoint, key = _env("AZURE_OPENAI_ENDPOINT"), _env("AZURE_OPENAI_API_KEY")
    names: list[str] = []
    configured = _env("AZURE_OPENAI_DEPLOYMENT" if provider == "azure" else "FOUNDRY_DEPLOYMENT")
    if configured:
        names.append(configured)
    if endpoint and key:
        base = endpoint.rstrip("/")
        for suffix in ("/openai/v1", "/openai"):
            base = base.removesuffix(suffix)
        data = await _get_json(f"{base}/openai/deployments", {"api-key": key}, {"api-version": "2022-12-01"})
        for row in data.get("data") or []:
            if isinstance(row, dict) and row.get("id") and row.get("status", "succeeded") == "succeeded":
                kind = f"{row.get('model') or ''} {row['id']}".lower()
                # Typed tasks need a chat model: realtime, speech, transcription,
                # embedding and image deployments belong elsewhere (Live lists
                # its realtime models separately).
                from palantiri.live.audiochat import is_realtime

                if any(word in kind for word in NOT_CHAT) or is_realtime(kind):
                    continue
                names.append(str(row["id"]))
    return list(dict.fromkeys(names))


#: Deployment kinds that cannot plan typed tasks.
NOT_CHAT = ("realtime", "tts", "transcribe", "whisper", "embedding", "dall-e", "image", "audio", "sora")


async def _pi() -> list[str]:
    """`provider/model` ids from `pi --list-models` (no model is called)."""
    binary = cli_agents.find_binary("pi")
    if not binary:
        return []
    proc = await asyncio.create_subprocess_exec(
        binary, "--list-models", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=cli_agents.child_env(), cwd=str(cli_agents.workdir()),
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 15)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return []
    models = []
    for line in out.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] != "provider":
            models.append(f"{parts[0]}/{parts[1]}")
    return [""] + list(dict.fromkeys(models)) if models else []


_LIVE = {
    "anthropic": _anthropic,
    "openai": _openai,
    "deepseek": _deepseek,
    "openrouter": _openrouter,
    "vercel": _vercel,
    "gemini": _gemini,
    "gemini-computer-use": _gemini,
    "azure": lambda: _azure_like("azure"),
    "foundry": lambda: _azure_like("foundry"),
    "pi": _pi,
}


async def list_models(provider: str) -> ModelList:
    if provider == "live":
        # Live mode's realtime models: `detail` says where they run (openai | azure | gemini).
        from palantiri.voice.endpoint import realtime_models

        try:
            vendor, models = await realtime_models()
        except Exception as exc:  # noqa: BLE001
            return ModelList("live", [], "none", str(exc)[:200])
        return ModelList("live", models, "live" if models else "none", vendor)
    suggested = list(SUGGESTED.get(provider, []))
    fetch = _LIVE.get(provider)
    if fetch is None:
        return ModelList(provider, suggested, "suggested" if suggested else "none")
    try:
        live = await fetch()
    except Exception as exc:  # the picker still works with suggestions
        return ModelList(provider, suggested, "suggested" if suggested else "none", str(exc)[:200])
    if not live:
        return ModelList(provider, suggested, "suggested" if suggested else "none")
    # Live first, then any suggestion the live list does not have (but not for
    # deployments: an Azure resource has exactly the deployments it lists).
    if provider in ("azure", "foundry", "pi"):
        return ModelList(provider, live, "live")
    merged = list(dict.fromkeys([*[m for m in suggested if m in live], *live]))
    return ModelList(provider, merged, "live")


async def list_all(providers: list[str]) -> list[ModelList]:
    return list(await asyncio.gather(*(list_models(p) for p in providers)))


def as_json(lists: list[ModelList]) -> str:
    return json.dumps([asdict(m) for m in lists], indent=1)
