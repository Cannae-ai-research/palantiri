"""Find the model providers that work on this Mac right now.

A provider is a *candidate* when its credentials are present (keys in the
environment, an agent CLI installed). Each candidate is then *probed* with a one-word request, in parallel,
so only providers that actually answer are reported. The app uses this to
connect to a working provider automatically.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass

from palantiri.models import cli_agents
from palantiri.models.catalog import BY_ID, PROVIDERS, missing_settings

PROBE_TIMEOUT_S = 25.0
#: Preference when several work: subscriptions the user already signed in to,
#: then saved keys in catalog order.
_CLI_ORDER = ("claude-code", "codex", "pi")


@dataclass
class Found:
    id: str
    label: str
    model: str
    spec: str
    works: bool
    detail: str = ""
    ms: int | None = None


def candidates() -> list[tuple[str, str]]:
    """(provider id, model) pairs whose credentials are present, in preference order."""
    out: list[tuple[str, str]] = []
    for pid in _CLI_ORDER:
        if cli_agents.find_binary(cli_agents.ALL[pid].binary):
            out.append((pid, ""))
    for p in PROVIDERS:
        if p.cli or p.id == "demo":
            continue
        required = [s for s in p.settings if not s.optional]
        # Every required setting present (a key, a region, a server URL).
        if not required or missing_settings(p.id):
            continue
        out.append((p.id, p.example_model))
    return out


async def _probe(pid: str, model: str) -> Found:
    from palantiri.models.planner import Message, PlannerModel

    info = BY_ID[pid]
    spec = f"{pid}:{model}" if model else pid
    start = time.monotonic()
    if pid in ("azure", "foundry"):
        # A cloud resource is connected when its key can list its deployments
        # (the catalogue's example model is only a placeholder name).
        from palantiri.models.listing import _azure_like

        try:
            names = await asyncio.wait_for(_azure_like(pid), PROBE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - any failure means "not usable now"
            return Found(pid, info.label, model, spec, False, str(exc)[:300])
        ms = int((time.monotonic() - start) * 1000)
        first = names[0] if names else model
        return Found(pid, info.label, first, f"{pid}:{first}", True, "", ms)
    try:
        planner = PlannerModel(spec)
        msgs = [Message("system", "Answer with one word."), Message("user", "Reply with OK.")]
        text = await asyncio.wait_for(planner.complete(msgs, max_tokens=16), PROBE_TIMEOUT_S)
        ms = int((time.monotonic() - start) * 1000)
        ok = bool(text.strip())
        return Found(pid, info.label, model, spec, ok, "" if ok else "empty answer", ms)
    except asyncio.TimeoutError:
        return Found(pid, info.label, model, spec, False, f"no answer within {int(PROBE_TIMEOUT_S)} s")
    except Exception as exc:  # any failure means "not usable now"
        return Found(pid, info.label, model, spec, False, str(exc)[:300])


async def detect(only: list[str] | None = None) -> list[Found]:
    pairs = candidates()
    if only:
        pairs = [p for p in pairs if p[0] in only]
    return list(await asyncio.gather(*(_probe(pid, model) for pid, model in pairs)))


def as_json(found: list[Found]) -> str:
    return json.dumps([asdict(f) for f in found], indent=1)
