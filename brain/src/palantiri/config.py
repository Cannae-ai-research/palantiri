"""Configuration: defaults, then user file, then (restricted) working-directory
file, then PALANTIRI_* environment, then CLI flags. Keys are never stored;
config only names the environment variables that hold them."""

from __future__ import annotations

import dataclasses
import ipaddress
import math
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from palantiri import redact


class ConfigError(ValueError):
    pass


DEFAULT_KEY_ENVS: dict[str, list[str]] = {
    "openai": ["OPENAI_API_KEY"],
    "anthropic": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
    "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    "openrouter": ["OPENROUTER_API_KEY"],
    "deepseek": ["DEEPSEEK_API_KEY"],
    "vercel": ["AI_GATEWAY_API_KEY"],
    "deepgram": ["DEEPGRAM_API_KEY"],
    "typesafe": ["TYPESAFE_API_KEY"],
    "dashscope": ["DASHSCOPE_API_KEY"],
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com",
    "vercel": "https://ai-gateway.vercel.sh/v1",
    "whisper-local": "http://127.0.0.1:8178/v1",
}

VENDOR_NAMES = {
    "openai": "OpenAI", "anthropic": "Anthropic", "gemini": "Google Gemini", "openrouter": "OpenRouter",
    "deepseek": "DeepSeek", "vercel": "Vercel AI Gateway", "deepgram": "Deepgram",
    "typesafe": "TypeSafe", "dashscope": "DashScope",
}

# A ./palantiri.toml may arrive with a cloned repository: it may not reroute
# traffic, change keys, weaken safety or pick where things are written.
UNTRUSTED_KEYS = frozenset({
    "base_urls", "keys", "key_envs", "decider", "allowed_providers", "allowed_deciders", "risk_check",
    "risk_threshold", "risk_timeout_s", "risk_fast_path", "confirmations", "pointer",
    "provider", "stt", "stt_early", "live_provider", "live_model", "data_dir", "runs_dir", "log_sessions", "display",
    "app_notes", "reasoning_effort",
})


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip("[]").lower().rstrip(".")
    if h == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback


