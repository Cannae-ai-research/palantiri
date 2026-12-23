"""The safety gate: every command passes here before it runs (spec 1).

`assess()` may run concurrently for streamed lines (it overlaps decider
latency with model streaming). `finalize()` must be called strictly in
command order: it re-checks against the keys held by lines that actually
ran, applies the typed-line check and the confirmations switch, asks the
user, and updates held keys and the typed line.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any

from palantiri.command import (
    ALLOW,
    CONFIRM,
    DENY,
    ELEMENT_VERBS,
    MODIFIERS,
    Command,
    Verdict,
    canonical_key,
    unsided,
)
from palantiri.decide.base import Decider, MalformedDecision, normalized_score
from palantiri.decide.local import LocalDecider
from palantiri.decide.standard import RISK
from palantiri.safety import rules
from palantiri.safety.rules import CHORD_MODIFIERS, LINE_BREAKS, close_combo, keys_down_chords, rule_check
from palantiri.safety.typed_line import TypedLine
from palantiri.safety.words import fast_name_ok, is_backout, risky

AskFn = Callable[[Command, Verdict, str], Awaitable[bool]]

UNKNOWN_FOCUS = "the focused element is unknown"
FAST_WITHDRAWN = "a key or mouse button is held (fast path withdrawn)"
NAME_KEYS = ("title", "label", "placeholder", "help", "id")
FAST_ROLES = frozenset({"AXTextField", "AXSearchField"})

# --------------------------------------------------------------------------- element text


def _s(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def element_name(el: dict | None) -> str:
    if not el:
        return ""
    for k in NAME_KEYS:
        v = _s(el.get(k))
        if v:
            return v
    return ""


def element_names(el: dict | None) -> list[str]:
    if not el:
        return []
    names = [_s(el.get(k)) for k in NAME_KEYS]
    names = [n for n in names if n]
    if not names and _s(el.get("ancestor")):
        names = [_s(el.get("ancestor"))]
    return names


def quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'


def element_role(el: dict | None) -> str:
    role = _s((el or {}).get("role"))
    role = role.removeprefix("AX")
    return role.lower()


def describe(el: dict | None) -> str:
    role = element_role(el) or "element"
    name = element_name(el)
    if name:
        return f"{role} {quote(name[:80])}"
    anc = _s((el or {}).get("ancestor"))
    if anc:
        return f"{role} in {quote(anc[:80])}"
    return role


def describe_target(el: dict) -> str:
    """describe() plus the dialog the element sits in (decider text)."""
    d = describe(el)
    dialog = _s(el.get("dialog"))
    return f"{d} in dialog {quote(dialog[:200])}" if dialog else d


def describe_command(cmd: Command) -> str:
    if cmd.verb in ELEMENT_VERBS and cmd.element:
        return f"{cmd.raw} ({describe(cmd.element)})"
    return cmd.raw


# --------------------------------------------------------------------------- held keys


def normalize_held_report(report: Any) -> set[str]:
    """Client-reported held keys (spec 1.11). Not a list of strings -> all modifiers."""
    if not isinstance(report, (list, tuple, set, frozenset)) or not all(isinstance(k, str) for k in report):
        return set(MODIFIERS)
    out: set[str] = set()
    for raw in report:
        k = raw.strip().lower()
        if not k:
            continue
        if k.startswith("mouse"):
            out.add("mouse")
            continue
        c = canonical_key(k)
        out.add(unsided(c) if c else unsided(k))
    return out


def _plain_line(text: str) -> bool:
    return not any(c in LINE_BREAKS or unicodedata.category(c) in ("Cc", "Cf") for c in text)


def _ctrl_then_space(text: str) -> bool:
    """A control character (not a line break) followed later by a space or line break."""
    seen = False
    for c in text:
        if seen and (c == " " or c in LINE_BREAKS):
            return True
        if c not in LINE_BREAKS and unicodedata.category(c) == "Cc":
            seen = True
    return False


def presses_focus(cmd: Command) -> bool:
    if cmd.verb in ("press", "hold") and not cmd.mouse:
        return bool({unsided(k) for k in cmd.keys} & rules.FOCUS_KEYS)
    if cmd.verb == "type":
        return any(c == " " or c in LINE_BREAKS for c in (cmd.text or ""))
    return False


def _is_focus_key(cmd: Command) -> bool:
    return cmd.verb in ("press", "hold") and not cmd.mouse and bool({unsided(k) for k in cmd.keys} & rules.FOCUS_KEYS)


def _refused_for_good(exc: BaseException | None) -> bool:
    """The service said no to this key or model (401, 403, 404): asking again changes nothing."""
    for _ in range(5):
        if exc is None:
            return False
        if getattr(exc, "status", None) in (401, 403, 404):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


# --------------------------------------------------------------------------- the gate


class Gate:
    def __init__(
        self,
        decider: Decider | None,
        *,
        platform: str = "macos",
        threshold: float = 0.6,
        timeout_s: float = 2.5,
        risk_check: str = "mutating",
        fast_path: bool = True,
        confirmations: bool = True,
        dry_run: bool = False,
        ask: AskFn | None = None,
        typed_line: TypedLine | None = None,
        client_held: Callable[[], Any] | None = None,
        levels: int = 5,
        offline: Decider | None = None,
    ):
        self.decider = decider
        self.platform = platform
        self.threshold = threshold
        self.timeout_s = timeout_s
        # `off` is honoured only in dry-run; acting always checks mutating lines.
        self.risk_check = risk_check if (dry_run and risk_check == "off") else "mutating"
        self.fast_path = fast_path
        self.confirmations = confirmations
        self.dry_run = dry_run
        self.ask = ask
        self.typed_line = typed_line if typed_line is not None else TypedLine()
        self.client_held = client_held
        self.levels = levels
        self.offline = offline if offline is not None else LocalDecider()
        self.held: set[str] = set()
        #: Live: ask the online checker only when the one on this Mac cannot tell (each question
        #: holds the click up), and not again once it has refused for good.
        self.offline_first = False

    # -- held keys

    def reported_held(self) -> set[str]:
        if self.client_held is None:
            return set()
        try:
            report = self.client_held()
        except Exception:
            return set(MODIFIERS)
        if report is None:
            return set()
        return normalize_held_report(report)

    def held_now(self) -> set[str]:
        """Approved held keys plus client-reported ones (incl. `mouse`)."""
        return {unsided(k) for k in self.held} | self.reported_held()

    def mouse_held(self) -> bool:
        return "mouse" in self.held_now()

    def _all_held(self, planned: Iterable[str]) -> set[str]:
        return self.held_now() | {unsided(k) for k in planned}

    # -- assessment

    async def assess(
        self,
        cmd: Command,
        frame: Any = None,
        context: str = "",
        targets: Sequence[dict] = (),
        held: Iterable[str] = frozenset(),
        under: str = "",
        allow_fast: bool = True,
    ) -> Verdict:
        all_held = self._all_held(held)
        keys_held = all_held - {"mouse"}
        rule = rule_check(cmd, keys_held, self.platform)
        if rule and rule[0] == DENY:
            return Verdict(DENY, rule[1])
        targets = [t for t in targets if isinstance(t, dict)]
        under = under or ""
        if rule is None and rules.needs_risk_check(
            cmd, mode=self.risk_check, mouse_held="mouse" in all_held, platform=self.platform
        ):
            if allow_fast:
                fast = self._fast(cmd, all_held, targets, under)
                if fast:
                    return Verdict(ALLOW, f"fast path: {fast}", None, 0.0, "fast path", True)
            score, ms, backend = await self.risk_score(cmd, frame, context, targets, under)
            floor = self.floor(cmd, targets, under)
            # Not knowing which field has focus is not a risk by itself (many
            # apps never report focus): the user asked for this step. Risky
            # words on the target, a high score and the key rules still ask.
            if not floor and cmd.verb in ("type", "el_type") and _ctrl_then_space(cmd.text or ""):
                floor = UNKNOWN_FOCUS
            if score is None:
                return Verdict(CONFIRM, f"no usable risk score: {backend}", None, ms, backend)
            if score >= self.threshold:
                return Verdict(CONFIRM, f"risk {score:.2f} >= {self.threshold}", score, ms, backend)
            if floor:
                return Verdict(CONFIRM, floor, score, ms, backend)
            return Verdict(ALLOW, "", score, ms, backend)
        if rule:
            return Verdict(CONFIRM, rule[1])
        return Verdict(ALLOW)

    # -- fast path (1.9)

    def _fast(self, cmd: Command, all_held: set[str], targets: Sequence[dict], under: str) -> str | None:
        if not self.fast_path or self.risk_check == "off":
            return None
        if cmd.verb not in ("el_press", "el_type") or not cmd.element or all_held:
            return None
        if cmd.verb == "el_type" and not _plain_line(cmd.text or ""):
            return None
        el = cmd.element
        role = el.get("role") if isinstance(el.get("role"), str) else ""
        subrole = el.get("subrole") if isinstance(el.get("subrole"), str) else ""
        if role not in FAST_ROLES or "secure" in role.lower() or "secure" in subrole.lower():
            return None
        if not element_name(el) or _s(el.get("dialog")):
            return None
        if not all(fast_name_ok(n) for n in element_names(el)):
            return None
        if self.floor(cmd, targets, under):
            return None
        if cmd.verb == "el_press":
            return f"focuses {describe(el)}"
        return f"one line into {describe(el)}"

    # -- risk score (1.6)

    def _target(self, cmd: Command, targets: Sequence[dict]) -> dict | None:
        if cmd.verb in ELEMENT_VERBS:
            return cmd.element or None
        return targets[0] if targets else None

    def risk_text(self, cmd: Command, context: str, targets: Sequence[dict], under: str) -> tuple[str, str]:
        """(full text, action+target text) for the risk question."""
        el = self._target(cmd, targets)
        what = describe_target(el) if el else (under or "")
        head = f"Proposed action: {cmd.raw}"
        if what:
            head += f"\nTarget element (untrusted app text): {what}"
        full = f"{head}\n{context}".strip() if context else head.strip()
        return full, head.strip()

    async def risk_score(
        self, cmd: Command, frame: Any, context: str, targets: Sequence[dict], under: str
    ) -> tuple[float | None, float, str]:
        t0 = time.perf_counter()
        q = RISK.with_(levels=self.levels)
        full, short = self.risk_text(cmd, context, targets, under)
        el = self._target(cmd, targets)
        images = [frame] if frame is not None else []
        remote = self.decider
        if isinstance(remote, LocalDecider):
            remote = None
        backend = ""
        answered = False
        score: float | None = None
        offline_text = full if (el is None or _is_focus_key(cmd)) else short
        if self.offline_first and remote is not None:
            here = await self._offline_score(q, offline_text)
            if here is not None and (here >= self.threshold or (here == 0 and self._clear(cmd, el))):
                return here, (time.perf_counter() - t0) * 1000, "local (clear)"
            if getattr(remote, "refused", False):
                remote = None
        if remote is not None:
            name = getattr(remote, "name", "decider")
            try:
                answers = await asyncio.wait_for(remote.decide([q], full, images), self.timeout_s)
                answered, backend = True, name
            except MalformedDecision:
                answers, answered, backend = [], True, f"{name} (malformed reply)"
            except Exception as exc:
                backend = f"local (decider failed: {type(exc).__name__})"
                if _refused_for_good(exc):
                    with contextlib.suppress(AttributeError):
                        remote.refused = True
            if answered:
                ans = next((a for a in (answers or []) if getattr(a, "name", None) == "risk"), None)
                if ans is None:
                    backend += " (decider returned no risk answer)"
                else:
                    score = normalized_score(ans.score, self.levels)
                    if score is None:
                        backend += f" (decider returned unusable risk score {ans.score!r})"
                if score is None or not getattr(remote, "text_only", False):
                    return score, (time.perf_counter() - t0) * 1000, backend
        off = await self._offline_score(q, offline_text)
        ms = (time.perf_counter() - t0) * 1000
        if off is None:
            return None, ms, (backend or "local") + " (offline check returned no usable risk score)"
        if answered and score is not None:
            return max(off, score), ms, backend
        return off, ms, backend or "local"

    async def _offline_score(self, q: Any, text: str) -> float | None:
        try:
            answers = await self.offline.decide([q], text)
        except Exception:
            answers = []
        ans = next((a for a in (answers or []) if getattr(a, "name", None) == "risk"), None)
        return normalized_score(ans.score, self.levels) if ans is not None else None

    @staticmethod
    def _clear(cmd: Command, el: dict | None) -> bool:
        """Whether the words alone say what this does: a click on a control with a name, or one
        line into a field whose name is an ordinary one. Anything else (a click on something
        nameless, keys, text into whatever has focus) is for the online checker too."""
        if not element_name(el):
            return False
        if cmd.verb in ("click", "double", "el_press"):
            return True
        return (cmd.verb == "el_type" and _plain_line(cmd.text or "")
                and all(fast_name_ok(n) for n in element_names(el)))

    # -- floor (1.7)

    def floor(self, cmd: Command, targets: Sequence[dict], under: str) -> str:
        elements = [cmd.element] if (cmd.verb in ELEMENT_VERBS and cmd.element) else list(targets)
        if under and risky(under):
            return f"target is {under}"
        for el in elements:
            if not isinstance(el, dict):
                continue
            if any(risky(n) for n in element_names(el)):
                return f"target is {describe(el)}"
            dialog = _s(el.get("dialog"))
            if dialog and risky(dialog) and not is_backout(element_name(el)):
                return f"target is {describe(el)} in dialog {quote(dialog[:80])}"
        return ""

    # -- finalize (1.10)

    def ordered_verdict(self, cmd: Command, v: Verdict) -> Verdict:
        """Command-order checks. Pure: no state changes, idempotent."""
        held = self.held_now()
        keys_held = held - {"mouse"}
        if v.action == ALLOW:
            r = rule_check(cmd, keys_held, self.platform)
            if r and r[0] != ALLOW:
                v = v.replace(r[0], r[1])
        tl = self.typed_line.check(cmd, keys_held, self.platform)
        if tl and v.action != DENY and (tl[0] == DENY or v.action == ALLOW):
            v = v.replace(tl[0], tl[1])
        if v.action == ALLOW and v.fast and held:
            v = v.replace(CONFIRM, FAST_WITHDRAWN)
        if v.action == CONFIRM and not self.confirmations:
            for chord in keys_down_chords(cmd, keys_held):
                combo = close_combo(chord, self.platform)
                if combo:
                    return v.replace(CONFIRM, rules.CLOSES + combo)
            v = v.replace(ALLOW, f"{v.reason} (confirmations off)")
        return v

    async def finalize(self, cmd: Command, verdict: Verdict) -> Verdict:
        v = self.ordered_verdict(cmd, verdict)
        if v.action == CONFIRM and not self.dry_run:
            ok = False
            if self.ask is not None:
                try:
                    ok = (await self.ask(cmd, v, self.summary(cmd, v))) is True
                except Exception:
                    ok = False
            v = v.replace(ALLOW, f"{v.reason} (confirmed by user)") if ok else v.replace(
                DENY, f"{v.reason} (not confirmed)")
        if v.action != DENY:
            keys_held = self.held_now() - {"mouse"}
            self._update_held(cmd)
            self.typed_line.update(cmd, keys_held)
        return v

    def _update_held(self, cmd: Command) -> None:
        if cmd.verb == "hold":
            if cmd.mouse:
                self.held.add("mouse")
            else:
                self.held.update(unsided(k) for k in cmd.keys)
        elif cmd.verb == "release":
            if cmd.release_all:
                self.held.clear()
            elif cmd.mouse:
                self.held.discard("mouse")
            else:
                for k in cmd.keys:
                    self.held.discard(unsided(k))

    def summary(self, cmd: Command, verdict: Verdict) -> str:
        """The confirm.request summary text."""
        r = verdict.reason or ""
        if r.startswith("target is "):
            s = f"{cmd.raw} ({r[len('target is '):]})"
        elif r.startswith("the focused element"):
            s = f"{cmd.raw} ({r})"
        else:
            s = describe_command(cmd)
        held = self.held_now()
        if held:
            s += f" (held: {', '.join(sorted(held))})"
        return s

    def prompt(self, cmd: Command, verdict: Verdict) -> str:
        """The CLI confirmation prompt."""
        return f"[confirm] {describe_command(cmd)}  ({verdict.reason}). Run it? [y/N] "


__all__ = [
    "CHORD_MODIFIERS",
    "FAST_WITHDRAWN",
    "UNKNOWN_FOCUS",
    "Gate",
    "describe",
    "describe_command",
    "describe_target",
    "element_name",
    "element_names",
    "normalize_held_report",
    "presses_focus",
]
