"""Safety gate, hard rules, risk words, typed line and the acting lock.

Names are loaded lazily: `palantiri.decide` imports `safety.words`, and the
gate imports `palantiri.decide`, so an eager import here would be circular.
"""

from importlib import import_module
from typing import Any

_NAMES = {
    "Gate": "gate", "describe": "gate", "describe_command": "gate", "element_name": "gate",
    "element_names": "gate", "normalize_held_report": "gate",
    "ActingLock": "lock", "ActingLockError": "lock",
    "needs_risk_check": "rules", "rule_check": "rules", "text_rules": "rules",
    "TypedLine": "typed_line", "line_after": "typed_line",
    "fast_name_ok": "words", "risky": "words",
}

__all__ = [
    "ActingLock", "ActingLockError", "Gate", "TypedLine", "describe", "describe_command", "element_name",
    "element_names", "fast_name_ok", "line_after", "needs_risk_check", "normalize_held_report", "risky",
    "rule_check", "text_rules",
]


def __getattr__(name: str) -> Any:
    mod = _NAMES.get(name)
    if mod is None:
        raise AttributeError(f"module 'palantiri.safety' has no attribute {name!r}")
    return getattr(import_module(f"palantiri.safety.{mod}"), name)