@dataclass
class Config:
    # Models
    provider: str = "openrouter:google/gemini-3.1-flash-lite"
    decider: str = "openai:gpt-5-mini"
    dry_run: bool = True
    coordinate_space: str = "auto"
    reasoning_effort: str = ""
    allowed_providers: list[str] = field(default_factory=list)
    allowed_deciders: list[str] = field(default_factory=list)
    # Capture
    max_edge: int = 1280
    fps: float = 4.0
    jpeg_quality: int = 70
    change_threshold: float = 1.5
    heartbeat_s: float = 2.0
    ring_size: int = 8
    display: int = 0
    exclude_bundle_ids: list[str] = field(default_factory=list)
    # Brain
    max_turns: int = 0
    max_seconds: float = 120.0
    max_tokens: int = 600
    frames_per_turn: int = 1
    app_response_timeout_s: float = 1.5
    # Safety
    risk_threshold: float = 0.6
    risk_timeout_s: float = 2.5
    risk_check: str = "mutating"
    risk_fast_path: bool = True
    confirmations: bool = True
    # Voice
    stt: str = "auto"
    stt_language: str = ""
    partial_every_s: float = 1.0
    stt_early: str = "auto"
    tts: str = "auto"                 # auto | openai | off: Palantiri's own spoken voice (OpenAI speech)
    tts_voice: str = "marin"
    tts_speed: float = 1.0
    # Live mode (OpenAI Realtime)
    live_model: str = "gpt-realtime-2.1"
    live_voice: str = "marin"
    live_silence_ms: int = 300
    # Storage
    runs_dir: str = "runs"
    log_sessions: bool = False
    data_dir: str = "~/.palantiri"
    app_notes: bool = True
    # Tables
    key_envs: dict = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_KEY_ENVS.items()})
    base_urls: dict = field(default_factory=lambda: dict(DEFAULT_BASE_URLS))

    # -- keys ---------------------------------------------------------------

    def key_env_names(self, vendor: str) -> list[str]:
        return list(self.key_envs.get(vendor, []))

    def api_key(self, vendor: str) -> str:
        for name in self.key_envs.get(vendor, []):
            value = os.environ.get(name, "")
            if value.strip():
                return value.strip()
        return ""

    def api_key_source(self, vendor: str) -> str | None:
        for name in self.key_envs.get(vendor, []):
            if os.environ.get(name, "").strip():
                return name
        return None

    def set_key_env(self, vendor: str, name: str) -> None:
        names = [n for n in self.key_envs.get(vendor, []) if n != name]
        self.key_envs[vendor] = [name, *names]
        redact.register_env(name)

    # -- endpoints ----------------------------------------------------------

    def base_url_unchecked(self, vendor: str) -> str:
        env = os.environ.get(f"PALANTIRI_{vendor.upper().replace('-', '_')}_BASE_URL", "").strip()
        url = env or self.base_urls.get(vendor) or DEFAULT_BASE_URLS.get(vendor, "")
        return url.rstrip("/")

    def base_url(self, vendor: str) -> str:
        url = self.base_url_unchecked(vendor)
        if not url:
            return url
        try:
            parts = urlsplit(url)
            _ = parts.port
        except ValueError:
            raise ValueError(f"base URL for '{vendor}' is not a valid URL") from None
        if "@" in parts.netloc:
            raise ValueError(f"base URL for '{vendor}' must not contain credentials")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"base URL for '{vendor}' must be an http:// or https:// URL")
        if parts.scheme == "http" and not is_loopback(parts.hostname):
            if os.environ.get("PALANTIRI_ALLOW_CLEARTEXT_BASE_URL") != "1":
                raise ValueError(
                    f"base URL for '{vendor}' would send keys and screenshots unencrypted; use https://, "
                    "an SSH tunnel to a local port, or set PALANTIRI_ALLOW_CLEARTEXT_BASE_URL=1"
                )
        return url

    # -- derived ------------------------------------------------------------

    def turns_for(self, mode: str) -> int:
        if self.max_turns > 0:
            return self.max_turns
        return 10 if mode in ("action", "live") else 6

    def data_path(self) -> Path:
        return Path(os.path.expanduser(self.data_dir))

    def public_dict(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d.pop("base_urls", None)
        return d


_FIELDS = {f.name: f for f in dataclasses.fields(Config)}


def _type_name(default: Any) -> str:
    if isinstance(default, bool):
        return "a boolean"
    if isinstance(default, int):
        return "an integer"
    if isinstance(default, float):
        return "a number"
    if isinstance(default, str):
        return "a string"
    if isinstance(default, list):
        return "a list of strings"
    return "a table"


def _check(key: str, value: Any, default: Any) -> Any:
    ok: bool
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif isinstance(default, float):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        if ok:
            value = float(value)
    elif isinstance(default, str):
        ok = isinstance(value, str)
    elif isinstance(default, list):
        ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
    else:
        ok = isinstance(value, dict)
    if not ok:
        raise ConfigError(f"config '{key}' must be {_type_name(default)}, got {value!r}")
    return value


def _apply_file(cfg: Config, path: Path, trusted: bool) -> None:
    try:
        raw = path.read_bytes().decode("utf-8-sig")
        data = tomllib.loads(raw)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    data = {k.replace("-", "_"): v for k, v in data.items()}
    if not trusted:
        dropped = sorted(k for k in data if k in UNTRUSTED_KEYS)
        if dropped:
            print(
                f"warning: ignoring {', '.join(dropped)} from ./palantiri.toml (a working-directory config "
                "may not change keys, endpoints or safety checks; use the user config or --config)",
                file=sys.stderr,
            )
        for k in dropped:
            data.pop(k)
        if "exclude_bundle_ids" in data:
            extra = _check("exclude_bundle_ids", data.pop("exclude_bundle_ids"), [])
            cfg.exclude_bundle_ids = sorted({*cfg.exclude_bundle_ids, *extra})
    for key, value in data.items():
        if key == "keys":
            if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
                raise ConfigError(f"cannot read config {path}: config 'keys' must be a table of strings")
            for vendor, env in value.items():
                cfg.set_key_env(vendor, env)
            continue
        if key == "base_urls":
            if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
                raise ConfigError(f"cannot read config {path}: config 'base_urls' must be a table of strings")
            cfg.base_urls.update(value)
            continue
        f = _FIELDS.get(key)
        if f is None:
            continue
        default = getattr(Config(), key)
        setattr(cfg, key, _check(key, value, default))


def _apply_env(cfg: Config) -> None:
    for name, f in _FIELDS.items():
        default = getattr(cfg, name)
        if isinstance(default, dict):
            continue
        raw = os.environ.get(f"PALANTIRI_{name.upper()}")
        if raw is None:
            continue
        env = f"PALANTIRI_{name.upper()}"
        if isinstance(default, bool):
            setattr(cfg, name, raw.strip().lower() in ("1", "true", "yes", "on"))
        elif isinstance(default, int):
            try:
                setattr(cfg, name, int(raw))
            except ValueError:
                raise ConfigError(f"{env} must be an integer, got {raw!r}") from None
        elif isinstance(default, float):
            try:
                v = float(raw)
            except ValueError:
                raise ConfigError(f"{env} must be a number, got {raw!r}") from None
            if not math.isfinite(v):
                raise ConfigError(f"{env} must be a finite number, got {raw!r}")
            setattr(cfg, name, v)
        elif isinstance(default, list):
            setattr(cfg, name, [p.strip() for p in raw.split(",") if p.strip()])
        else:
            setattr(cfg, name, raw)


def _validate(cfg: Config) -> None:
    if not cfg.data_dir.strip():
        raise ConfigError("data_dir must not be blank (check PALANTIRI_DATA_DIR and your config)")
    if not cfg.runs_dir.strip():
        raise ConfigError("runs_dir must not be blank (check PALANTIRI_RUNS_DIR and your config)")
    if cfg.ring_size < 1:
        raise ConfigError("ring_size must be 1 or more")
    if cfg.max_turns < 0:
        raise ConfigError("max_turns must be 0 (= the mode's default) or more")
    if cfg.frames_per_turn < 1:
        raise ConfigError("frames_per_turn must be 1 or more")
    cfg.stt_early = cfg.stt_early.strip().lower()
    if cfg.stt_early not in ("auto", "on", "off"):
        raise ConfigError("stt_early must be auto, on or off")
    cfg.tts = (cfg.tts or "auto").strip().lower()
    if cfg.tts not in ("auto", "openai", "off", "none", "system", "fake"):
        raise ConfigError("tts must be auto, openai or off")
    if not cfg.live_model.strip():
        raise ConfigError("live_model must not be blank")
    if not 100 <= cfg.live_silence_ms <= 3000:
        raise ConfigError("live_silence_ms must be between 100 and 3000")
    if not 0.5 <= cfg.tts_speed <= 2.0:
        raise ConfigError("tts_speed must be between 0.5 and 2")


def load(path: str | None = None, overrides: dict[str, Any] | None = None) -> Config:
    cfg = Config()
    if path:
        p = Path(path).expanduser()
        if not p.is_file():
            raise ConfigError(f"cannot read config {p}: no such file")
        _apply_file(cfg, p, trusted=True)
    else:
        user = Path("~/.config/palantiri/config.toml").expanduser()
        if user.is_file():
            _apply_file(cfg, user, trusted=True)
        local = Path("palantiri.toml")
        if local.is_file():
            _apply_file(cfg, local, trusted=False)
    _apply_env(cfg)
    for key, value in (overrides or {}).items():
        if value is not None and key in _FIELDS:
            setattr(cfg, key, value)
    _validate(cfg)
    return cfg
