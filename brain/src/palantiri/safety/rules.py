"""Hard rules: shortcut combos, line breaks, dangerous shell text and the
self-launch rule. No model is involved.

Linear time is a requirement (spec 1.4.6): the regexes here are anchored on
literals and use possessive quantifiers, and the shell-shaped checks are
single left-to-right scans with precomputed "next occurrence" tables instead
of regexes that could rescan the input from every start position.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Iterable

from palantiri.command import ALLOW, CONFIRM, DENY, MODIFIERS, SAFE_KEYS, Command, unsided

# --------------------------------------------------------------------------- line breaks

LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
_LB_CLASS = "".join(re.escape(c) for c in sorted(LINE_BREAKS))
CHORD_MODIFIERS = frozenset({"cmd", "control", "option"})


def has_line_break(text: str) -> bool:
    return any(c in LINE_BREAKS for c in text)


def char_key(ch: str) -> str:
    if ch in LINE_BREAKS:
        return "return"
    if ch == " ":
        return "space"
    if ch == "\t":
        return "tab"
    return ch.lower()


# --------------------------------------------------------------------------- combos

def _sets(*items: str) -> tuple[frozenset[str], ...]:
    return tuple(frozenset(i.split("+")) for i in items)


_DELETE_MAC = _sets("cmd+delete", "cmd+shift+delete", "cmd+option+delete")
# cmd+w closes one tab or window (cmd+shift+t brings a tab back; apps ask before
# dropping unsaved work), so it runs without a question; quitting a whole app asks.
_CLOSE_MAC = _sets("cmd+q", "cmd+shift+w", "cmd+option+w")
_CLOSE_PC_EXTRA = _sets("cmd+w")
_SEND_MAC = _sets("cmd+return", "cmd+shift+d")
_DELETE_PC = _DELETE_MAC + _sets("shift+forwarddelete")
_CLOSE_PC = _CLOSE_MAC + _CLOSE_PC_EXTRA + _sets("option+f4", "control+f4", "control+w", "control+q")
_SEND_PC = _sets("control+return", "option+s")
_SYSTEM_WIN = _sets("cmd+r", "cmd+l")

DELETES, CLOSES, SENDS, SYSTEM = "deletes: ", "quits or closes: ", "sends: ", "opens Run or locks the PC: "


def combo_table(platform: str) -> list[tuple[str, tuple[frozenset[str], ...]]]:
    if platform == "macos":
        return [(DELETES, _DELETE_MAC), (CLOSES, _CLOSE_MAC), (SENDS, _SEND_MAC)]
    table = [(DELETES, _DELETE_PC), (CLOSES, _CLOSE_PC), (SENDS, _SEND_PC)]
    if platform == "windows":
        table.append((SYSTEM, _SYSTEM_WIN))
    return table


def combo_name(keys: Iterable[str]) -> str:
    return "+".join(sorted(keys))


def combo_check(keys_down: Iterable[str], platform: str = "macos") -> tuple[str, str] | None:
    down = frozenset(unsided(k) for k in keys_down)
    for prefix, sets in combo_table(platform):
        if any(s <= down for s in sets):
            return CONFIRM, prefix + combo_name(down)
    return None


def close_combo(keys_down: Iterable[str], platform: str = "macos") -> str | None:
    down = frozenset(unsided(k) for k in keys_down)
    sets = _CLOSE_MAC if platform == "macos" else _CLOSE_PC
    return combo_name(down) if any(s <= down for s in sets) else None


SAFE_COMBOS_MAC = _sets(
    "cmd+l", "cmd+t", "cmd+f", "cmd+c", "cmd+a", "cmd+z", "cmd+space", "cmd+tab", "cmd+shift+t", "cmd+r",
    "cmd+[", "cmd+]", "cmd+=", "shift+tab", "cmd+shift+tab", "control+tab", "control+shift+tab",
) + (frozenset({"cmd", "+"}), frozenset({"cmd", "-"}))
SAFE_COMBOS_PC = _sets(
    "control+l", "control+t", "control+f", "control+c", "control+a", "control+z", "control+r",
    "control+tab", "control+=", "shift+tab", "option+tab", "control+shift+tab", "control+shift+t",
) + (frozenset({"control", "+"}), frozenset({"control", "-"}))


def safe_combo(keys: Iterable[str], platform: str = "macos") -> bool:
    s = frozenset(unsided(k) for k in keys)
    return s in (SAFE_COMBOS_MAC if platform == "macos" else SAFE_COMBOS_PC)


# --------------------------------------------------------------------------- deny normalisation

_IFS = re.compile(r"\$\{IFS\}|\$IFS")
_BS_NL = re.compile(r"\\\r?\n")
_ANSI_C = re.compile(r"\$'((?:[\w./-]++|\\x[0-9A-Fa-f]{1,2}+|\\[0-7]{1,3}+)*+)'")
_ANSI_PIECE = re.compile(r"\\x([0-9A-Fa-f]{1,2})|\\([0-7]{1,3})|([^\\]+)")
_QUOTED_RUN = re.compile(r"'([\w./-]*+)'|\"([\w./-]*+)\"")
_BS_ALNUM = re.compile(r"\\(?=[^\W_])")
_KEEP = re.compile(r"[\w./-]")


def _decode_ansi(m: re.Match) -> str:
    out: list[str] = []
    for hx, octal, lit in _ANSI_PIECE.findall(m.group(1)):
        if lit:
            out.append(lit)
            continue
        cp = int(hx, 16) if hx else int(octal, 8)
        if cp == 0:
            break
        ch = chr(cp)
        out.append(ch if _KEEP.fullmatch(ch) else "_")
    return "".join(out)


def deny_normalize(text: str) -> str:
    """The reading the Unix deny check sees (spec 1.4.3)."""
    t = _IFS.sub(" ", text)
    t = _BS_NL.sub(" ", t)
    t = _ANSI_C.sub(_decode_ansi, t)
    t = _QUOTED_RUN.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(2), t)
    return _BS_ALNUM.sub("", t)


_CONTINUATION = re.compile(r"\\(?:\r\n|[" + _LB_CLASS + "])")


def join_continuations(text: str) -> str:
    """Backslash + line break removed with nothing in between (spec 1.4.4)."""
    return _CONTINUATION.sub("", text)


# --------------------------------------------------------------------------- unix deny: simple patterns

_SIMPLE_DENY = re.compile(
    r"\bsudo\b|\bmkfs\b|\bdd\s++if=|:\(\)\s*+\{|\bdiskutil\s++erase|\bcsrutil\s++disable", re.IGNORECASE
)
_RM = re.compile(r"\brm\s++-([a-z]++)", re.IGNORECASE)

SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "ash", "csh", "tcsh", "mksh", "yash", "fish")
_SHELL_START = re.compile(r"(?:" + "|".join(SHELLS) + r")(?!\w)")
_SHELL_WORD = re.compile(r"(?<!\w)(?:" + "|".join(SHELLS) + r")(?!\w)")
WRAPPERS = frozenset({
    "env", "command", "exec", "nohup", "xargs", "busybox", "nice", "setsid", "time", "stdbuf", "timeout",
    "sudo", "doas", "caffeinate", "unbuffer", "arch", "ionice", "chrt", "flock",
})
_INTERP = re.compile(r"(?:python[\d.]*|perl[\d.]*|ruby|node|nodejs|php[\d.]*|osascript)")
_PWSH = re.compile(r"(?:pwsh|powershell)(?:\.exe)?")
_FETCHER = re.compile(r"\b(?:curl|wget)\b")
_WORD = re.compile(r"[\w/.$~-]++")
_NUMBER = re.compile(r"[\d.]+[smhd]?")
_ASSIGN = re.compile(r"\w+=")
_REDIRECT = re.compile(r"\d*+>(?!=)")
STDIN_MARKERS = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
_PY_PROGRAM_LONG = ("--eval", "--print", "--command")
_PWSH_PROGRAM = frozenset({"-c", "-command", "-commandwithargs", "-cwa", "-e", "-ec", "-encodedcommand", "-f",
                           "-file"})
_PWSH_STDIN_OPT = frozenset({"-c", "-command", "-f", "-file"})

_TOKEN_STOP = frozenset(" \t|;&<>()`") | LINE_BREAKS
_TERMINATORS = frozenset("|;&") | LINE_BREAKS


def _is_hspace(c: str) -> bool:
    return c.isspace() and c not in LINE_BREAKS


def _basename(tok: str) -> str:
    return tok.rsplit("/", 1)[-1]


class _Scan:
    """Shared state for one deny check over one (lower-cased) reading."""

    def __init__(self, s: str):
        self.s = s
        self.n = len(s)

    def skip_space(self, i: int) -> int:
        s, n = self.s, self.n
        while i < n and _is_hspace(s[i]):
            i += 1
        return i

    def token(self, i: int) -> tuple[str, str, int]:
        """Read one token at i (non-space). Returns (text, kind, end)."""
        s, n = self.s, self.n
        if i >= n:
            return "", "", i
        c = s[i]
        if c in "'\"":
            j = i + 1
            while j < n and s[j] != c and s[j] not in LINE_BREAKS:
                j += 1
            if j < n and s[j] == c:
                j += 1
            return s[i:j], "quoted", j
        if c == "`" or (c == "$" and i + 1 < n and s[i + 1] == "("):
            # Content runs to the first `)` or backtick (precomputed, so a
            # long unclosed run is never rescanned from every pipe).
            j = i + (1 if c == "`" else 2)
            close = self.close[j]
            self.last_subst_shell = self.shell[j] < close
            return s[i:j], "subst", min(close + 1, n)
        if c in _TOKEN_STOP:
            return "", "", i
        j = i
        while j < n and s[j] not in _TOKEN_STOP and not (s[j] == "$" and j + 1 < n and s[j + 1] == "("):
            j += 1
        return s[i:j], "bare", j

    # -- what a pipe feeds

    def runner(self, tok: str, kind: str) -> bool:
        if kind == "subst":
            return self.last_subst_shell
        if kind == "quoted":
            inner = tok.strip("'\"")
            return inner.startswith(("$shell", "${shell")) or _SHELL_START.fullmatch(_basename(inner)) is not None \
                or (_SHELL_START.match(_basename(inner)) is not None and "/" in inner)
        if tok.startswith(("$shell", "${shell")):
            return True
        if _SHELL_START.match(_basename(tok)):
            return True
        return any(c in tok for c in "?*[")

    def at_command_end(self, i: int) -> bool:
        s, n = self.s, self.n
        i = self.skip_space(i)
        if i >= n or s[i] in ";&|)#" or s[i] in LINE_BREAKS:
            return True
        return _REDIRECT.match(s, i) is not None

    def _marker_here(self, i: int) -> bool:
        tok, kind, j = self.token(i)
        if kind != "bare" or tok not in STDIN_MARKERS:
            return False
        return j >= self.n or self.s[j] in " \t;&|)" or _is_hspace(self.s[j]) or self.s[j] in LINE_BREAKS

    def interp_reads_stdin(self, i: int, pwsh: bool) -> bool:
        while True:
            if self.at_command_end(i):
                return True
            i = self.skip_space(i)
            if self._marker_here(i):
                return True
            tok, kind, j = self.token(i)
            if kind != "bare" or not tok.startswith("-"):
                return False
            if pwsh:
                if tok in _PWSH_STDIN_OPT:
                    k = self.skip_space(j)
                    return self._marker_here(k)
                if tok in _PWSH_PROGRAM:
                    return False
                i = j
                k = self.skip_space(j)
                if not self.at_command_end(k) and not self._marker_here(k):
                    v, _vkind, vj = self.token(k)
                    if v and not v.startswith("-"):
                        i = vj
                continue
            if tok == "--":
                return self._marker_here(self.skip_space(j))
            if tok.startswith("--"):
                if tok.split("=", 1)[0] in _PY_PROGRAM_LONG:
                    return False
            elif any(ch in "cemrp" for ch in tok[1:]):
                return False
            i = j

    def feeds_runner(self, i: int, fetch_arg: bool) -> bool:
        """Does the pipe segment starting at i run a shell (or a stdin interpreter)?"""
        s, n = self.s, self.n
        while True:
            i = self.skip_space(i)
            if i < n and s[i] in "({":
                i += 1
                continue
            break
        in_wrapper = False
        while True:
            i = self.skip_space(i)
            if i >= n or s[i] in _TERMINATORS:
                return False
            tok, kind, j = self.token(i)
            if not tok:
                return False
            if self.runner(tok, kind):
                return True
            base = _basename(tok)
            if kind == "bare" and tok in ("source", "."):
                k = self.skip_space(j)
                return self._marker_here(k)
            if fetch_arg and kind == "bare":
                if _INTERP.fullmatch(base):
                    return self.interp_reads_stdin(j, False)
                if _PWSH.fullmatch(base):
                    return self.interp_reads_stdin(j, True)
            if kind == "bare" and base in WRAPPERS:
                in_wrapper = True
                i = j
                continue
            if in_wrapper and (
                tok.startswith("-") or "/" in tok or _NUMBER.fullmatch(tok) or _ASSIGN.match(tok)
            ):
                i = j
                continue
            return False

    def fetch_pipes(self) -> bool:
        """Forms 1 and 3: a fetch piped into a shell or stdin interpreter."""
        s, n = self.s, self.n
        fetch_at = {m.start(): m.end() for m in _FETCHER.finditer(s)}
        if not fetch_at:
            return False
        active = arg = nonblank = False
        i = 0
        while i < n:
            c = s[i]
            if c in LINE_BREAKS:
                active = nonblank = False
                i += 1
                continue
            end = fetch_at.get(i)
            if end is not None:
                active = nonblank = True
                k = end
                arg = False
                if k < n and _is_hspace(s[k]):
                    k = self.skip_space(k)
                    arg = k < n and s[k] != "|" and s[k] not in LINE_BREAKS
                i = end
                continue
            if c == "|":
                if i + 1 < n and s[i + 1] == "|":
                    nonblank = False
                    i += 2
                    continue
                j = i + 2 if i + 1 < n and s[i + 1] == "&" else i + 1
                if active and nonblank and self.feeds_runner(j, arg):
                    return True
                nonblank = False
                i = j
                continue
            if c == ">" and i + 1 < n and s[i + 1] == "(":
                if active and self.feeds_runner(i + 2, arg):
                    return True
                nonblank = False
                i += 2
                continue
            if c in ";&":
                nonblank = False
            elif not c.isspace():
                nonblank = True
            i += 1
        return False

    # -- substitutions whose content contains a fetch

    def tables(self) -> None:
        s, n = self.s, self.n
        close = [n] * (n + 1)
        nxt = n
        for i in range(n - 1, -1, -1):
            if s[i] in ")`":
                nxt = i
            close[i] = nxt
        self.close = close
        self.fetch = self._next_table(_FETCHER)
        self.shell = self._next_table(_SHELL_WORD)

    def _next_table(self, pattern: re.Pattern) -> list[int]:
        """t[i]: start of the first match of `pattern` at or after i (n if none)."""
        n = self.n
        starts = {m.start() for m in pattern.finditer(self.s)}
        table = [n] * (n + 1)
        nxt = n
        for i in range(n - 1, -1, -1):
            if i in starts:
                nxt = i
            table[i] = nxt
        return table

    def subst_fetches(self, content_start: int) -> bool:
        f = self.fetch[content_start] if content_start <= self.n else self.n
        return f < self.n and f + 4 <= self.close[content_start]

    def opener(self, i: int) -> int:
        """Length of a substitution opener at i (`$(`, `<(`, `=(`, backtick), else 0."""
        s, n = self.s, self.n
        c = s[i]
        if c == "`":
            return 1
        if i + 1 < n and s[i + 1] == "(":
            if c in "$<":
                return 2
            if c == "=" and (i == 0 or not (s[i - 1].isalnum() or s[i - 1] in "_]")):
                return 2
        return 0

    def starter_handed_fetch(self) -> bool:
        """Form 2: sh/eval/source/. handed a substitution that fetches."""
        s, n = self.s, self.n
        starters: set[int] = set()
        for m in _WORD.finditer(s):
            w = m.group()
            if w in ("eval", "source") or _SHELL_START.fullmatch(_basename(w)):
                starters.add(m.start())
            elif w == ".":
                k = m.start() - 1
                while k >= 0 and _is_hspace(s[k]):
                    k -= 1
                if k < 0 or s[k] in ";&|(" or s[k] in LINE_BREAKS:
                    starters.add(m.start())
        if not starters:
            return False
        depth = 0
        starter = in_tick = False
        i = 0
        while i < n:
            if i in starters:
                starter = True
            c = s[i]
            if c == "`":
                if not in_tick and starter and self.subst_fetches(i + 1):
                    return True
                in_tick = not in_tick
                i += 1
                continue
            k = self.opener(i)
            if k:
                if starter and self.subst_fetches(i + k):
                    return True
                depth += 1
                i += k
                continue
            if c == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and (c in ";&|" or c in LINE_BREAKS):
                starter = False
            i += 1
        return False

    def interpreter_program_fetch(self) -> bool:
        """Form 4: an interpreter whose program is a substitution that fetches."""
        s, n = self.s, self.n
        for m in _WORD.finditer(s):
            w = m.group()
            if w.startswith("-") or (m.start() > 0 and s[m.start() - 1] == "-"):
                continue
            base = _basename(w)
            if not (_INTERP.fullmatch(base) or _PWSH.fullmatch(base)):
                continue
            i = m.end()
            while True:
                k = self.skip_space(i)
                if k == i or k >= n:
                    break
                if s[k] in "'\"":
                    k += 1
                    if k < n and self.opener(k) and self.subst_fetches(k + self.opener(k)):
                        return True
                    break
                if self.opener(k):
                    if self.subst_fetches(k + self.opener(k)):
                        return True
                    break
                if s[k] == "-":
                    tok, _kind, j = self.token(k)
                    if not tok:
                        break
                    i = j
                    continue
                break
        return False


def unix_deny(text: str) -> bool:
    """The Unix deny patterns (spec 1.4.1) on an already-normalised reading."""
    if _SIMPLE_DENY.search(text):
        return True
    for m in _RM.finditer(text):
        flags = m.group(1).lower()
        if "r" in flags and "f" in flags:
            return True
    s = text.lower()
    if "curl" not in s and "wget" not in s:
        return False
    scan = _Scan(s)
    scan.tables()
    if scan.fetch_pipes():
        return True
    return scan.starter_handed_fetch() or scan.interpreter_program_fetch()


def dangerous_shell(text: str) -> bool:
    if unix_deny(deny_normalize(text)):
        return True
    joined = join_continuations(text)
    return joined != text and unix_deny(deny_normalize(joined))


# --------------------------------------------------------------------------- self-launch

_PRE = r"(?:^|(?<=[\s;&|(`'\"" + _LB_CLASS + r"]))"
_PATH = r"(?:[\w.~:%$-]*+[/\\])*+"
_AGENT = re.compile(
    _PRE
    + r"(?:"
    + _PATH + r"(?:python[\d.]*+|py)(?:\.exe)?[\"']?(?:\s++-(?!m\s)[\w-]++)*+\s++-m\s++palantiri(?:\.cli)?"
    + r"|(?:uvx\s++|pipx\s++run\s++|uv\s++run\s++|uv\s++tool\s++run\s++)?"
    + r"(?:" + _PATH + r"|[\"'][^\"'" + _LB_CLASS + r"]*?[/\\])?palantiri(?:-client)?(?:\.exe)?[\"']?"
    + r")\s++(?:run|serve|connect|mcp)\b",
    re.IGNORECASE,
)
_CHECKS_OFF = re.compile(
    r"(?<!\S)(?:--y|--no-c|--confirmations(?:\s++|=)[\"']?off\b|--confirm(?:\s++|=)[\"']?yes\b)", re.IGNORECASE
)
SELF_LAUNCH_DENY = "starts another Palantiri agent with its checks off"
SELF_LAUNCH_CONFIRM = "starts another Palantiri agent"
_CMD_END = frozenset(";&|`)") | LINE_BREAKS
_BACK_OVER = frozenset("'\"(`")


def command_position(s: str, i: int) -> bool:
    k = i - 1
    saw_break = False
    while k >= 0 and (s[k].isspace() or s[k] in _BACK_OVER or s[k] in LINE_BREAKS):
        if s[k] in LINE_BREAKS:
            saw_break = True
        k -= 1
    if k < 0 or saw_break:
        return True
    c = s[k]
    if c in ";&|" or c in LINE_BREAKS:
        return True
    return c == "$" and k + 1 < len(s) and s[k + 1] == "("


def _command_ends(s: str) -> list[int]:
    """end[i]: where the command starting (outside quotes) at i ends."""
    n = len(s)
    nxt = {"'": [n] * (n + 1), '"': [n] * (n + 1)}
    nlb = [n] * (n + 1)
    a = b = lb = n
    for i in range(n - 1, -1, -1):
        c = s[i]
        if c == "'":
            a = i
        elif c == '"':
            b = i
        elif c in LINE_BREAKS:
            lb = i
        nxt["'"][i], nxt['"'][i], nlb[i] = a, b, lb
    end = [n] * (n + 1)
    for i in range(n - 1, -1, -1):
        c = s[i]
        if c in _CMD_END:
            end[i] = i
        elif c in "'\"":
            k = nxt[c][i + 1]
            end[i] = end[k + 1] if k < nlb[i + 1] and k < n else end[i + 1]
        else:
            end[i] = end[i + 1]
    return end


def _self_launch_one(s: str) -> str | None:
    result = None
    ends = None
    flags = None
    for m in _AGENT.finditer(s):
        if result is None:
            result = CONFIRM
        if not command_position(s, m.start()):
            continue
        if ends is None:
            ends = _command_ends(s)
            flags = [f.start() for f in _CHECKS_OFF.finditer(s)]
        stop = ends[m.end()]
        k = bisect.bisect_left(flags, m.end())
        if k < len(flags) and flags[k] < stop:
            return DENY
    return result


def self_launch(text: str) -> tuple[str, str] | None:
    """Typing a command that starts another Palantiri agent (spec 1.4.5)."""
    result = None
    for reading in (join_continuations(text), join_continuations(deny_normalize(text))):
        r = _self_launch_one(reading)
        if r == DENY:
            return DENY, SELF_LAUNCH_DENY
        result = result or r
    return (CONFIRM, SELF_LAUNCH_CONFIRM) if result else None


# --------------------------------------------------------------------------- text rules

DANGEROUS = "dangerous shell text"
MULTILINE = "multiline text presses Return"


def text_rules(text: str, platform: str = "macos") -> tuple[str, str] | None:
    """Deny for dangerous shell text; deny/confirm for self-launch (spec 1.4)."""
    if not text:
        return None
    if dangerous_shell(text):
        return DENY, DANGEROUS
    # Windows deny check (1.4.2) is a later feature.
    return self_launch(text)


# --------------------------------------------------------------------------- rule check


def is_typed(cmd: Command) -> bool:
    return cmd.verb in ("type", "el_type")


def typed_chords(text: str, held: frozenset[str]) -> Iterable[frozenset[str]]:
    for ch in text:
        yield held | {char_key(ch)}


def rule_check(cmd: Command, held: Iterable[str] = (), platform: str = "macos") -> tuple[str, str] | None:
    """Hard rules for one command given the keys held (unsided, no mouse)."""
    held_set = frozenset(unsided(k) for k in held) - {"mouse"}
    if is_typed(cmd):
        text = cmd.text or ""
        v = text_rules(text, platform)
        if v:
            return v
        if has_line_break(text):
            return CONFIRM, MULTILINE
        if held_set & CHORD_MODIFIERS:
            for chord in typed_chords(text, held_set):
                hit = combo_check(chord, platform)
                if hit:
                    return hit
        return None
    if cmd.verb == "press" or (cmd.verb == "hold" and not cmd.mouse and cmd.keys):
        own = frozenset(unsided(k) for k in cmd.keys)
        down = own | held_set
        if not down:
            return None
        if cmd.verb == "press" or not own <= MODIFIERS or not down <= MODIFIERS:
            return combo_check(down, platform)
    return None


def keys_down_chords(cmd: Command, held: Iterable[str]) -> list[frozenset[str]]:
    """Every key set this command forms with the held keys (for the close check)."""
    held_set = frozenset(unsided(k) for k in held) - {"mouse"}
    if is_typed(cmd):
        if held_set & CHORD_MODIFIERS:
            return list(typed_chords(cmd.text or "", held_set))
        return []
    if cmd.verb == "press" or (cmd.verb == "hold" and not cmd.mouse and cmd.keys):
        return [frozenset(unsided(k) for k in cmd.keys) | held_set]
    return []


# --------------------------------------------------------------------------- needs_risk_check

FOCUS_KEYS = frozenset({"space", "return"})
_ALWAYS_CHECKED = frozenset({"click", "double", "drag", "type", "open", "el_press", "el_type"})


def needs_risk_check(cmd: Command, *, mode: str = "mutating", mouse_held: bool = False,
                     platform: str = "macos") -> bool:
    if mode == "off":
        return False
    v = cmd.verb
    if v in ("hold", "release") and cmd.mouse:
        return True
    if v == "release" and cmd.release_all:
        return mouse_held
    keys = frozenset(unsided(k) for k in cmd.keys)
    if v in ("press", "hold") and keys & FOCUS_KEYS:
        return True
    if v == "hold":
        return bool(keys - MODIFIERS - SAFE_KEYS)
    if v in _ALWAYS_CHECKED:
        return True
    if v == "press":
        if not keys or keys <= SAFE_KEYS or safe_combo(keys, platform):
            return False
        return True
    return False


__all__ = [
    "ALLOW",
    "CHORD_MODIFIERS",
    "CONFIRM",
    "DENY",
    "LINE_BREAKS",
    "close_combo",
    "combo_check",
    "command_position",
    "dangerous_shell",
    "deny_normalize",
    "has_line_break",
    "join_continuations",
    "keys_down_chords",
    "needs_risk_check",
    "rule_check",
    "safe_combo",
    "self_launch",
    "text_rules",
    "unix_deny",
]
