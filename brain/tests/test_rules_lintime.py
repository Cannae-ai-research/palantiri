"""Linear-time acceptance test (spec 1.4.6).

The matrix runs in a child process (this file run as a script) under a
watchdog: a catastrophic regex cannot be interrupted from inside the
process. The child prints one JSON line listing failures.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

from palantiri.safety.rules import dangerous_shell, self_launch

CAP = 2000
PREFIXES = ["", "curl x | ", "curl x | env", "curl x | python3", "curl x | pwsh", "curl x", "cmd /c ",
            "powershell", "$'", "echo $'"]
UNITS = [
    "python3", "python3 ", " -u", "-u", " --x", " -", " --", " /dev/stdin", " /dev/fd/0", "python3 -",
    "| python3", " 2>", ">", " #", "|", "||", " &", ")", "pwsh", " -a b", " -a", " -c", " b", " -c -", "env",
    "env ", " -a/b", "-a/b", " 1.2", "1.2", " a/b", "a/", " /b?", "/b?", "nohup ", "flock /l ", "/", "(", "( ",
    "{", "{ ", '"/', "'/", '"/a ', "`", "$(", "$(a", "|$(a", "/s?", "[a", "[a]", "sh", "sh ", "$SHELL", "${",
    "source -", ". ", "s?", "curl x | ", "curl x", "curl ", "| ", "wget x|", "cmd", "cmd ", "cmd/c", "/c", " /c",
    "-sc", " -sc", "/v:on", "/s/c", '"cmd" ', '"', "%comspec%", "$env:", "${env:", "$env:a\\", "a\\", "C:\\",
    "^", '"^', '/c "^', "[scriptblock]::create(", "= iex", "=iex(", "iex ", "iex(", "wmic shadowcopy ", "-a ",
    "-", "ſ", "-ſc ", "$'\\x41", "$'\\101", "$'\\x41'", "$'a", "$'\\x0a'", "\\x", "\\x41", "\\101", "\\x4", "\\1",
]
CHECKS = {"unix": dangerous_shell, "self_launch": self_launch}


def build(prefix, unit, count):
    return prefix + unit * count


def timed(fn, text, runs):
    best = float("inf")
    verdict = None
    for _ in range(runs):
        t0 = time.perf_counter()
        verdict = fn(text)
        best = min(best, time.perf_counter() - t0)
    return best * 1000, verdict


def check_pair(fn, prefix, unit):
    fill = max(1, (CAP - len(prefix)) // len(unit))
    half = max(1, fill // 2)
    for runs in (5, 15, 31):
        problems = []
        t = {}
        v = {}
        for count in (10, 20, 40, 80, half, fill):
            ms, verdict = timed(fn, build(prefix, unit, count), runs)
            t[count], v[count] = ms, verdict
            if ms > 200:
                problems.append(f"x{count} took {ms:.1f} ms")
        if t[fill] > 10:
            problems.append(f"cap took {t[fill]:.2f} ms")
        if t[40] >= 0.5 and t[80] > 3 * t[40]:
            problems.append(f"x40->x80 grew {t[80] / t[40]:.1f}x")
        if v[half] == v[fill] and t[half] >= 0.5 and t[fill] > 3 * t[half]:
            problems.append(f"half->cap grew {t[fill] / t[half]:.1f}x")
        if not problems:
            return None
    return problems


def main():
    failures = []
    for name, fn in CHECKS.items():
        for prefix in PREFIXES:
            for unit in UNITS:
                p = check_pair(fn, prefix, unit)
                if p:
                    failures.append({"check": name, "prefix": prefix, "unit": unit, "problems": p})
    print(json.dumps({"failures": failures}))


if __name__ == "__main__":
    sys.exit(main())


def test_deny_and_self_launch_checks_are_linear_time():
    try:
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())], capture_output=True, text=True, timeout=600
        )
    except subprocess.TimeoutExpired:
        raise AssertionError("linear-time check hung (catastrophic backtracking?)") from None
    assert proc.returncode == 0, proc.stderr[-2000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["failures"] == []


def test_self_launch_adversarial_input_is_fast():
    text = ("\u2028" * 1333 + "'a/palantiri' run " * 60)[:2000]
    best = min(timed(self_launch, text, 1)[0] for _ in range(5))
    assert best < 15
