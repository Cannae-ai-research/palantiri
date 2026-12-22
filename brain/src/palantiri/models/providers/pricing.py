"""Token prices and cost estimation.

Prices are US dollars per million tokens. They are list prices for the
vendor's own API at the time of writing; resellers (Bedrock, Azure,
OpenRouter) may differ slightly. Costs are therefore *estimates*, good for
budgeting and dashboards, not for invoicing. Unknown models cost ``None``.

Lookup is forgiving about how a model is named: provider prefixes
(``anthropic.``, ``us.anthropic.``, ``openai/``), Bedrock version suffixes
(``-v1:0``), date stamps (``-20250929``, ``-2024-08-06``) and dotted Claude
versions (``claude-sonnet-4.5``) are normalised away, then the longest known
model prefix wins (so ``gpt-4o-mini`` is not billed as ``gpt-4o``).

Add or override entries at runtime with :func:`register_price`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from palantiri.models.types import Usage

__all__ = ["ModelPrice", "canonical_model_id", "estimate_cost", "price_for", "register_price"]


@dataclass(frozen=True)
class ModelPrice:
    """Per-million-token prices for one model.

    ``cache_read`` / ``cache_write`` default to the vendor-typical multipliers
    of the base input price when not given explicitly: Anthropic-style caches
    bill reads at 10% and 5-minute writes at 125%.

    Models whose rates rise with prompt size set ``long_context`` (the rates
    for large prompts) and ``long_context_threshold``: a request whose whole
    prompt (uncached + cache read + cache write tokens) exceeds the threshold
    is billed entirely at the long-context rates.
    """

    input: float
    output: float
    cache_read: float | None = None
    cache_write: float | None = None
    long_context: ModelPrice | None = None
    long_context_threshold: int | None = None

    @property
    def cache_read_rate(self) -> float:
        return self.cache_read if self.cache_read is not None else self.input * 0.1

    @property
    def cache_write_rate(self) -> float:
        return self.cache_write if self.cache_write is not None else self.input * 1.25

    def tier(self, usage: Usage) -> ModelPrice:
        """The rate card that applies to ``usage`` (long-context tier when it is crossed)."""
        if self.long_context is None or self.long_context_threshold is None:
            return self
        prompt = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
        return self.long_context if prompt > self.long_context_threshold else self

    def cost(self, usage: Usage) -> float:
        """Dollar cost of ``usage`` (input_tokens = uncached prompt tokens)."""
        rates = self.tier(usage)
        if rates is not self:
            return rates.cost(usage)
        total = (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_read_tokens * self.cache_read_rate
            + usage.cache_write_tokens * self.cache_write_rate
        )
        return round(total / 1_000_000, 10)


def _openai(inp: float, out: float, cached: float) -> ModelPrice:
    # OpenAI caches automatically: no write premium, discounted reads.
    return ModelPrice(input=inp, output=out, cache_read=cached, cache_write=inp)


def _deepseek(miss: float, hit: float, out: float) -> ModelPrice:
    return ModelPrice(input=miss, output=out, cache_read=hit, cache_write=miss)


_PRICES: dict[str, ModelPrice] = {
    # ---------------------------------------------------------------- Anthropic
    "claude-fable-5-2": ModelPrice(8.0, 40.0, cache_read=0.20, cache_write=10.0),
    "claude-mythos-5-2": ModelPrice(8.0, 40.0, cache_read=0.20, cache_write=10.0),
    "claude-fable-5-1": ModelPrice(10.0, 50.0, cache_read=0.25),
    "claude-mythos-5-1": ModelPrice(10.0, 50.0, cache_read=0.25),
    "claude-fable-5": ModelPrice(10.0, 50.0, cache_read=1.0),
    "claude-mythos-5": ModelPrice(10.0, 50.0, cache_read=1.0),
    "claude-opus-5-5": ModelPrice(4.0, 20.0, cache_read=0.20),
    "claude-opus-5": ModelPrice(5.0, 25.0),
    "claude-opus-4-8": ModelPrice(5.0, 25.0),
    "claude-opus-4-7": ModelPrice(5.0, 25.0),
    "claude-opus-4-6": ModelPrice(5.0, 25.0),
    "claude-opus-4-5": ModelPrice(5.0, 25.0),
    "claude-opus-4-1": ModelPrice(15.0, 75.0),
    "claude-opus-4": ModelPrice(15.0, 75.0),
    "claude-sonnet-5-5": ModelPrice(2.0, 10.0, cache_read=0.10),
    "claude-sonnet-5": ModelPrice(2.0, 10.0),
    "claude-sonnet-4-6": ModelPrice(3.0, 15.0),
    "claude-sonnet-4-5": ModelPrice(3.0, 15.0),
    "claude-sonnet-4": ModelPrice(3.0, 15.0),
    "claude-3-7-sonnet": ModelPrice(3.0, 15.0),
    "claude-haiku-5-5": ModelPrice(
        0.10, 0.50, long_context=ModelPrice(0.50, 2.50), long_context_threshold=100_000
    ),
    "claude-haiku-4-5": ModelPrice(1.0, 5.0),
    "claude-3-5-haiku": ModelPrice(0.80, 4.0),
    # ---------------------------------------------------------------- OpenAI
    "gpt-5": _openai(1.25, 10.0, 0.125),
    "gpt-5.1": _openai(1.25, 10.0, 0.125),
    "gpt-5-codex": _openai(1.25, 10.0, 0.125),
    "gpt-5-pro": ModelPrice(15.0, 120.0, cache_read=15.0, cache_write=15.0),
    "gpt-5-mini": _openai(0.25, 2.0, 0.025),
    "gpt-5-nano": _openai(0.05, 0.40, 0.005),
    "gpt-4.1": _openai(2.0, 8.0, 0.50),
    "gpt-4.1-mini": _openai(0.40, 1.60, 0.10),
    "gpt-4.1-nano": _openai(0.10, 0.40, 0.025),
    "gpt-4o": _openai(2.50, 10.0, 1.25),
    "gpt-4o-mini": _openai(0.15, 0.60, 0.075),
    "o1": _openai(15.0, 60.0, 7.50),
    "o1-mini": _openai(1.10, 4.40, 0.55),
    "o1-pro": ModelPrice(150.0, 600.0, cache_read=150.0, cache_write=150.0),
    "o3": _openai(2.0, 8.0, 0.50),
    "o3-mini": _openai(1.10, 4.40, 0.55),
    "o3-pro": ModelPrice(20.0, 80.0, cache_read=20.0, cache_write=20.0),
    "o4-mini": _openai(1.10, 4.40, 0.275),
    # ---------------------------------------------------------------- DeepSeek
    "deepseek-chat": _deepseek(0.28, 0.028, 0.42),
    "deepseek-reasoner": _deepseek(0.28, 0.028, 0.42),
    "deepseek-v3": _deepseek(0.28, 0.028, 0.42),
    "deepseek-r1": _deepseek(0.55, 0.14, 2.19),
}

# Vendor / region / org prefixes stripped before lookup (longest first).
_PREFIXES = (
    "global.anthropic.",
    "apac.anthropic.",
    "us-gov.anthropic.",
    "us.anthropic.",
    "eu.anthropic.",
    "jp.anthropic.",
    "au.anthropic.",
    "anthropic.",
    "anthropic/",
    "openai/",
    "deepseek/",
    "deepseek.",
    "us.deepseek.",
    "azure/",
)
_SUFFIX_BEDROCK = re.compile(r"-v\d+(?::\d+)?(?::\d+k)?$")
_SUFFIX_DATE = re.compile(r"(?:-\d{8}|-\d{4}-\d{2}-\d{2}|@\d{8})$")
_CLAUDE_DOTTED = re.compile(r"^(claude-[a-z]+-\d+)\.(\d+)")
# OpenRouter routing variants ("vendor/model:nitro") bill like the base model,
# except ":free". Any other ":tag" (Ollama "deepseek-r1:7b", ":latest") names
# a local or self-hosted build, which must not inherit a hosted API price.
_ROUTE_VARIANTS = frozenset({"beta", "nitro", "floor", "online", "extended", "thinking", "exacto"})
_FREE_VARIANT = ":free"
_ROUTE_SUFFIX = re.compile(r":([a-z0-9_-]+)$")
_FREE = ModelPrice(0.0, 0.0, cache_read=0.0, cache_write=0.0)


def canonical_model_id(model: str) -> str:
    """Normalise a provider-specific model id for price lookup."""
    mid = model.strip().lower()
    for prefix in _PREFIXES:
        if mid.startswith(prefix):
            mid = mid[len(prefix) :]
            break
    mid = _SUFFIX_BEDROCK.sub("", mid)
    route = _ROUTE_SUFFIX.search(mid)
    if route and route.group(1) in _ROUTE_VARIANTS:
        mid = mid[: route.start()]
    mid = _SUFFIX_DATE.sub("", mid)
    mid = _CLAUDE_DOTTED.sub(r"\1-\2", mid)
    return mid


def register_price(model: str, price: ModelPrice) -> None:
    """Add or replace the price for ``model`` (and every id it prefixes)."""
    _PRICES[canonical_model_id(model)] = price


def price_for(model: str) -> ModelPrice | None:
    """Return the price entry for ``model`` or ``None`` when unknown."""
    if not model:
        return None
    if model.strip().lower().endswith(_FREE_VARIANT) and "/" in model:
        return _FREE  # OpenRouter's no-cost routes, e.g. "meta-llama/llama-3.3-70b:free"
    mid = canonical_model_id(model)
    if mid in _PRICES:
        return _PRICES[mid]
    best: str | None = None
    for key in _PRICES:
        rest = mid[len(key) :]
        # Only accept variant suffixes ("-mini", "-codex"), never a version
        # continuation ("claude-opus-4" must not price "claude-opus-4-9").
        if not (mid.startswith(key) and len(rest) > 1 and rest[0] == "-" and not rest[1].isdigit()):
            continue
        if best is None or len(key) > len(best):
            best = key
    return _PRICES[best] if best else None


def estimate_cost(model: str, usage: Usage) -> float | None:
    """Estimated dollar cost of ``usage`` on ``model``; ``None`` if unpriced."""
    price = price_for(model)
    return None if price is None else price.cost(usage)
