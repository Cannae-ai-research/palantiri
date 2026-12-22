"""`palantiri` command line: serve, run, doctor, providers, version."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from palantiri import __version__, redact
from palantiri.config import ConfigError, load

PING_TEXT = "Reply with the single word: ok"


# --------------------------------------------------------------------------- helpers


def _print(*a, **k) -> None:
    print(*a, **k, flush=True)


def _overrides(args, *names: str) -> dict:
    return {n: getattr(args, n, None) for n in names}


def _provider_id(spec: str) -> str:
    return (spec or "").split(":", 1)[0].strip().lower()


def _missing_env(spec: str) -> str | None:
    from palantiri.models.catalog import missing_settings

    miss = missing_settings(_provider_id(spec))
    return miss[0].env if miss else None


def _key_env(spec: str) -> str | None:
    from palantiri.models.catalog import BY_ID

    info = BY_ID.get(_provider_id(spec))
    if info is None:
        return None
    for s in info.settings:
        if s.secret and not s.optional:
            return s.env
    return None


def python_origin() -> str:
    prefix = Path(sys.prefix)
    # Palantiri.app/Contents/Resources/brain/python
    if prefix.name == "python" and prefix.parent.name == "brain" and prefix.parent.parent.name == "Resources":
        return "bundled in Palantiri.app"
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return f"venv {sys.prefix}"
    return "not bundled"


def serve_notes(cfg) -> list[str]:
    """Adjust config for an unattended brain; return plain-words notes."""
    notes = []
    from palantiri.models.catalog import BY_ID

    dec_id = _provider_id(cfg.decider)
    if dec_id in BY_ID and _missing_env(cfg.decider):
        notes.append(f"decider {cfg.decider} has no key ({_missing_env(cfg.decider)}); using the offline local "
                     "checker")
        cfg.decider = "local"
    env = _missing_env(cfg.provider)
    app_keys = {k.strip() for k in os.environ.get("PALANTIRI_APP_KEYS", "").split(",") if k.strip()}
    if env:
        if os.environ.get("PALANTIRI_APP_KEYS") is not None:
            notes.append(f"model {cfg.provider} needs {env}, which is not saved in Palantiri.app; tasks will fail "
                         "until you paste it in Settings > Models")
        else:
            notes.append(f"model {cfg.provider} needs {env}; tasks will fail until you export {env}=... before "
                         "starting this brain (keys saved in the app reach only the brain the app starts)")
    else:
        key = _key_env(cfg.provider)
        if key:
            src = "saved in Palantiri.app" if key in app_keys else "from this environment"
            notes.append(f"model {cfg.provider} uses {key}, {src}")
    if _provider_id(cfg.stt) == "whisper-local":
        from palantiri.voice.stt import LocalURLError, WhisperLocalSTT

        try:
            notes.append(f"speech to text at {WhisperLocalSTT().base_url}: audio stays on this Mac")
        except LocalURLError as exc:
            notes.append(f"local speech to text refused: {exc}")
    if cfg.stt_language:
        from palantiri.voice.transcript import language_name, normalize_language

        notes.append(f"spoken language: {language_name(normalize_language(cfg.stt_language))}")
    return notes


# --------------------------------------------------------------------------- serve


def cmd_serve(args) -> int:
    cfg = load(args.config, _overrides(args, "provider", "decider", "stt", "stt_language", "runs_dir"))
    if args.runs_dir:
        cfg.log_sessions = True
    if cfg.stt_language:
        from palantiri.voice.transcript import normalize_language

        try:
            normalize_language(cfg.stt_language)
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
    import logging

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    _print(f"brain python: {sys.executable} (Python {sys.version.split()[0]}, {python_origin()})")
    for note in serve_notes(cfg):
        _print(f"note: {note}")
    from palantiri.server.hub import port_in_use, run_server, watch_stdin_for_exit
    from palantiri.server.owner import Owner

    owner = Owner.from_environment()
    if os.environ.get("PALANTIRI_EXIT_WITH_APP") == "1":
        watch_stdin_for_exit()

    def ready() -> None:
        from palantiri.voice.stt import resolve_spec

        stt = resolve_spec(cfg.stt)
        _print(f"brain listening on ws://{args.host}:{args.port}/v1/session "
               f"(provider={cfg.provider} decider={cfg.decider} stt={stt})")

    try:
        asyncio.run(run_server(cfg, args.host, args.port, owner=owner, on_ready=ready))
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        if port_in_use(exc):
            print(f"error: port {args.port} is already in use. Another brain may be running (check with: lsof -i "
                  f":{args.port}), or pass --port.", file=sys.stderr)
            return 2
        raise
    return 0


# --------------------------------------------------------------------------- run


class RunLog:
    """One private JSONL file per run (frames are never stored)."""

    def __init__(self, runs_dir: str):
        d = Path(runs_dir).expanduser()
        if not d.exists():
            d.mkdir(mode=0o700, parents=True)
        self.id = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        self.path = d / f"{self.id}.jsonl"
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self._f = os.fdopen(fd, "a", encoding="utf-8")
        self._t0 = time.monotonic()

    def write(self, type_: str, **fields) -> None:
        rec = {"t": round(time.monotonic() - self._t0, 4), "type": type_, **fields}
        self._f.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
        self._f.flush()

    def close(self) -> None:
        self._f.close()


def capture_frame(max_edge: int = 1280, path: str | None = None) -> tuple[bytes, int, int]:
    """A screenshot of the main display (`screencapture -x`), or an image file, as a JPEG <= max_edge."""
    from PIL import Image

    if path:
        src = path
        cleanup = None
    else:
        fd, src = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cleanup = src
        try:
            proc = subprocess.run(["screencapture", "-x", "-t", "png", src], capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as exc:
            os.unlink(src)
            raise RuntimeError(f"screencapture failed ({exc})") from None
        if proc.returncode != 0 or os.path.getsize(src) == 0:
            os.unlink(src)
            raise RuntimeError("screencapture produced no image (Screen Recording permission for this terminal?)")
    try:
        img = Image.open(src).convert("RGB")
        img.load()
    finally:
        if cleanup:
            os.unlink(cleanup)
    w, h = img.size
    scale = min(1.0, max_edge / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue(), img.size[0], img.size[1]


def timing_table(timings) -> list[str]:
    rows = ["  line        obs     net     inf    line    disp     app      fb   (ms)"]
    for m in timings:
        r = m.report()

        def f(k):
            v = r.get(k)
            return f"{v:7.1f}" if isinstance(v, (int, float)) else "      -"

        rows.append(f"  {m.cmd_id[:9]:9} {f('obs')} {f('net')} {f('inf')} {f('line')} {f('disp')} {f('app')} "
                    f"{f('fb')}")
    rows.append("  obs=frame age at request, net=to headers, inf=to first token of the line, line=writing it, "
                "disp=gate+dispatch, app=screen reaction, fb=until the model saw it")
    return rows


async def _transcribe_file(path: str, cfg) -> str:
    from palantiri.voice.audio import heard_speech, read_wav
    from palantiri.voice.stt import make_stt
    from palantiri.voice.transcript import clean, normalize_language

    pcm, rate = read_wav(path)
    if not heard_speech(pcm, rate):
        return ""
    stt = make_stt(cfg.stt, language=normalize_language(cfg.stt_language))
    return clean(await stt.transcribe(pcm, rate))


def cmd_run(args) -> int:
    cfg = load(args.config, _overrides(args, "provider", "decider", "max_turns", "stt", "stt_language", "runs_dir"))
    if args.live:
        print("error: live input from the terminal is not available in this build; use Palantiri.app for "
              "Background or Drive, or run without --live for a dry run", file=sys.stderr)
        return 2
    text = (args.text or "").strip()
    if not text and not args.voice_file:
        print("nothing to do: pass --text or --voice-file", file=sys.stderr)
        return 2
    if args.voice_file:
        try:
            text = asyncio.run(_transcribe_file(args.voice_file, cfg))
        except Exception as exc:  # noqa: BLE001
            print(f"error: transcription failed: {redact.one_line(exc, 200)}", file=sys.stderr)
            return 3
        if not text:
            print("no speech heard", file=sys.stderr)
            return 1
        _print(f"heard: {text}")
    return asyncio.run(_run(args, cfg, text))


async def _run(args, cfg, text: str) -> int:
    from palantiri.decide import LocalDecider, make_decider
    from palantiri.frames import Frame, FrameRing
    from palantiri.models.planner import MissingKey, PlannerModel
    from palantiri.planner.loop import Brain, DryRunSink, user_message
    from palantiri.safety.gate import Gate
    from palantiri.tasks import TaskStore

    log = RunLog(cfg.runs_dir)
    try:
        _print(f"palantiri {__version__} | mode=dry-run (nothing is injected) | session {log.id}")
        try:
            model = PlannerModel(cfg.provider)
            model.check_key()
        except MissingKey as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        try:
            if _provider_id(cfg.decider) not in ("local", "fake") and _missing_env(cfg.decider):
                _print(f"note: the decider {cfg.decider} has no key; using the offline local checker")
                decider = LocalDecider()
            else:
                decider = make_decider(cfg.decider, cfg)
        except Exception:  # noqa: BLE001
            decider = LocalDecider()
        _print(f"provider={model.name} decider={getattr(decider, 'name', cfg.decider)}")
        public = {k: v for k, v in cfg.public_dict().items() if k not in ("key_envs",)}
        log.write("session", version=__version__, live=False, provider=model.name, decider=cfg.decider,
                  config=public)
        try:
            jpeg, w, h = await asyncio.to_thread(capture_frame, cfg.max_edge, args.frame)
        except Exception as exc:  # noqa: BLE001
            print(f"capture unavailable: {exc}", file=sys.stderr)
            return 2
        clock_t0 = time.monotonic()
        ring = FrameRing(cfg.ring_size, )
        ring.push(Frame(jpeg, w, h, 0.0, 1, meta={"display": 0}))

        def on_line(raw: str, events: list[str]) -> None:
            if not args.quiet:
                _print(f"  -> {raw}" + (f"   [{'; '.join(events)}]" if events else ""))

        sink = DryRunSink(clock=lambda: time.monotonic() - clock_t0, on_line=on_line)
        gate = Gate(decider, platform="macos", threshold=cfg.risk_threshold, timeout_s=cfg.risk_timeout_s,
                    risk_check=cfg.risk_check, fast_path=cfg.risk_fast_path, confirmations=not args.no_confirm,
                    dry_run=True)
        brain = Brain(model, gate, sink, ring, None, TaskStore(), decider, cfg, mode="dry-run", app_client=False,
                      clock=lambda: time.monotonic() - clock_t0, use_tables=False)
        try:
            result = await brain.run(text)
        except (KeyboardInterrupt, asyncio.CancelledError):
            brain.kill("Ctrl+C")
            _print("stopped (Ctrl+C); held keys released")
            return 130
        for m in result.timings:
            log.write("timing", **m.report())
        log.write("run_done", status=result.status, summary=result.summary)
        line = f"result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"
        if result.status == "unverified":
            line += f": claimed '{result.summary}' but {result.error}"
        else:
            if result.summary:
                line += f": {result.summary}"
            if result.error:
                line += f" [{user_message(result)}]"
        _print(line)
        if result.timings and not args.quiet:
            for row in timing_table(result.timings):
                _print(row)
        _print(f"log: {log.path}")
        ok = result.status in ("done", "asked", "max_turns") or result.status == "unverified"
        return 0 if ok else 1
    finally:
        log.close()


# --------------------------------------------------------------------------- doctor


def _brain_running(host: str = "127.0.0.1", port: int = 8765) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


async def ping(spec: str) -> str:
    from palantiri.models.planner import Message, PlannerModel

    t0 = time.monotonic()
    first = None
    parts: list[str] = []
    try:
        model = PlannerModel(spec)
        async for piece in model.stream([Message("user", PING_TEXT)], (), 20):
            if first is None:
                first = time.monotonic()
            parts.append(piece)
    except Exception as exc:  # noqa: BLE001
        return f"FAIL {type(exc).__name__}: {redact.one_line(exc, 160)}"
    text = "".join(parts).strip()
    if not text:
        return "FAIL no text returned within the 20-token ping limit"
    total = (time.monotonic() - t0) * 1000
    ft = ((first or time.monotonic()) - t0) * 1000
    return f"ok  first token {ft:.0f} ms, total {total:.0f} ms, reply '{text[:20]}'"


def cmd_doctor(args) -> int:
    from palantiri.models.catalog import PROVIDERS, missing_settings

    cfg = load(args.config, _overrides(args, "provider", "decider", "stt", "stt_language"))
    fixes: list[str] = []
    _print(f"palantiri {__version__} doctor")
    _print("\nPermissions")
    _print("  Screen Recording, Accessibility, Input Monitoring and Microphone are granted to Palantiri.app and")
    _print("  cannot be checked from Python; the app's onboarding shows their state.")
    _print("\nBrain")
    for mod in ("websockets", "httpx", "PIL", "numpy", "pydantic", "anthropic", "openai"):
        try:
            m = __import__(mod)
            _print(f"  {mod:10} ok ({getattr(m, '__version__', '?')})")
        except Exception as exc:  # noqa: BLE001
            _print(f"  {mod:10} MISSING ({type(exc).__name__})")
            fixes.append(f"Install the brain's dependencies: pip install -e brain (missing {mod})")
    _print("\nProvider keys (env var names only, values never printed)")
    usable = []
    for p in PROVIDERS:
        miss = missing_settings(p.id)
        if not p.settings:
            status = "needs no key"
        elif miss:
            status = "missing (" + " | ".join(s.env for s in miss) + ")"
        else:
            found = [s.env for s in p.settings if os.environ.get(s.env, "").strip()]
            status = "found in $" + ", $".join(found) if found else "ok"
        if not miss and p.id != "demo":
            usable.append(p.id)
        _print(f"  {p.id:22} {status}")
    _print(f"\nConfigured: provider={cfg.provider} decider={cfg.decider} stt={cfg.stt}")
    env = _missing_env(cfg.provider)
    key = _key_env(cfg.provider)
    if env:
        _print(f"FAIL: its key {env} is NOT set in this terminal, so every request to a brain started here fails.")
        fixes.append(f"The configured model {cfg.provider} needs {env}, which is not set. Set {env} in your "
                     "environment, or pick another model with --provider.")
    elif key:
        _print(f"Selected model: {cfg.provider}. Its key {key} is available here.")
    else:
        _print(f"Selected model: {cfg.provider} (needs no key)")
    if not usable:
        fixes.append("No model is reachable: export OPENROUTER_API_KEY (or another provider key), sign in to an agent tool, or "
                     "try the offline demo: palantiri run --provider demo --text hi")
    running = _brain_running()
    _print("Brain on 127.0.0.1:8765: " + ("running" if running else "not running (start it with: palantiri serve)"))
    from palantiri.voice.stt import resolve_spec

    vendor = _provider_id(resolve_spec(cfg.stt))
    if vendor == "whisper-local":
        from palantiri.voice.stt import LocalURLError, WhisperLocalSTT

        try:
            voice = asyncio.run(WhisperLocalSTT().probe())
        except LocalURLError as exc:
            voice = f"REFUSED: {exc}"
        _print(f"Voice: whisper-local {voice}")
    elif vendor == "fake":
        _print("Voice: scripted (fake)")
    else:
        from palantiri.voice.stt import BASE_URLS, KEY_ENVS

        missing = not any(os.environ.get(e, "").strip() for e in KEY_ENVS.get(vendor, ()))
        _print(f"Voice: audio is sent to {BASE_URLS.get(vendor, vendor)}" + (" (key missing)" if missing else ""))
    if args.ping:
        _print("\nPing (tiny text requests, provider charges may apply)")
        specs = args.ping_spec or ([cfg.provider] if not env else [])
        for spec in specs:
            res = asyncio.run(ping(spec))
            _print(f"  {spec}: {res}")
            if res.startswith("FAIL"):
                fixes.append(f"{spec} did not answer the ping: {res[5:]}")
    if _provider_id(cfg.decider) not in ("local", "fake") and _missing_env(cfg.decider):
        _print(f"\nNote: the decider {cfg.decider} has no key, so the offline local checker is used.")
    if fixes:
        _print(f"\nTo fix ({len(fixes)}):")
        for i, f in enumerate(fixes, 1):
            _print(f"  {i}. {f}")
    else:
        _print('\nAll good. Try a safe dry run: palantiri run --text "open the Downloads folder"')
    return 0


# --------------------------------------------------------------------------- providers, version


def cmd_providers(args) -> int:
    from palantiri.models.catalog import PROVIDERS, as_json, has_credentials

    if args.json:
        _print(json.dumps(as_json(), indent=2))
        return 0
    for p in PROVIDERS:
        if p.cli:
            mark = "installed (uses its own sign-in)" if has_credentials(p.id) else f"not installed ({p.cli})"
        else:
            mark = "ready" if has_credentials(p.id) else "needs " + ", ".join(
                s.env for s in p.settings if not s.optional)
        example = f"{p.id}:{p.example_model}" if p.example_model else p.id
        _print(f"{p.id:22} {p.label:32} e.g. {example:42} {mark}")
    return 0


def cmd_detect(args) -> int:
    """Probe every provider whose credentials are present; print the ones that answer."""
    from palantiri.models.detect import as_json, detect

    found = asyncio.run(detect(args.only or None))
    if args.json:
        _print(as_json(found))
        return 0
    if not found:
        _print("No model providers found: no saved keys or signed-in agent tools.")
        return 1
    for f in found:
        mark = f"works ({f.ms} ms)" if f.works else f"not working: {f.detail}"
        _print(f"{f.spec:44} {mark}")
    return 0 if any(f.works for f in found) else 1


def cmd_models(args) -> int:
    """List the models each provider offers (live from your credentials when possible)."""
    from palantiri.models.catalog import PROVIDERS
    from palantiri.models.listing import as_json, list_all

    ids = args.provider or [p.id for p in PROVIDERS]
    lists = asyncio.run(list_all(ids))
    if args.json:
        _print(as_json(lists))
        return 0
    for m in lists:
        shown = ", ".join(x or "(default)" for x in m.models[:12]) or "-"
        more = f" (+{len(m.models) - 12} more)" if len(m.models) > 12 else ""
        _print(f"{m.provider:22} [{m.source}] {shown}{more}")
    return 0


def cmd_version(args) -> int:
    _print(f"palantiri {__version__}")
    return 0


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="palantiri", allow_abbrev=False,
                                description="Palantiri brain by Cannae ai")
    p.add_argument("--version", action="version", version=f"palantiri {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", allow_abbrev=False, help="run the brain for Palantiri.app")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--provider")
    s.add_argument("--decider")
    s.add_argument("--stt")
    s.add_argument("--config")
    s.add_argument("--stt-language", dest="stt_language")
    s.add_argument("--runs-dir", dest="runs_dir")
    s.set_defaults(func=cmd_serve)

    r = sub.add_parser("run", allow_abbrev=False, help="plan one task as a dry run")
    r.add_argument("--config")
    r.add_argument("--provider")
    r.add_argument("--decider")
    r.add_argument("--text")
    r.add_argument("--voice-file", dest="voice_file")
    r.add_argument("--stt")
    r.add_argument("--stt-language", dest="stt_language")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True)
    g.add_argument("--live", action="store_true")
    r.add_argument("--max-turns", dest="max_turns", type=int)
    r.add_argument("--runs-dir", dest="runs_dir")
    r.add_argument("--frame", help="use this image instead of a screenshot")
    r.add_argument("--no-confirm", dest="no_confirm", action="store_true")
    r.add_argument("--quiet", action="store_true")
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("doctor", allow_abbrev=False, help="check keys, dependencies and the brain")
    d.add_argument("--config")
    d.add_argument("--provider")
    d.add_argument("--decider")
    d.add_argument("--stt")
    d.add_argument("--stt-language", dest="stt_language")
    d.add_argument("--ping", action="store_true")
    d.add_argument("--ping-spec", dest="ping_spec", action="append")
    d.set_defaults(func=cmd_doctor)

    pr = sub.add_parser("providers", allow_abbrev=False, help="list model providers")
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(func=cmd_providers)

    ml = sub.add_parser("models", allow_abbrev=False, help="list the models each provider offers")
    ml.add_argument("--provider", action="append", metavar="PROVIDER", help="only this provider (repeatable)")
    ml.add_argument("--json", action="store_true")
    ml.set_defaults(func=cmd_models)

    dt = sub.add_parser("detect", allow_abbrev=False, help="find model providers that work on this Mac")
    dt.add_argument("--json", action="store_true")
    dt.add_argument("--only", action="append", metavar="PROVIDER", help="probe only this provider (repeatable)")
    dt.set_defaults(func=cmd_detect)

    v = sub.add_parser("version", allow_abbrev=False, help="print the version")
    v.set_defaults(func=cmd_version)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
