"""The WebSocket server: one connection = one session at /v1/session."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import signal
import sys
import threading
from typing import Any, Callable

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed, InvalidMessage

from palantiri import wire
from palantiri.server.owner import Owner
from palantiri.server.session import CREATE_TIMEOUT_S, CreateRefused, Session

log = logging.getLogger("palantiri.hub")


class _ProbeFilter(logging.Filter):
    """A port probe (connect and close, or plain HTTP) is normal: no traceback for it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.getMessage() != "opening handshake failed" or not record.exc_info:
            return True
        exc = record.exc_info[1]
        while exc is not None:
            if isinstance(exc, (EOFError, ConnectionResetError, BrokenPipeError)):
                return False
            if isinstance(exc, InvalidMessage) and exc.__cause__ is None:
                return False
            exc = exc.__cause__
        return True


class Hub:
    def __init__(self, config, *, owner: Owner | None = None, session_factory: Callable[..., Session] | None = None):
        self.config = config
        self.owner = owner if owner is not None else Owner(None)
        self.session_factory = session_factory
        self.sessions: set[Session] = set()

    def _process_request(self, connection: ServerConnection, request) -> Any:
        if request.headers.get("Origin") is not None:
            return connection.respond(403, "browsers may not connect to the Palantiri brain\n")
        return None

    async def handler(self, ws: ServerConnection) -> None:
        if ws.request is None or ws.request.path != wire.PATH:
            await ws.close(1008, "expected /v1/session")
            return

        async def send(msg) -> None:
            await ws.send(msg)

        factory = self.session_factory or (lambda send_, cfg, owner: Session(send_, cfg, owner=owner))
        session = factory(send, self.config, self.owner)
        session.start()
        try:
            try:
                first = await asyncio.wait_for(ws.recv(), CREATE_TIMEOUT_S)
            except (asyncio.TimeoutError, ConnectionClosed):
                await ws.close(1008, "invalid session.create or missing consent")
                return
            prepare = getattr(session, "prepare", None)
            if prepare is not None:
                await prepare()
            try:
                session.open(first)
            except CreateRefused as exc:
                await ws.close(1008, exc.reason)
                return
            self.sessions.add(session)
            async for msg in ws:
                if isinstance(msg, bytes):
                    await session.handle_binary(msg)
                else:
                    await session.handle_text(msg)
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(session)
            await session.close()

    def serve(self, host: str, port: int):
        logging.getLogger("websockets.server").addFilter(_ProbeFilter())
        return serve(self.handler, host, port, max_size=wire.MAX_MESSAGE, process_request=self._process_request,
                     ping_interval=20, ping_timeout=60)


def watch_stdin_for_exit() -> None:
    """PALANTIRI_EXIT_WITH_APP=1: when stdin hits EOF (the app quit or died), terminate."""

    def run() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except Exception:  # noqa: BLE001
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=run, name="exit-with-app", daemon=True).start()


async def run_server(config, host: str, port: int, *, owner: Owner | None = None,
                     on_ready: Callable[[], None] | None = None) -> None:
    hub = Hub(config, owner=owner)
    async with hub.serve(host, port) as server:
        if on_ready is not None:
            on_ready()
        await server.serve_forever()


def port_in_use(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and exc.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1))
