"""Scrub secrets out of anything that might be shown or logged."""

from __future__ import annotations

import os
import re

MARK = "[redacted]"
SCAN_LIMIT = 64 * 1024
MIN_SECRET = 8

_extra_env_names: set[str] = set()
_extra_values: set[str] = set()

_SECRET_SUFFIXES = ("_API_KEY", "_KEY", "_TOKEN", "_SECRET")
_KNOWN_KEY_ENVS = {
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "AI_GATEWAY_API_KEY", "OPENAI_COMPATIBLE_API_KEY",
    "DEEPGRAM_API_KEY", "TYPESAFE_API_KEY", "DASHSCOPE_API_KEY", "PALANTIRI_OWNER_TOKEN",
    "PALANTIRI_LIVE_API_KEY", "AZURE_OPENAI_API_KEY", "FOUNDRY_API_KEY",
}

_BEARER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{6,}", re.I)
_AUTH_SCHEMES = (
    "Token|ApiKey|API-Key|OAuth|Digest|Negotiate|Hawk|Mutual|HOBA|MAC|HMAC|AWS4-HMAC-SHA256|SCRAM-SHA-\\d+"
)
_AUTH_KNOWN = re.compile(rf"(authorization\s*[:=]\s*)({_AUTH_SCHEMES})\s+\S+", re.I)
_AUTH_OTHER = re.compile(r"(authorization\s*[:=]\s*)(?!Bearer|Basic|\[redacted\])[^\s,;]+(?:\s+[^\s,;]+)?", re.I)
_URL_CREDS = re.compile(r"(://)[^\s/]*@")
_QUERY_KEY = re.compile(
    r"([?&](?:api[_-]?key|key|token|access[_-]?token|secret|password|sig|signature)=)[^&\s#]+", re.I
)
_KV_KEY = re.compile(
    r"\b((?:api[_-]?key|x-api-key|x-goog-api-key|secret|password|access[_-]?token|token)\s*[:=]\s*[\"']?)"
    r"[^\s\"',;]{6,}",
    re.I,
)
_LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9_\-])(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}")
_B64_TOKEN = re.compile(r"(?<![A-Za-z0-9+/=])(?=[A-Za-z0-9+/]*[+/])[A-Za-z0-9+/]{32,}={0,2}")
_MASKED = re.compile(r"\b[A-Za-z0-9_\-]{2,}\*{4,}[A-Za-z0-9_\-]*")
_SUPPORT_ID = re.compile(r"^(?:req_|gen-|chatcmpl-|msg_|resp_)", re.I)


def register_env(name: str) -> None:
    _extra_env_names.add(name)


def register_value(value: str) -> None:
    if value and len(value) >= MIN_SECRET:
        _extra_values.add(value)


def _secret_values() -> list[str]:
    values = set(_extra_values)
    for name, value in os.environ.items():
        if not value or len(value) < MIN_SECRET:
            continue
        if name in _KNOWN_KEY_ENVS or name in _extra_env_names or name.endswith(_SECRET_SUFFIXES):
            values.add(value)
    return sorted(values, key=len, reverse=True)


def _keep_support_ids(text: str, pattern: re.Pattern[str]) -> str:
    def repl(m: re.Match[str]) -> str:
        token = m.group(0)
        before = text[max(0, m.start() - 24):m.start()].lower()
        if _SUPPORT_ID.match(token) or "request id" in before or "cf-ray" in before or "trace id" in before:
            return token
        return MARK

    return pattern.sub(repl, text)


def redact(text: object, *, provider_text: bool = False, extra: tuple[str, ...] = ()) -> str:
    s = str(text)[:SCAN_LIMIT]
    for value in sorted({*_secret_values(), *(e for e in extra if len(e) >= MIN_SECRET)}, key=len, reverse=True):
        s = s.replace(value, MARK)
    s = _BEARER.sub(lambda m: f"{m.group(1)} {MARK}", s)
    s = _AUTH_KNOWN.sub(lambda m: f"{m.group(1)}{m.group(2)} {MARK}", s)
    s = _AUTH_OTHER.sub(lambda m: f"{m.group(1)}{MARK}", s)
    s = _URL_CREDS.sub(lambda m: f"{m.group(1)}{MARK}@", s)
    s = _QUERY_KEY.sub(lambda m: f"{m.group(1)}{MARK}", s)
    s = _KV_KEY.sub(lambda m: f"{m.group(1)}{MARK}", s)
    if provider_text:
        s = _MASKED.sub(MARK, s)
        s = _keep_support_ids(s, _LONG_TOKEN)
        s = _keep_support_ids(s, _B64_TOKEN)
    return s


def one_line(text: object, limit: int = 300) -> str:
    s = " ".join(redact(text).split())
    return s if len(s) <= limit else s[: limit - 1] + "…"
