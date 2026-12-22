"""The providers Palantiri offers, with the settings each one needs.

Cloud APIs, cloud resources (Azure OpenAI, Microsoft Foundry, AWS Bedrock),
agent tools that use the user's own sign-in, and a few extras. Only
providers whose models can read screenshots and drive Palantiri are offered:
no local servers. Environment variable names match Basilisk's where both
apps offer a provider, so a key saved for one Cannae ai app works for the
other. Live mode's realtime models are not planner providers; see
palantiri.voice.endpoint.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Setting:
    env: str
    label: str
    secret: bool = True
    optional: bool = False
    help: str = ""


@dataclass(frozen=True)
class ProviderInfo:
    id: str
    label: str
    settings: tuple[Setting, ...] = ()
    example_model: str = ""
    local: bool = False
    note: str = ""
    # Settings that may be satisfied another way (AWS profiles, Azure login...).
    needs_key: bool = True
    # An agent CLI that uses the user's own sign-in (no key in Palantiri).
    cli: str = ""
    # Where the app lists it: cloud | resource | agent | plus (see GROUPS).
    group: str = "cloud"


_ANTHROPIC = Setting("ANTHROPIC_API_KEY", "Anthropic API key")
_OPENAI = Setting("OPENAI_API_KEY", "OpenAI API key")
_DEEPSEEK = Setting("DEEPSEEK_API_KEY", "DeepSeek API key")
_AWS = (
    Setting("AWS_ACCESS_KEY_ID", "AWS access key id", optional=True,
            help="Or sign in with an AWS profile (aws configure)"),
    Setting("AWS_SECRET_ACCESS_KEY", "AWS secret access key", optional=True),
    Setting("AWS_REGION", "AWS region", secret=False, help="e.g. us-east-1"),
)

_GEMINI = Setting("GEMINI_API_KEY", "Google Gemini API key", help="From Google AI Studio (aistudio.google.com)")

#: Groups, in the order the app shows them.
GROUPS: dict[str, str] = {
    "cloud": "Cloud APIs",
    "resource": "Cloud resources",
    "agent": "Agent tools",
    "plus": "Plus",
}

PROVIDERS: tuple[ProviderInfo, ...] = (
    # Cloud APIs
    ProviderInfo("anthropic", "Anthropic", (_ANTHROPIC,), "claude-haiku-5-5", group="cloud"),
    ProviderInfo("openai", "OpenAI", (_OPENAI,), "gpt-6.1-sol", note="Responses API", group="cloud"),
    ProviderInfo("gemini", "Google Gemini", (_GEMINI,), "gemini-3.1-flash-lite", group="cloud"),
    ProviderInfo("openrouter", "OpenRouter", (Setting("OPENROUTER_API_KEY", "OpenRouter API key"),),
                 "google/gemini-3.1-flash-lite", group="cloud"),
    ProviderInfo("deepseek", "DeepSeek", (_DEEPSEEK,), "deepseek-chat", group="cloud"),
    ProviderInfo("vercel", "Vercel AI Gateway", (Setting("AI_GATEWAY_API_KEY", "Vercel AI Gateway key"),),
                 "anthropic/claude-haiku-5-5", group="cloud"),
    # Cloud resources
    ProviderInfo(
        "azure", "Azure OpenAI",
        (Setting("AZURE_OPENAI_API_KEY", "Azure OpenAI API key", optional=True,
                 help="Or sign in with Azure (az login)"),
         Setting("AZURE_OPENAI_ENDPOINT", "Azure OpenAI endpoint", secret=False,
                 help="https://<resource>.openai.azure.com")),
        "my-deployment", needs_key=False, group="resource",
    ),
    ProviderInfo(
        "foundry", "Microsoft Foundry",
        (Setting("FOUNDRY_API_KEY", "Microsoft Foundry API key"),
         Setting("FOUNDRY_ENDPOINT", "Microsoft Foundry resource", secret=False,
                 help="https://<resource>.services.ai.azure.com, or just the resource name")),
        "my-deployment", group="resource",
    ),
    ProviderInfo("bedrock", "AWS Bedrock", _AWS, "us.anthropic.claude-haiku-5-5", needs_key=False,
                 group="resource"),
    # Agent tools
    ProviderInfo("claude-code", "Claude Code", (), "", needs_key=False, cli="claude",
                 note="Uses your Claude Code sign-in", group="agent"),
    ProviderInfo("codex", "Codex", (), "", needs_key=False, cli="codex",
                 note="Uses your Codex (ChatGPT) sign-in", group="agent"),
    ProviderInfo("pi", "Pi", (), "", needs_key=False, cli="pi",
                 note="Uses the provider you signed in to in Pi", group="agent"),
    # Plus
    ProviderInfo("gemini-computer-use", "Gemini Computer Use", (_GEMINI,), "gemini-3.5-flash-lite",
                 note="Gemini's own computer-use tool", group="plus"),
    ProviderInfo("demo", "Demo (scripted, no key)", (), "demo", local=True, needs_key=False,
                 note="Plans a dry run without any model", group="plus"),
)

BY_ID = {p.id: p for p in PROVIDERS}


#: Other names a setting may be saved under.
ALIASES: dict[str, tuple[str, ...]] = {
    "GEMINI_API_KEY": ("GOOGLE_API_KEY",),
}


def _present(env: str) -> bool:
    return any(os.environ.get(n, "").strip() for n in (env, *ALIASES.get(env, ())))


def missing_settings(provider_id: str) -> list[Setting]:
    """Required settings for a provider that are not in the environment."""
    info = BY_ID.get(provider_id)
    if info is None:
        return []
    return [s for s in info.settings if not s.optional and not _present(s.env)]


def has_credentials(provider_id: str) -> bool:
    info = BY_ID.get(provider_id)
    if info is not None and info.cli:
        from palantiri.models.cli_agents import find_binary

        return find_binary(info.cli) is not None
    return not missing_settings(provider_id)


def as_json() -> list[dict]:
    out = []
    for p in PROVIDERS:
        d = asdict(p)
        d["configured"] = has_credentials(p.id)
        out.append(d)
    return out

